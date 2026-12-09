"""
The AI depth models to choose from: Small ships with the app; Large is downloaded the
first time it is picked (about 1.3 GB) into the app's models folder, so the portable zip
stays small. A model already in that folder is used without downloading.
"""

import os
import sys
import urllib.request

APP_DIR = os.path.dirname(sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__))
FOLDER = os.path.join(APP_DIR, "models")  # the models sit next to the app, and Large is downloaded here
HF = "https://huggingface.co/onnx-community/depth-anything-v2-%s/resolve/main/onnx/model.onnx"

MODELS = {
    "small": dict(name="Small", file="depth_anything_v2_small.onnx", url=HF % "small", size=99060839,
                  license="Apache-2.0"),
    "large": dict(name="Large", file="depth_anything_v2_large.onnx", url=HF % "large", size=1336922232,
                  license="CC BY-NC 4.0 (non-commercial use only)"),
}
KEYS = list(MODELS)
DEFAULT = "small"


class Cancelled(Exception):
    pass


def path(key):
    return os.path.join(FOLDER, MODELS[key]["file"])


def find(key):
    """Path of the model's file in the models folder, or None when it isn't there (yet).
    A file put there by hand is used as it is."""
    p = path(key)
    return p if os.path.isfile(p) else None


def available(key):
    return find(key) is not None


def size_text(key):
    n = MODELS[key]["size"]
    return "%.1f GB" % (n / 1e9) if n >= 1e9 else "%d MB" % round(n / 1e6)


def download(key, progress=None, cancelled=lambda: False):
    """Fetch the model into the models folder; returns its path. progress(done_bytes, total_bytes).
    A half-done download is resumed next time. One already there is not fetched again."""
    m = MODELS[key]
    if find(key):
        return find(key)
    dest = path(key)
    try:
        os.makedirs(FOLDER, exist_ok=True)
    except OSError as e:
        raise OSError("can't write to the models folder %s (%s). Move the app to a folder you can "
                      "write to, or put %s there yourself" % (FOLDER, e.strerror or e, m["file"]))
    part = dest + ".part"
    done = os.path.getsize(part) if os.path.isfile(part) else 0
    if done > m["size"]:
        os.remove(part)
        done = 0
    headers = {"User-Agent": "LeiaSR-Viewer"}
    if done:
        headers["Range"] = "bytes=%d-" % done
    req = urllib.request.Request(m["url"], headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        if done and resp.status != 206:  # the server sent the whole file: start over
            done = 0
        with open(part, "ab" if done else "wb") as f:
            while True:
                if cancelled():
                    raise Cancelled()
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, m["size"])
    if os.path.getsize(part) != m["size"]:
        raise OSError("the download stopped early (%d of %d bytes); try again to resume it"
                      % (os.path.getsize(part), m["size"]))
    os.replace(part, dest)
    return dest
