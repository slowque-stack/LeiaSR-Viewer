"""SAM 3D: things and people in the picture as 3D models, with the models and code of SAM 3D Studio.

It runs in SAM 3D Studio's own Python (its .venv), which has PyTorch, SAM 3, MoGe, SAM 3D Objects and SAM 3D Body.
Its one action, "make", opens a window (picker.py) to pick things in the picture, makes them (making.py), and gives
the viewer the files to open. The models stay loaded between runs, in normal memory; they leave the graphics card
after a run, and the process lets go of them after half an hour without use.
"""

import os
import sys
import threading
import time

FREE_GPU_SECS = 600     # as SAM 3D Studio
FREE_ALL_SECS = 1800    # then the models leave normal memory too


class Plugin:
    def __init__(self, ctx):
        self.ctx = ctx
        self.se = self.engine = None  # studio_engine and its Engine, once loaded
        self.root = ""
        self.listener = None          # what the window shows the engine's messages with
        self.kept = None              # (digest, picks): the picks for the picture last worked on
        self.loading = threading.Lock()
        threading.Thread(target=self._idle, daemon=True).start()

    # ---- the action ----
    def action(self, key, rgb, p, info):
        from . import picker
        root = studio_folder(p.get("studio", ""))
        return picker.Picker(self, root, rgb, p, info).run()

    def load(self, root):
        """studio_engine, from SAM 3D Studio's folder; slow the first time (PyTorch)."""
        with self.loading:
            if self.engine is not None:
                if os.path.normcase(root) != os.path.normcase(self.root):
                    raise RuntimeError("SAM 3D Studio was loaded from %s: turn the plugin off and on to use another folder"
                                       % self.root)
                return self.se, self.engine
            os.chdir(root)  # Meta's code reads some files relative to it
            if root not in sys.path:
                sys.path.insert(0, root)
            import studio_engine as se
            self.se, self.engine, self.root = se, se.Engine(log=self._log), root
            return se, self.engine

    def _log(self, text):
        self.ctx.log(text)
        if self.listener is not None:
            self.listener(text)

    # ---- memory ----
    def _idle(self):
        while True:
            time.sleep(30)
            e = self.engine
            if e is None or not e.lock.acquire(blocking=False):
                continue
            try:
                idle = time.time() - e.last_used
                if e.parts and idle > FREE_ALL_SECS:
                    self.ctx.log("idle: the models leave memory")
                    e.free(everything=True)
                elif e.on_gpu and idle > FREE_GPU_SECS:
                    e.free()
            finally:
                e.lock.release()

    def close(self):
        if self.engine is not None:
            self.engine.free(everything=True)


def studio_folder(chosen):
    """SAM 3D Studio's folder: the one in the settings, or the one this Python is in (its .venv)."""
    chosen = (chosen or "").strip().strip('"')
    tries = [chosen] if chosen else [os.path.dirname(os.path.abspath(sys.prefix)), os.environ.get("SAM3D_STUDIO", "")]
    for d in tries:
        if d and os.path.isfile(os.path.join(d, "studio_engine.py")):
            return os.path.abspath(d)
    if chosen:
        raise RuntimeError("there is no studio_engine.py in %s: set the SAM 3D Studio folder in the Plugins window" % chosen)
    raise RuntimeError("this Python (%s) is not SAM 3D Studio's: pick the python.exe in its .venv\\Scripts folder in the "
                       "Plugins window" % sys.executable)
