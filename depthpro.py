"""
Apple Depth Pro 2 as a depth model choice (D), next to Depth Anything V2 Small and Large.

Depth Pro 2 needs PyTorch with CUDA, which the viewer doesn't ship, so it runs in a separate
Python that has it (depthpro_worker.py), found like SHARP's: Stereo3D Studio's install, or
"depth_pro" in settings.json. Its checkpoints (depthpro2-s / -b / -l / -h) are what is listed.
The estimator here looks like depth.DepthEstimator to the rest of the viewer.
"""

import glob
import itertools
import json
import os
import struct
import subprocess
import sys
import threading

import cv2
import numpy as np

import scene  # STUDIO_DIRS, WORKER location

WORKER = os.path.join(os.path.dirname(scene.WORKER), "depthpro_worker.py")
CHECKPOINT_GLOB = os.path.join("models", "iw3", "pretrained_models", "hub", "checkpoints", "depthpro2-*.pt")
SIZES = {"s": "Small", "b": "Base", "l": "Large", "h": "Huge+"}
STEP = 32  # Depth Pro 2 works on sides that are multiples of this


def find_config(settings):
    """{"python", "code", "checkpoints": [paths]} or None. settings["depth_pro"] wins, as for SHARP."""
    own = settings.get("depth_pro") if isinstance(settings.get("depth_pro"), dict) else {}
    cfg = {"python": own.get("python"), "code": own.get("code"),
           "checkpoints": [p for p in own.get("checkpoints", []) if isinstance(p, str) and os.path.isfile(p)]}
    for d in [own.get("studio")] + scene.STUDIO_DIRS:
        if not d or not os.path.isdir(d):
            continue
        py = os.path.join(d, "runtime", "Scripts", "python.exe")
        if not cfg["python"] and os.path.isfile(py):
            cfg["python"] = py
        code = os.path.join(d, "thirdparty")
        if not cfg["code"] and os.path.isfile(os.path.join(code, "depth_pro_2", "model.py")):
            cfg["code"] = code
        if not own.get("checkpoints"):
            cfg["checkpoints"] += sorted(glob.glob(os.path.join(d, CHECKPOINT_GLOB)))
    cfg["code"] = cfg["code"] or ""
    if cfg["python"] and os.path.isfile(cfg["python"]) and cfg["checkpoints"]:
        return cfg
    return None


def variant(path):
    """'h' for depthpro2-h-....pt"""
    name = os.path.basename(path).lower()
    return name[len("depthpro2-")] if name.startswith("depthpro2-") else "?"


def model_name(path):
    return "Depth Pro 2 " + SIZES.get(variant(path), variant(path).upper())


class DepthProEstimator:
    """Runs depthpro_worker.py, started on first use; predict() as depth.DepthEstimator's."""

    def __init__(self, cfg, checkpoint, log_dir):
        self.cfg, self.checkpoint, self.log_dir = cfg, checkpoint, log_dir
        self.name = model_name(checkpoint)
        self.proc = None
        self.gpu = ""
        self.device = "CUDA"
        self.lock = threading.Lock()
        self.streams = itertools.count(1)  # one id per video, for Depth Pro 2's frame cache
        self.still_size = (768, 1536)  # photos: finer than Depth Anything's 518, about 0.3 s on an RTX 3090

    def _start(self):
        os.makedirs(self.log_dir, exist_ok=True)
        log = open(os.path.join(self.log_dir, "depthpro.log"), "w", encoding="utf-8", errors="replace")
        env = dict(os.environ)
        for k in ("PYTHONPATH", "PYTHONHOME"):
            env.pop(k, None)
        self.proc = subprocess.Popen([self.cfg["python"], "-u", WORKER, "--code", self.cfg["code"],
                                      "--checkpoint", self.checkpoint],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, env=env,
                                     creationflags=0x08000000)  # CREATE_NO_WINDOW
        head, _ = self._read()
        if not head.get("ready"):
            raise RuntimeError(head.get("error", "Depth Pro 2 did not start"))
        self.gpu = head.get("device", "")
        self.device = "%s (CUDA)" % self.gpu
        print("[LeiaSR] %s loaded in %d ms on %s" % (self.name, head.get("ms", 0), self.gpu), flush=True)

    def _read(self):
        f = self.proc.stdout
        n = f.read(4)
        if len(n) < 4:
            self.proc = None
            raise RuntimeError("the Depth Pro 2 process stopped; see %s" % os.path.join(self.log_dir, "depthpro.log"))
        head = json.loads(f.read(struct.unpack("<I", n)[0]))
        size = head.get("bytes", 0)
        return head, (f.read(size) if size else b"")

    def _call(self, head, data=b""):
        with self.lock:
            if self.proc is None or self.proc.poll() is not None:
                self._start()
            raw = json.dumps(dict(head, bytes=len(data))).encode()
            self.proc.stdin.write(struct.pack("<I", len(raw)) + raw + data)
            self.proc.stdin.flush()
            return self._read()

    def predict(self, rgb, short=518, max_long=1036, stream=None):
        """RGB uint8 (H, W, 3) -> relative inverse depth float32 (bigger = nearer), at work size."""
        h, w = rgb.shape[:2]
        s = short / min(h, w)
        if max(h, w) * s > max_long:
            s = max_long / max(h, w)
        wh, ww = max(STEP, round(h * s / STEP) * STEP), max(STEP, round(w * s / STEP) * STEP)
        x = cv2.resize(rgb, (ww, wh), interpolation=cv2.INTER_AREA if ww < w else cv2.INTER_CUBIC)
        head, data = self._call({"op": "depth", "h": wh, "w": ww, "stream": stream},
                                np.ascontiguousarray(x).tobytes())
        if not head.get("ok"):
            raise RuntimeError("Depth Pro 2: %s" % head.get("error"))
        return np.frombuffer(data, np.float32).reshape(head["h"], head["w"])

    def new_stream(self):
        return next(self.streams)

    def end_stream(self, sid):
        if self.proc is not None:
            try:
                self._call({"op": "end", "stream": sid})
            except Exception:
                pass

    def close(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.stdin.close()
                self.proc.wait(3)
            except Exception:
                self.proc.kill()
        self.proc = None
