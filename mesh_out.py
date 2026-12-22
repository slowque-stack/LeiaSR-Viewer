"""
Writing a scene as OBJ (with its .mtl and textures), STL or PLY, for programs that don't read GLB: 3D printing, CAD, older
modelling tools and point-cloud software. glb_out.py writes GLB, which keeps the most.

write(path, items, progress, stop): items are glb_out.Solid and glb_out.Card, as for glb_out.write. Everything is put where it
stands in the scene, in one set of axes:
- OBJ: Y up, with materials, textures (PNG or JPEG beside it), normals, and vertex colours as most tools write them.
  Pictures become flat textured cards.
- STL: binary, triangles only, in millimetres with Z up, as slicers and CAD programs expect. Points and pictures have no
  place in it.
- PLY: binary, Y up, with normals and a colour for every vertex: from the vertex colours, else the texture, else the
  material. Point clouds stay point clouds. Pictures are left out.

Returns what was left out, {name: why}, for the note after saving.
"""

import os
import struct

import cv2
import numpy as np

KINDS = {".obj": "OBJ", ".stl": "STL", ".ply": "PLY"}


class _Piece:
    """One part of a model, in the scene's place: pos, nrm (or None), uv (or None, already moved by the material's
    texture transform), col (sRGB + opacity uint8, or None), idx (or None for points), the material and the layer's opacity."""

    def __init__(self, name, pos, nrm, uv, col, idx, mat, opacity, card=None):
        self.name, self.pos, self.nrm, self.uv, self.col, self.idx = name, pos, nrm, uv, col, idx
        self.mat, self.opacity, self.card = mat, opacity, card


def _pieces(items):
    """Solids and Cards -> _Pieces in the scene's place; and what had to be left out."""
    import glb_out
    out, left = [], {}
    for it in items:
        if isinstance(it, glb_out.Solid):
            if it.model.splats is not None:
                left[it.name] = "Gaussian splats"
                continue
            turn = np.asarray(it.up, float) * float(it.size)
            at = np.asarray(it.at, float)
            mirror = np.linalg.det(turn) < 0
            for p in it.model.parts:
                pos = p.pos.astype(np.float64) @ turn.T + at
                nrm = None
                if p.nrm is not None:
                    n = np.nan_to_num(p.nrm.astype(np.float64)) @ np.asarray(it.up, float).T
                    nrm = n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)
                uv = None
                if p.uv is not None:
                    a, b, c, d, x, y = p.mat.uv
                    uv = p.uv.astype(np.float64) @ np.array([[a, b], [c, d]]) + (x, y)
                idx = None
                if not p.points:
                    idx = p.idx.astype(np.int64).reshape(-1, 3)
                    if mirror:
                        idx = idx[:, ::-1]
                out.append(_Piece(it.name, pos, nrm, uv, p.col, idx, p.mat, it.opacity))
        else:
            c = it.corners
            n = np.cross(c[3] - c[0], c[1] - c[0])
            n = n / max(float(np.linalg.norm(n)), 1e-30)
            out.append(_Piece(it.name, c.copy(), np.tile(n, (4, 1)), np.array([[0, 0], [1, 0], [1, 1], [0, 1]], float), None,
                              np.array([[0, 3, 2], [0, 2, 1]]), None, it.opacity, card=it))
    return out, left


def _srgb(c):
    c = np.clip(np.nan_to_num(np.asarray(c, float)), 0.0, 1.0)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * c ** (1 / 2.4) - 0.055)


def _colors(p):
    """sRGB + opacity uint8 for every vertex of a piece: its own, else its texture's at its UVs, else its material's."""
    if p.col is not None:
        col = p.col.astype(np.uint8)
        if col.shape[1] == 3:
            col = np.concatenate([col, np.full((len(col), 1), 255, np.uint8)], 1)
        return col
    base = np.array([1.0, 1.0, 1.0, 1.0]) if p.mat is None else np.asarray(p.mat.base, float)
    tex = p.mat.tex.get("base") if p.mat is not None else None
    one = np.empty(4)
    one[:3], one[3] = _srgb(base[:3]), base[3] * p.opacity
    one = (np.clip(one, 0, 1) * 255 + 0.5).astype(np.uint8)
    if tex is None or p.uv is None:
        return np.tile(one, (len(p.pos), 1))
    px = tex.pixels
    h, w = px.shape[:2]
    u, v = np.nan_to_num(p.uv[:, 0]) % 1.0, np.nan_to_num(p.uv[:, 1]) % 1.0  # repeat; top row first, as glTF
    got = px[np.clip((v * h).astype(int), 0, h - 1), np.clip((u * w).astype(int), 0, w - 1)].astype(np.float64)
    got[:, 3] *= p.opacity
    return np.clip(got * (one.astype(np.float64) / 255.0) if (base[:3] < 0.999).any() else got, 0, 255).astype(np.uint8)


def _replace(path, write):
    """Write to path.part, then put it in place, so a stopped save leaves no half file."""
    part = path + ".part"
    try:
        with open(part, "wb") as f:
            write(f)
        os.replace(part, path)
    finally:
        if os.path.exists(part):
            os.remove(part)


def _rows(f, fmt, *cols):
    """Lines of numbers, fast: fmt is applied to each row of the columns put side by side."""
    a = np.column_stack(cols)
    step = 200000
    for i in range(0, len(a), step):
        f.write(("\n".join(fmt % tuple(r) for r in a[i:i + step].tolist()) + "\n").encode("ascii"))


# ---- OBJ ----------------------------------------------------------------------------------
def _image(pixels, path):
    """Save a texture as PNG, or JPEG when it is a photo without see-through parts. -> the file's name."""
    n = pixels.shape[2]
    if n == 4 and (pixels[..., 3] == 255).all():
        pixels, n = pixels[..., :3], 3
    name = path + (".png" if n == 4 else ".jpg")
    data = cv2.cvtColor(np.ascontiguousarray(pixels), cv2.COLOR_RGBA2BGRA if n == 4 else cv2.COLOR_RGB2BGR)
    ok, buf = cv2.imencode(os.path.splitext(name)[1], data, [cv2.IMWRITE_JPEG_QUALITY, 95] if n == 3 else
                           [cv2.IMWRITE_PNG_COMPRESSION, 3])
    if not ok:
        raise ValueError("a texture can't be written")
    with open(name, "wb") as f:
        f.write(buf.tobytes())
    return os.path.basename(name)


def _write_obj(path, pieces, progress, stop):
    folder, stem = os.path.dirname(os.path.abspath(path)), os.path.splitext(os.path.basename(path))[0]
    mtl_lines, mats, pictures = ["# written by LeiaSR Viewer"], {}, {}

    def picture(key, pixels):
        if key not in pictures:
            pictures[key] = _image(pixels, os.path.join(folder, "%s_%d" % (stem, len(pictures) + 1)))
        return pictures[key]

    def material(p):
        m = p.mat
        key = ("card", id(p.card)) if p.card is not None else (id(m), p.opacity, p.uv is not None)
        if key in mats:
            return mats[key]
        name = "%s_%d" % ("".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in
                                  (p.name if p.card is not None else m.name or "material"))[:40], len(mats) + 1)
        mats[key] = name
        mtl_lines.append("\nnewmtl " + name)
        if p.card is not None:
            mtl_lines.extend(["Kd 1 1 1", "Ka 0 0 0", "Ks 0 0 0", "illum 0", "map_Kd " + picture(key, p.card.pixels())])
            if p.opacity < 1.0:
                mtl_lines.append("d %.4f" % p.opacity)
            return name
        r, g, b = _srgb(m.base[:3])
        mtl_lines.extend(["Kd %.4f %.4f %.4f" % (r, g, b), "Ks 0.04 0.04 0.04", "Ns %.1f" % max(1.0, 2.0 / max(m.rough, 0.05) ** 4 - 2.0),
                      "Pr %.3f" % m.rough, "Pm %.3f" % m.metal, "illum 2"])
        if any(m.emissive):
            mtl_lines.append("Ke %.4f %.4f %.4f" % tuple(min(float(c), 1.0) for c in m.emissive))
        alpha = m.base[3] * p.opacity
        if alpha < 1.0:
            mtl_lines.append("d %.4f" % alpha)
        if p.uv is not None:
            for slot, key2 in (("base", "map_Kd"), ("emissive", "map_Ke"), ("normal", "norm")):
                t = m.tex.get(slot)
                if t is not None:
                    mtl_lines.append(key2 + " " + picture(id(t), t.pixels))
            t = m.tex.get("base")
            if t is not None and (t.pixels[..., 3] < 255).any() and m.alpha != "opaque":
                mtl_lines.append("map_d " + picture(id(t), t.pixels))
        return name

    def write(f):
        f.write(b"# written by LeiaSR Viewer\nmtllib %s\n" % (stem + ".mtl").encode("utf-8"))
        nv = nt = nn = 0
        for i, p in enumerate(pieces):
            if stop():
                raise InterruptedError("saving was stopped")
            progress(0.95 * i / len(pieces))
            name = material(p)
            f.write(("\no %s\nusemtl %s\n" % (p.name.replace("\n", " ") or "object", name)).encode("utf-8"))
            if p.col is not None:
                _rows(f, "v %.6g %.6g %.6g %.4f %.4f %.4f", p.pos, p.col[:, :3] / 255.0)
            else:
                _rows(f, "v %.6g %.6g %.6g", p.pos)
            if p.uv is not None:
                _rows(f, "vt %.6g %.6g", p.uv[:, 0], 1.0 - p.uv[:, 1])  # OBJ counts from the bottom of the picture
            if p.nrm is not None:
                _rows(f, "vn %.4f %.4f %.4f", p.nrm)
            if p.idx is None:
                _rows(f, "p %d", np.arange(len(p.pos)) + nv + 1)
            else:
                v = p.idx + nv + 1
                if p.uv is not None and p.nrm is not None:
                    _rows(f, "f %d/%d/%d %d/%d/%d %d/%d/%d", *(np.stack([v[:, k], p.idx[:, k] + nt + 1, p.idx[:, k] + nn + 1], 1)
                                                            for k in range(3)))
                elif p.uv is not None:
                    _rows(f, "f %d/%d %d/%d %d/%d", *(np.stack([v[:, k], p.idx[:, k] + nt + 1], 1) for k in range(3)))
                elif p.nrm is not None:
                    _rows(f, "f %d//%d %d//%d %d//%d", *(np.stack([v[:, k], p.idx[:, k] + nn + 1], 1) for k in range(3)))
                else:
                    _rows(f, "f %d %d %d", v)
            nv += len(p.pos)
            nt += len(p.uv) if p.uv is not None else 0
            nn += len(p.nrm) if p.nrm is not None else 0

    _replace(path, write)
    _replace(os.path.join(folder, stem + ".mtl"), lambda f: f.write(("\n".join(mtl_lines) + "\n").encode("utf-8")))


# ---- STL ----------------------------------------------------------------------------------
_Z_UP = np.array([[1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [0.0, 1.0, 0.0]])  # Y up -> Z up
MM = 1000.0  # the scene is in metres; STL files have no unit, and slicers read them as millimetres


def _write_stl(path, pieces, progress, stop):
    tris = [p.pos[p.idx] @ (_Z_UP.T * MM) for p in pieces if p.idx is not None and len(p.idx)]
    if not tris:
        raise ValueError("there are no triangles to put in an STL file: it can't hold points")
    tri = np.concatenate(tris).astype(np.float32)
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-30)
    rec = np.zeros(len(tri), np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("attr", "<u2")]))
    rec["n"], rec["v"] = n, tri
    if len(rec) > 0xFFFFFFFF:
        raise ValueError("there are too many triangles for an STL file")

    def write(f):
        f.write(b"binary STL written by LeiaSR Viewer, millimetres, Z up".ljust(80, b" ") + struct.pack("<I", len(rec)))
        step = 1000000
        for i in range(0, len(rec), step):
            if stop():
                raise InterruptedError("saving was stopped")
            progress(i / len(rec))
            f.write(rec[i:i + step].tobytes())
    _replace(path, write)


# ---- PLY ----------------------------------------------------------------------------------
def _write_ply(path, pieces, progress, stop):
    pieces = [p for p in pieces if len(p.pos)]
    if not pieces:
        raise ValueError("there is nothing to put in a PLY file")
    meshes = [p for p in pieces if p.idx is not None]  # points of a point cloud beside them are vertices without faces
    normals = all(p.nrm is not None for p in pieces)
    pos = np.concatenate([p.pos for p in pieces]).astype("<f4")
    col = np.concatenate([_colors(p) for p in pieces])
    fields = [("x", "<f4"), ("y", "<f4"), ("z", "<f4")]
    if normals:
        fields += [("nx", "<f4"), ("ny", "<f4"), ("nz", "<f4")]
    fields += [("red", "u1"), ("green", "u1"), ("blue", "u1"), ("alpha", "u1")]
    vert = np.zeros(len(pos), np.dtype(fields))
    vert["x"], vert["y"], vert["z"] = pos.T
    if normals:
        nrm = np.concatenate([p.nrm for p in pieces]).astype("<f4")
        vert["nx"], vert["ny"], vert["nz"] = nrm.T
    vert["red"], vert["green"], vert["blue"], vert["alpha"] = col.T
    faces = None
    if meshes:
        base = np.cumsum([0] + [len(p.pos) for p in pieces[:-1]])
        idx = np.concatenate([p.idx + b for p, b in zip(pieces, base) if p.idx is not None])
        faces = np.zeros(len(idx), np.dtype([("n", "u1"), ("v", "<i4", 3)]))
        faces["n"], faces["v"] = 3, idx
    head = ["ply", "format binary_little_endian 1.0", "comment written by LeiaSR Viewer, Y up", "element vertex %d" % len(vert)]
    head += ["property %s %s" % ({"<f4": "float", "u1": "uchar"}[t], k) for k, t in fields]
    if faces is not None:
        head += ["element face %d" % len(faces), "property list uchar int vertex_indices"]
    head.append("end_header")

    def write(f):
        f.write(("\n".join(head) + "\n").encode("ascii"))
        for a in (vert, faces):
            if a is None:
                continue
            step = 1000000
            for i in range(0, len(a), step):
                if stop():
                    raise InterruptedError("saving was stopped")
                progress(i / len(a) * (0.5 if a is vert and faces is not None else 1.0) + (0.5 if a is faces else 0.0))
                f.write(a[i:i + step].tobytes())
    _replace(path, write)


def write(path, items, progress=lambda part: None, stop=lambda: False):
    """-> {name: why it was left out}."""
    kind = KINDS.get(os.path.splitext(path)[1].lower())
    if kind is None:
        raise ValueError("this viewer can't write that kind of 3D file")
    pieces, left = _pieces(items)
    if kind != "OBJ":
        for p in [p for p in pieces if p.card is not None]:
            left[p.name] = "pictures"
        pieces = [p for p in pieces if p.card is None]
    if kind == "STL":
        for p in pieces:
            if p.idx is None:
                left.setdefault(p.name, "point clouds")
    if not pieces:
        raise ValueError("there is nothing to put in an %s file: it can't hold %s" % (
            kind, " or ".join(sorted(set(left.values()))) or "this"))
    {"OBJ": _write_obj, "STL": _write_stl, "PLY": _write_ply}[kind](path, pieces, progress, stop)
    progress(1.0)
    return left
