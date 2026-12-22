"""
Opening files: what a file contains (stereo pair, packed image|depth, or a plain 2D
picture) and how to turn it into a message for the viewer.
"""

import os
import re

import cv2
import numpy as np

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".jxr", ".mpo", ".jps", ".pns",
             ".gif", ".tga", ".qoi"}
VIDEO_EXT = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".wmv", ".ts", ".m2ts", ".mts", ".mpg",
             ".mpeg", ".flv"}
MODEL_EXT = {".glb", ".gltf", ".obj", ".fbx", ".stl", ".ply", ".splat", ".ksplat", ".spz"}  # 3D models, see model3d.py

# Layouts the user can pick (L key). "auto" resolves to one of the others per file.
LAYOUTS = ["auto", "2d", "sbs", "sbs_rl", "tb", "bt", "depth"]
LAYOUT_NAMES = {"auto": "Auto", "2d": "2D → 3D (AI depth)", "sbs": "Side-by-side",
                "sbs_rl": "Side-by-side crossed", "tb": "Top-bottom", "bt": "Bottom-top",
                "depth": "Image | depth", "model": "3D model"}

LEFT_TAGS = ("_l", "-l", ".l", "_left", "-left", " left")
RIGHT_TAGS = ("_r", "-r", ".r", "_right", "-right", " right")
DEPTH_TAGS = ("_depth", "-depth", ".depth", "_depthmap", "-depthmap", " depth", "_disp", "_d")


def kind(path):
    ext = os.path.splitext(path)[1].lower()
    return ("image" if ext in IMAGE_EXT else "video" if ext in VIDEO_EXT else "model" if ext in MODEL_EXT
            else None)


# ---- reading ---------------------------------------------------------------------------
def read_image(path):
    """RGB uint8; handles non-ASCII paths and formats OpenCV lacks (via Pillow)."""
    buf = np.fromfile(path, np.uint8)
    img = cv2.imdecode(buf, cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION) if buf.size else None
    if img is not None:
        img = _exif_rotate(path, img)
        return cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
    from PIL import Image, ImageOps
    with Image.open(path) as im:
        return np.asarray(ImageOps.exif_transpose(im).convert("RGB"))


def _exif_rotate(path, bgr):
    try:
        from PIL import Image
        with Image.open(path) as im:
            o = im.getexif().get(0x0112, 1)
    except Exception:
        return bgr
    return {3: lambda a: cv2.rotate(a, cv2.ROTATE_180),
            6: lambda a: cv2.rotate(a, cv2.ROTATE_90_CLOCKWISE),
            8: lambda a: cv2.rotate(a, cv2.ROTATE_90_COUNTERCLOCKWISE)}.get(o, lambda a: a)(bgr)


def read_depth(path):
    """Depth map file -> uint16 (keeps 16-bit PNG/TIFF precision)."""
    d = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_GRAYSCALE | cv2.IMREAD_ANYDEPTH)
    if d is None:
        from PIL import Image
        with Image.open(path) as im:
            d = np.asarray(im.convert("L"))
    if d.dtype == np.uint16:
        return np.ascontiguousarray(d)
    if d.dtype in (np.float32, np.float64):
        return (np.clip(d, 0, 1) * 65535).astype(np.uint16)
    return (d.astype(np.uint16) * 257)


def read_mpo(path):
    """Fujifilm/Nintendo MPO stereo photo -> (left, right), or None if it has one picture."""
    from PIL import Image
    with Image.open(path) as im:
        if getattr(im, "n_frames", 1) < 2:
            return None
        im.seek(0)
        left = np.asarray(im.convert("RGB"))
        im.seek(1)
        right = np.asarray(im.convert("RGB"))
    return left, right


def video_sample(path):
    """One frame from ~10 % into the video (BGR), for layout detection."""
    cap = cv2.VideoCapture(path, cv2.CAP_FFMPEG)
    try:
        n = cap.get(cv2.CAP_PROP_FRAME_COUNT)
        if n > 10:
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(n * 0.1))
        ok, f = cap.read()
        return f if ok else None
    finally:
        cap.release()


# ---- companions ------------------------------------------------------------------------
def _stem_variants(path):
    d, name = os.path.split(path)
    stem, ext = os.path.splitext(name)
    return d, stem, ext


def find_partner(path):
    """For a/b_L.png -> ("pair", left, right); a.png + a_depth.png -> ("depth", image, depth).
    Works from either file of the pair. None if no partner exists."""
    d, stem, ext = _stem_variants(path)
    low = stem.lower()
    try:
        siblings = {f.lower(): f for f in os.listdir(d or ".")}
    except OSError:
        return None

    def find(base, tags):
        for t in tags:
            for e in [ext] + sorted(IMAGE_EXT - {ext.lower()}):
                f = siblings.get((base + t + e).lower())
                if f:
                    return os.path.join(d, f)
        return None

    for lt, rt in zip(LEFT_TAGS, RIGHT_TAGS):
        if low.endswith(lt):
            r = find(stem[:-len(lt)], (rt,))
            if r:
                return "pair", path, r
        if low.endswith(rt):
            left = find(stem[:-len(rt)], (lt,))
            if left:
                return "pair", left, path
    for t in DEPTH_TAGS:
        if low.endswith(t):
            img = find(stem[:-len(t)], ("",))
            if img and img != path:
                return "depth", img, path
    dep = find(stem, DEPTH_TAGS)
    if dep:
        return "depth", path, dep
    return None


def is_companion(path):
    """Right-eye or depth files whose partner exists; folder browsing skips them."""
    if kind(path) == "model":  # arm_L.obj and arm_R.obj are two models
        return False
    p = find_partner(path)
    return p is not None and p[2] == path


# ---- layout detection ------------------------------------------------------------------
def _tokens(path):
    return set(re.split(r"[^a-z0-9]+", os.path.splitext(os.path.basename(path))[0].lower()))


def layout_from_name(path):
    """(layout, half) from naming conventions, or (None, None)."""
    t = _tokens(path)
    half = bool(t & {"half", "h", "hsbs", "htb", "hou", "htab"})
    if t & {"rgbd", "imagedepth", "2dz", "2dplusdepth"}:
        return "depth", False
    if t & {"rl", "crossed", "cross", "crosseye", "crosseyed", "sbsrl"}:
        return "sbs_rl", half
    if t & {"bt", "bottomtop"}:
        return "bt", half
    if t & {"tb", "ou", "tab", "overunder", "topbottom", "htb", "hou", "htab", "abl"}:
        return "tb", half
    if t & {"sbs", "lr", "hsbs", "fsbs", "sidebyside", "3dsbs", "parallel"}:
        return "sbs", half
    return None, None


def _small_gray(a, size=96):
    g = a if a.ndim == 2 else cv2.cvtColor(a, cv2.COLOR_RGB2GRAY)
    g = cv2.resize(g, (size, size), interpolation=cv2.INTER_AREA).astype(np.float32)
    g -= g.mean()
    return g / (np.linalg.norm(g) + 1e-6)


def _similar(a, b):
    """Best normalized correlation of two halves over small horizontal shifts (stereo disparity)."""
    ga, gb = _small_gray(a), _small_gray(b)
    best = -1.0
    for s in range(-6, 7, 2):
        x = np.roll(gb, s, axis=1)[:, 8:-8]
        y = ga[:, 8:-8]
        best = max(best, float((x * y).sum() / (np.linalg.norm(x) * np.linalg.norm(y) + 1e-6)))
    return best


def _grayish(a):
    if a.ndim == 2:
        return True
    s = cv2.resize(a, (64, 64), interpolation=cv2.INTER_AREA).astype(np.int16)
    return float(np.abs(s - s.mean(axis=2, keepdims=True)).mean()) < 2.0


def detect_layout(rgb, path=""):
    """(layout, half) for a frame: naming first, then the picture's own structure."""
    lay, half = layout_from_name(path)
    if lay:
        return lay, half
    h, w = rgb.shape[:2]
    aspect = w / h
    looks_16x9 = 1.70 <= aspect <= 1.82
    if w >= 64:
        left, right = rgb[:, :w // 2], rgb[:, w // 2:w // 2 * 2]
        if _grayish(right) and not _grayish(left):  # a depth map beside a colour picture
            return "depth", False
        if _similar(left, right) > 0.85:
            return "sbs", looks_16x9
    if h >= 64:
        top, bottom = rgb[:h // 2], rgb[h // 2:h // 2 * 2]
        if _similar(top, bottom) > 0.85:
            return "tb", looks_16x9
    return "2d", False


def split(rgb, layout):
    """Frame -> (a, b) per layout (stereo views, or image + depth u16 for "depth")."""
    h, w = rgb.shape[:2]
    if layout in ("tb", "bt"):
        a, b = rgb[:h // 2], rgb[h // 2:h // 2 * 2]
    else:
        a, b = rgb[:, :w // 2], rgb[:, w // 2:w // 2 * 2]
    if layout in ("sbs_rl", "bt"):
        a, b = b, a
    a = np.ascontiguousarray(a)
    if layout == "depth":
        return a, np.ascontiguousarray(b[..., 1].astype(np.uint16) * 257)
    return a, np.ascontiguousarray(b)


def par_for(layout, half):
    if not half:
        return (1.0, 1.0)
    return (1.0, 2.0) if layout in ("tb", "bt") else (2.0, 1.0)


# ---- folder browsing -------------------------------------------------------------------
def _natural(s):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def folder_files(path):
    d = os.path.dirname(path) or "."
    try:
        names = sorted(os.listdir(d), key=_natural)
    except OSError:
        return [path]
    files = [os.path.join(d, n) for n in names if kind(n)]
    return [f for f in files if os.path.normcase(f) == os.path.normcase(path) or not is_companion(f)]
