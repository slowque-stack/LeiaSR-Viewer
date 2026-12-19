"""Talking to AI search, and hearing its answers, with Windows' own speech (voice.ps1 does it, in Windows PowerShell).

Nothing to install, and nothing leaves the PC. Both classes answer from threads of their own: the window hands what
they say to its own thread. End a Speaker's process and it is silent at once.
"""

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
