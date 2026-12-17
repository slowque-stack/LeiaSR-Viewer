"""
The plugin's side of the plugin system: what a plugin is given (Context), how its code is loaded,
and the helper process for plugins that run in a Python of their own ("runtime": "process").

Such a plugin can use PyTorch or anything else that Python has, and a crash in it doesn't take the
viewer down. The viewer (plugin_host.py) starts:

    python plugin_worker.py --folder <the plugin's folder> --entry plugin.py --id <id> --data <folder>

Binary messages on stdin / stdout, each a 4-byte little-endian length, a JSON header, then data:
  <- {"ready": true, "hooks": ["image", "depth"]}
  -> {"op": "image", "rgb": [h, w], "params": {...}, "info": {...}} + RGB uint8
  <- {"ok": true, "rgb": [h, w] or null} + RGB uint8                  (null: unchanged)
  -> {"op": "depth", "rgb": [h, w], "depth": [h, w], ...} + RGB uint8 + float32 depth
  <- {"ok": true, "rgb": ..., "depth": ...} + the ones that are not null
  -> {"op": "action", "key": "...", "rgb": [h, w], ...} + RGB uint8
  <- {"show": {"open": [...], "layers": bool, "note": "..."}}           (any number, while the action runs)
  <- {"ok": true, "result": {...} or null}

This file needs only NumPy, and has to run in other Python versions than the viewer's.
"""

import argparse
import importlib.util
import json
import os
import struct
import sys
import threading
import traceback

import numpy as np

HOOKS = ("image", "depth", "action")


class Context:
    """What a plugin gets when it is made: Plugin(ctx)."""

    def __init__(self, ident, folder, data):
        self.id = ident
        self.folder = folder  # where its files are
        self.data = data      # where it may keep files of its own, such as downloaded models
        self.shower = None    # set by whoever runs it, while an action is running

    def show(self, open=(), layers=False, note=""):
        """While an action runs (a chat window, say): the viewer opens these files or web links now, and the action
        goes on. layers: as new layers, else the first in place of what is on screen. note: a few words to show.
        From any thread."""
        shower = self.shower
        if shower is None:
            raise RuntimeError("ctx.show works only while an action is running")
        item = action_result({"open": open, "layers": layers, "note": note})
        shower({"open": item["open"], "layers": item["layers"], "note": item["note"]})

    def log(self, text):
        print("[plugin %s] %s" % (self.id, text), flush=True)

    def session(self, path, shape=None):
        """An ONNX Runtime session on the GPU, or on the CPU when there is no other way. shape: the input's, when
        the model leaves it open; DirectML is many times faster when it is fixed."""
        import onnxruntime as ort
        have = ort.get_available_providers()
        providers = [p for p in ("CUDAExecutionProvider", "DmlExecutionProvider", "CPUExecutionProvider") if p in have]
        so = ort.SessionOptions()
        if shape is not None:
            look = ort.SessionOptions()
            look.graph_optimization_level = ort.GraphOptimizationLevel.ORT_DISABLE_ALL
            names = ort.InferenceSession(path, look, providers=["CPUExecutionProvider"]).get_inputs()[0].shape
            for name, size in zip(names, shape):
                if isinstance(name, str):
                    so.add_free_dimension_override_by_name(name, int(size))
        return ort.InferenceSession(path, so, providers=providers)

    @staticmethod
    def tiled(rgb, fn, tile=512, overlap=16, fixed=False):
        """A picture through fn piece by piece, for models that can't take all of it at once. fn gets a piece
        (h, w, 3) and returns it 1, 2, 3... times as big. fixed: all pieces have the same size, filled up at the
        picture's edges."""
        h, w = rgb.shape[:2]
        out = None
        for y in range(0, h, tile):
            for x in range(0, w, tile):
                y0, x0 = max(0, y - overlap), max(0, x - overlap)
                part = rgb[y0:min(h, y + tile + overlap), x0:min(w, x + tile + overlap)]
                if fixed:
                    n = tile + 2 * overlap
                    part = np.pad(part, ((0, n - part.shape[0]), (0, n - part.shape[1]), (0, 0)), "edge")
                r = fn(np.ascontiguousarray(part))
                s = r.shape[0] // part.shape[0]
                if out is None:
                    out = np.empty((h * s, w * s, 3), r.dtype)
                ye, xe = min(h, y + tile), min(w, x + tile)
                out[y * s:ye * s, x * s:xe * s] = r[(y - y0) * s:(ye - y0) * s, (x - x0) * s:(xe - x0) * s]
        return out


def make(folder, entry, ident, data, ctx_out=None):
    """Load a plugin's code and make its Plugin. It is a package of its own, so that it can use its other files with
    "from . import other" and two plugins with files of the same name don't get in each other's way."""
    name = "leiasr_plugin_" + "".join(c if c.isalnum() else "_" for c in ident)
    for old in [m for m in sys.modules if m == name or m.startswith(name + ".")]:  # its files may have changed
        del sys.modules[old]
    spec = importlib.util.spec_from_file_location(name, os.path.join(folder, entry), submodule_search_locations=[folder])
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    if not hasattr(module, "Plugin"):
        raise RuntimeError("%s has no class named Plugin" % entry)
    os.makedirs(data, exist_ok=True)
    ctx = Context(ident, folder, data)
    if ctx_out is not None:
        ctx_out.append(ctx)
    plugin = module.Plugin(ctx)
    if not hooks(plugin):
        raise RuntimeError("its Plugin class has no image, depth or action method")
    return plugin


def hooks(plugin):
    return [h for h in HOOKS if callable(getattr(plugin, h, None))]


def depth_result(out):
    """What a depth method returned, as (picture or None, depth or None)."""
    if isinstance(out, (tuple, list)):
        if len(out) != 2:
            raise ValueError("depth must return the depth map, or (picture, depth map)")
        return out[0], out[1]
    return None, out


def action_result(out):
    """What an action returned: None, or {"open": [paths], "layers": bool, "note": text, "params": {key: value}}."""
    if out is None:
        return None
    if not isinstance(out, dict):
        raise ValueError("an action must return a dict or None, not %s" % type(out).__name__)
    paths = out.get("open") or []
    paths = [paths] if isinstance(paths, str) else [str(p) for p in paths]
    params = out.get("params") or {}
    if not isinstance(params, dict):
        raise ValueError("\"params\" must be a dict")
    return {"open": paths, "layers": bool(out.get("layers", True)), "note": str(out.get("note") or ""),
            "params": json.loads(json.dumps(params))}


def check_rgb(a):
    a = np.asarray(a)
    if a.ndim != 3 or a.shape[2] != 3 or a.dtype != np.uint8 or not a.size:
        raise ValueError("the picture must be uint8 with the shape (height, width, 3), not %s %s" % (a.dtype, a.shape))
    return np.ascontiguousarray(a)


def check_depth(d):
    d = np.asarray(d)
    if d.ndim != 2 or not d.size or d.dtype.kind != "f":
        raise ValueError("the depth map must be floats with the shape (height, width), not %s %s" % (d.dtype, d.shape))
    return np.ascontiguousarray(d, np.float32)


# ---- messages ----------------------------------------------------------------------------------
def read_msg(f):
    n = f.read(4)
    if len(n) < 4:
        return None, None
    head = json.loads(f.read(struct.unpack("<I", n)[0]))
    size = head.get("bytes", 0)
    data = f.read(size) if size else b""
    return (head, data) if len(data) == size else (None, None)


def write_msg(f, head, arrays=()):
    raw = json.dumps(dict(head, bytes=sum(a.nbytes for a in arrays))).encode()
    f.write(struct.pack("<I", len(raw)) + raw)
    for a in arrays:
        f.write(memoryview(a).cast("B"))
    f.flush()


def unpack(head, data):
    """The arrays after a header -> (picture or None, depth or None); both may be written to."""
    rgb = depth = None
    at = 0
    data = bytearray(data)
    if head.get("rgb"):
        h, w = head["rgb"]
        rgb = np.frombuffer(data, np.uint8, h * w * 3).reshape(h, w, 3)
        at = rgb.nbytes
    if head.get("depth"):
        h, w = head["depth"]
        depth = np.frombuffer(data[at:], np.float32, h * w).reshape(h, w)
    return rgb, depth


def message(head, rgb, depth):
    """(header, arrays) for write_msg."""
    return (dict(head, rgb=None if rgb is None else list(rgb.shape[:2]),
                 depth=None if depth is None else list(depth.shape)), [a for a in (rgb, depth) if a is not None])


def main():
    ap = argparse.ArgumentParser()
    for name in ("folder", "entry", "id", "data"):
        ap.add_argument("--" + name, required=True)
    a = ap.parse_args()
    # the messages keep stdout to themselves: what the plugin and its libraries print goes to the log
    out = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    inp = sys.stdin.buffer
    lock = threading.Lock()  # ctx.show may come from the plugin's own threads
    ctxs = []
    try:
        plugin = make(a.folder, a.entry, a.id, a.data, ctxs)
    except Exception as e:
        traceback.print_exc()
        write_msg(out, {"ready": False, "error": "%s: %s" % (type(e).__name__, e)})
        return
    write_msg(out, {"ready": True, "hooks": hooks(plugin)})
    while True:
        head, data = read_msg(inp)
        if head is None:
            break
        try:
            rgb, depth = unpack(head, data)
            if head["op"] == "action":
                def shower(item):
                    with lock:
                        write_msg(out, {"show": item})
                ctxs[0].shower = shower
                try:
                    result = action_result(plugin.action(head["key"], rgb, head["params"], head["info"]))
                finally:
                    with lock:
                        ctxs[0].shower = None
                with lock:
                    write_msg(out, {"ok": True, "result": result})
                continue
            if head["op"] == "image":
                new, d = plugin.image(rgb, head["params"], head["info"]), None
            else:
                new, d = depth_result(plugin.depth(rgb, depth, head["params"], head["info"]))
            write_msg(out, *message({"ok": True}, None if new is None else check_rgb(new),
                                    None if d is None else check_depth(d)))
        except Exception as e:
            traceback.print_exc()
            with lock:
                write_msg(out, {"ok": False, "error": "%s: %s" % (type(e).__name__, e)})
    if hasattr(plugin, "close"):
        plugin.close()


if __name__ == "__main__":
    main()
