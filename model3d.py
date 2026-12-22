"""
Reading 3D models: GLB / glTF 2.0, OBJ (with its .mtl), STL and PLY (meshes, point clouds and
Gaussian splats), with NumPy only. SPLAT, KSPLAT and SPZ splats are read by splat_files.py, FBX by fbx_file.py.

load(path) returns a Model: triangles and points in the model's own axes, moved so that its centre
is at 0, with their materials and decoded textures, ready for model_view.ModelRenderer.

Models come from anywhere, so a file is never trusted: every index is checked before it reaches the
graphics driver, and the files a model names (textures, buffers, .mtl) are only read from the
model's own folder and the folders in it, never from the network or elsewhere on the PC.
"""

import base64
import io
import json
import os
import re
import struct
import threading
import urllib.parse

import numpy as np

MAX_TEXTURE = 4096  # bigger textures are scaled down
MAX_DRAWS = 400  # see-through parts kept apart, so they can be drawn far to near
CREASE_LIMIT = 64  # ear clipping is slow: polygons with more corners than this are fanned


_used = threading.local()  # .files: what the model being read in this thread names and has


class ModelError(Exception):
    """A file this viewer can't show, with a message for the user."""


class Texture:
    def __init__(self, pixels, srgb, wrap=("repeat", "repeat")):
        self.pixels, self.srgb, self.wrap = pixels, srgb, wrap  # pixels: (h, w, 4) uint8, top row first


class Material:
    def __init__(self, name="", base=(0.6, 0.6, 0.6, 1.0), metal=0.0, rough=0.6):
        self.name = name
        self.base = tuple(base)  # linear RGB and opacity
        self.metal, self.rough = float(metal), float(rough)
        self.emissive = (0.0, 0.0, 0.0)
        self.normal_scale = 1.0
        self.alpha = "opaque"  # or "mask" (cut out), "blend" (see-through)
        self.cutoff = 0.5
        self.unlit = False
        self.uv = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)  # texture transform: 2x2 matrix by columns, offset
        self.tex = {}  # "base", "normal", "mr", "emissive", "ao" -> Texture


class Part:
    """Triangles (or points) with one material. nrm, uv and col may be None; col is sRGB + opacity, uint8.
    creased: the normals were made here by averaging, so sharp edges must not be smoothed over.
    extra: more numbers for each vertex, kept with it (an animation's rest positions and bone weights); a part
    that has them is never joined with another."""

    def __init__(self, pos, idx=None, nrm=None, uv=None, col=None, mat=None, points=False, creased=False, extra=None):
        self.pos, self.idx, self.nrm, self.uv, self.col = pos, idx, nrm, uv, col
        self.mat = mat or DEFAULT
        self.points, self.creased = points, creased
        self.extra = extra or {}
        self.center = np.zeros(3)


DEFAULT = Material("default")


class Splats:
    """3D Gaussians: pos (n, 3), cov (n, 6) = xx xy xz yy yz zz, size (n) the longest standard deviation,
    alpha (n) uint8. sh (n, 3 * terms) holds the colours: for each term of the spherical harmonics, red,
    green, blue; the first term is the plain colour, the others change it with the direction it is seen from."""

    def __init__(self, pos, cov, size, alpha, sh):
        self.pos, self.cov, self.size, self.alpha, self.sh = pos, cov, size, alpha, sh

    def __len__(self):
        return len(self.pos)


class Model:
    def __init__(self, path, parts, up="y", notes=(), kind="3D model", splats=None, inside=False):
        self.path, self.up, self.kind = path, up, kind
        self.notes = list(notes)  # things in the file that aren't shown
        self.splats = splats
        self.files = list(getattr(_used, "files", ()))  # what it needs besides its own file: textures and so on
        self.inside = inside  # it was made from a camera at 0 in the middle of it: start there
        if splats is None:
            self.parts = _finish(parts)
            if not self.parts:
                raise ModelError("there is nothing to show in it: no triangles and no points")
            self.center, self.radius, self.box = _place(self.parts)
        else:
            self.parts = []
            self.center, self.radius, self.box = _place_splats(splats, inside)
        self.triangles = sum(len(p.idx) // 3 for p in self.parts if not p.points)
        self.points = sum(len(p.pos) for p in self.parts if p.points)
        self.uploaded = None  # GL objects, made by ModelRenderer.upload
        self.sample = self._sample()
        self.animation = None  # what moves in it, if anything: see fbx_file.Animation
        self.posed = self.sent = 0  # poses it was put in, and the last one the graphics card has

    def _sample(self, n=40000):
        """Some of its points, to measure how far away what you see is when you stand in it."""
        if self.splats is not None:
            p = self.splats.pos[self.splats.alpha > 90]
            return p[::max(1, len(p) // n)].copy()
        total = sum(len(p.pos) for p in self.parts)
        out = [p.pos[::max(1, total // n)] for p in self.parts]
        if sum(len(p) for p in out) < n and self.triangles:  # few, big triangles: points all over them too
            tri = np.concatenate([p.pos[p.idx.reshape(-1, 3)] for p in self.parts if not p.points])
            a, b, c = tri[:, 0], tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]
            area = np.cumsum(np.linalg.norm(np.cross(b, c), axis=1), dtype=np.float64)
            if np.isfinite(area[-1]) and area[-1] > 0:
                rng = np.random.default_rng(0)
                k = np.searchsorted(area, rng.random(n) * area[-1]).clip(0, len(a) - 1)
                u, v = rng.random((2, n, 1)).astype(np.float32)
                over = u + v > 1
                out.append(a[k] + b[k] * np.where(over, 1 - u, u) + c[k] * np.where(over, 1 - v, v))
        return np.concatenate(out)

    def summary(self):
        if self.splats is not None:
            return "%s Gaussian splats" % format(len(self.splats), ",")
        out = []
        if self.triangles:
            out.append("%s triangles" % format(self.triangles, ","))
        if self.points:
            out.append("%s points" % format(self.points, ","))
        return ("" if self.kind == "3D model" else self.kind + ", ") + " and ".join(out)


def load(path, status=lambda text: None):
    ext = os.path.splitext(path)[1].lower()
    fn = {".glb": load_gltf, ".gltf": load_gltf, ".obj": load_obj, ".stl": load_stl, ".ply": load_ply, ".fbx": _fbx_file,
          ".splat": _splat_file, ".ksplat": _splat_file, ".spz": _splat_file}.get(ext)
    if fn is None:
        raise ModelError("not a 3D model this viewer knows")
    _used.files = []
    try:
        with np.errstate(all="ignore"):
            return fn(path, status)
    except (ModelError, OSError):
        raise
    except MemoryError:
        raise ModelError("it is too big for this PC's memory")
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, struct.error, RecursionError) as e:
        raise ModelError("the file is damaged or not a real %s file (%s)" % (ext[1:].upper(), e)) from e


def _fbx_file(path, status):
    import fbx_file
    return fbx_file.load_fbx(path, status)


def _splat_file(path, status):
    import splat_files
    return getattr(splat_files, "load_" + os.path.splitext(path)[1][1:].lower())(path, status)


# ---- putting the parts together -----------------------------------------------------------
def _finish(parts):
    """Check every index, drop what can't be drawn, and join parts that can be drawn in one go."""
    good = []
    for p in parts:
        n = len(p.pos)
        if not n:
            continue
        ok = np.isfinite(p.pos).all(1)
        for k in ("nrm", "uv", "col"):
            a = getattr(p, k)
            if a is not None and len(a) != n:
                setattr(p, k, None)
        if p.points:
            if not ok.all():
                for k in ("pos", "nrm", "uv", "col"):
                    if getattr(p, k) is not None:
                        setattr(p, k, getattr(p, k)[ok])
            if len(p.pos):
                good.append(p)
            continue
        idx = np.arange(n) if p.idx is None else np.asarray(p.idx).reshape(-1)
        idx = idx[:len(idx) // 3 * 3].astype(np.int64)
        bad = (idx < 0) | (idx >= n)
        bad[~bad] = ~ok[idx[~bad]]
        if bad.any():
            idx = idx.reshape(-1, 3)[~bad.reshape(-1, 3).any(1)].reshape(-1)
        p.idx = idx
        if not ok.all():
            p.pos = np.where(ok[:, None], p.pos, p.pos[idx[0]] if len(idx) else 0.0)
        if len(idx):
            if p.creased and p.nrm is not None:
                _crease(p)
            good.append(p)
    blends = sum(p.mat.alpha == "blend" for p in good)
    groups, out = {}, []
    for p in good:
        if p.mat.alpha == "blend" and blends <= MAX_DRAWS:
            out.append(p)
        else:
            key = (id(p.mat), p.points, p.creased, p.nrm is None, p.uv is None, p.col is None, id(p) if p.extra else None)
            groups.setdefault(key, []).append(p)
    for ps in groups.values():
        a = ps[0]
        if len(ps) > 1:
            base = np.cumsum([0] + [len(p.pos) for p in ps[:-1]])
            for k in ("pos", "nrm", "uv", "col"):
                if getattr(a, k) is not None:
                    setattr(a, k, np.concatenate([getattr(p, k) for p in ps]))
            if not a.points:
                a.idx = np.concatenate([p.idx + b for p, b in zip(ps, base)])
        out.append(a)
    return out


def _place(parts):
    """Move the model's centre to 0 (in double precision: survey data has huge coordinates) and
    measure it. Returns the centre, the radius around it, and the half size of its box."""
    lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
    for p in parts:
        if p.points:  # scans have stray points far away: leave them out of the size
            s = p.pos[::max(1, len(p.pos) // 200000)]
            a, b = np.percentile(s, 0.5, axis=0), np.percentile(s, 99.5, axis=0)
        else:
            used = p.pos if len(p.idx) >= len(p.pos) else p.pos[p.idx]
            a, b = used.min(0), used.max(0)
        lo, hi = np.minimum(lo, a), np.maximum(hi, b)
    c = (lo + hi) / 2.0
    half = (hi - lo) / 2.0
    r = 0.0
    for p in parts:
        p.pos = np.ascontiguousarray(p.pos - c, np.float32)
        if not p.points:
            p.idx = np.ascontiguousarray(p.idx, np.uint32)
            used = p.pos if len(p.idx) >= len(p.pos) else p.pos[p.idx]
            r = max(r, float(np.sqrt((used.astype(np.float64) ** 2).sum(1).max())))
        else:
            d = np.abs(p.pos[::max(1, len(p.pos) // 200000)])
            d = d[(d <= half * 1.001).all(1)].astype(np.float64)
            r = max(r, float(np.sqrt((d ** 2).sum(1).max())) if len(d) else 0.0)
        p.center = (p.pos.min(0) + p.pos.max(0)) / 2.0
        if p.nrm is not None:
            p.nrm = np.ascontiguousarray(p.nrm, np.float32)
        if p.uv is not None:
            p.uv = np.ascontiguousarray(np.nan_to_num(p.uv), np.float32)
        if p.col is not None:
            p.col = np.ascontiguousarray(p.col, np.uint8)
    if not np.isfinite(r) or r <= 0.0:
        r = 1.0  # a single point
    return c, r, np.maximum(half, r * 1e-4)


def _place_splats(s, inside=False):
    """_place for splats: the size leaves out the few far away, such as bits of sky."""
    p = s.pos[s.alpha > 60] if (s.alpha > 60).any() else s.pos
    p = p[::max(1, len(p) // 200000)]
    lo, hi = np.percentile(p, 1, axis=0), np.percentile(p, 99, axis=0)
    c, half = (lo + hi) / 2.0, (hi - lo) / 2.0
    # a capture of a thing with its surroundings, perhaps in a sphere of sky: what it is about is where
    # most of its splats are, and that is what has to fit the screen
    mid = np.median(p, axis=0)
    away = np.linalg.norm(p - mid, axis=1)
    reach = 2.5 * float(np.median(away))
    if not inside and 0 < reach < 0.6 * float(np.linalg.norm(half)):
        near = p[away < reach]
        lo, hi = np.percentile(near, 2, axis=0), np.percentile(near, 98, axis=0)
        c, half = (lo + hi) / 2.0, (hi - lo) / 2.0
    d = np.abs(p - c)
    d = d[(d <= half * 1.001).all(1)]
    r = float(np.sqrt((d ** 2).sum(1).max())) if len(d) else 0.0
    s.pos = np.ascontiguousarray(s.pos - c, np.float32)
    if not np.isfinite(r) or r <= 0.0:
        r = 1.0
    return c, r, np.maximum(half, r * 1e-4)


def _smooth_normals(pos, idx):
    """One normal per vertex: the mean of its triangles', bigger ones counting more."""
    t = np.asarray(idx).reshape(-1, 3)
    a = pos[t[:, 0]]
    fn = np.cross(pos[t[:, 1]] - a, pos[t[:, 2]] - a)
    fn = np.nan_to_num(fn)
    n = np.stack([sum(np.bincount(t[:, c], fn[:, k], len(pos)) for c in range(3)) for k in range(3)], 1)
    return _unit(n).astype(np.float32)


def _unit(n):
    return n / np.maximum(np.linalg.norm(n, axis=-1, keepdims=True), 1e-30)


def _crease(p, sharp=0.766, most=3000000):
    """Keep the sharp edges of a part whose normals were averaged: where its triangles meet at more than about 40 degrees,
    each corner gets a vertex of its own, with the mean of only those that go on smoothly there. With too many of them
    (a rough scan) it stays as it is, for the shader to sort out."""
    t = p.idx.reshape(-1, 3)
    pos = np.asarray(p.pos, np.float64)
    big = np.nan_to_num(np.cross(pos[t[:, 1]] - pos[t[:, 0]], pos[t[:, 2]] - pos[t[:, 0]]))
    face = _unit(big)
    edge = np.zeros(len(pos), bool)
    for c in range(3):
        edge[t[np.abs((face * p.nrm[t[:, c]]).sum(1)) < 0.9, c]] = True
    at = np.flatnonzero(edge[p.idx])  # the corners to split
    if not len(at):
        p.creased = False
        return
    if len(at) > most:
        return
    _, spot = np.unique(pos[p.idx[at]], axis=0, return_inverse=True)  # the same place can have several vertices
    spot = spot.reshape(-1)
    order = np.argsort(spot, kind="stable")
    at, spot = at[order], spot[order]
    tri = at // 3
    total = big[tri].copy()
    for step in range(1, min(int(np.bincount(spot).max()), 64)):  # each with the one that many further on in its group
        a = np.flatnonzero(spot[step:] == spot[:-step])
        b = a + step
        d = (face[tri[a]] * face[tri[b]]).sum(1)
        near = np.abs(d) > sharp
        a, b, s = a[near], b[near], np.sign(d[near])[:, None]
        total[a] += s * big[tri[b]]
        total[b] += s * big[tri[a]]
    old = p.idx[at]
    p.idx[at] = len(pos) + np.arange(len(at))
    p.nrm = np.concatenate([p.nrm, _unit(total).astype(np.float32)])
    for k in ("pos", "uv", "col"):
        v = getattr(p, k)
        if v is not None:
            setattr(p, k, np.concatenate([v, v[old]]))
    for k, v in p.extra.items():
        p.extra[k] = np.concatenate([v, v[old]])
    p.creased = False


def _ear_clip(p):
    """Triangles of one flat polygon that isn't convex: corner numbers, three by three."""
    q = np.roll(p, -1, 0)
    n = np.cross(p, q).sum(0)  # Newell's normal
    ax = int(np.argmax(np.abs(n)))
    xy = np.delete(p, ax, 1)
    if (n[ax] < 0) != (ax == 1):
        xy = xy[:, ::-1]
    xy = xy.tolist()

    def area(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    left, out = list(range(len(xy))), []
    while len(left) > 3:
        for i in range(len(left)):
            a, b, c = left[i - 1], left[i], left[(i + 1) % len(left)]
            A, B, C = xy[a], xy[b], xy[c]
            if area(A, B, C) <= 0:
                continue
            if any(area(A, B, xy[o]) >= 0 and area(B, C, xy[o]) >= 0 and area(C, A, xy[o]) >= 0
                   for o in left if o not in (a, b, c) and xy[o] not in (A, B, C)):
                continue
            break
        else:
            i = 0  # it crosses itself: cut anywhere
        out.append((left[i - 1], left[i], left[(i + 1) % len(left)]))
        del left[i]
    out.append(tuple(left))
    return out


def _triangulate(pos, faces):
    """faces (M, k) of vertex numbers -> (face numbers, corner numbers (T, 3)) of the triangles."""
    m, k = faces.shape
    which = np.arange(m)
    if k == 3:
        return which, np.broadcast_to(np.array([0, 1, 2]), (m, 3))
    fan = np.array([[0, i, i + 1] for i in range(1, k - 1)])
    p = pos[np.clip(faces, 0, max(len(pos) - 1, 0))]
    if k == 4:
        n1 = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
        n2 = np.cross(p[:, 2] - p[:, 0], p[:, 3] - p[:, 0])
        dent = (n1 * n2).sum(1) < 0  # split along the other diagonal
        corners = np.where(dent[:, None, None], np.array([[0, 1, 3], [1, 2, 3]]), fan)
        return np.repeat(which, 2), corners.reshape(-1, 3)
    d = np.roll(p, -1, 1) - p
    turn = np.cross(np.roll(d, 1, 1), d)
    n = np.cross(p - p[:, :1], np.roll(p, -1, 1) - p[:, :1]).sum(1)
    size = (n * n).sum(1)
    dent = ((turn * n[:, None]).sum(2) < -1e-6 * size[:, None]).any(1) & (k <= CREASE_LIMIT)
    corners = np.broadcast_to(fan, (m, k - 2, 3)).copy()
    for f in np.flatnonzero(dent):
        corners[f] = _ear_clip(p[f])
    return np.repeat(which, k - 2), corners.reshape(-1, 3)


# ---- files a model names -------------------------------------------------------------------
def _inside(folder, name):
    """The file a model names, if it is in the model's folder or a folder in it; else None. Paths of
    the PC the model was made on are common in .mtl files: then a file of that name here will do."""
    name = name.strip().strip('"').replace("\\", "/")
    if not name or "\0" in name:
        return None
    root = os.path.realpath(folder)
    tries = [name] if not (name.startswith("/") or ":" in name) else []  # a network path or other drive: no
    tries.append(name.rsplit("/", 1)[-1])
    for t in tries:
        if ":" in t or t in ("", ".", ".."):
            continue
        p = os.path.realpath(os.path.join(root, t))
        try:
            if os.path.commonpath([root, p]) == root and os.path.isfile(p):
                if hasattr(_used, "files"):
                    _used.files.append(os.path.join(folder, os.path.relpath(p, root)))
                return p
        except ValueError:  # another drive
            pass
    return None


def _decode(data, srgb, wrap=("repeat", "repeat")):
    """Picture bytes (or a file's path) -> Texture."""
    from PIL import Image
    with Image.open(io.BytesIO(data) if isinstance(data, (bytes, memoryview)) else data) as im:
        if max(im.size) > MAX_TEXTURE:
            im.draft("RGB", (MAX_TEXTURE, MAX_TEXTURE))  # JPEGs: decoded smaller, much faster
            im.thumbnail((MAX_TEXTURE, MAX_TEXTURE))
        if im.mode.startswith("I") or im.mode == "F":  # 16-bit grey
            a = np.asarray(im).astype(np.float32)
            a = (a / (65535.0 if a.max() > 255 else 255.0) * 255.0).clip(0, 255).astype(np.uint8)
            a = np.dstack([a, a, a, np.full_like(a, 255)])
        else:
            a = np.asarray(im.convert("RGBA"))
    return Texture(np.ascontiguousarray(a), srgb, wrap)


def _to_srgb8(c):
    """Linear colours -> sRGB uint8."""
    c = np.clip(np.nan_to_num(c), 0.0, 1.0)
    return (np.where(c <= 0.0031308, c * 12.92, 1.055 * c ** (1 / 2.4) - 0.055) * 255.0 + 0.5).astype(np.uint8)


def _to_linear(c):
    c = np.clip(np.asarray(c, float), 0.0, 1.0)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


# ---- glTF ----------------------------------------------------------------------------------
_COMPONENT = {5120: "i1", 5121: "u1", 5122: "<i2", 5123: "<u2", 5125: "<u4", 5126: "<f4"}
_WIDTH = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT2": 4, "MAT3": 9, "MAT4": 16}
_WRAP = {33071: "clamp", 33648: "mirror", 10497: "repeat"}
_KNOWN = {"KHR_texture_transform", "KHR_materials_unlit", "KHR_mesh_quantization", "EXT_texture_webp",
          "KHR_materials_pbrSpecularGlossiness", "KHR_lights_punctual", "EXT_texture_avif"}
_PACKED = {"KHR_draco_mesh_compression": "Draco", "EXT_meshopt_compression": "Meshopt"}


class _Gltf:
    def __init__(self, path):
        self.folder = os.path.dirname(os.path.abspath(path))
        self.notes = []
        with open(path, "rb") as f:
            data = f.read()
        self.bin = None
        if data[:4] == b"glTF":
            version, total = struct.unpack_from("<II", data, 4)
            if version != 2:
                raise ModelError("it is glTF version %d; this viewer reads version 2" % version)
            at, text = 12, None
            while at + 8 <= min(total, len(data)):
                size, kind = struct.unpack_from("<II", data, at)
                chunk = memoryview(data)[at + 8:at + 8 + size]
                if kind == 0x4E4F534A and text is None:
                    text = bytes(chunk)
                elif kind == 0x004E4942 and self.bin is None:
                    self.bin = chunk
                at += 8 + size
            if text is None:
                raise ModelError("the GLB file is cut short or damaged")
            data = text
        self.j = json.loads(data.decode("utf-8-sig"))
        if not str(self.j.get("asset", {}).get("version", "")).startswith("2"):
            raise ModelError("it is an old glTF 1 file; this viewer reads glTF 2")
        need = set(self.j.get("extensionsRequired", []))
        for ext, name in _PACKED.items():
            if ext in need:
                raise ModelError("its geometry is compressed with %s, which this viewer can't read yet. Save it "
                                 "again without compression, for example from Blender" % name)
        used = set(self.j.get("extensionsUsed", []))
        if "KHR_texture_basisu" in used:
            self.notes.append("its KTX2 textures aren't shown")
        if "EXT_mesh_gpu_instancing" in used:
            self.notes.append("repeated copies aren't shown")
        if self.j.get("animations"):
            self.notes.append("its animation isn't played")
        self.buffers, self.textures, self.materials = {}, {}, {}

    def list(self, name):
        return self.j.get(name) or []

    def uri(self, uri):
        if uri.startswith("data:"):
            head, _, body = uri.partition(",")
            return base64.b64decode(body) if head.endswith(";base64") else urllib.parse.unquote_to_bytes(body)
        p = _inside(self.folder, urllib.parse.unquote(uri))
        if p is None:
            raise ModelError("it needs the file %s, which isn't in its folder" % uri[:120])
        with open(p, "rb") as f:
            return f.read()

    def buffer(self, i):
        if i not in self.buffers:
            b = self.list("buffers")[i]
            if "uri" in b:
                self.buffers[i] = memoryview(self.uri(b["uri"]))
            elif i == 0 and self.bin is not None:
                self.buffers[i] = self.bin
            else:
                raise ModelError("part of its data is missing or compressed in a way this viewer can't read")
        return self.buffers[i]

    def view(self, i):
        v = self.list("bufferViews")[i]
        at = v.get("byteOffset", 0)
        return self.buffer(v["buffer"])[at:at + v["byteLength"]], v.get("byteStride", 0)

    def accessor(self, i):
        """The accessor's values as an (n, width) array; whole numbers marked normalized become floats."""
        a = self.list("accessors")[i]
        dt, w, n = np.dtype(_COMPONENT[a["componentType"]]), _WIDTH[a["type"]], int(a["count"])
        if n < 0 or n > 1 << 30:
            raise ValueError("bad accessor")

        def read(view, offset, count, dt, w):
            data, stride = self.view(view)
            stride = stride or dt.itemsize * w
            if offset < 0 or count and offset + stride * (count - 1) + dt.itemsize * w > len(data):
                raise ValueError("data is cut short")
            return np.ndarray((count, w), dt, data, offset, (stride, dt.itemsize)) if count else np.zeros((0, w), dt)
        if "bufferView" in a:
            out = read(a["bufferView"], a.get("byteOffset", 0), n, dt, w)
        elif "sparse" in a or n == 0:
            out = np.zeros((n, w), dt)
        else:
            raise ModelError("part of its data is missing or compressed in a way this viewer can't read")
        sp = a.get("sparse")
        if sp:
            out = out.copy()
            si, sv = sp["indices"], sp["values"]
            at = read(si["bufferView"], si.get("byteOffset", 0), sp["count"],
                      np.dtype(_COMPONENT[si["componentType"]]), 1)[:, 0]
            out[at] = read(sv["bufferView"], sv.get("byteOffset", 0), sp["count"], dt, w)
        if a.get("normalized") and dt.kind in "iu":
            out = np.maximum(out.astype(np.float32) / np.iinfo(dt).max, -1.0)
        return out

    def texture(self, info, srgb):
        """A material's texture, or None when it can't be read (the model still shows)."""
        i = info["index"]
        if (i, srgb) not in self.textures:
            tex = None
            try:
                t = self.list("textures")[i]
                ext = t.get("extensions", {})
                src = next((ext[e]["source"] for e in ("EXT_texture_webp", "EXT_texture_avif") if e in ext),
                           t.get("source"))
                if src is not None:
                    im = self.list("images")[src]
                    data = self.uri(im["uri"]) if "uri" in im else bytes(self.view(im["bufferView"])[0])
                    s = self.list("samplers")[t["sampler"]] if "sampler" in t else {}
                    tex = _decode(data, srgb, (_WRAP.get(s.get("wrapS"), "repeat"), _WRAP.get(s.get("wrapT"), "repeat")))
            except Exception as e:
                print("[LeiaSR] texture %s of the model can't be read: %s" % (i, e), flush=True)
                if "some textures can't be read" not in self.notes:
                    self.notes.append("some textures can't be read")
            self.textures[i, srgb] = tex
        return self.textures[i, srgb]

    def material(self, i):
        """(Material, the texture coordinate set it uses)."""
        if i is None:
            if None not in self.materials:  # glTF's default: white and, oddly, all metal; grey shows better
                self.materials[None] = (DEFAULT, 0)
            return self.materials[None]
        if i in self.materials:
            return self.materials[i]
        m = self.list("materials")[i]
        pbr, ext = m.get("pbrMetallicRoughness", {}), m.get("extensions", {})
        out = Material(m.get("name", ""), pbr.get("baseColorFactor", (1, 1, 1, 1)), pbr.get("metallicFactor", 1.0),
                       pbr.get("roughnessFactor", 1.0))
        infos = {"base": pbr.get("baseColorTexture"), "mr": pbr.get("metallicRoughnessTexture"),
                 "normal": m.get("normalTexture"), "ao": m.get("occlusionTexture"), "emissive": m.get("emissiveTexture")}
        sg = ext.get("KHR_materials_pbrSpecularGlossiness")
        if sg is not None:  # the older way Sketchfab wrote materials
            out.base = tuple(sg.get("diffuseFactor", (1, 1, 1, 1)))
            out.metal, out.rough = 0.0, max(0.3, 1.0 - float(sg.get("glossinessFactor", 1.0)))
            infos["base"], infos["mr"] = sg.get("diffuseTexture"), None
        power = float(ext.get("KHR_materials_emissive_strength", {}).get("emissiveStrength", 1.0))
        out.emissive = tuple(min(float(c) * power, 4.0) for c in m.get("emissiveFactor", (0, 0, 0)))
        out.alpha = {"MASK": "mask", "BLEND": "blend"}.get(m.get("alphaMode"), "opaque")
        out.cutoff = float(m.get("alphaCutoff", 0.5))
        glass = float(ext.get("KHR_materials_transmission", {}).get("transmissionFactor", 0.0))
        if glass > 0.0 and out.alpha == "opaque":  # clear glass, as plain see-through
            out.alpha = "blend"
            out.base = out.base[:3] + (out.base[3] * (1.0 - 0.75 * min(glass, 1.0)),)
        out.unlit = "KHR_materials_unlit" in ext
        out.normal_scale = float((m.get("normalTexture") or {}).get("scale", 1.0))
        uv_set = None
        for k in ("base", "normal", "emissive", "mr", "ao"):  # the first one picks the coordinates for all
            info = infos[k]
            if not info:
                continue
            tr = info.get("extensions", {}).get("KHR_texture_transform", {})
            coord = tr.get("texCoord", info.get("texCoord", 0))
            if uv_set is None:
                uv_set = coord
                (sx, sy), (ox, oy) = tr.get("scale", (1, 1)), tr.get("offset", (0, 0))
                c, s = np.cos(tr.get("rotation", 0.0)), np.sin(tr.get("rotation", 0.0))
                out.uv = (c * sx, -s * sx, s * sy, c * sy, ox, oy)
            elif coord != uv_set:
                continue  # baked light on its own coordinates, mostly: do without
            tex = self.texture(info, k in ("base", "emissive"))
            if tex is not None:
                out.tex[k] = tex
        if "emissive" in infos and infos["emissive"] and "emissive" not in out.tex:
            out.emissive = (0.0, 0.0, 0.0)
        self.materials[i] = (out, uv_set or 0)
        return self.materials[i]


def _node_matrix(n):
    if "matrix" in n:
        return np.array(n["matrix"], float).reshape(4, 4).T
    m = np.eye(4)
    x, y, z, w = _unit(np.array(n.get("rotation", (0, 0, 0, 1)), float))
    m[:3, :3] = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                          [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                          [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])
    m[:3, :3] *= np.array(n.get("scale", (1, 1, 1)), float)[None]
    m[:3, 3] = n.get("translation", (0, 0, 0))
    return m


def load_gltf(path, status):
    g = _Gltf(path)
    nodes = g.list("nodes")
    scenes = g.list("scenes")
    if scenes:
        roots = scenes[g.j.get("scene", 0)].get("nodes", [])
    else:
        children = {c for n in nodes for c in n.get("children", [])}
        roots = [i for i in range(len(nodes)) if i not in children]
    world, todo = {}, [(i, np.eye(4)) for i in roots]
    while todo:
        i, up = todo.pop()
        if i in world:
            continue  # a node in two places, or a loop
        world[i] = up @ _node_matrix(nodes[i])
        todo += [(c, world[i]) for c in nodes[i].get("children", [])]
    if not nodes and g.list("meshes"):  # meshes without a scene
        nodes = [{"mesh": i} for i in range(len(g.list("meshes")))]
        world = {i: np.eye(4) for i in range(len(nodes))}

    parts = []
    mover = None
    if g.list("animations") and nodes:
        import anim
        mover = anim.GltfAnimation(g, nodes, g.notes)
        mover = mover if mover.clips else None
    drawn = [i for i in sorted(world) if "mesh" in nodes[i]]
    for done, i in enumerate(drawn):
        if done % 50 == 0:
            status("reading the model %d%%…" % (100 * done // len(drawn)))
        n = nodes[i]
        mesh = g.list("meshes")[n["mesh"]]
        joints = rig = None
        if "skin" in n:  # a figure with a skeleton, in the pose it was saved in
            skin = g.list("skins")[n["skin"]]
            joints = np.stack([world.get(j, np.eye(4)) for j in skin["joints"]])
            ibm = np.tile(np.eye(4), (len(joints), 1, 1))
            if "inverseBindMatrices" in skin:
                got = np.asarray(g.accessor(skin["inverseBindMatrices"]), float).reshape(-1, 4, 4).transpose(0, 2, 1)
                ibm[:len(got)] = got[:len(joints)]
            joints = joints @ ibm
            if mover is not None:
                rig = mover.rig(i, np.eye(4), [j for j in skin["joints"]], ibm)
        elif mover is not None:
            rig = mover.rig(i, np.eye(4))
        weights = n.get("weights", mesh.get("weights")) or []
        for pr in mesh["primitives"]:
            mode = pr.get("mode", 4)
            if mode in (1, 2, 3):
                if "its lines aren't shown" not in g.notes:
                    g.notes.append("its lines aren't shown")
                continue
            part = _gltf_part(g, pr, mode, world[i], joints, weights, rig)
            if part is not None:
                parts.append(part)
    model = Model(path, parts, "y", g.notes)
    if mover is not None:
        mover.join()
        mover.parts = [p for p in model.parts if getattr(p, "rig", None) is not None and p.extra and not p.points]
        if mover.parts:
            model.animation, model.kind = mover, "animated"
            model.notes = [n for n in model.notes if n != "its animation isn't played"]
            status("measuring the animation…")
            mover.fit(model)
        else:
            mover.rigs = []
    return model


def _gltf_part(g, pr, mode, m, joints, weights, rig=None):
    at = pr["attributes"]
    if "POSITION" not in at:
        return None
    pos = np.asarray(g.accessor(at["POSITION"]), float)[:, :3]
    nrm = np.asarray(g.accessor(at["NORMAL"]), float)[:, :3] if "NORMAL" in at else None
    for w, target in zip(weights, pr.get("targets", [])):
        if w:
            if "POSITION" in target:
                pos = pos + w * g.accessor(target["POSITION"])
            if nrm is not None and "NORMAL" in target:
                nrm = nrm + w * g.accessor(target["NORMAL"])
    rest = None
    if rig is not None and mode != 0:  # it moves: keep it as the file has it, and which bones move each vertex
        import anim
        rest = (pos.copy(), nrm.copy() if nrm is not None else np.zeros_like(pos), None, None)
    if joints is not None and "JOINTS_0" in at and "WEIGHTS_0" in at:
        ws = [np.asarray(g.accessor(at[k]), float) for k in ("WEIGHTS_0", "WEIGHTS_1") if k in at]
        js = [np.minimum(g.accessor(at[k]).astype(int), len(joints) - 1) for k in ("JOINTS_0", "JOINTS_1") if k in at]
        if rest is not None and rig["bones"]:
            w4 = ws[0]
            if w4.dtype.kind in "iu":
                w4 = w4 / float(np.iinfo(w4.dtype).max)
            rest = rest[:2] + anim.normalized(js[0].astype(np.float32), np.asarray(w4, np.float32)[:, :4], len(rig["bones"]))
        total = sum(w.sum(1) for w in ws)
        p2, n2 = np.zeros_like(pos), np.zeros_like(pos)
        for w4, j4 in zip(ws, js):
            for c in range(4):
                mats = joints[j4[:, c]]
                w = (w4[:, c] / np.maximum(total, 1e-9))[:, None]
                p2 += w * (np.einsum("nij,nj->ni", mats[:, :3, :3], pos) + mats[:, :3, 3])
                if nrm is not None:
                    n2 += w * np.einsum("nij,nj->ni", mats[:, :3, :3], nrm)
        pos, nrm = p2, n2 if nrm is not None else None
    else:
        pos = pos @ m[:3, :3].T + m[:3, 3]
        if nrm is not None:
            a = m[:3, :3]
            cof = np.stack([np.cross(a[1], a[2]), np.cross(a[2], a[0]), np.cross(a[0], a[1])])
            nrm = nrm @ cof.T  # the inverse transpose, without dividing by a scale of 0
    if nrm is not None:
        nrm = _unit(nrm)
    mat, uv_set = g.material(pr.get("material"))
    uv = None
    if mat.tex and "TEXCOORD_%d" % uv_set in at:
        uv = np.asarray(g.accessor(at["TEXCOORD_%d" % uv_set]), np.float32)
    col = None
    if "COLOR_0" in at:
        c = np.asarray(g.accessor(at["COLOR_0"]))
        if c.dtype.kind in "iu":  # should have been marked normalized
            c = c / float(np.iinfo(c.dtype).max)
        col = np.full((len(c), 4), 255, np.uint8)
        col[:, :3] = _to_srgb8(c[:, :3])
        if c.shape[1] == 4:
            col[:, 3] = (np.clip(c[:, 3], 0, 1) * 255 + 0.5).astype(np.uint8)
    if mode == 0:
        return Part(pos, None, nrm, uv, col, mat, points=True)
    extra = None
    if rest is not None:
        import anim
        extra = anim.Animation.extra(rig, rest[0], rest[1], *(rest[2:] if rest[2] is not None else ()))
    idx = g.accessor(pr["indices"])[:, 0].astype(np.int64) if "indices" in pr else np.arange(len(pos))
    if mode == 5 and len(idx) > 2:  # strip
        t = np.stack([idx[:-2], idx[1:-1], idx[2:]], 1)
        t[1::2] = t[1::2, ::-1]
        idx = t.reshape(-1)
    elif mode == 6 and len(idx) > 2:  # fan
        idx = np.stack([np.full(len(idx) - 2, idx[0]), idx[1:-1], idx[2:]], 1).reshape(-1)
    part = Part(pos, idx, nrm, uv, col, mat, extra=extra)
    part.rig = rig if extra is not None else None
    return part


# ---- OBJ -----------------------------------------------------------------------------------
def _numbers(lines):
    """Lines of numbers -> (n, columns); lines with other counts are cut or padded to the first's."""
    if not lines:
        return np.zeros((0, 3))
    cols = len(lines[0].split())
    try:
        a = np.fromstring(b" ".join(lines), float, sep=" ")
        if a.size == cols * len(lines):
            return a.reshape(-1, cols)
    except (ValueError, DeprecationWarning):
        pass
    out = np.zeros((len(lines), cols))
    for i, ln in enumerate(lines):
        for k, t in enumerate(ln.split(b"#")[0].split()[:cols]):
            out[i, k] = float(t)
    return out


def load_obj(path, status):
    with open(path, "rb") as f:
        data = f.read()
    if b"\0" in data[:4096]:
        raise ModelError("it isn't a 3D model: compilers also write .obj files")
    data = data.replace(b"\\\r\n", b" ").replace(b"\\\n", b" ").replace(b"\r", b"\n").replace(b"\t", b" ")
    v, vt, vn, libs, loose = [], [], [], [], []
    groups = {}  # (material, "v" / "v/t" / "v//n" / "v/t/n", corners) -> face lines
    mat = b""
    status("reading the model…")
    for ln in data.split(b"\n"):
        if ln[:1] == b" ":
            ln = ln.lstrip()
        c = ln[:2]
        if c == b"v ":
            v.append(ln[2:])
        elif c == b"f ":
            t = (ln.split(b"#")[0] if b"#" in ln else ln)[2:].split()
            if b"-" in ln:  # counted back from the last one so far
                have = (len(v), len(vt), len(vn))
                t = [b"/".join(b"%d" % (int(x) + have[k] + 1) if x.startswith(b"-") else x
                               for k, x in enumerate(y.split(b"/"))) for y in t]
            if len(t) >= 3:
                s = t[0].count(b"/")
                sig = 0 if s == 0 else 1 if s == 1 else 2 if b"//" in t[0] else 3
                groups.setdefault((mat, sig, len(t)), []).append(b" ".join(t))
        elif c == b"vt":
            vt.append(ln[3:])
        elif c == b"vn":
            vn.append(ln[3:])
        elif c == b"p ":
            loose.append(ln[2:])
        elif ln.startswith(b"usemtl"):
            mat = ln[6:].strip()
        elif ln.startswith(b"mtllib"):
            libs.append(ln[6:].strip().decode("utf-8", "replace"))
    del data
    if not v:
        raise ModelError("there are no points in it, so it isn't a 3D model")
    status("building the model…")
    v, vt, vn = _numbers(v), _numbers(vt), _numbers(vn)
    col = None
    if v.shape[1] >= 6:  # x y z r g b, as scanners write
        c = v[:, -3:]
        c = c * 255.0 if c.max(initial=0) <= 1.0 else c
        col = np.full((len(v), 4), 255, np.uint8)
        col[:, :3] = np.clip(c, 0, 255).astype(np.uint8)
    pos = v[:, :3]
    if not groups:
        return Model(path, [Part(pos, None, None, None, col, points=True)], "y", kind="point cloud")

    notes, mats = [], {}
    folder = os.path.dirname(os.path.abspath(path))
    for lib in libs:
        p = _inside(folder, lib) or _inside(folder, os.path.splitext(os.path.basename(path))[0] + ".mtl")
        if p:
            _read_mtl(p, mats, notes)
        elif "its materials file (.mtl) is missing" not in notes:
            notes.append("its materials file (.mtl) is missing")

    found = []
    for (mat, sig, k), lines in groups.items():
        width = (1, 2, 2, 3)[sig]
        a = None
        try:
            a = np.fromstring(b" ".join(lines).replace(b"//", b"/").replace(b"/", b" "), np.int64, sep=" ")
            a = a.reshape(len(lines), k, width) - 1
        except (ValueError, DeprecationWarning):  # corners written in different ways: one by one
            a = np.full((len(lines), k, 3), -1, np.int64)
            for i, ln in enumerate(lines):
                for j, t in enumerate(ln.split()):
                    for m, x in enumerate(t.split(b"/")[:3]):
                        if x:
                            a[i, j, m] = int(x) - 1
            sig = 3
        fv = a[:, :, 0]
        ok = ((fv >= 0) & (fv < len(pos))).all(1)
        if not ok.all():
            a, fv = a[ok], fv[ok]
        if not len(a):
            continue
        which, corner = _triangulate(pos, fv)
        t = a[which[:, None], corner]  # (T, 3, width)
        ft = t[..., 1] if sig in (1, 3) and len(vt) else None
        fn = t[..., -1] if sig in (2, 3) and len(vn) else None
        if fn is not None and ((fn < 0) | (fn >= len(vn))).any():
            fn = None
        found.append((mat, t[..., 0], ft, fn))
    smooth = None
    if any(f[3] is None for f in found):  # averaged over the whole model, across materials
        smooth = _smooth_normals(pos, np.concatenate([f[1] for f in found]))
    parts = []
    for mat, fv, ft, fn in found:
        m = mats.get(mat.decode("utf-8", "replace"), DEFAULT)
        # corners that share position, coordinates and normal become one vertex
        fv = fv.reshape(-1)
        key = fv
        if ft is not None:
            ft = np.where((ft >= 0) & (ft < len(vt)), ft, 0).reshape(-1)
            key = key * len(vt) + ft
        if fn is not None:
            fn = fn.reshape(-1)
            if float(len(pos)) * max(len(vt), 1) * len(vn) < 9e18:
                key = key * len(vn) + fn
            else:
                key = None
        if key is None:
            first, idx = np.arange(len(fv)), np.arange(len(fv))
        else:
            _, first, idx = np.unique(key, return_index=True, return_inverse=True)
        pv = fv[first]
        uv = None
        if ft is not None and m.tex:
            uv = vt[ft[first]][:, :2].copy()
            uv[:, 1] = 1.0 - uv[:, 1]  # OBJ counts from the bottom of the picture
        parts.append(Part(pos[pv], idx, _unit(vn[fn[first]][:, :3]) if fn is not None else smooth[pv], uv,
                          col[pv] if col is not None else None, m, creased=fn is None))
    return Model(path, parts, "y", notes)


def _read_mtl(path, mats, notes):
    folder, cache = os.path.dirname(path), {}
    with open(path, "rb") as f:
        text = f.read().decode("utf-8", "replace")

    def texture(args, srgb):
        # options (-s 1 1 1, -bm 0.5...) come first; the rest is the name, which may have spaces
        rest = re.sub(r"^\s*(-(?:blendu|blendv|cc|clamp|imfchan|type|texres|boost|bm)\s+\S+\s+|"
                      r"-(?:mm)\s+\S+\s+\S+\s+|-(?:o|s|t)(?:\s+[-+.\deE]+){1,3}\s+)*", "", args).strip()
        p = _inside(folder, rest) or _inside(folder, args.split()[-1] if args.split() else "")
        if p is None:
            if "some textures are missing" not in notes:
                notes.append("some textures are missing")
            return None
        if (p, srgb) not in cache:
            try:
                cache[p, srgb] = _decode(p, srgb)
            except Exception as e:
                print("[LeiaSR] texture %s can't be read: %s" % (os.path.basename(p), e), flush=True)
                notes.append("some textures can't be read")
                cache[p, srgb] = None
        return cache[p, srgb]

    m = None
    for ln in text.splitlines():
        key, _, args = ln.strip().partition(" ")
        key, args = key.lower(), args.strip()
        if key == "newmtl":
            m = mats[args] = Material(args)
            continue
        if m is None or not args:
            continue
        try:
            if key == "kd":
                m.base = tuple(float(c) for c in _to_linear([float(x) for x in (args.split() * 3)[:3]])) + (m.base[3],)
            elif key in ("d", "tr"):
                a = float(args.split()[-1])
                a = min(1.0, max(0.0, a if key == "d" else 1.0 - a))
                m.base = m.base[:3] + (a,)
            elif key == "ns":
                m.rough = float(np.clip((2.0 / (max(float(args), 0.0) + 2.0)) ** 0.25, 0.15, 1.0))
            elif key == "pr":
                m.rough = float(np.clip(float(args), 0.05, 1.0))
            elif key == "pm":
                m.metal = float(np.clip(float(args), 0.0, 1.0))
            elif key == "ke":
                m.emissive = tuple(min(float(x), 4.0) for x in (args.split() * 3)[:3])
            elif key == "map_kd":
                t = texture(args, True)
                if t is not None:
                    m.tex["base"] = t
            elif key == "map_ke":
                t = texture(args, True)
                if t is not None:
                    m.tex["emissive"], m.emissive = t, (1.0, 1.0, 1.0)
            elif key in ("norm", "map_kn", "map_bump", "bump"):
                t = texture(args, False)
                # "bump" may be a normal map (mostly blue) or a height map, which isn't used
                if t is not None:
                    r, gr, b = t.pixels[::8, ::8, :3].reshape(-1, 3).mean(0)
                    if b > 180 and abs(r - 128) < 40 and abs(gr - 128) < 40:
                        m.tex["normal"] = t
            elif key == "map_d":
                m.alpha = "mask"  # leaves and hair: the opacity is nearly always in map_Kd as well
        except ValueError:
            pass
    for m in mats.values():
        t = m.tex.get("base")
        if t is not None:
            m.base = (1.0, 1.0, 1.0, m.base[3])  # exporters often leave Kd grey or black beside a texture
            if m.alpha == "mask" and t.pixels[..., 3].min() == 255:
                m.alpha = "opaque"
            elif m.alpha == "opaque" and t.pixels[..., 3].min() < 128:
                m.alpha = "mask"
        if m.base[3] <= 0.0:  # nothing would show: some exporters write Tr the wrong way round
            m.base = m.base[:3] + (1.0,)
        if m.base[3] < 0.99:
            m.alpha = "blend"


# ---- STL -----------------------------------------------------------------------------------
def load_stl(path, status):
    with open(path, "rb") as f:
        data = f.read()
    n = struct.unpack_from("<I", data, 80)[0] if len(data) >= 84 else 0
    text = data[:1024].lstrip()[:5].lower() == b"solid" and b"facet" in data[:4096].lower()
    if len(data) == 84 + 50 * n and n or not text:
        n = min(n, (len(data) - 84) // 50) if len(data) >= 84 else 0
        if n <= 0:
            raise ModelError("there are no triangles in it")
        rec = np.frombuffer(data, np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]), n, 84)
        pos = rec["v"].reshape(-1, 3)
    else:
        rows = re.findall(rb"vertex\s+(\S+)\s+(\S+)\s+(\S+)", data, re.I)
        pos = np.array(rows, dtype="S").astype(float).reshape(-1, 3)
        pos = pos[:len(pos) // 3 * 3]
    return Model(path, [Part(pos)], "z")  # no normals: drawn with the flat facets the file holds


# ---- PLY -----------------------------------------------------------------------------------
_PLY = {"char": "i1", "int8": "i1", "uchar": "u1", "uint8": "u1", "short": "i2", "int16": "i2", "ushort": "u2",
        "uint16": "u2", "int": "i4", "int32": "i4", "uint": "u4", "uint32": "u4", "float": "f4", "float32": "f4",
        "double": "f8", "float64": "f8"}


def _ply_header(data):
    end = re.search(rb"end_header[^\n\r]*(\r\n|\n|\r)", data[:1 << 20])
    if not data.startswith(b"ply") or not end:
        raise ModelError("the file is damaged or not a real PLY file")
    fmt, elements, texture = None, [], None
    for ln in data[:end.start()].decode("latin-1").splitlines():
        w = ln.split()
        if not w:
            continue
        if w[0] == "format":
            fmt = w[1]
        elif w[0] == "element":
            elements.append((w[1].lower(), int(w[2]), []))
        elif w[0] == "property":
            if w[1] == "list":
                elements[-1][2].append((w[4].lower(), _PLY[w[3]], _PLY[w[2]]))
            else:
                elements[-1][2].append((w[2].lower(), _PLY[w[1]], None))
        elif w[0] == "comment" and len(w) > 2 and w[1].lower() == "texturefile":
            texture = ln.split(None, 2)[2].strip()
    if fmt not in ("ascii", "binary_little_endian", "binary_big_endian"):
        raise ModelError("unknown kind of PLY file: %s" % fmt)
    return fmt, elements, texture, end.end()


def _ply_body(data, fmt, elements, at):
    """Each element's properties: {element: {property: array}}; a list property is an array when all its
    lists are as long, else a python list of arrays."""
    out = {}
    e = ">" if fmt == "binary_big_endian" else "<"
    if fmt == "ascii":
        nums = np.fromstring(data[at:], float, sep=" ")
        at = 0

        def scalar(pos, t):
            return nums[pos], pos + 1

        def array(pos, t, n):
            return nums[pos:pos + n], pos + n
    else:
        def scalar(pos, t):
            return np.frombuffer(data, e + t, 1, pos)[0], pos + np.dtype(t).itemsize

        def array(pos, t, n):
            return np.frombuffer(data, e + t, n, pos), pos + n * np.dtype(t).itemsize
    for name, count, props in elements:
        got = out.setdefault(name, {})
        if not count or not props:
            continue
        # rows are nearly always all the same: read the first one, and take the rest to be like it
        pos, row = at, []
        for p, t, ct in props:
            if ct is None:
                pos += 1 if fmt == "ascii" else np.dtype(t).itemsize
                row.append((p, t, None, 1))
            else:
                n, pos = scalar(pos, ct)
                _, pos = array(pos, t, int(n))
                row.append((p, t, ct, int(n)))
        same = True
        if fmt == "ascii":
            width = pos - at
            if at + width * count <= len(nums):
                a = nums[at:at + width * count].reshape(count, width)
                c = 0
                for p, t, ct, n in row:
                    if ct is not None:
                        same = same and bool((a[:, c] == n).all())
                        c += 1
                    got[p] = a[:, c] if ct is None else a[:, c:c + n]
                    c += n
                after = at + width * count
            else:
                same = False
        else:
            fields = []
            for i, (p, t, ct, n) in enumerate(row):
                if ct is not None:
                    fields.append(("n%d" % i, e + ct))
                fields.append(("f%d" % i, e + t) if ct is None else ("f%d" % i, e + t, (n,)))
            dt = np.dtype(fields)
            if at + dt.itemsize * count <= len(data):
                a = np.frombuffer(data, dt, count, at)
                for i, (p, t, ct, n) in enumerate(row):
                    if ct is not None:
                        same = same and bool((a["n%d" % i] == n).all())
                    got[p] = a["f%d" % i]
                after = at + dt.itemsize * count
            else:
                same = False
        if same:
            at = after
            continue
        if all(ct is None for _, _, ct in props):
            raise ModelError("the PLY file is cut short")
        got.clear()
        rows = {p: [] for p, _, _ in props}
        for _ in range(count):  # faces with different numbers of corners: one by one
            for p, t, ct in props:
                if ct is None:
                    x, at = scalar(at, t)
                else:
                    n, at = scalar(at, ct)
                    n = int(n)
                    x, at = array(at, t, n)
                    if n < 0 or len(x) != n:
                        raise ModelError("the PLY file is cut short")
                rows[p].append(x)
        for p, t, ct in props:
            got[p] = np.array(rows[p]) if ct is None else rows[p]
    return out


def _pick(d, *names):
    """The first full set of properties there is, as columns."""
    for s in names:
        if all(k in d for k in s):
            return np.stack([np.asarray(d[k]) for k in s], 1)
    return None


def _ply_colors(d, types):
    c = _pick(d, ("red", "green", "blue"), ("diffuse_red", "diffuse_green", "diffuse_blue"), ("r", "g", "b"))
    if c is None:
        for k in ("intensity", "scalar_intensity", "gray", "grey"):
            if k in d and len(d[k]):
                x = np.asarray(d[k], float)
                lo, hi = np.nanpercentile(x, [1, 99])
                g = np.clip((x - lo) / max(hi - lo, 1e-9), 0, 1) * 225 + 30
                return np.stack([g, g, g, np.full(len(g), 255)], 1).astype(np.uint8)
        return None
    t = types.get("red") or types.get("diffuse_red") or types.get("r")
    scale = {"u2": 1 / 257.0, "f4": 255.0, "f8": 255.0}.get(t, 1.0)
    if t in ("f4", "f8") and np.nanmax(c, initial=0) > 1.5:
        scale = 1.0  # floats, but from 0 to 255
    out = np.full((len(c), 4), 255, np.uint8)
    out[:, :3] = np.clip(np.nan_to_num(c.astype(float) * scale), 0, 255)
    return out


def load_ply(path, status):
    with open(path, "rb") as f:
        data = f.read()
    fmt, elements, texture, at = _ply_header(data)
    status("reading the model…")
    got = _ply_body(data, fmt, elements, at)
    vert = got.get("vertex", {})
    types = {n: t for name, _, props in elements if name == "vertex" for n, t, _ in props}
    if "packed_position" in vert:
        import splat_files
        status("building the splats…")
        return splat_files.compressed_ply(path, got)
    pos = _pick(vert, ("x", "y", "z"))
    if pos is None:
        raise ModelError("there are no points in it, so it can't be shown")
    pos = pos.astype(float)
    nrm = _pick(vert, ("nx", "ny", "nz"), ("normal_x", "normal_y", "normal_z"))
    if nrm is not None:
        nrm = _unit(np.nan_to_num(nrm.astype(float)))
        if not np.abs(nrm).max(initial=0) > 0.5:
            nrm = None  # splat files write zeros

    if "f_dc_0" in vert and "opacity" in vert and "scale_0" in vert and all("rot_%d" % i in vert for i in range(4)):
        status("building the splats\u2026")
        return _splat_model(path, pos, vert)
    col = _ply_colors(vert, types)
    face = got.get("face", {})
    faces = face.get("vertex_indices", face.get("vertex_index"))
    if faces is None or not len(faces):
        notes = ["its triangle strips aren't shown"] if "tristrips" in got else []
        return Model(path, [Part(pos, None, nrm, None, col, points=True)], "y", notes, "point cloud")

    status("building the model…")
    wedge = face.get("texcoord")
    if isinstance(faces, list):
        sizes = np.array([len(f) for f in faces])
        sets = [(np.flatnonzero(sizes == k)) for k in np.unique(sizes) if k >= 3]
        sets = [(s, np.stack([faces[i] for i in s])) for s in sets]
    else:
        sets = [(np.arange(len(faces)), np.asarray(faces))] if faces.shape[1] >= 3 else []
    tris, owner, wedges = [], [], []
    for s, f in sets:
        f = f.astype(np.int64)
        which, corner = _triangulate(pos, f)
        tris.append(f[which[:, None], corner])
        owner.append(s[which])
        if wedge is not None:
            k = f.shape[1]
            w = np.stack([np.asarray(wedge[i], float) for i in s]) if isinstance(wedge, list) and \
                all(len(wedge[i]) == 2 * k for i in s) else np.asarray(wedge, float)[s] if not isinstance(wedge, list) else None
            if w is None or w.shape[1] != 2 * k:
                wedge = None
            else:
                wedges.append(w.reshape(-1, k, 2)[which[:, None], corner])
    if not tris:
        raise ModelError("there are no triangles in it")
    idx, owner = np.concatenate(tris).reshape(-1), np.concatenate(owner)
    ok = ((idx >= 0) & (idx < len(pos))).reshape(-1, 3).all(1)
    if not ok.all():
        idx, owner = idx.reshape(-1, 3)[ok].reshape(-1), owner[ok]
    inside, up = _panorama_mesh(pos, idx.reshape(-1, 3))
    notes, mat = [], DEFAULT
    uv = _pick(vert, ("s", "t"), ("u", "v"), ("texture_u", "texture_v"))
    if texture:
        p = _inside(os.path.dirname(os.path.abspath(path)), texture)
        try:
            tex = _decode(p, True) if p else None
        except Exception:
            tex = None
        if tex is None:
            notes.append("its texture is missing")
        else:
            mat = Material("texture", (1, 1, 1, 1))
            mat.tex["base"] = tex
    creased = nrm is None
    if creased:
        nrm = _smooth_normals(pos, idx)
    face_col = _ply_colors(face, {n: t for name, _, props in elements if name == "face" for n, t, _ in props}) \
        if col is None else None
    if (wedges and wedge is not None and mat.tex) or face_col is not None:  # values per corner: split the vertices
        if wedges and wedge is not None and mat.tex:
            uv = np.concatenate(wedges)[ok].reshape(-1, 2)
        else:
            uv = uv[idx] if uv is not None else None
        pos, nrm = pos[idx], nrm[idx]
        col = np.repeat(face_col[owner], 3, 0) if face_col is not None else col[idx] if col is not None else None
        idx = np.arange(len(idx))
    if uv is not None and mat.tex:
        uv = uv.astype(float)
        uv[:, 1] = 1.0 - uv[:, 1]
        if mat.tex:
            col = None  # the texture holds the colours
    else:
        uv = None
    if inside and (col is not None or mat.tex):  # a photo: the light is in its colours already
        if mat is DEFAULT:
            mat = Material("photo", (1, 1, 1, 1))
        mat.unlit = True
    return Model(path, [Part(pos, idx, nrm, uv, col, mat, creased=creased)], up, notes, inside=inside)


def _panorama_mesh(pos, tri):
    """A panorama turned into a mesh by its depth has its camera at 0, with the scene all around. Every
    triangle faces the camera and, being a pixel, is bigger the further away it is; those of a thing or
    of a modelled room aren't. (Was it made from 0?, the axis that points up)."""
    t = pos[tri[::max(1, len(tri) // 200000)]].astype(float)
    mid = t.mean(1)
    far = np.linalg.norm(mid, axis=1)
    faces = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    edge = np.linalg.norm(t - np.roll(t, 1, 1), axis=2).min(1)
    ok = (edge > 0) & (far > 0) & np.isfinite(far) & np.isfinite(edge)
    if ok.sum() < 5000:
        return False, "y"
    mid, far, faces, edge = mid[ok], far[ok], faces[ok], edge[ok]
    sides = np.bincount(((mid > 0) * [1, 2, 4]).sum(1), minlength=8) / len(mid)
    a, b = np.log(far), np.log(edge)
    if ((faces * mid).sum(1) < 0).mean() < 0.95 or sides.min() < 0.01 or a.std() < 0.1 or b.std() <= 0 or \
            np.corrcoef(a, b)[0, 1] < 0.6:
        return False, "y"
    # its points come row by row from the top of the panorama: the first are up
    p = pos[::max(1, len(pos) // 200000)].astype(float)
    p = p[np.isfinite(p).all(1)]
    p /= np.maximum(np.linalg.norm(p, axis=1), 1e-12)[:, None]
    rows = np.nan_to_num([np.corrcoef(np.arange(len(p)), p[:, k])[0, 1] for k in (1, 2)])
    k = int(np.abs(rows).argmax())
    return True, ("-" if rows[k] > 0 else "") + "yz"[k] if abs(rows[k]) > 0.8 else "y"


def _splat_model(path, pos, vert):
    """Gaussian splats, as 3D Gaussian Splatting (Inria) and most tools since write them."""
    n = len(pos)

    def column(name):
        return np.asarray(vert[name]).astype(np.float32)
    alpha = 1.0 / (1.0 + np.exp(-np.clip(column("opacity"), -30, 30)))
    log = np.stack([column("scale_%d" % i) if "scale_%d" % i in vert else np.full(n, -14.0, np.float32)
                    for i in range(3)], 1)  # flat (2D) Gaussians have no third size
    rot = np.stack([column("rot_%d" % i) for i in range(4)], 1)
    # f_rest_* holds all of red's terms, then green's, then blue's
    rest = sum(("f_rest_%d" % i) in vert for i in range(45))
    terms = {9: 4, 24: 9, 45: 16}.get(rest, 1)

    def sh(ok):
        out = np.empty((int(ok.sum()), 3 * terms), np.float16 if terms > 1 else np.float32)
        for c in range(3):
            out[:, c] = column("f_dc_%d" % c)[ok]
            for t in range(1, terms):
                out[:, 3 * t + c] = column("f_rest_%d" % (c * (terms - 1) + t - 1))[ok]
        return out
    return splat_model(path, pos, np.exp(log), rot, alpha, sh)


def splat_model(path, pos, size, rot, alpha, sh, up=None):
    """The model of splats with these standard deviations, rotations (quaternions, w x y z) and opacities
    (0 to 1). sh(ok) gives the colours (see Splats) of the ones that are kept. up: the axis that points up,
    when the file says so."""
    ok = np.isfinite(pos).all(1) & np.isfinite(rot).all(1) & (size >= 0).all(1) & (size < 1e13).all(1) & (alpha > 0.008)
    if not ok.any():
        raise ModelError("there are no visible splats in it")
    sh = sh(ok)
    for at in range(0, len(sh), 1 << 20):
        sh[at:at + (1 << 20)] = np.clip(np.nan_to_num(sh[at:at + (1 << 20)]), -100, 100)
    pos, size, alpha, rot = pos[ok], size[ok], alpha[ok], rot[ok]
    rot /= np.maximum(np.linalg.norm(rot, axis=1, keepdims=True), 1e-12)
    cov = np.empty((len(pos), 6), np.float32)
    for at in range(0, len(pos), 1 << 20):  # in pieces: a big scene would need gigabytes otherwise
        w, x, y, z = rot[at:at + (1 << 20)].T
        m = np.stack([1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y),
                      2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x),
                      2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)], 1).reshape(-1, 3, 3)
        m *= size[at:at + (1 << 20), None, :]
        c = m @ m.transpose(0, 2, 1)
        cov[at:at + (1 << 20)] = c[:, [0, 0, 0, 1, 1, 2], [0, 1, 2, 1, 2, 2]]
    seen = pos[alpha > 0.3] if (alpha > 0.3).any() else pos
    if up is None:
        inside, up = _camera_at_origin(seen, size.max(1)[alpha > 0.3])
    else:  # turned so that y points down and z into the picture
        x, y, z = seen.T
        seen = np.stack({"y": (x, -y, -z), "z": (x, -z, y), "-z": (x, z, -y)}.get(up, (x, y, z)), 1)
        inside, as_is = _camera_at_origin(seen, size.max(1)[alpha > 0.3])
        inside = inside and as_is == "-y"
    return Model(path, [], up, kind="Gaussian splats", inside=inside,
                 splats=Splats(pos, cov, size.max(1), (alpha * 255 + 0.5).astype(np.uint8), sh))


def _camera_at_origin(pos, size):
    """Splats made from a photo or a panorama have their camera at 0, with the scene in front of it or
    all around; captures of a thing are walked around. (Was it made from 0?, the axis that points up)."""
    step = max(1, len(pos) // 200000)
    p, size = pos[::step], size[::step]
    front, z = float((p[:, 2] > 0).mean()), np.abs(p[:, 2])
    if front > 0.98 or front < 0.02:
        # a photo: what a camera sees is a cone, wider further away, with nothing at its tip. A thing that
        # stands on the ground at z = 0 is all on one side too
        wide, (lo, mid, hi) = np.hypot(p[:, 0], p[:, 1]), np.percentile(z, [1, 50, 95])
        photo = len(p) > 100 and (wide > 3 * z).mean() < 0.02 and lo > 0.03 * mid and \
            (hi < 2 * lo or np.median(wide[z > mid]) > 1.2 * np.median(wide[z <= mid]))
        return bool(photo), "y" if photo and front < 0.02 else "-y"  # z out of the picture, as in OpenGL, or into it
    r = np.linalg.norm(p, axis=1)
    sides = np.bincount(((p > 0) * [1, 2, 4]).sum(1), minlength=8) / len(p)
    if sides.min() < 0.06 or len(size) != len(p):
        return False, "-y"
    # splats made for a camera here look about equally big from here; those of a capture don't
    a, b = np.log(np.maximum(r, 1e-9)), np.log(np.maximum(size, 1e-9))
    grows = float(np.corrcoef(a, b)[0, 1]) if a.std() > 0 and b.std() > 0 else 0.0
    q1, q3 = np.percentile(b - a, [25, 75])
    return bool(grows > 0.7 and q3 - q1 < 0.87), "-y"
