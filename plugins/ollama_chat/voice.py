"""Talking to AI search, and hearing its answers.

Answers are read by Windows' own voices (voice.ps1, in Windows PowerShell). Spoken prompts are heard by Whisper when this
PC has it (whisper_worker.py, in the Python of a program with faster-whisper), which understands far better than Windows'
own speech recognition; that is what is left without it. Nothing leaves the PC. The classes answer from threads of their own: the window hands what
they say to its own thread. End a Speaker's process and it is silent at once.
"""

import glob
import json
import os
import re
import subprocess
import threading

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "voice.ps1")
POWERSHELL = os.path.expandvars(r"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe")  # 7 has no System.Speech
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW: no console flashes up


def _start(*args):
    return subprocess.Popen([POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", SCRIPT,
                             *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            creationflags=NO_WINDOW)


def _messages(proc):
    for line in proc.stdout:
        try:
            m = json.loads(line.decode("utf-8", "replace"))
        except ValueError:
            continue  # something PowerShell itself printed
        if isinstance(m, dict):
            yield m


def plain(text):
    """An answer as it should be read out: no Markdown signs, links, code or emoji."""
    text = re.sub(r"```.*?(```|\Z)", " ", text, flags=re.S)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"(?m)^\s*(#{1,6}|[-*+>])\s+", "", text)
    text = re.sub(r"\*+|`+|~~|__", "", text)
    text = re.sub("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]", "", text)
    return re.sub(r"[ \t]+", " ", text).strip()


class Speaker:
    """Reads one text at a time. ended(key, error or None) is called when it is done, not when it was stopped."""

    def __init__(self, ended):
        self.ended = ended
        self.lock = threading.Lock()
        self.proc = self.key = None

    def say(self, text, key=None, voice="", rate=0):
        self.stop()
        text = plain(text)
        if not text:
            return False
        args = ["-Mode", "speak", "-Rate", str(int(rate))]
        if voice.strip():
            args += ["-Voice", voice.strip()]
        proc = _start(*args)
        with self.lock:
            self.proc, self.key = proc, key
        threading.Thread(target=self._run, args=(proc, key, text), daemon=True).start()
        return True

    def _run(self, proc, key, text):
        error = None
        try:
            proc.stdin.write(text.encode("utf-8"))
            proc.stdin.close()
        except OSError:
            pass
        for m in _messages(proc):
            error = m.get("error") or error
        code = proc.wait()
        with self.lock:
            if self.proc is not proc:
                return  # stopped, or something else is read now
            self.proc = self.key = None
        self.ended(key, error or ("Windows' speech ended early (%d)" % code if code else None))

    def stop(self):
        with self.lock:
            proc, self.proc, self.key = self.proc, None, None
        if proc is not None:
            proc.kill()


class Listener:
    """Hears from the microphone until stop(), or a while of quiet. on(message) gets voice.ps1's messages, the last
    of them always {"end": ...} or {"error": ...}, unless it was dropped."""

    def __init__(self, on, language="", extra=()):
        self.on, self.dropped = on, False
        args = ["-Mode", "listen", *extra]
        if language.strip():
            args += ["-Language", language.strip()]
        self.proc = _start(*args)
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        last = {}
        for last in _messages(self.proc):
            if not self.dropped:
                self.on(last)
        self.proc.wait()
        if not self.dropped and "end" not in last and "error" not in last:
            self.on({"error": "Windows' speech recognition ended early"})

    def stop(self):
        """No more after the phrase being said now."""
        try:
            self.proc.stdin.write(b"stop\n")
            self.proc.stdin.flush()
        except (OSError, ValueError):
            pass

    def drop(self):
        """End it now, with nothing more from it."""
        self.dropped = True
        self.proc.kill()


# ---- Whisper ---------------------------------------------------------------------------------------------
WORKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "whisper_worker.py")
BEST = ("turbo", "distil-large", "large", "medium", "small", "base", "tiny")  # in what a model's name says


def _rank(folder):
    name = folder.lower()
    return next((i for i, w in enumerate(BEST) if w in name), len(BEST)), ".en" in name


def _is_model(folder):
    return all(os.path.isfile(os.path.join(folder, f)) for f in ("model.bin", "config.json", "tokenizer.json"))


def _packages(python):
    return os.path.join(os.path.dirname(python), "..", "Lib", "site-packages") if \
        os.path.basename(os.path.dirname(python)).lower() == "scripts" else \
        os.path.join(os.path.dirname(python), "Lib", "site-packages")


def _has_whisper(python):
    s = _packages(python)
    return os.path.isfile(python) and all(os.path.isdir(os.path.join(s, d)) for d in (
        "faster_whisper", "ctranslate2", "onnxruntime"))


def _has_cuda(python):
    s = _packages(python)
    return os.path.isfile(os.path.join(s, "torch", "lib", "cublas64_12.dll")) or \
        bool(glob.glob(os.path.join(s, "nvidia", "*", "bin", "cublas64_12.dll")))


def find_whisper(python="", model="", own=None, kept=None):
    """(a Python with faster-whisper, [model folders, the best first]), or None. python, model: the settings, empty to
    look for them: in this Python, and in the programs in an AI folder at the top of a drive, where they usually are.
    kept: a file that remembers what was found, as looking takes a few seconds."""
    python, model = python.strip().strip('"'), model.strip().strip('"')
    if python and not _has_whisper(python):
        raise ValueError("%s has no faster-whisper (pip install faster-whisper)" % python)
    if python and model:
        return python, [model]
    try:
        with open(kept, encoding="utf-8") as f:
            old = json.load(f)
        old_python, models = python or old["python"], [m for m in old["models"] if _is_model(m)]
        if _has_whisper(old_python) and (model or models):
            return old_python, [model] if model else models
    except (OSError, ValueError, KeyError, TypeError):
        pass
    apps = [d for c in "CDEFGHIJKLMNOPQRSTUVWXYZ" if os.path.isdir(c + ":\\AI") for d in glob.glob(c + ":\\AI\\*\\")]
    if not python:
        found = [own] if own else []
        for a in apps:
            for sub in ("", "*\\"):
                for env in ("python*\\", "venv\\Scripts\\", ".venv\\Scripts\\"):
                    found += glob.glob(os.path.join(a, sub, env, "python.exe"))
        found = [p for p in found if _has_whisper(p)]
        if not found:
            return None
        python = next((p for p in found if _has_cuda(p)), found[0])
    if model:
        models = [model]
    else:
        hubs = [os.path.join(os.environ.get("HF_HOME") or os.path.expanduser("~\\.cache\\huggingface"), "hub")]
        models = []
        for base in hubs + [a + sub for a in apps for sub in ("", "*", "*\\*", "*\\*\\*")]:
            models += glob.glob(os.path.join(base, "models--*whisper*", "snapshots", "*"))
            models += glob.glob(os.path.join(base, "*whisper*"))
        models = sorted({os.path.normpath(m) for m in models if _is_model(m)}, key=_rank)
        if not models:
            return None
    if kept:
        try:
            with open(kept, "w", encoding="utf-8") as f:
                json.dump({"python": python, "models": models}, f, indent=1)
        except OSError:
            pass
    return python, models


class Whisper:
    """The Whisper process: it keeps the model while the window is open. listen() is as a Listener, which it returns
    itself as; only one at a time."""

    def __init__(self, python, models, log=None, extra=()):
        self.on = None
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
        if os.path.isdir(models[0]):
            env["HF_HUB_OFFLINE"] = "1"  # all it needs is here
        for k in ("PYTHONHOME", "PYTHONPATH"):
            env.pop(k, None)
        self.proc = subprocess.Popen([python, "-u", WORKER, "--models", "|".join(models), *extra], env=env,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log or subprocess.DEVNULL,
                                     creationflags=NO_WINDOW)
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        for m in _messages(self.proc):
            on = self.on
            if "end" in m or "error" in m:
                self.on = None
            if on:
                on(m)
        self.proc.wait()
        on, self.on = self.on, None
        if on:
            on({"error": "Whisper ended early", "gone": True})

    def alive(self):
        return self.proc.poll() is None

    def _tell(self, line):
        try:
            self.proc.stdin.write(line.encode("utf-8") + b"\n")
            self.proc.stdin.flush()
        except (OSError, ValueError):
            pass

    def listen(self, on, language=""):
        self.on = on
        self._tell("listen " + re.split("[-_]", language.strip())[0].lower())
        return self

    def stop(self):
        self._tell("stop")

    def drop(self):
        """End it, and free the graphics card."""
        self.on = None
        try:
            self.proc.stdin.close()  # ends the worker too when a virtual environment's python.exe only started it
        except OSError:
            pass
        self.proc.kill()
