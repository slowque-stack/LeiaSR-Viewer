"""Hears spoken prompts with Whisper (faster-whisper), for voice.py. It runs in a Python that has faster-whisper, such
as another AI program's, and stays, with the model loaded, as long as the AI search window is open.

    python whisper_worker.py --models <folder>|<folder>...      the best first; on a PC without CUDA a small one is taken

A line on stdin says what to do: "listen" or "listen de" (a language), and "stop". Answers are lines of JSON:
    {"ready": "Whisper large-v3-turbo", "loading": true}   {"part": "words so far"}   {"text": "a finished phrase"}
    {"end": "asked" or "quiet"}   {"error": "..."}
The microphone is recorded from the first moment, also while the model still loads. Nothing is kept or sent anywhere.
"""

import argparse
import ctypes
import ctypes.wintypes as wt
import glob
import json
import os
import queue
import re
import sys
import threading
import time
import traceback

import numpy as np

RATE = 16000
PAUSE = 0.9    # seconds of silence that end a phrase
QUIET = 6.0    # and that end the listening
LONGEST = 25   # seconds of one phrase: Whisper looks at 30 at a time


class WAVEFORMATEX(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("tag", wt.WORD), ("channels", wt.WORD), ("rate", wt.DWORD), ("bytes_s", wt.DWORD), ("align", wt.WORD),
                ("bits", wt.WORD), ("extra", wt.WORD)]


class WAVEHDR(ctypes.Structure):
    _fields_ = [("data", ctypes.c_void_p), ("size", wt.DWORD), ("got", wt.DWORD), ("user", ctypes.c_size_t),
                ("flags", wt.DWORD), ("loops", wt.DWORD), ("next", ctypes.c_void_p), ("reserved", ctypes.c_size_t)]


class Microphone:
    """Windows' default microphone, as float samples at 16 kHz (waveIn: every Windows has it)."""

    def __init__(self):
        self.mm = ctypes.WinDLL("winmm")
        for name in ("waveInPrepareHeader", "waveInUnprepareHeader", "waveInAddBuffer"):
            getattr(self.mm, name).argtypes = [ctypes.c_void_p, ctypes.POINTER(WAVEHDR), wt.UINT]
        for name in ("waveInStart", "waveInReset", "waveInClose"):
            getattr(self.mm, name).argtypes = [ctypes.c_void_p]
        self.h = ctypes.c_void_p()
        fmt = WAVEFORMATEX(1, 1, RATE, RATE * 2, 2, 16, 0)
        if self.mm.waveInOpen(ctypes.byref(self.h), wt.UINT(0xFFFFFFFF), ctypes.byref(fmt), ctypes.c_size_t(0),
                              ctypes.c_size_t(0), wt.DWORD(0)):
            raise RuntimeError("No microphone can be used. Connect one, and allow desktop apps to use it in Windows' "
                               "Settings, under Privacy & security, Microphone.")
        self.bufs = []
        for _ in range(100):  # 10 seconds: it may be a while before they are read
            raw = ctypes.create_string_buffer(RATE // 10 * 2)
            hdr = WAVEHDR(ctypes.addressof(raw), len(raw))
            self.mm.waveInPrepareHeader(self.h, ctypes.byref(hdr), ctypes.sizeof(hdr))
            self.mm.waveInAddBuffer(self.h, ctypes.byref(hdr), ctypes.sizeof(hdr))
            self.bufs.append((hdr, raw))
        self.at = 0
        self.mm.waveInStart(self.h)

    def read(self):
        out = []
        while self.bufs[self.at][0].flags & 1:  # WHDR_DONE
            hdr, raw = self.bufs[self.at]
            out.append(np.frombuffer(raw.raw[:hdr.got], np.int16).astype(np.float32) / 32768.0)
            hdr.flags &= ~1
            hdr.got = 0
            self.mm.waveInAddBuffer(self.h, ctypes.byref(hdr), ctypes.sizeof(hdr))
            self.at = (self.at + 1) % len(self.bufs)
        return np.concatenate(out) if out else np.zeros(0, np.float32)

    def close(self):
        """The rest of what it heard; then it is off."""
        self.mm.waveInReset(self.h)  # gives all buffers back, the one being filled too
        out = []
        for i in range(len(self.bufs)):
            hdr, raw = self.bufs[(self.at + i) % len(self.bufs)]
            out.append(np.frombuffer(raw.raw[:hdr.got], np.int16).astype(np.float32) / 32768.0)
            self.mm.waveInUnprepareHeader(self.h, ctypes.byref(hdr), ctypes.sizeof(hdr))
        self.mm.waveInClose(self.h)
        return np.concatenate(out)


class Recording:
    """A 16 kHz mono wav file in place of the microphone, at the speed of speech: for tests."""

    def __init__(self, path):
        import wave
        with wave.open(path) as w:
            a = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768.0
            n = int(len(a) * RATE / w.getframerate())
            self.a = np.interp(np.arange(n) * w.getframerate() / RATE, np.arange(len(a)), a).astype(np.float32)
        self.t, self.at = time.perf_counter(), 0

    def read(self):
        n = int((time.perf_counter() - self.t) * RATE) - self.at
        part = self.a[self.at:self.at + n]
        self.at += n
        return np.concatenate([part, np.zeros(n - len(part), np.float32)])

    def close(self):
        return self.read()


def name_of(folder):
    m = re.search(r"models--[^\\/]+--([^\\/]+)", folder)
    return re.sub(r"^faster-|whisper-", "", m[1] if m else os.path.basename(os.path.normpath(folder)))


class Whisper:
    """The model, loaded on a thread of its own."""

    def __init__(self, models):
        self.models, self.error, self.model = models, None, None
        self.name = name_of(models[0])
        self.fast = False  # quick enough to show words while they are said
        self.ready = threading.Event()
        threading.Thread(target=self._load, daemon=True).start()

    def _load(self):
        try:
            self._load_best()
        except Exception as e:
            traceback.print_exc()
            self.error = "Whisper can't be used: %s" % e
        self.ready.set()

    def _load_best(self):
        # CUDA's libraries, where PyTorch or NVIDIA's packages bring them
        for s in [p for p in sys.path if p.endswith("site-packages")]:
            for d in [os.path.join(s, "torch", "lib"), *glob.glob(os.path.join(s, "nvidia", "*", "bin"))]:
                if os.path.isdir(d):
                    os.add_dll_directory(d)
                    os.environ["PATH"] = d + os.pathsep + os.environ["PATH"]
        import ctranslate2
        from faster_whisper import WhisperModel
        tries = []
        if ctranslate2.get_cuda_device_count():
            tries.append((self.models[0], "cuda", "float16"))
        # without CUDA the big ones take far longer than the speech
        small = [m for m in self.models if re.search(r"small|base|tiny", name_of(m))]
        tries.append(((small or self.models)[0], "cpu", "int8"))
        for i, (folder, device, kind) in enumerate(tries):
            try:
                model = WhisperModel(folder, device=device, compute_type=kind)
                t = time.perf_counter()
                list(model.transcribe(np.zeros(RATE, np.float32), language="en", beam_size=1)[0])  # libraries may lack
                took = time.perf_counter() - t
                self.model, self.name, self.fast = model, name_of(folder), device == "cuda"
                print("Whisper: %s on %s, first run %.1f s" % (self.name, device, took), flush=True)
                return
            except Exception:
                if i == len(tries) - 1:
                    raise
                traceback.print_exc()

    def speech(self, audio):
        """Where speech is: [(first sample, last sample)]."""
        from faster_whisper.vad import VadOptions, get_speech_timestamps
        opts = VadOptions(min_silence_duration_ms=300, speech_pad_ms=100, min_speech_duration_ms=150)
        return [(s["start"], s["end"]) for s in get_speech_timestamps(audio, opts)]

    def text(self, audio, language, final):
        if not self.model.model.is_multilingual:
            language = "en"
        segs, _ = self.model.transcribe(audio, language=language or None, beam_size=5 if final else 1,
                                        condition_on_previous_text=False, vad_filter=False)
        return " ".join(s.text.strip() for s in segs if s.no_speech_prob < 0.8).strip()


def listen(whisper, source, language, stopped, send):
    """One time of listening, until stopped() or a while of quiet."""
    audio = np.zeros(0, np.float32)
    spoken_at = None       # samples since speech was last heard; counted in sound, not in time: loading takes a while
    quiet = 0
    last_part = 0.0
    why = ""
    while not why:
        time.sleep(0.15)
        if stopped():
            audio = np.concatenate([audio, source.close()])
            why = "asked"
        else:
            new = source.read()
            audio = np.concatenate([audio, new])
            quiet += len(new)
        if not whisper.ready.is_set():
            if not why:
                continue
            whisper.ready.wait()
        if whisper.error:
            if not why:
                source.close()
            raise RuntimeError(whisper.error)
        spoken = whisper.speech(audio)
        if not spoken:
            audio = audio[-RATE // 2:]  # what comes next may have begun already
            if not why and quiet > QUIET * RATE:
                source.close()
                why = "quiet"
            continue
        end = spoken[-1][1]
        quiet = len(audio) - end
        if why or quiet > PAUSE * RATE or len(audio) > LONGEST * RATE:
            cut = min(len(audio), end + RATE // 5)
            said = whisper.text(audio[max(0, spoken[0][0] - RATE // 5):cut], language, True)
            audio = audio[cut:]
            send({"text": said} if said else {"part": ""})
        elif whisper.fast and time.perf_counter() - last_part > 0.6:
            send({"part": whisper.text(audio[max(0, spoken[0][0] - RATE // 5):], language, False)})
            last_part = time.perf_counter()
    send({"end": why})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", required=True)
    ap.add_argument("--wav")
    a = ap.parse_args()
    out = os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n")  # the messages have stdout to themselves
    os.dup2(2, 1)
    sys.stdout = sys.stderr

    def send(m):
        out.write(json.dumps(m) + "\n")
        out.flush()
    todo = queue.Queue()

    def read():
        for line in sys.stdin:
            todo.put(line.strip())
        os._exit(0)  # the window is gone
    threading.Thread(target=read, daemon=True).start()
    whisper = None

    def stopped():
        try:
            return todo.get_nowait() == "stop"
        except queue.Empty:
            return False
    while True:
        line = todo.get()
        if not line.startswith("listen"):
            continue  # a "stop" after it had stopped by itself
        try:
            source = Recording(a.wav) if a.wav else Microphone()
            whisper = whisper or Whisper(a.models.split("|"))
            send({"ready": "Whisper " + whisper.name, "loading": not whisper.ready.is_set()})
            listen(whisper, source, line[6:].strip(), stopped, send)
        except Exception as e:
            traceback.print_exc()
            send({"error": str(e)})


if __name__ == "__main__":
    main()
