"""
Reading Gaussian splats from SPLAT, KSPLAT and SPZ files and compressed PLYs, with NumPy. (Plain splat
PLYs are in model3d.py.)

- SPLAT (antimatter15's web viewer): 32 bytes a splat and nothing else.
- KSPLAT (mkkellogg's GaussianSplats3D): sections of splats, whose positions may be stored from the
  centre of the block of space they are in.
- SPZ (Niantic): each kind of value kept together, as small numbers. Versions 1 to 3 are one gzip
  stream, version 4 has a Zstandard stream for each kind of value.
- Compressed PLY (PlayCanvas's SuperSplat): four 32-bit numbers a splat, counted between the lowest and
  highest values in its block of 256 splats. model3d.py reads the PLY itself.

Every count comes from the file, so each is checked against the file's size before it is used.
"""

import gzip
import os
import struct
import zlib

import numpy as np

from model3d import ModelError, splat_model

SH0 = 0.28209479
MOST = 1032  # gzip makes nothing smaller than this many times; the same limit is used for Zstandard
# SPZ files may name the directions of their axes, as in "right, up, back". In the order of their numbers
SYSTEMS = [None, "LDB", "RDB", "LUB", "RUB", "LDF", "RDF", "LUF", "RUF", "LFD", "RFD", "LFU", "RFU",
           "LBD", "RBD", "LBU", "RBU"]
COORDINATES = 0xADBE0003  # the SPZ extension that holds that number
ODD_IN_X = [3, 4, 7, 10, 13, 15]  # the spherical harmonics that change sign in a mirror


def _damaged(text):
    return ModelError("the file is damaged: " + text)


def load_splat(path, status):
    data = np.memmap(path, np.dtype([("pos", "<f4", 3), ("size", "<f4", 3), ("rgba", "u1", 4), ("rot", "u1", 4)]),
                     "r") if os.path.getsize(path) >= 32 and os.path.getsize(path) % 32 == 0 else None
    if data is None:
        raise ModelError("the file is damaged or not a real SPLAT file: those hold 32 bytes for each splat")
    status("building the splats…")
    pos, size = np.array(data["pos"]), np.array(data["size"])
    good = np.isfinite(pos).all(1) & np.isfinite(size).all(1) & (size >= 0).all(1) & (np.abs(pos) < 1e9).all(1)
    if good.mean() < 0.5:  # the format has no mark to know it by
        raise ModelError("it isn't a SPLAT file: what is in it makes no sense as splats")
    size[~good] = np.nan  # left out below
    rgba = np.array(data["rgba"])
    rot = (np.array(data["rot"]).astype(np.float32) - 128.0) / 128.0
    del data
    return splat_model(path, pos, size, rot, rgba[:, 3] / np.float32(255.0),
                       lambda ok: (rgba[ok, :3] / np.float32(255.0) - 0.5) / SH0)


def load_ksplat(path, status):
    with open(path, "rb") as f:
        data = f.read()
    if len(data) < 4096:
        raise ModelError("the file is damaged or not a real KSPLAT file")
    if data[0] != 0 or data[1] < 1:
        raise ModelError("it isn't a KSPLAT file, or one of a version this viewer doesn't know")
    sections = struct.unpack_from("<I", data, 4)[0]
    level = struct.unpack_from("<H", data, 20)[0]
    lo, hi = struct.unpack_from("<2f", data, 36)
    lo, hi = lo or -1.5, hi or 1.5
    if level > 2:
        raise ModelError("it isn't a KSPLAT file, or one of a version this viewer doesn't know")
    at = 4096 + sections * 1024
    if not sections or at > len(data):
        raise _damaged("parts of it are missing")
    status("building the splats…")
    number, colors = ("<f4", "<f4") if level == 0 else ("<f2", "<f2") if level == 1 else ("<f2", "u1")
    parts = []
    for s in range(sections):
        head = 4096 + s * 1024
        n, per_bucket, buckets = struct.unpack_from("<3I", data, head + 4)
        block = struct.unpack_from("<f", data, head + 16)[0]
        bucket_bytes = struct.unpack_from("<H", data, head + 20)[0]
        steps = struct.unpack_from("<I", data, head + 24)[0] or 32767
        full, partial = struct.unpack_from("<2I", data, head + 32)
        degree = struct.unpack_from("<H", data, head + 40)[0]
        if degree > 2:
            raise _damaged("its colours have an unknown form")
        values = {0: 0, 1: 9, 2: 24}[degree]
        kind = np.dtype([("pos", number if level == 0 else "<u2", 3), ("size", number, 3), ("rot", number, 4),
                         ("rgba", "u1", 4)] + ([("sh", colors, values)] if values else []))
        start = at + partial * 4 + buckets * bucket_bytes
        end = start + n * kind.itemsize
        if end > len(data):
            raise _damaged("parts of it are missing")
        a = np.frombuffer(data, kind, n, start)
        if level == 0:
            pos = a["pos"].astype(np.float32)
        elif n:
            if bucket_bytes != 12:
                raise _damaged("its blocks have an unknown form")
            lengths = np.frombuffer(data, "<u4", partial, at).astype(np.int64)
            centers = np.frombuffer(data, "<f4", buckets * 3, at + partial * 4).reshape(-1, 3)
            whole = min(full * per_bucket, n)
            if int(lengths.sum()) < n - whole:
                raise _damaged("its blocks don't add up")
            bucket = np.empty(n, np.int64)
            bucket[:whole] = np.arange(whole) // max(per_bucket, 1)
            ends = np.cumsum(lengths)
            bucket[whole:] = full + np.searchsorted(ends, np.arange(n - whole), side="right")
            if bucket.max() >= buckets:
                raise _damaged("its blocks don't add up")
            pos = (a["pos"].astype(np.float32) - steps) * np.float32(block / 2.0 / steps) + centers[bucket]
        if n:
            parts.append((pos, a, degree))
        at = end
    if not parts:
        raise ModelError("there are no splats in it")
    terms = {0: 1, 1: 4, 2: 9}[max(p[2] for p in parts)]

    def join(name):
        return np.concatenate([a[name].astype(np.float32) for _, a, _ in parts])
    rgba = np.concatenate([a["rgba"] for _, a, _ in parts])

    def sh(ok):
        out = np.zeros((len(rgba), 3 * terms), np.float32 if terms == 1 else np.float16)
        out[:, :3] = (rgba[:, :3] / np.float32(255.0) - 0.5) / SH0
        first = 0
        for _, a, degree in parts:
            rows = out[first:first + len(a)]
            first += len(a)
            # all of red's, then green's, then blue's, first for the 3 terms of degree 1, then the 5 of degree 2
            for d, base, count in ((1, 0, 3), (2, 9, 5)):
                if degree < d:
                    continue
                for c in range(3):
                    v = a["sh"][:, base + c * count:base + (c + 1) * count].astype(np.float32)
                    if level == 2:
                        v = v / 255.0 * (hi - lo) + lo
                    rows[:, 3 * (base // 3 + 1) + c:3 * (base // 3 + 1 + count)][:, ::3] = v
        return out[ok]
    return splat_model(path, np.concatenate([p[0] for p in parts]), join("size"), join("rot"),
                       rgba[:, 3] / np.float32(255.0), sh)


# ---- compressed PLY ----------------------------------------------------------------------------
def compressed_ply(path, got):
    """got: the PLY's elements, as model3d._ply_body gives them."""
    vert, block, rest = got["vertex"], got.get("chunk", {}), got.get("sh", {})
    packed = [vert.get("packed_" + k) for k in ("position", "rotation", "scale", "color")]
    if any(not isinstance(p, np.ndarray) or p.ndim != 1 for p in packed):
        raise _damaged("parts of its splats are missing")
    where, rot, scale, color = (p.astype(np.uint32) for p in packed)
    n = len(where)
    blocks = (n + 255) // 256

    def limits(*names):
        cols = [block.get(k) for k in names]
        if any(not isinstance(c, np.ndarray) or c.ndim != 1 or len(c) < blocks for c in cols):
            raise _damaged("the sizes of its blocks are missing")
        return np.stack([c[:blocks].astype(np.float32) for c in cols], 1)

    def spread(v, low, high):
        """v: 0 to 1, between the limits of each splat's block."""
        for at in range(0, n, 1 << 20):  # a whole number of blocks
            part = v[at:at + (1 << 20)]
            b = np.arange(at, at + len(part)) >> 8
            part *= high[b] - low[b]
            part += low[b]
        return v

    def three(v):
        return np.stack([(v >> 21) / np.float32(2047), (v >> 11 & 1023) / np.float32(1023),
                         (v & 2047) / np.float32(2047)], 1).astype(np.float32)
    with np.errstate(all="ignore"):  # a damaged file's splats are left out by splat_model
        pos = spread(three(where), limits("min_x", "min_y", "min_z"), limits("max_x", "max_y", "max_z"))
        size = np.exp(spread(three(scale), limits("min_scale_x", "min_scale_y", "min_scale_z"),
                             limits("max_scale_x", "max_scale_y", "max_scale_z")))
        rgb = np.stack([(color >> s & 255) / np.float32(255) for s in (24, 16, 8)], 1).astype(np.float32)
        if "min_r" in block:  # older files have the colours as they are
            rgb = spread(rgb, limits("min_r", "min_g", "min_b"), limits("max_r", "max_g", "max_b"))
    quat = np.empty((n, 4), np.float32)  # w x y z without the biggest; the top two bits say which one that is
    for k in range(4):
        rows = np.flatnonzero(rot >> 30 == k)
        v = np.stack([rot[rows] >> s & 1023 for s in (20, 10, 0)], 1)
        v = (v / np.float32(1023) - np.float32(0.5)) * np.float32(2 ** 0.5)
        quat[rows[:, None], [i for i in range(4) if i != k]] = v
        quat[rows, k] = np.sqrt(np.maximum(0.0, 1.0 - (v ** 2).sum(1)))

    count = 0  # of the colours that change with the direction, all of red's first, then green's, then blue's
    while "f_rest_%d" % count in rest:
        count += 1
    each = {9: 3, 24: 8, 45: 15, 72: 24}.get(count, 0)
    more = [rest["f_rest_%d" % i] for i in range(3 * each)]
    if any(not isinstance(c, np.ndarray) or c.shape != (n,) or c.dtype.kind == "f" and c.dtype.itemsize < 8
           for c in more):
        raise _damaged("its colours have an unknown form")
    terms = 1 + min(each, 15)
    values = (np.arange(256, dtype=np.float32) + 0.5) / 32 - 4
    values[0], values[255] = -4, 4

    def sh(ok):
        out = np.empty((int(ok.sum()), 3 * terms), np.float16 if terms > 1 else np.float32)
        out[:, :3] = (rgb[ok] - 0.5) / SH0
        for c in range(3):
            for t in range(1, terms):
                out[:, 3 * t + c] = values[more[c * each + t - 1][ok].astype(np.uint8)]
        return out
    return splat_model(path, pos, size, quat, (color & 255) / np.float32(255), sh)


# ---- SPZ ---------------------------------------------------------------------------------------
def load_spz(path, status):
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        mark = f.read(4)
        f.seek(0)
        if mark[:2] == b"\x1f\x8b":
            try:
                with gzip.GzipFile(fileobj=f) as z:
                    head, streams, more = _spz_gzip(z, size)
            except (EOFError, gzip.BadGzipFile, zlib.error) as e:
                raise _damaged("it can't be unpacked (%s)" % e)
        elif mark == b"NGSP":
            head, streams, more = _spz_zstd(f.read())
        else:
            raise ModelError("the file is damaged or not a real SPZ file")
    version, n, degree, bits = head
    status("building the splats…")
    pos, alpha, color, scale, rot, rest = streams
    if version == 1:
        pos = np.frombuffer(pos, "<f2").reshape(n, 3).astype(np.float32)
    else:  # 24-bit whole numbers
        b = np.frombuffer(pos, np.uint8).reshape(n, 3, 3)
        wide = np.zeros((n, 3, 4), np.uint8)
        wide[..., 1:] = b
        pos = (wide.view("<i4")[..., 0] >> 8).astype(np.float32) / np.float32(2.0 ** bits)
    size = np.exp(np.frombuffer(scale, np.uint8).reshape(n, 3).astype(np.float32) / 16.0 - 10.0)
    rot = _smallest_three(np.frombuffer(rot, "<u4")) if version >= 3 else _first_three(
        np.frombuffer(rot, np.uint8).reshape(n, 3))
    color = np.frombuffer(color, np.uint8).reshape(n, 3)
    terms = min((degree + 1) ** 2, 16)  # the finest ones, of degree 4, are left out
    rest = np.frombuffer(rest, np.uint8).reshape(n, -1)[:, :3 * (terms - 1)] if terms > 1 else None
    up, mirror = _axes(more)
    if mirror:
        pos[:, 0] *= -1
        rot[:, 2:] *= -1  # a rotation seen in a mirror across x: its y and z parts turn the other way

    def sh(ok):
        out = np.empty((int(ok.sum()), 3 * terms), np.float16 if terms > 1 else np.float32)
        out[:, :3] = (color[ok] / np.float32(255.0) - 0.5) / 0.15
        if terms > 1:
            out[:, 3:] = (rest[ok].astype(np.float32) - 128.0) / 128.0
        if mirror:
            for t in ODD_IN_X:
                if t < terms:
                    out[:, 3 * t:3 * t + 3] *= -1
        return out
    return splat_model(path, pos, size, rot, np.frombuffer(alpha, np.uint8) / np.float32(255.0), sh, up)


def _spz_sizes(version, n, degree, bits, file_size):
    """The bytes of each kind of value, once the header makes sense."""
    if degree > 4 or (bits > 23 and version > 1):
        raise _damaged("its header makes no sense")
    sizes = [n * (6 if version == 1 else 9), n, n * 3, n * 3, n * (4 if version >= 3 else 3),
             n * 3 * ((degree + 1) ** 2 - 1)]
    if not n:
        raise ModelError("there are no splats in it")
    if sum(sizes) > file_size * MOST:
        raise _damaged("it says it holds more splats than it can")
    return sizes


def _spz_gzip(z, file_size):
    head = z.read(16)
    if len(head) < 16 or head[:4] != b"NGSP":
        raise ModelError("the file is damaged or not a real SPZ file")
    version, n, degree, bits, flags = struct.unpack_from("<2I3B", head, 4)
    if not 1 <= version <= 3:
        raise ModelError("it is SPZ version %d, which this viewer doesn't know" % version)
    streams = []
    for size in _spz_sizes(version, n, degree, bits, file_size):
        streams.append(z.read(size))
        if len(streams[-1]) != size:
            raise _damaged("parts of it are missing")
    return (version, n, degree, bits), streams, z.read(1 << 16) if flags & 2 else b""


def _spz_zstd(data):
    import zstandard
    if len(data) < 32:
        raise _damaged("parts of it are missing")
    version, n, degree, bits, flags, count, toc = struct.unpack_from("<2I4BI", data, 4)
    if version != 4:
        raise ModelError("it is SPZ version %d, which this viewer doesn't know" % version)
    sizes = _spz_sizes(version, n, degree, bits, len(data))
    wanted = [s for s in sizes if s]
    if count != len(wanted) or toc < 32 or toc + 16 * count > len(data):
        raise _damaged("its header makes no sense")
    at, streams = toc + 16 * count, []
    for i, size in enumerate(wanted):
        packed, unpacked = struct.unpack_from("<2Q", data, toc + 16 * i)
        if unpacked != size or packed > len(data) - at:
            raise _damaged("parts of it are missing")
        piece = data[at:at + packed]
        at += packed
        try:
            if zstandard.frame_content_size(piece) not in (size, -1):  # checked before it makes room for it
                raise _damaged("its parts have the wrong size")
            out = zstandard.ZstdDecompressor().decompress(piece, max_output_size=size)
        except zstandard.ZstdError as e:
            raise _damaged("it can't be unpacked (%s)" % e)
        if len(out) != size:
            raise _damaged("parts of it are missing")
        streams.append(out)
    return (version, n, degree, bits), streams + [b""] * (6 - len(streams)), data[32:toc] if flags & 2 else b""


def _axes(more):
    """Which axis points up, and whether left and right are swapped, from an SPZ file's extensions."""
    at, name = 0, "RUB"
    while at + 8 <= len(more):
        kind, size = struct.unpack_from("<2I", more, at)
        if kind == COORDINATES and size >= 4 and at + 12 <= len(more):
            k = struct.unpack_from("<I", more, at + 8)[0]
            name = (SYSTEMS[k] if k < len(SYSTEMS) else None) or name
            break
        at += 8 + size
    axes = {"R": (1, 0, 0), "L": (-1, 0, 0), "U": (0, 1, 0), "D": (0, -1, 0), "B": (0, 0, 1), "F": (0, 0, -1)}
    k = next(i for i, c in enumerate(name) if c in "UD")
    return ("" if name[k] == "U" else "-") + "xyz"[k], bool(np.linalg.det([axes[c] for c in name]) < 0)


def _first_three(b):
    q = np.empty((len(b), 4), np.float32)
    q[:, 1:] = b / np.float32(127.5) - 1.0
    q[:, 0] = np.sqrt(np.maximum(0.0, 1.0 - (q[:, 1:] ** 2).sum(1)))
    return q


def _smallest_three(v):
    """The biggest of x y z w is left out; the top two bits say which one that is."""
    q = np.empty((len(v), 4), np.float32)  # x y z w
    big = v >> 30
    for k in range(4):
        rows = np.flatnonzero(big == k)
        bits, total = v[rows], np.zeros(len(rows), np.float32)
        for i in (i for i in (3, 2, 1, 0) if i != k):
            part = (bits & 511).astype(np.float32) * np.float32(0.5 ** 0.5 / 511.0)
            q[rows, i] = np.where(bits & 512, -part, part)
            total += part ** 2
            bits = bits >> 10
        q[rows, k] = np.sqrt(np.maximum(0.0, 1.0 - total))
    return q[:, [3, 0, 1, 2]]
