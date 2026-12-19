"""
Plugins: image processing from elsewhere, in the viewer's own pipeline.

A plugin is a folder with a plugin.json and a Python file (plugins/README.md describes both). It
can change the picture before its depth is made (upscaling, denoising, colours), the depth map
after that (with the picture: segmentation, background blur), or both. "runtime" in plugin.json
says where it runs: "inline" in the viewer, with NumPy, OpenCV and ONNX Runtime, or "process" in a
Python of its own (plugin_worker.py), for PyTorch and the like.

A plugin can also have actions: commands in the Plugins window that get the picture on screen, may show
windows of their own (in a "process" plugin), and give back files for the viewer to open, such as 3D models
made from the picture.

Manager finds the plugins and keeps them loaded; a Chain takes one picture or video through those
that are turned on; Frames is a Chain for the frames of a video or a stream. No code of a plugin
runs before someone turned it on.
"""

import ctypes
import gc
import base64
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import zipfile

import cv2
import numpy as np

import plugin_worker as pw
import scene  # STUDIO_DIRS

API = 1
MANIFEST = "plugin.json"
WORKER = os.path.join(os.path.dirname(scene.WORKER), "plugin_worker.py")
MAX_SIDE = 8192  # a plugin's picture is made no bigger than this, so that it fits in a texture
START_SECS = 600  # a process plugin may load big models, or download them
MAX_FAILS = 3  # failures in a row before it is left out
PARAM_TYPES = {"float": 0.0, "int": 0, "bool": False, "choice": "", "text": "", "file": ""}


class BadPlugin(Exception):
    """What is wrong with a plugin, in words for its user."""


class Exists(Exception):
    """A plugin with this id is installed already."""


class Stopped(Exception):
    """The picture being worked on is no longer wanted."""


# ---- plugin.json -------------------------------------------------------------------------------
def read_manifest(raw):
    """The bytes of a plugin.json -> its checked contents, with everything that may be left out filled in."""
    try:
        m = json.loads(raw.decode("utf-8-sig"))
    except ValueError as e:
        raise BadPlugin("plugin.json can't be read: %s" % e)
    if not isinstance(m, dict):
        raise BadPlugin("plugin.json must hold one { }")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", str(m.get("id", ""))):
        raise BadPlugin("plugin.json needs an \"id\" of letters, digits, - and _")
    if m.get("api", API) != API:
        raise BadPlugin("it is made for another version of the viewer (api %s, this one has %d)" % (m["api"], API))
    if m.get("runtime", "inline") not in ("inline", "process"):
        raise BadPlugin("\"runtime\" must be \"inline\" or \"process\"")
    out = {"id": m["id"], "runtime": m.get("runtime", "inline"), "video": bool(m.get("video", True)),
           "pictures": bool(m.get("pictures", True))}
    for k, default in (("name", m["id"]), ("version", ""), ("author", ""), ("description", ""), ("needs", ""),
                       ("entry", "plugin.py")):
        out[k] = str(m.get(k, default))
    if os.path.basename(out["entry"]) != out["entry"] or not out["entry"].endswith(".py"):
        raise BadPlugin("\"entry\" must be a .py file in the plugin's folder")
    try:
        out["timeout"] = max(1.0, float(m.get("timeout", 120)))
        out["params"] = [_param(p) for p in m.get("params", [])]
        out["actions"] = [_action(a) for a in m.get("actions", [])]
        out["pythons"] = [str(p) for p in m.get("pythons", [])]
    except (TypeError, ValueError, KeyError, AttributeError) as e:
        raise BadPlugin("plugin.json: %s: %s" % (type(e).__name__, e))
    return out


def _param(p):
    kind = p.get("type", "float")
    if kind not in PARAM_TYPES:
        raise ValueError("parameter type %r is none of %s" % (kind, ", ".join(PARAM_TYPES)))
    q = {"key": str(p["key"]), "type": kind, "label": str(p.get("label", p["key"])), "help": str(p.get("help", ""))}
    if kind in ("float", "int"):
        as_type = float if kind == "float" else int
        q["min"], q["max"] = as_type(p.get("min", 0)), as_type(p.get("max", 1 if kind == "float" else 100))
        if q["min"] >= q["max"]:
            raise ValueError("parameter %s: min must be below max" % q["key"])
        q["step"] = as_type(p.get("step", 0.01 if kind == "float" else 1))
    elif kind == "choice":
        q["choices"] = [str(c) for c in p["choices"]]
        if not q["choices"]:
            raise ValueError("parameter %s has no choices" % q["key"])
    elif kind == "text":  # with a list to pick from: texts, or [value, what the list says]
        q["choices"] = [(str(c[0]), str(c[1])) if isinstance(c, (list, tuple)) else (str(c), str(c)) for c in p.get("choices", [])]
        q["choices_from"] = str(p.get("choices_from", ""))  # or one this PC has, by its name in LISTS
        if q["choices_from"] and q["choices_from"] not in LISTS:
            raise ValueError("parameter %s: choices_from %r is none of %s" % (q["key"], q["choices_from"], ", ".join(LISTS)))
        q["empty"] = str(p.get("empty", ""))  # what the list says for no text
    elif kind == "file":
        q["filter"] = str(p.get("filter", "*.*"))  # "*.onnx *.pth"
    default = p.get("default", q["choices"][0] if kind == "choice" else q.get("min", PARAM_TYPES[kind]))
    q["default"] = clean(q, default, None)
    return q


VOICES = r"""
$ErrorActionPreference = 'Stop'
$seen = @{}
$all = @(foreach ($where in 'Speech', 'Speech_OneCore') {
    try {
        $c = New-Object -ComObject SAPI.SpObjectTokenCategory
        $c.SetId("HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\$where\Voices", $false)
        foreach ($t in $c.EnumerateTokens()) {
            $n = $t.GetAttribute('Name')
            if ($n -and -not $seen[$n]) { $seen[$n] = 1; , @($n, $t.GetDescription()) }
        }
    } catch { }
})
$json = ConvertTo-Json @($all) -Compress
[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json))
"""


def windows_voices():
    """The voices Windows can read aloud with, as [(name, description with the language)]: those of the desktop and those
    of the newer speech settings. Asked of Windows PowerShell, as some are not in the registry. Takes about a second."""
    exe = os.path.expandvars(r"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe")
    r = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-Command", VOICES], capture_output=True, timeout=30,
                       stdin=subprocess.DEVNULL, creationflags=0x08000000)  # CREATE_NO_WINDOW
    found = json.loads(base64.b64decode(r.stdout).decode("utf-8") or "[]")
    return sorted(((str(n), re.sub(r"(?<=\w)\(", " (", str(d or n))) for n, d in found), key=lambda v: v[1].lower())


LISTS = {"voices": windows_voices}  # what "choices_from" may name


def _action(a):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", str(a.get("key", ""))):
        raise ValueError("an action needs a \"key\" of letters, digits, - and _")
    return {"key": str(a["key"]), "label": str(a.get("label", a["key"])), "help": str(a.get("help", "")),
            "picture": bool(a.get("picture", True))}  # False: it works without a picture on screen, and may get None


def clean(param, value, default):
    """A value that fits the parameter, or the default."""
    kind = param["type"]
    try:
        if kind in ("float", "int"):
            value = float(value)
            value = min(param["max"], max(param["min"], value)) if value == value else default
            return value if kind == "float" else int(round(value))
        if kind == "bool":
            return bool(value)
        if kind == "choice":
            return value if value in param["choices"] else param["choices"][0] if default is None else default
        return str(value)
    except (TypeError, ValueError):
        if default is None:
            raise ValueError("parameter %s: %r is no %s" % (param["key"], value, kind))
        return default


# ---- one plugin ----------------------------------------------------------------------------------
class Plugin:
    """A plugin that was found, whether it runs or not. Calls come from the threads that load pictures and decode
    videos, one at a time."""

    def __init__(self, folder, data_dir):
        self.folder = folder
        self.id = self.name = os.path.basename(folder)
        self.error = ""    # what went wrong last
        self.out = False   # left out because of it, until something about it is changed
        self.broken = ""   # what is wrong with its plugin.json
        self.fails = 0
        self.ms = None     # how long it took last
        self.runs = 0      # pictures it has done, so that the Plugins window can tell when it has worked
        self.lock = threading.RLock()
        self.hooks = None  # what it can do; known once it runs
        self.code = None   # its Plugin, when it runs inline
        self.proc = None   # its process, when it does not
        self.late = False
        self.python = ""   # the Python its process was started with
        self.busy = False  # an action is running
        self.ctx = None    # its Context, when it runs inline
        self.manifest = {"params": [], "runtime": "inline", "video": False, "version": "", "author": "", "description": "",
                         "needs": "", "entry": "", "timeout": 120.0, "actions": [], "pythons": [], "pictures": True}
        try:
            with open(os.path.join(folder, MANIFEST), "rb") as f:
                self.manifest = read_manifest(f.read())
            self.id, self.name = self.manifest["id"], self.manifest["name"]
            if not os.path.isfile(os.path.join(folder, self.manifest["entry"])):
                raise BadPlugin("%s is missing" % self.manifest["entry"])
        except (OSError, BadPlugin) as e:
            self.broken = str(e)
        self.data = os.path.join(data_dir, "plugin-data", self.id)
        self.log = os.path.join(data_dir, "plugin-logs", self.id + ".log")

    def process(self):
        return self.manifest["runtime"] == "process"

    def find_python(self, settings, item):
        """The Python for its process: picked in the Plugins window, its own, one of "pythons" in its plugin.json,
        "plugin_python" in settings.json, or Stereo3D Studio's."""
        own = [os.path.join(self.folder, d, "Scripts", "python.exe") for d in (".venv", "venv")]
        own += [os.path.join(self.folder, d, "python.exe") for d in ("python", "python_embeded")]
        named = [os.path.expandvars(p) for p in self.manifest["pythons"]]
        studio = [os.path.join(d, "runtime", "Scripts", "python.exe") for d in scene.STUDIO_DIRS]
        for p in [item.get("python"), *own, *[p for p in named if "%" not in p], settings.get("plugin_python"), *studio]:
            if p and os.path.isfile(p):
                return p
        return ""

    # ---- starting and stopping ----
    def _start(self, python):
        m = self.manifest
        t = time.perf_counter()
        if not self.process():
            ctxs = []
            self.code = pw.make(self.folder, m["entry"], self.id, self.data, ctxs)
            self.ctx = ctxs[0]
            self.hooks = pw.hooks(self.code)
        else:
            if not python:
                raise RuntimeError("it needs a Python%s: pick its python.exe in the Plugins window" % (
                    " with " + m["needs"] if m["needs"] else ""))
            os.makedirs(os.path.dirname(self.log), exist_ok=True)
            env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME")}
            env["PYTHONIOENCODING"] = "utf-8"
            with open(self.log, "w", encoding="utf-8", errors="replace") as log:
                self.proc = subprocess.Popen(
                    [python, "-u", WORKER, "--folder", self.folder, "--entry", m["entry"], "--id", self.id,
                     "--data", self.data], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, env=env,
                    creationflags=0x08000000)  # CREATE_NO_WINDOW
            self.python = python
            head, _ = self._talk(None, START_SECS)
            if not head.get("ready"):
                self._kill()
                raise RuntimeError(head.get("error", "it did not start"))
            self.hooks = head["hooks"]
        print("[LeiaSR] plugin %s started in %d ms" % (self.id, (time.perf_counter() - t) * 1000), flush=True)

    def _talk(self, msg, secs):
        """Send a message to its process (or None) and read the answer; a process that takes too long is ended."""
        proc = self.proc
        self.late = False

        def give_up():
            self.late = True
            proc.kill()
        timer = threading.Timer(secs or 0, give_up)  # secs None: as long as it takes, such as a window open for you
        timer.daemon = True
        if secs is not None:
            timer.start()
        try:
            if msg is not None:
                pw.write_msg(proc.stdin, *msg)
            head, data = pw.read_msg(proc.stdout)
        except (OSError, ValueError):
            head = None
        finally:
            timer.cancel()
        if head is None:
            self._kill()
            raise RuntimeError("it took longer than %d s and was stopped" % secs if self.late else
                               "its process ended: %s" % (self._last_words() or "see %s" % self.log))
        return head, data

    def _last_words(self):
        try:
            with open(self.log, encoding="utf-8", errors="replace") as f:
                lines = [ln.strip() for ln in f if ln.strip()]
            return lines[-1][:200] if lines else ""
        except OSError:
            return ""

    def _kill(self):
        proc, self.proc = self.proc, None
        if proc is not None:
            proc.kill()
            proc.wait(5)
            for f in (proc.stdin, proc.stdout):
                try:
                    f.close()
                except OSError:
                    pass

    def stop(self, wait=-1):
        """Free its memory. wait: for a call still running, in seconds (-1: until it ends)."""
        if not self.lock.acquire(timeout=wait):
            proc = self.proc  # still at work: ending its process ends the call as well
            if proc is not None:
                proc.kill()
            return
        try:
            code, self.code, self.hooks, self.ctx = self.code, None, None, None
            if hasattr(code, "close"):
                try:
                    code.close()
                except Exception:
                    traceback.print_exc()
            proc = self.proc
            if proc is not None:
                try:
                    proc.stdin.close()  # it ends by itself then
                    proc.wait(3)
                except (OSError, subprocess.TimeoutExpired):
                    pass
                self._kill()
        finally:
            self.lock.release()

    # ---- work ----
    def _ready(self, python):
        if self.proc is not None and (self.proc.poll() is not None or python != self.python):
            self._kill()
        if self.code is None and self.proc is None:
            self.hooks = None
            self._start(python)

    def act(self, key, rgb, params, info, python, show=None):
        """One of its actions on a picture: {"open": [paths], "layers": bool, "note": text, "params": {...}} or None.
        It may show windows and wait for you, so it has no time limit; its pictures wait meanwhile.
        show(item): what it asks the viewer to open while it is still at work (ctx.show), from this thread."""
        show = show or (lambda item: None)
        self.busy = True
        try:
            with self.lock:
                self._ready(python)
                if "action" not in self.hooks:
                    raise RuntimeError("its Plugin class has no action method")
                if self.process():
                    try:  # its window may come to the front, over the viewer
                        ctypes.windll.user32.AllowSetForegroundWindow(self.proc.pid)
                    except (AttributeError, OSError):
                        pass
                    head = {"op": "action", "key": key, "params": params, "info": info}
                    head, _ = self._talk(pw.message(head, None if rgb is None else pw.check_rgb(rgb), None), None)
                    while "show" in head:  # ctx.show: open it now, and go on waiting for the action's end
                        try:
                            show(pw.action_result(head["show"]))
                        except Exception:
                            traceback.print_exc()
                        head, _ = self._talk(None, None)
                    if not head.get("ok"):
                        raise RuntimeError(head.get("error", "no reason given"))
                    return head.get("result")
                self.ctx.shower = show
                try:
                    return pw.action_result(self.code.action(key, None if rgb is None else rgb.copy(), params, info))
                finally:
                    self.ctx.shower = None
        finally:
            self.busy = False

    def call(self, hook, rgb, depth, params, info, python, wanted):
        """(picture or None, depth or None); None: nothing changed."""
        with self.lock:
            if not wanted():  # turned off while another picture was in it
                return None, None
            self._ready(python)
            if hook not in self.hooks:
                return None, None
            t = time.perf_counter()
            if self.process():
                head = {"op": hook, "params": params, "info": info}
                head, data = self._talk(pw.message(head, pw.check_rgb(rgb), depth), self.manifest["timeout"])
                if not head.get("ok"):
                    raise RuntimeError(head.get("error", "no reason given"))
                new, d = pw.unpack(head, data)
            else:
                rgb = rgb if rgb.flags.writeable else rgb.copy()
                if hook == "image":
                    new, d = self.code.image(rgb, params, info), None
                else:
                    new, d = pw.depth_result(self.code.depth(rgb, depth, params, info))
                new, d = None if new is None else pw.check_rgb(new), None if d is None else pw.check_depth(d)
            self.ms = (time.perf_counter() - t) * 1000
            self.runs += 1
        if new is not None:
            (h, w), (nh, nw) = rgb.shape[:2], new.shape[:2]
            if abs(nw * h / (nh * w) - 1) > 0.02:
                raise RuntimeError("it changed the picture's shape from %d x %d to %d x %d" % (w, h, nw, nh))
            if max(nw, nh) > MAX_SIDE:
                s = MAX_SIDE / max(nw, nh)
                new = cv2.resize(new, (max(1, round(nw * s)), max(1, round(nh * s))), interpolation=cv2.INTER_AREA)
        return new, d


# ---- all of them -------------------------------------------------------------------------------------
class Manager:
    """settings["plugins"]: {"on": bool, "order": [ids], "items": {id: {"enabled", "allowed", "video", "python",
    "params": {...}}}}."""

    def __init__(self, settings, app_dir, data_dir, note=None):
        self.settings, self.data_dir = settings, data_dir
        self.user_dir = os.path.join(data_dir, "plugins")
        self.dirs = [self.user_dir, os.path.join(app_dir, "plugins")]  # yours first: it wins over one that came along
        self.note = note or (lambda text: print("[LeiaSR] " + text, flush=True))
        self.ids = itertools.count(1)  # one per picture or video, for plugins that remember the frames before
        s = settings.get("plugins")
        self.s = settings["plugins"] = s if isinstance(s, dict) else {}
        self.s.setdefault("on", True)
        for k, kind in (("order", list), ("items", dict)):
            if not isinstance(self.s.get(k), kind):
                self.s[k] = kind()
        self.plugins = []
        self.scan()

    @property
    def on(self):
        return bool(self.s["on"])

    def scan(self):
        """Look for plugins again. Those that are loaded and unchanged stay so."""
        old = {os.path.normcase(p.folder): p for p in self.plugins}
        found = {}
        for d in self.dirs:
            try:
                names = sorted(os.listdir(d))
            except OSError:
                continue
            for n in names:
                folder = os.path.join(d, n)
                if os.path.isfile(os.path.join(folder, MANIFEST)) and not n.startswith("."):
                    p = Plugin(folder, self.data_dir)
                    before = old.get(os.path.normcase(folder))
                    if before is not None and before.manifest == p.manifest and before.broken == p.broken:
                        p = before
                    found.setdefault(p.id, p)
        order = {k: i for i, k in enumerate(self.s["order"])}
        self.plugins = sorted(found.values(), key=lambda p: (order.get(p.id, len(order)), p.name.lower()))
        for p in old.values():
            if p not in self.plugins:
                threading.Thread(target=p.stop, daemon=True).start()

    def item(self, p):
        it = self.s["items"].get(p.id)
        if not isinstance(it, dict):
            it = self.s["items"][p.id] = {}
        return it

    def enabled(self, p):
        it = self.s["items"].get(p.id)
        return isinstance(it, dict) and it.get("enabled") is True and it.get("allowed") is True and not p.broken

    def for_video(self, p):
        return bool(self.item(p).get("video", p.manifest["video"]))

    def params(self, p):
        own = self.item(p).get("params")
        own = own if isinstance(own, dict) else {}
        return {q["key"]: clean(q, own.get(q["key"], q["default"]), q["default"]) for q in p.manifest["params"]}

    def active(self, video):
        """The plugins a picture or a video goes through, in order."""
        return [p for p in list(self.plugins) if self.enabled(p) and p.manifest["pictures"] and
                (not video or self.for_video(p))] if self.on else []

    def python(self, p):
        return p.find_python(self.settings, self.item(p)) if p.process() else ""

    # ---- changes, from the window's thread ----
    def retry(self, p):
        p.error, p.fails, p.out = "", 0, False

    def enable(self, p, on):
        self.item(p)["enabled"] = on
        self.retry(p)
        if not on:  # after a frame in flight
            threading.Thread(target=p.stop, daemon=True).start()

    def set_param(self, p, key, value):
        it = self.item(p)
        if not isinstance(it.get("params"), dict):
            it["params"] = {}
        it["params"][key] = value
        self.retry(p)

    def move(self, p, d):
        i = self.plugins.index(p)
        j = max(0, min(len(self.plugins) - 1, i + d))
        self.plugins.insert(j, self.plugins.pop(i))
        self.s["order"] = [q.id for q in self.plugins]

    def yours(self, p):
        """Whether it is in your plugins folder, and not one that came with the viewer."""
        return os.path.normcase(os.path.dirname(p.folder)) == os.path.normcase(self.user_dir)

    def uninstall(self, p, recycle):
        """Take a plugin out of your plugins folder, and forget its settings and that it was allowed. recycle(path)
        moves a folder to the Recycle Bin and tells if it went."""
        if not self.yours(p):
            raise BadPlugin("it came with the viewer")
        item = self.s["items"].pop(p.id, None)  # off from here on, also for a video that is playing
        p.stop(5)
        gc.collect()  # what it had open
        try:
            if os.path.islink(p.folder) or os.path.isjunction(p.folder):  # only the link: the folder is someone's work
                os.unlink(p.folder)
            else:
                probe = os.path.join(self.user_dir, ".gone-" + p.id)
                os.rename(p.folder, probe)  # can't be done while a file in it is in use: all of it goes, or nothing
                os.rename(probe, p.folder)
                if not recycle(p.folder):
                    raise OSError("Windows did not delete %s" % p.folder)
        except OSError as e:
            if isinstance(item, dict) and os.path.isdir(p.folder):
                self.s["items"][p.id] = dict(item, enabled=False)
            raise BadPlugin("%s. A file of it may be in use: close the viewer and delete the folder yourself" % e)
        if os.path.isdir(p.data):
            recycle(p.data)
        try:
            os.remove(p.log)
        except OSError:
            pass
        self.s["order"] = [i for i in self.s["order"] if i != p.id]
        self.scan()

    def install(self, path, replace=False):
        """Put a plugin from a .zip file in your plugins folder. It starts turned off."""
        try:
            z = zipfile.ZipFile(path)
        except (OSError, zipfile.BadZipFile) as e:
            raise BadPlugin("the file is not a readable .zip: %s" % e)
        with z:
            names = [n for n in z.namelist() if n.split("/")[-1] == MANIFEST]
            if not names:
                raise BadPlugin("there is no plugin.json in it")
            top = min(names, key=lambda n: n.count("/"))
            root = top[:-len(MANIFEST)]  # "" or the folder it is in, as in a .zip from GitHub
            ident = read_manifest(z.read(top))["id"]
            target = next((p.folder for p in self.plugins if p.id == ident and os.path.dirname(p.folder) == self.user_dir),
                          os.path.join(self.user_dir, ident))
            if os.path.exists(target) and not replace:
                raise Exists(ident)
            os.makedirs(self.user_dir, exist_ok=True)
            tmp = tempfile.mkdtemp(prefix=".new-", dir=self.user_dir)
            try:
                new = os.path.join(tmp, "new")
                for i in z.infolist():
                    if not i.filename.startswith(root) or i.is_dir():
                        continue
                    out = os.path.abspath(os.path.join(new, i.filename[len(root):]))
                    if os.path.commonpath([os.path.abspath(new), out]) != os.path.abspath(new):
                        raise BadPlugin("it has a file that would go outside its folder: %s" % i.filename)
                    os.makedirs(os.path.dirname(out), exist_ok=True)
                    with z.open(i) as a, open(out, "wb") as b:
                        shutil.copyfileobj(a, b)
                self.s["items"].pop(ident, None)  # other code than what was allowed
                for p in self.plugins:
                    if p.id == ident:
                        p.stop(5)
                old = os.path.join(tmp, "old")
                if os.path.exists(target):
                    os.rename(target, old)
                try:
                    os.rename(new, target)
                except OSError:
                    if os.path.exists(old):
                        os.rename(old, target)
                    raise
            except OSError as e:
                raise BadPlugin("it could not be put in %s: %s" % (self.user_dir, e))
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
        self.plugins = [p for p in self.plugins if p.id != ident]
        self.scan()
        return next((p for p in self.plugins if p.id == ident), None)

    def chain(self, **kw):
        return Chain(self, **kw)

    def close(self):
        for p in self.plugins:
            p.stop(1.0)


# ---- a picture or video going through ------------------------------------------------------------
class Chain:
    """One picture, video or stream. video: use the plugins that are on for videos, and follow changes while it plays.
    strict: for saving: the plugins and their settings stay as they are now, and a failure raises instead of leaving the
    plugin out, so that a file never silently lacks what you saw. stop: says when to give up (Stopped)."""

    def __init__(self, mgr, video=False, strict=False, path="", status=None, stop=None):
        self.mgr, self.video, self.strict = mgr, video, strict
        self.status, self.stop = status, stop
        self.info = {"stream": next(mgr.ids), "video": video, "path": path or ""}
        self.frame = -1
        self.fixed = [(p, mgr.params(p), mgr.python(p)) for p in mgr.active(video)] if strict else None

    def steps(self):
        if self.fixed is not None:
            return self.fixed
        return [(p, self.mgr.params(p), self.mgr.python(p)) for p in self.mgr.active(self.video) if not p.out]

    def next_frame(self):
        self.frame += 1

    def _run(self, hook, rgb, depth, eye):
        for p, params, python in self.steps():
            if self.stop is not None and self.stop():
                raise Stopped()
            if p.hooks is not None and hook not in p.hooks:
                continue
            if self.status:
                self.status(("%s…" if p.hooks else "starting %s…") % p.name)
            try:
                new, d = p.call(hook, rgb, depth, params, dict(self.info, eye=eye, frame=max(0, self.frame)), python,
                                lambda: self.strict or self.mgr.on and self.mgr.enabled(p))
                p.fails, p.error = 0, ""
            except Exception as e:
                if self.strict:
                    raise RuntimeError("the plugin %s failed: %s" % (p.name, e))
                self._failed(p, e)
                continue
            rgb = rgb if new is None else new
            depth = depth if d is None else d
        return rgb, depth

    def _failed(self, p, e):
        """Shown without it: the picture matters more."""
        if not self.mgr.enabled(p):
            return  # turned off in the middle of it
        traceback.print_exc()
        p.fails += 1
        p.error = str(e) or type(e).__name__
        p.out = p.hooks is None or p.fails >= MAX_FAILS  # it doesn't start, or keeps failing
        if p.out or not self.video:
            self.mgr.note("the plugin %s failed%s: %s" % (p.name, " and is left out" if p.out else "", p.error))

    def image(self, rgb, eye="mono"):
        """Before the depth is made."""
        return self._run("image", rgb, None, eye)[0]

    def depth(self, rgb, d):
        """After it: (picture, depth map as uint16)."""
        if not self.steps():
            return rgb, d
        was = d.astype(np.float32) / (65535.0 if d.dtype == np.uint16 else 255.0)
        rgb, now = self._run("depth", rgb, was, "mono")
        if now is not was:
            d = (np.clip(np.nan_to_num(now), 0.0, 1.0) * 65535.0 + 0.5).astype(np.uint16)
        return rgb, np.ascontiguousarray(d)

    def pair(self, a, b, mode):
        """Two views, or (mode "depth") a picture with its own depth map."""
        if mode == "depth":
            return self.depth(self.image(a), b)
        return self.image(a, "left"), self.image(b, "right")


class Frames:
    """A frame_fn for VideoSource and LiveSource: BGR frame -> (left, right) or (picture, depth map), through the plugins.
    frame_fn: how the viewer makes them without; one with a .depth(rgb) makes depth from a 2D frame."""

    def __init__(self, chain, layout, frame_fn):
        self.chain, self.layout, self.fn = chain, layout, frame_fn

    def __call__(self, bgr):
        c = self.chain
        c.next_frame()
        if not c.steps():
            return self.fn(bgr)
        make = getattr(self.fn, "depth", None)
        if make is None:
            a, b = self.fn(bgr)
            return c.pair(a, b, "depth" if self.layout == "depth" else "stereo")
        rgb = c.image(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
        return c.depth(rgb, make(rgb))
