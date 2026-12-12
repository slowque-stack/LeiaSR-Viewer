"""
Panoramas: pictures and videos that show more than a flat picture can, seen from where the camera stood.

Source: how the file holds its picture (equirectangular, cube faces, EAC, pyramid, cylinder...).
View: where you look, and how that is drawn (normal, wide, little planet, tunnel, the whole map).
PanoRenderer draws the view of a Source, and of its depth map, with OpenGL. The result is an ordinary
picture (two for stereo panoramas, or one with a depth map), which the viewer shows in 3D like any other.

Directions: x right, y up, -z ahead (the middle of the picture), as in model_view.
"""

import math
import os
import re
import zlib

import cv2
import numpy as np

import media
import model_view

GL = None  # PyOpenGL, loaded with the renderer

# What the user can pick (Y key): key -> name
KINDS = {"auto": "Automatic", "off": "Not a panorama", "equirect": "Equirectangular 360°",
         "equi180": "Equirectangular 180° (VR180)", "vr180": "VR180 (YouTube)", "cube": "Cubemap (3×2, cross or strip)",
         "eac": "Equi-angular cubemap, EAC (YouTube)", "pyramid": "Pyramid (truncated square)",
         "barrel": "Barrel (Facebook)", "cylinder": "Cylindrical", "flat": "Rectilinear (normal photo)"}
SHORT = {"equirect": "equirectangular", "equi180": "180° equirectangular", "vr180": "YouTube VR180", "cube": "cubemap", "eac": "EAC cubemap",
         "pyramid": "pyramid", "barrel": "barrel", "cylinder": "cylindrical", "flat": "rectilinear"}
VIEWS = ["normal", "wide", "planet", "tunnel", "map"]  # V key
VIEW_NAMES = {"normal": "Normal", "wide": "Wide", "planet": "Little planet", "tunnel": "Tunnel", "map": "Whole map"}
# degrees at first, at most zoomed in and out: along the window's longer side; for planet and tunnel the shorter
FOVS = {"normal": (90.0, 8.0, 120.0), "wide": (200.0, 30.0, 360.0), "planet": (262.0, 60.0, 335.0),
        "tunnel": (262.0, 60.0, 335.0), "map": (360.0, 30.0, 360.0)}
PHONE_TALL = 60.0  # degrees a hand-held sweep is high, when the file doesn't say
PHOTO_WIDE = 65.0  # degrees an ordinary photo is wide, likewise
STEREO_BACK = 0.01  # stereo panoramas: what is endlessly far sits this far behind the screen, in picture widths

# cube faces: right, left, up, down, front, back; each (to its right, down in it, ahead)
FACES = np.array([[[0, 0, 1], [0, -1, 0], [1, 0, 0]], [[0, 0, -1], [0, -1, 0], [-1, 0, 0]],
                  [[1, 0, 0], [0, 0, -1], [0, 1, 0]], [[1, 0, 0], [0, 0, 1], [0, -1, 0]],
                  [[1, 0, 0], [0, -1, 0], [0, 0, -1]], [[-1, 0, 0], [0, -1, 0], [0, 0, 1]]], np.float64)
# where each face is: (columns, rows), then (column, row, quarter turns clockwise it was stored with)
GRIDS = {"3x2": ((3, 2), [(0, 0, 0), (1, 0, 0), (2, 0, 0), (0, 1, 0), (1, 1, 0), (2, 1, 0)]),
         "6x1": ((6, 1), [(0, 0, 0), (1, 0, 0), (2, 0, 0), (3, 0, 0), (4, 0, 0), (5, 0, 0)]),
         "1x6": ((1, 6), [(0, 0, 0), (0, 1, 0), (0, 2, 0), (0, 3, 0), (0, 4, 0), (0, 5, 0)]),
         "cross": ((4, 3), [(2, 1, 0), (0, 1, 0), (1, 0, 0), (1, 2, 0), (1, 1, 0), (3, 1, 0)]),
         "tall cross": ((3, 4), [(2, 1, 0), (0, 1, 0), (1, 0, 0), (1, 2, 0), (1, 1, 0), (1, 3, 2)]),
         "eac": ((3, 2), [(2, 0, 0), (0, 0, 0), (2, 1, 3), (0, 1, 3), (1, 0, 0), (1, 1, 1)])}
_MODES = {"equirect": 0, "equi180": 0, "vr180": 0, "cylinder": 1, "flat": 2, "cube": 3, "eac": 3, "pyramid": 4, "barrel": 5}
BARREL_PAD = 0.99


class Source:
    """How a picture (for stereo: each eye's) holds the panorama."""

    def __init__(self, kind, aspect=2.0, crop=None, wide=None):
        """aspect: the picture's shape. crop: the part (x, y, w, h) of the whole sphere's map an equirectangular
        picture shows. wide: the degrees a cylinder or a flat picture spans."""
        self.kind, self.aspect = kind, aspect
        self.own_depth = False  # the depth map came with the file, laid out as its picture
        self.crop = crop or ((0.25, 0.0, 0.5, 1.0) if kind in ("equi180", "vr180") else (0.0, 0.0, 1.0, 1.0))
        self.grid = "eac" if kind == "eac" else min(("3x2", "6x1", "1x6", "cross", "tall cross"), key=lambda g: abs(
            math.log(aspect * GRIDS[g][0][1] / GRIDS[g][0][0])))
        if wide is None:
            wide = PHOTO_WIDE if kind == "flat" else math.degrees(aspect * 2 * math.tan(math.radians(PHONE_TALL / 2)))
        self.set_wide(wide)

    def set_wide(self, wide):
        if self.kind == "cylinder":
            self.wide = min(360.0, max(20.0, wide))
            self.tall = math.radians(self.wide) / self.aspect / 2  # tangent of half its height
        else:
            self.wide = min(150.0, max(10.0, wide))
            self.tall = math.tan(math.radians(self.wide / 2)) / self.aspect

    def spans(self):
        """(left, right), (bottom, top) in degrees."""
        if self.kind in ("cylinder", "flat"):
            t = math.degrees(math.atan(self.tall))
            return (-self.wide / 2, self.wide / 2), (-t, t)
        x, y, w, h = self.crop
        return ((x - 0.5) * 360.0, (x + w - 0.5) * 360.0), ((0.5 - y - h) * 180.0, (0.5 - y) * 180.0)

    def whole(self):
        """It goes all the way round."""
        (a, b), _ = self.spans()
        return b - a > 359.5

    def wraps(self):
        """Its right edge goes on at its left one."""
        return self.whole() and _MODES[self.kind] <= 1

    def depth_source(self):
        """How its depth map is laid out: that of a cube and its like is made from a whole map."""
        return self if self.own_depth or _MODES[self.kind] <= 2 else Source("equirect")

    def lookup(self, d):
        """Directions (..., 3) -> where they are in the picture, x and y from 0 to 1, and whether it shows them.
        The same as the shader's, for making whole maps out of cubes and for checking it."""
        d = d / np.linalg.norm(d, axis=-1, keepdims=True)
        x, y, z = d[..., 0], d[..., 1], d[..., 2]
        mode = _MODES[self.kind]
        with np.errstate(all="ignore"):
            if mode <= 1:
                u = 0.5 + np.arctan2(x, -z) / (2 * np.pi)
                if mode == 0:
                    cx, cy, cw, ch = self.crop
                    u, v = (u - cx) / cw, (0.5 - np.arcsin(np.clip(y, -1, 1)) / np.pi - cy) / ch
                    if self.kind == "vr180":  # more of the picture for what is in front
                        u, v = (np.where(np.abs(t - 0.5) < 0.5, 0.5 + np.arctan(2 * np.tan(np.pi * (t - 0.5))) / np.pi, t)
                                for t in (u, v))
                else:
                    u, v = (u - 0.5) * 360.0 / self.wide + 0.5, 0.5 - y / np.hypot(x, z) / self.tall / 2
            elif mode == 2:
                t = math.tan(math.radians(self.wide / 2))
                u, v = np.where(z < 0, 0.5 + x / -z / t / 2, -1.0), 0.5 - y / -z / self.tall / 2
            else:
                return (*(self._barrel(d) if mode == 5 else self._cube(d)), np.ones(x.shape, bool))
        return u, v, (u >= 0) & (u <= 1) & (v >= 0) & (v <= 1)

    @staticmethod
    def _barrel(d):
        """A band round the middle on the left four fifths; what is above and below it as two discs on the right."""
        x, y, z = d[..., 0], d[..., 1], d[..., 2]
        lat = np.arcsin(np.clip(y, -1, 1))
        band = np.abs(lat) <= np.pi / 4
        p, q = x / np.abs(y) * BARREL_PAD, z / y * BARREL_PAD
        return (np.where(band, (np.arctan2(x, -z) / np.pi * BARREL_PAD + 1) * 0.4, 0.8 + (p + 1) * 0.1),
                np.where(band, 0.5 - lat / (np.pi / 4) * BARREL_PAD / 2, np.where(y > 0, 0.0, 0.5) + (1 - q) / 4))

    def _cube(self, d):
        a = np.einsum("fkc,...c->...fk", FACES, d)
        f = np.argmax(a[..., 2], axis=-1)
        p = np.take_along_axis(a, f[..., None, None], axis=-2)[..., 0, :]
        s, t = p[..., 0] / p[..., 2], p[..., 1] / p[..., 2]
        if self.kind == "eac":
            s, t = np.arctan(s) * 4 / np.pi, np.arctan(t) * 4 / np.pi
        s, t = (s + 1) / 2, (t + 1) / 2
        if self.kind == "pyramid":
            return _pyramid(f, s, t)
        (cols, rows), cells = GRIDS[self.grid]
        c = np.array(cells)[f]
        for n in range(1, 4):  # stored turned clockwise
            turn = c[..., 2] >= n
            s, t = np.where(turn, 1 - t, s), np.where(turn, s, t)
        return (c[..., 0] + s) / cols, (c[..., 1] + t) / rows

    def name(self):
        (a, b), _ = self.spans()
        return SHORT[self.kind] + ("" if self.kind in ("equi180", "vr180") else " %.0f°" % (b - a))


def _pyramid(f, s, t):
    """The truncated square pyramid: the front at full size on the left half, the back small in the middle of the
    right half, the sides between them."""
    u = [0.1875 * s + 0.5, 0.1875 * s + 0.8125, 0.1875 * t - 0.375 * s * t - 0.125 * s + 0.8125,
         1 - 0.1875 * t - 0.5 * s + 0.375 * s * t, 0.5 * s, 0.125 * s + 0.6875]
    v = [0.375 * s - 0.75 * s * t + t, 0.25 * t + 0.75 * s * t - 0.375 * s + 0.375, 0.375 - 0.375 * t, 1 - 0.375 * t,
         t, 0.25 * t + 0.375]
    return np.choose(f, u), np.choose(f, v)


# ---- what a file is ------------------------------------------------------------------------
def _num(tags, key):
    try:
        return float(tags[key])
    except (KeyError, ValueError):
        return 0.0


def photo_tags(path):
    """The GPano notes in a picture's XMP: what phones, 360 cameras and stitchers write."""
    with open(path, "rb") as f:
        raw = f.read(1 << 18)
    out = {}
    for m in re.finditer(rb'GPano:(\w+)\s*(?:=\s*["\']([^"\']*)["\']|>([^<]*)<)', raw):
        out.setdefault(m[1].decode(), (m[2] if m[2] is not None else m[3]).decode(errors="replace").strip())
    return out


def from_tags(tags, aspect):
    kind = tags.get("ProjectionType", "").lower()
    fw, fh = _num(tags, "FullPanoWidthPixels"), _num(tags, "FullPanoHeightPixels")
    w, h = _num(tags, "CroppedAreaImageWidthPixels"), _num(tags, "CroppedAreaImageHeightPixels")
    if kind == "cylindrical":
        return Source("cylinder", aspect, wide=360.0 * w / fw if fw and w else None)
    if kind == "equirectangular" or (kind == "" and fw and w):
        crop = None
        if fw and fh and w and h and (w < fw * 0.998 or h < fh * 0.998):
            x, y = _num(tags, "CroppedAreaLeftPixels"), _num(tags, "CroppedAreaTopPixels")
            crop = (x / fw, y / fh, min(1.0, w / fw), min(1.0, h / fh))
        return Source("equirect", aspect, crop)
    return None


def video_tags(path):
    """(kind, layout) from a video file's own notes (MP4 spherical boxes or XML, Matroska), or (None, None)."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            raw = f.read(1 << 21)
            if size > 1 << 21:
                f.seek(max(1 << 21, size - (1 << 23)))  # the index is often at the end
                raw += f.read()
    except OSError:
        return None, None
    if raw[:4] == b"\x1aE\xdf\xa3":  # Matroska, WebM
        return _webm_tags(raw)
    return _mp4_tags(raw)


def web_tags(info):
    """(kind, layout) of a video from a site, as webvideo.resolve found it: from the notes at the start of the
    stream, or else from what the site says."""
    sphere, raw = info.get("sphere"), info.get("head") or b""
    if not sphere:
        return None, None
    kind, lay = _webm_tags(raw) if raw[:4] == b"\x1aE\xdf\xa3" else _mp4_tags(raw)
    if sphere == "mesh":  # YouTube's own two: one for VR180, and the EAC for what is all round
        behind = _mesh_behind(raw)
        kind = "eac" if behind or (behind is None and lay != "sbs") else "vr180"
    return kind or "equirect", lay or "2d"


def _mesh_behind(raw):
    """Whether the mesh in a stream's notes (Spherical Video V2, deflated) goes on behind you; None: unreadable."""
    i = raw.find(b"dfl8")
    try:
        box = zlib.decompressobj(-15).decompress(raw[i + 4:]) if i >= 0 else b""
        i = box.index(b"mesh") + 4
        n = int.from_bytes(box[i:i + 4], "big") & 0x7FFFFFFF
        at = np.frombuffer(box, ">f4", n, i + 4)
        i += 4 + 4 * n
        count = int.from_bytes(box[i:i + 4], "big") & 0x7FFFFFFF
        # for each corner x, y, z, u, v: which of those numbers, as the step from the corner before
        size = math.ceil(math.log2(2 * n))
        bits = np.unpackbits(np.frombuffer(box, np.uint8, (count * 5 * size + 7) // 8, i + 4))[:count * 5 * size]
        step = bits.reshape(count, 5, size).astype(np.int64) @ (1 << np.arange(size - 1, -1, -1))
        z = at[np.cumsum((step >> 1) ^ -(step & 1), axis=0)[:, 2]]
        return bool(z.max() > 0.1 * np.abs(z).max())
    except (ValueError, IndexError, zlib.error):
        return None


def _webm_tags(raw):
    head = raw[:1 << 16]
    m = re.search(rb"\x76\x70.{1,8}?\x76\x71\x81([\x00-\x03])", head, re.S)
    kind = {1: "equirect", 2: "cube"}.get(m[1][0]) if m else None
    m = re.search(rb"\x53\xb8\x81([\x00-\x0e])", head)
    return kind, {1: "sbs", 2: "bt", 3: "tb", 11: "sbs_rl"}.get(m[1][0]) if m else None


def _mp4_tags(raw):
    kind = lay = None
    i = raw.find(b"sv3d")
    if i >= 0:
        box = raw[i:i + 400]
        j = box.find(b"equi")
        if j >= 0:
            kind = "equirect"
            left, right = (int.from_bytes(box[j + 16 + 4 * k:j + 20 + 4 * k], "big") / 2 ** 32 for k in (0, 1))
            if left + right > 0.3:  # only the half in front
                kind = "equi180"
        elif b"cbmp" in box:
            kind = "cube"
    i = raw.find(b"st3d")
    if i >= 0 and len(raw) > i + 8:
        lay = {1: "tb", 2: "sbs"}.get(raw[i + 8])
    m = re.search(rb"GSpherical:ProjectionType>\s*(\w+)", raw)
    if kind is None and m and m[1].lower() == b"equirectangular":
        kind = "equirect"
    m = re.search(rb"GSpherical:StereoMode>\s*([\w-]+)", raw)
    if lay is None and m:
        lay = {b"top-bottom": "tb", b"left-right": "sbs"}.get(m[1].lower())
    return kind, lay


_NAMES = [("equi180", {"vr180", "180vr", "180x180", "equi180"}), ("eac", {"eac", "equiangular"}),
          ("pyramid", {"tsp", "pyramid"}), ("barrel", {"barrel"}), ("cube", {"cubemap", "cubic", "skybox"}),
          ("cylinder", {"cylindrical", "cylinder"}),
          ("equirect", {"equirect", "equirectangular", "360", "vr360", "360vr", "spherical", "photosphere", "360x180",
                        "latlong", "panorama", "pano"})]
_SHAPES = {"equi180": (1.0, 2.0, 0.5), "eac": (1.5, 16 / 9), "pyramid": (2.0,), "barrel": (2.5,),
           "cube": (1.5, 6.0, 1 / 6, 4 / 3, 0.75), "equirect": (1.0, 2.0, 4.0)}


def kind_from_name(name, w, h):
    """From words in the file's name, where the picture's shape agrees: an ordinary photo of a pyramid isn't one."""
    t, a = media._tokens(name), w / h
    if w < 1000:
        return None
    for kind, words in _NAMES:
        if t & words:
            if kind == "cylinder":
                return kind
            # "panorama" alone doesn't mean all the way round: a 4:1 one is a sweep, not two eyes' spheres
            shapes = (2.0,) if kind == "equirect" and not t & words - {"panorama", "pano"} else _SHAPES[kind]
            if min(abs(a - k) / k for k in shapes) < 0.02:
                return kind
            if t & {"panorama", "pano"} and a >= 2.2:
                return "cylinder"
    return None


def looks_equirect(rgb):
    """A 2:1 picture whose left and right edges meet, and whose top and bottom rows are each one point."""
    h, w = rgb.shape[:2]
    if w < 1500 or abs(w / h - 2.0) > 0.02:
        return False
    s = cv2.resize(rgb, (512, 256), interpolation=cv2.INTER_AREA).astype(np.float32)
    first, last = s[:, 0], s[:, -1]
    if first.mean(axis=1).std() < 10:  # a plain border tells nothing
        return False
    seam = np.abs(first - last).mean()
    usual = np.abs(s[:, 16:] - s[:, :-16]).mean()
    rows = s.mean(axis=2).std(axis=1)
    return bool(seam < 8 and seam < 0.5 * usual and max(rows[0], rows[-1]) < 0.3 * rows[64:192].mean())


def eye_layout(kind, w, h, name):
    """How a panorama file holds two eyes, when neither the user nor the file says."""
    lay, _ = media.layout_from_name(name)
    if lay:
        return lay
    a = w / h
    if kind == "equirect" and a < 1.05 or kind == "equi180" and a < 0.6:
        return "tb"
    if kind == "equirect" and a > 3.9 or kind == "equi180" and a > 1.9 or kind == "vr180":
        return "sbs"
    return "2d"


def make_source(kind, w, h, layout, tags=None):
    """The Source of a w x h picture that holds one or two views in this layout."""
    aspect = w / h * (0.5 if layout in ("sbs", "sbs_rl", "depth") else 2.0 if layout in ("tb", "bt") else 1.0)
    s = from_tags(tags, aspect) if tags else None
    s = s if s is not None and s.kind == kind else Source(kind, aspect)
    s.own_depth = layout == "depth"
    return s


def detect_photo(path, rgb):
    """(kind, tags) of a picture, or (None, {})."""
    h, w = rgb.shape[:2]
    tags = photo_tags(path)
    s = from_tags(tags, w / h)
    if s is not None:
        return s.kind, tags
    kind = kind_from_name(path, w, h)
    if kind is None and (looks_equirect(rgb) or (abs(w / h - 1.0) < 0.02 and looks_equirect(rgb[:h // 2])
                                                 and looks_equirect(rgb[h // 2:]))):
        kind = "equirect"
    if kind is None and w / h >= 3.0 and w >= 3000 and _from_camera(path) and \
            media.detect_layout(rgb, path)[0] == "2d":
        kind = "cylinder"  # a phone's sweep
    return kind, {}


def _from_camera(path):
    try:
        from PIL import Image
        with Image.open(path) as im:
            return bool(im.getexif().get(0x010F))
    except Exception:
        return False


def detect_video(path, frame):
    """(kind, layout or None) of a video file. frame: one of its pictures."""
    h, w = frame.shape[:2]
    kind, lay = video_tags(path)
    if kind is None:
        lay, kind = None, kind_from_name(path, w, h)
    if kind is None and looks_equirect(frame):
        kind = "equirect"
    return kind, lay


FACE_NAMES = [("px", "nx", "py", "ny", "pz", "nz"), ("posx", "negx", "posy", "negy", "posz", "negz"),
              ("right", "left", "up", "down", "front", "back"), ("right", "left", "top", "bottom", "front", "back"),
              ("rt", "lf", "up", "dn", "ft", "bk"), ("r", "l", "u", "d", "f", "b")]


def find_faces(path):
    """A cubemap in six files (sky_px.png ... sky_nz.png, or _right, _left...): their paths, right, left, up, down,
    front, back; or None."""
    d, name = os.path.split(path)
    stem, ext = os.path.splitext(name)
    for names in FACE_NAMES:
        for n in names:
            base, end = stem[:-len(n)], stem[-len(n):]
            if end.lower() != n or (base and base[-1].isalnum()):
                continue
            case = str.upper if end.isupper() and len(end) > 1 else str.capitalize if end[0].isupper() else str.lower
            files = [os.path.join(d, base + case(m) + ext) for m in names]
            if all(os.path.isfile(f) for f in files):
                return files
    return None


def join_faces(files):
    """Six faces -> one 3x2 picture."""
    ims = [media.read_image(f) for f in files]
    n = max(max(im.shape[:2]) for im in ims)
    ims = [im if im.shape[:2] == (n, n) else cv2.resize(im, (n, n), interpolation=cv2.INTER_AREA) for im in ims]
    return np.concatenate([np.concatenate(ims[:3], 1), np.concatenate(ims[3:], 1)], 0)


# ---- depth -----------------------------------------------------------------------------------
def directions(w, h):
    """The direction at each pixel of a whole 360 x 180 degrees map."""
    lon = ((np.arange(w) + 0.5) / w * 2 - 1) * np.pi
    lat = (0.5 - (np.arange(h) + 0.5) / h) * np.pi
    lon, lat = np.meshgrid(lon, lat)
    return np.stack([np.cos(lat) * np.sin(lon), np.sin(lat), -np.cos(lat) * np.cos(lon)], -1)


class Depth:
    """The depth map of a panorama's picture by a depth model: depth_fn(rgb) -> uint16 map."""

    def __init__(self, source, depth_fn, width=4096):
        self.source, self.fn, self.width = source, depth_fn, width
        self.maps = self.maps_for = None

    def __call__(self, rgb):
        s = self.source
        if _MODES[s.kind] > 2:  # cube faces make no sense to the model: unroll them
            if self.maps is None or self.maps_for != rgb.shape:  # a plugin can make a video's picture bigger
                self.maps_for = rgb.shape
                u, v, _ = s.lookup(directions(self.width // 2, self.width // 4))
                self.maps = ((u * rgb.shape[1] - 0.5).astype(np.float32), (v * rgb.shape[0] - 0.5).astype(np.float32))
            rgb = cv2.remap(rgb, *self.maps, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        elif not s.wraps():
            return self.fn(rgb)
        h, w = rgb.shape[:2]
        if w > self.width:
            h, w = int(round(h * self.width / w)), self.width
            rgb = cv2.resize(rgb, (w, h), interpolation=cv2.INTER_AREA)
        # shown to the model with some of the other side at both ends, so that the ends meet
        p = w // 8
        d = self.fn(np.concatenate([rgb[:, -p:], rgb, rgb[:, :p]], 1)).astype(np.float32)
        k = d.shape[1] / (w + 2 * p)
        p, w = int(round(p * k)), int(round(w * k))
        out = d[:, p:p + w].copy()
        on = d[:, p + w:p + w + p]  # the left part again, as what comes after the right end
        m = np.linspace(1.0, 0.0, on.shape[1], dtype=np.float32)
        out[:, :on.shape[1]] = out[:, :on.shape[1]] * (1 - m) + on * m
        return np.ascontiguousarray(out.astype(np.uint16))


class VideoFrames:
    """A frame_fn for 2D panorama videos: BGR frame -> (RGB picture, depth map)."""

    def __init__(self, source, est):
        import depth
        self.depth = Depth(source, depth.VideoDepth(est).depth, 1536)

    def __call__(self, bgr):
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        return rgb, self.depth(rgb)


def load_still(path, kind, tags, rgb, choice, estimator, status, max_size, plugins=None):
    """A panorama picture as the message "show" wants it. rgb: the file's picture, if it was read already.
    plugins: the plugin_host.Chain it goes through."""
    partner = media.find_partner(path) if choice == "auto" and rgb is None else None
    if partner is not None:
        other = media.read_image if partner[0] == "pair" else media.read_depth
        a, b = media.read_image(partner[1]), other(partner[2])
        lay = "sbs" if partner[0] == "pair" else "depth"
        source = make_source(kind, a.shape[1], a.shape[0], "2d", tags)
        source.own_depth = lay == "depth"
    else:
        rgb = media.read_image(path) if rgb is None else rgb
        h, w = rgb.shape[:2]
        lay = eye_layout(kind, w, h, path) if choice == "auto" else choice
        source = make_source(kind, w, h, lay, tags)
        a, b = (rgb, None) if lay == "2d" else media.split(rgb, lay)

    def fit(x):
        s = max_size / max(x.shape[:2])
        return x if s >= 1 else cv2.resize(x, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    if lay == "2d":
        a = fit(a if plugins is None else plugins.image(a))
        status("estimating depth…")
        import depth
        b = Depth(source, lambda im: depth.image_depth(estimator(), im))(a)
        if plugins is not None:
            a, b = (fit(x) for x in plugins.depth(a, b))
    else:
        if plugins is not None:
            a, b = plugins.pair(a, b, "depth" if lay == "depth" else "stereo")
        a, b = fit(a), fit(b)
    return dict(frames=[(a, b)], mode="depth" if lay in ("2d", "depth") else "stereo", par=(1.0, 1.0),
                resolved=(lay, False), pano=source)


# ---- looking around ----------------------------------------------------------------------------
class View(model_view.View):
    """Where you look in a panorama and how it is drawn. The turning is that of a 3D model seen from inside."""
    names = {(0, 1): "R", (0, -1): "L", (1, 1): "U", (1, -1): "D", (2, -1): "F", (2, 1): "B"}  # on the axis ball

    def __init__(self, source, aspect=16 / 9, proj="normal"):
        self.source = source
        self.up, self.inside = "y", True
        self.pivot = np.zeros(3)
        self.gliding = None
        self.proj = proj
        self.way = 1
        self.reset(aspect)

    # ---- the window on the picture: half its width and height in the projection's plane -------------
    def _half(self, fov):
        """Half the side the angle is measured along, in the plane."""
        f = math.radians(fov)
        return math.tan(f / 2) if self.proj == "normal" else 2 * math.tan(f / 4) if self.round() else f / 2

    def round(self):
        return self.proj in ("planet", "tunnel")

    def _side(self):
        return self._half(FOVS[self.proj][0]) / self.zoom

    def extents(self, aspect):
        side = self._side()
        if self.round():
            return (side * aspect, side) if aspect >= 1 else (side, side / aspect)
        if self.proj == "normal" and aspect < 1:
            return side * aspect, side
        return side, side / aspect

    def fov(self):
        """The angle the picture shows, as FOVS gives it."""
        side = self._side()
        return math.degrees(2 * math.atan(side) if self.proj == "normal" else 4 * math.atan(side / 2)
                            if self.round() else 2 * side)

    def reset(self, aspect=16 / 9):
        self.gliding = None
        self.aspect = aspect
        (x0, x1), (y0, y1) = self.source.spans()
        self.yaw = 0.0 if self.source.whole() else (x0 + x1) / 2
        self.pitch = -(y0 + y1) / 2 if y1 - y0 < 170 else 0.0
        self.roll, self.zoom = 0.0, 1.0
        if self.round():
            self.pitch = 90.0 if self.proj == "planet" else -90.0
        elif self.proj == "normal":  # a low panorama fills the height, without black above and below
            ey = self.extents(aspect)[1]
            self.zoom = max(1.0, ey / math.tan(math.radians(min((y1 - y0) / 2, 89.0))))
        else:  # as much as there is
            self.zoom = max(1.0, FOVS[self.proj][0] / (x1 - x0))
        self._keep()

    def set_proj(self, proj, aspect):
        """Another way to draw it: the view turns there from where it looked."""
        yaw = self.yaw
        self.proj, self.zoom = proj, 1.0
        self.glide(lambda: (self.reset(aspect), setattr(self, "yaw", yaw), self._keep()))

    def key(self):
        return (id(self.source), self.source.wide, self.proj, self.yaw, self.pitch, self.roll, self.zoom)

    def _keep(self):
        """Stay within the angles that make sense and, for a part of a panorama, on the picture."""
        first, lo, hi = (self._half(f) for f in FOVS[self.proj])
        self.zoom = min(first / lo, max(first / hi, self.zoom))
        self.pitch = min(90.0, max(-90.0, self.pitch))
        if self.round():
            return
        ex, ey = self.extents(self.aspect)
        ex, ey = (math.degrees(math.atan(e)) for e in (ex, ey)) if self.proj == "normal" else (math.degrees(ex), 0.0)
        (x0, x1), (y0, y1) = self.source.spans()
        if not self.source.whole():
            mid, room = (x0 + x1) / 2, max(0.0, (x1 - x0) / 2 - ex)
            self.yaw = min(mid + room, max(mid - room, self.yaw))
        if y1 - y0 < 170 or not self.source.whole():
            mid, room = -(y0 + y1) / 2, max(0.0, (y1 - y0) / 2 - ey)
            self.pitch = min(mid + room, max(mid - room, self.pitch))

    def turn(self, yaw, pitch=0.0):
        super().turn(yaw, pitch)
        self._keep()

    def turn_ball(self, dx, dy):
        super().turn_ball(-dx, -dy)  # its far side, which is what you look at, follows the mouse

    def spin(self, secs):
        was = self.yaw
        super().spin(secs * self.way)
        if not self.source.whole() and abs(self.yaw - was) < 1e-9:  # at the end: back again
            self.way = -self.way

    def drag(self, dx, dy, aspect, opts=None, at=None):
        """The picture follows the mouse. dx, dy: right and down, in window heights; at: where the mouse is now,
        from the window's middle, to turn a planet round under it."""
        self.aspect = aspect
        if at is not None and self.round() and abs(self.pitch) > 60:
            a = math.degrees(math.atan2(-at[1], at[0]) - math.atan2(dy - at[1], at[0] - dx))
            a = (a + 180.0) % 360.0 - 180.0
            self.turn(a if self.pitch > 0 else -a)
            return
        dx, dy = self._unroll(dx, dy)
        per = math.degrees(2 * self.extents(aspect)[1])
        self.turn(-dx * per / max(0.3, math.cos(math.radians(self.pitch))), -dy * per)

    def zoom_by(self, factor):
        self.gliding = None
        self.zoom *= factor
        self._keep()

    def look_along(self, axis, sign):
        super().look_along(axis, sign)
        self._keep()

    def _out(self, x, y):
        """A point of the projection's plane -> the direction there, seen from you."""
        if self.proj == "normal":
            d = np.array([x, y, -1.0])
        elif self.round():
            r = x * x + y * y
            d = np.array([4 * x, 4 * y, r - 4.0]) / (4 + r)
        elif self.proj == "wide":
            d = np.array([math.sin(x), y, -math.cos(x)])
        else:
            y = min(math.pi / 2, max(-math.pi / 2, y))
            d = np.array([math.sin(x) * math.cos(y), math.sin(y), -math.cos(x) * math.cos(y)])
        return d / np.linalg.norm(d)

    def zoom_to(self, x0, y0, x1, y1, aspect, opts=None):
        """Fill the window with a part of it, given in parts of the window from its top left."""
        self.gliding = None
        self.aspect = aspect
        ex, ey = self.extents(aspect)
        self._look(self.rotation().T @ self._out((x0 + x1 - 1) * ex, (1 - y0 - y1) * ey))
        self.zoom *= max(1.0, min(1 / max(abs(x1 - x0), 0.02), 1 / max(abs(y1 - y0), 0.02)))
        self._keep()

    def can_widen(self):
        return self.source.kind in ("cylinder", "flat")

    def widen(self, factor):
        """A panorama that doesn't say how many degrees it spans: set it by eye."""
        self.source.set_wide(self.source.wide * factor)
        self._keep()

    def title(self):
        return "panorama: %s | view: %s %.0f°" % (self.source.name(), VIEW_NAMES[self.proj], self.fov())


# ---- drawing ------------------------------------------------------------------------------------
VERT = """
#version 330
uniform vec2 side;
out vec2 P;
void main() {
    vec2 p = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2) * 2.0 - 1.0;
    P = p * side;
    gl_Position = vec4(p, 0.0, 1.0);
}
"""

FRAG = """
#version 330
in vec2 P;
out vec4 frag;
uniform sampler2D img;
uniform mat3 back;      // from what you see to the panorama's own directions
uniform int proj;       // 0 normal, 1 wide, 2 planet or tunnel, 3 map
uniform int mode;       // the source, see _MODES
uniform vec4 crop;      // equirectangular: the part of the sphere it shows
uniform vec2 size;      // cylinder, flat: half its width in radians or as a tangent, tangent of half its height
uniform bool eac;
uniform bool vr180;     // YouTube's: more of the picture for what is in front
uniform bool wraps;
uniform vec2 grid;
uniform vec3 cell[6];
const float PI = 3.14159265358979;
// to the right in each face, down in it, ahead
const mat3 FACE[6] = mat3[6](
    mat3(0, 0, 1, 0, -1, 0, 1, 0, 0), mat3(0, 0, -1, 0, -1, 0, -1, 0, 0), mat3(1, 0, 0, 0, 0, -1, 0, 1, 0),
    mat3(1, 0, 0, 0, 0, 1, 0, -1, 0), mat3(1, 0, 0, 0, -1, 0, 0, 0, -1), mat3(-1, 0, 0, 0, -1, 0, 0, 0, 1));

// The part of the picture a direction is on, so that its neighbours can be looked up on the same one
int part(vec3 d) {
    if (mode < 3)
        return 0;
    if (mode == 5)
        return abs(d.y) <= sqrt(0.5) ? 0 : d.y > 0.0 ? 1 : 2;
    vec3 a = abs(d);
    return a.x >= a.y && a.x >= a.z ? (d.x > 0.0 ? 0 : 1) : a.y >= a.z ? (d.y > 0.0 ? 2 : 3) : (d.z < 0.0 ? 4 : 5);
}

vec2 place(vec3 d, int f, float rim) {
    if (mode == 0) {
        d = normalize(d);
        vec2 t = (vec2(0.5 + atan(d.x, -d.z) / (2.0 * PI), 0.5 - asin(clamp(d.y, -1.0, 1.0)) / PI) - crop.xy) / crop.zw;
        if (vr180 && abs(t.x - 0.5) < 0.5)
            t.x = 0.5 + atan(2.0 * tan(PI * (t.x - 0.5))) / PI;
        if (vr180 && abs(t.y - 0.5) < 0.5)
            t.y = 0.5 + atan(2.0 * tan(PI * (t.y - 0.5))) / PI;
        return t;
    }
    if (mode == 1)
        return vec2(0.5 + atan(d.x, -d.z) / size.x / 2.0, 0.5 - d.y / length(d.xz) / size.y / 2.0);
    if (mode == 2)
        return d.z < 0.0 ? vec2(0.5 + d.x / -d.z / size.x / 2.0, 0.5 - d.y / -d.z / size.y / 2.0) : vec2(-1.0);
    if (mode == 5) {
        const float pad = 0.99;
        d = normalize(d);
        if (f == 0)
            return vec2((atan(d.x, -d.z) / PI * pad + 1.0) * 0.4, 0.5 - asin(d.y) / (PI / 4.0) * pad / 2.0);
        vec2 q = vec2(d.x / abs(d.y), d.z / d.y) * pad;
        return vec2(0.8 + (q.x + 1.0) * 0.1, (f == 1 ? 0.0 : 0.5) + (1.0 - q.y) / 4.0);
    }
    vec3 q = d * FACE[f];
    vec2 s = q.xy / q.z;
    if (eac)
        s = atan(s) * 4.0 / PI;
    s = (s + 1.0) / 2.0;
    if (rim > 0.0)
        s = clamp(s, rim, 1.0 - rim);  // nothing of the next face
    if (mode == 4) {
        float u = s.x, v = s.y;
        if (f == 0) return vec2(0.1875 * u + 0.5, 0.375 * u - 0.75 * u * v + v);
        if (f == 1) return vec2(0.1875 * u + 0.8125, 0.25 * v + 0.75 * u * v - 0.375 * u + 0.375);
        if (f == 2) return vec2(0.1875 * v - 0.375 * u * v - 0.125 * u + 0.8125, 0.375 - 0.375 * v);
        if (f == 3) return vec2(1.0 - 0.1875 * v - 0.5 * u + 0.375 * u * v, 1.0 - 0.375 * v);
        if (f == 4) return vec2(0.5 * u, v);
        return vec2(0.125 * u + 0.6875, 0.25 * v + 0.375);
    }
    for (int i = 0; i < int(cell[f].z + 0.5); i++)
        s = vec2(1.0 - s.y, s.x);
    return (cell[f].xy + s) / grid;
}

void main() {
    vec3 d;
    if (proj == 0)
        d = normalize(vec3(P, -1.0));
    else if (proj == 1)
        d = normalize(vec3(sin(P.x), P.y, -cos(P.x)));
    else if (proj == 2)
        d = vec3(4.0 * P, dot(P, P) - 4.0) / (4.0 + dot(P, P));
    else
        d = vec3(sin(P.x) * cos(P.y), sin(P.y), -cos(P.x) * cos(P.y));
    d = back * d;
    // how the place in the picture changes from pixel to pixel, worked out on one part of it: no seams
    vec3 dx = dFdx(d), dy = dFdy(d);
    int f = part(d);
    vec2 t = place(d, f, 0.0);
    vec2 gx = place(d + dx, f, 0.0) - t, gy = place(d + dy, f, 0.0) - t;
    if (mode < 2) {  // past the end it goes on at the start
        float turn = mode == 0 ? 1.0 / crop.z : PI / size.x;
        gx.x -= turn * round(gx.x / turn);
        gy.x -= turn * round(gy.x / turn);
    }
    if ((proj == 3 && (abs(P.x) > PI || abs(P.y) > PI / 2.0)) || (proj == 1 && abs(P.x) > PI) ||
        (mode < 3 && (t.y < 0.0 || t.y > 1.0 || (!wraps && (t.x < 0.0 || t.x > 1.0))))) {
        frag = vec4(0.0, 0.0, 0.0, 1.0);
        return;
    }
    if (mode == 3 || mode == 4) {
        vec2 px = vec2(textureSize(img, 0));
        float far = max(1.0, max(length(gx * px), length(gy * px)));
        t = place(d, f, min(0.5 * far / (mode == 3 ? px.x / grid.x : px.y * 0.5), 0.25));
    }
    frag = vec4(textureGrad(img, t, gx, gy).rgb, 1.0);
}
"""
_UNIFORMS = ["side", "img", "back", "proj", "mode", "crop", "size", "eac", "vr180", "wraps", "grid", "cell"]


class PanoRenderer:
    """Draws views into textures: up to two pictures and a depth map."""

    def __init__(self):
        global GL
        from OpenGL import GL
        from leiasr_core import compile_program
        self.prog = compile_program(VERT, FRAG)
        self.loc = {n: GL.glGetUniformLocation(self.prog, n) for n in _UNIFORMS}
        self.vao = GL.glGenVertexArrays(1)
        self.out = {}  # name -> (size, framebuffer, texture)

    def target(self, name, w, h):
        size, fbo, tex = self.out.get(name, (None, None, None))
        if size == (w, h):
            return fbo, tex
        if fbo:
            del self.out[name]
            GL.glDeleteFramebuffers(1, [fbo])
            GL.glDeleteTextures([tex])
        from leiasr_core import new_texture
        deep = name == "depth"
        tex = new_texture(False, nearest=deep)
        GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_R16 if deep else GL.GL_RGBA8, w, h, 0,
                        GL.GL_RED if deep else GL.GL_RGBA, GL.GL_UNSIGNED_SHORT if deep else GL.GL_UNSIGNED_BYTE, None)
        fbo = GL.glGenFramebuffers(1)
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, fbo)
        GL.glFramebufferTexture2D(GL.GL_FRAMEBUFFER, GL.GL_COLOR_ATTACHMENT0, GL.GL_TEXTURE_2D, tex, 0)
        if GL.glCheckFramebufferStatus(GL.GL_FRAMEBUFFER) != GL.GL_FRAMEBUFFER_COMPLETE:
            raise RuntimeError("the graphics card can't make a %dx%d picture to draw the panorama in" % (w, h))
        self.out[name] = ((w, h), fbo, tex)
        return fbo, tex

    @staticmethod
    def dress(tex, source, depth=False):
        """Set a source texture up for being looked at all round; source None: back to a flat picture's."""
        GL.glBindTexture(GL.GL_TEXTURE_2D, tex)
        GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_S,
                           GL.GL_REPEAT if source is not None and source.wraps() else GL.GL_CLAMP_TO_EDGE)
        if depth:
            kind = GL.GL_LINEAR if source is not None else GL.GL_NEAREST
            GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER, kind)
            GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MAG_FILTER, kind)
        else:
            try:
                GL.glTexParameterf(GL.GL_TEXTURE_2D, 0x84FE, 8.0 if source is not None else 1.0)  # anisotropic
            except GL.GLError:
                pass
        GL.glBindTexture(GL.GL_TEXTURE_2D, 0)

    def draw(self, view, name, tex, w, h, over=0.0):
        """The view (of its depth, for name "depth") into a w x h texture, which is returned. over: this much
        more than the window on the left and on the right, in window widths."""
        source = view.source.depth_source() if name == "depth" else view.source
        fbo, out = self.target(name, w, h)
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, fbo)
        GL.glViewport(0, 0, w, h)
        for cap in (GL.GL_BLEND, GL.GL_DEPTH_TEST, GL.GL_SCISSOR_TEST, GL.GL_CULL_FACE, GL.GL_STENCIL_TEST,
                    GL.GL_FRAMEBUFFER_SRGB):  # the weaver owns GL state between our passes
            GL.glDisable(cap)
        GL.glPolygonMode(GL.GL_FRONT_AND_BACK, GL.GL_FILL)
        GL.glColorMask(True, True, True, True)
        ex, ey = view.extents(view.aspect)
        mode = _MODES[source.kind]
        L = self.loc
        GL.glUseProgram(self.prog)
        GL.glUniform2f(L["side"], ex * (1 + 2 * over), ey)
        GL.glUniform1i(L["img"], 0)
        GL.glUniformMatrix3fv(L["back"], 1, True, view.rotation().T.astype(np.float32))
        GL.glUniform1i(L["proj"], {"normal": 0, "wide": 1, "planet": 2, "tunnel": 2, "map": 3}[view.proj])
        GL.glUniform1i(L["mode"], mode)
        GL.glUniform4f(L["crop"], *source.crop)
        half = math.radians(source.wide / 2)
        GL.glUniform2f(L["size"], half if mode == 1 else math.tan(min(half, 1.5)), source.tall)
        GL.glUniform1i(L["eac"], source.kind == "eac")
        GL.glUniform1i(L["vr180"], source.kind == "vr180")
        GL.glUniform1i(L["wraps"], source.wraps())
        (cols, rows), cells = GRIDS[source.grid]
        GL.glUniform2f(L["grid"], cols, rows)
        GL.glUniform3fv(L["cell"], 6, np.array(cells, np.float32))
        if bool(GL.glBindSampler):
            GL.glBindSampler(0, 0)
        GL.glActiveTexture(GL.GL_TEXTURE0)
        GL.glBindTexture(GL.GL_TEXTURE_2D, tex)
        GL.glBindVertexArray(self.vao)
        GL.glDrawArrays(GL.GL_TRIANGLES, 0, 3)
        GL.glBindVertexArray(0)
        GL.glBindTexture(GL.GL_TEXTURE_2D, 0)
        GL.glUseProgram(0)
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, 0)
        return out

    def read(self, name):
        """What was last drawn, as an array."""
        (w, h), fbo, _ = self.out[name]
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, fbo)
        GL.glPixelStorei(GL.GL_PACK_ALIGNMENT, 1)
        deep = name == "depth"
        raw = GL.glReadPixels(0, 0, w, h, GL.GL_RED if deep else GL.GL_RGB,
                              GL.GL_UNSIGNED_SHORT if deep else GL.GL_UNSIGNED_BYTE, outputType=bytes)
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, 0)
        a = np.frombuffer(raw, np.uint16 if deep else np.uint8).reshape((h, w) if deep else (h, w, 3))
        return np.ascontiguousarray(a[::-1])
