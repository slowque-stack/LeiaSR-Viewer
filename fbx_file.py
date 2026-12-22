"""
Reading Autodesk FBX models, binary and text, with NumPy only. model3d.load calls load_fbx.

An FBX file is a tree of nodes, each with a name, a few values and the nodes in it. Under Objects are the
Models (the places, each with its own turn, size and parents), the Geometry (the points and polygons), the
Materials, Textures and Videos (the pictures, sometimes kept inside the file); Connections says what goes
with what. Meshes are shown as the file keeps them, which for figures with a skeleton is the pose they
were made in. Animations of Models and skeletons are played (see Animation); NURBS and blend shapes aren't shown.

Every count and index comes from the file, so each is checked before it is used, and compressed arrays
are never let grow past the size the file says they have.
"""

import base64
import os
import re
import struct
import zlib

import numpy as np

from model3d import (DEFAULT, Material, Model, ModelError, Part, _decode, _inside, _smooth_normals, _to_linear,
                     _triangulate, _unit)

BINARY = b"Kaydara FBX Binary  \x00"
MOST_ARRAY = 1 << 31  # bytes one array may grow to when it is unpacked


class Node:
    __slots__ = ("name", "props", "kids")

    def __init__(self, name, props, kids):
        self.name, self.props, self.kids = name, props, kids

    def get(self, name):
        for k in self.kids:
            if k.name == name:
                return k
        return None

    def all(self, name):
        return [k for k in self.kids if k.name == name]

    def value(self, name, default=None):
        k = self.get(name)
        return k.props[0] if k is not None and k.props else default

    def array(self, name, dtype=float):
        """The numbers of the node called name: in 7.x one array; in text files and 6.x a list of values."""
        k = self.get(name)
        if k is None or not k.props:
            return None
        v = k.props[0] if len(k.props) == 1 else k.props
        if isinstance(v, np.ndarray):
            return v.astype(dtype, copy=False)
        if isinstance(v, (list, tuple)):
            return np.asarray([x for x in v if isinstance(x, (int, float))], dtype)
        if isinstance(v, (int, float)):
            return np.asarray([v], dtype)
        return None


def _text(v):
    if isinstance(v, bytes):
        v = v.decode("utf-8", "replace")
    return v if isinstance(v, str) else ""


def _short(name):
    """'Model::Cube' or 'Cube\\x00\\x01Model' -> 'Cube'."""
    s = _text(name)
    if "\x00\x01" in s:
        return s.split("\x00\x01")[0]
    return s.split("::", 1)[1] if "::" in s else s


# ---- binary --------------------------------------------------------------------------------
_ARRAY = {ord("f"): "<f4", ord("d"): "<f8", ord("l"): "<i8", ord("i"): "<i4", ord("b"): "u1"}
_SCALAR = {ord("Y"): ("<h", 2), ord("C"): ("?", 1), ord("I"): ("<i", 4), ord("F"): ("<f", 4),
           ord("D"): ("<d", 8), ord("L"): ("<q", 8)}


def _read_binary(data):
    version = struct.unpack_from("<I", data, 23)[0]
    wide = version >= 7500
    head = 25 if wide else 13
    form = "<QQQB" if wide else "<IIIB"

    def node(at, depth):
        end, count, _, n = struct.unpack_from(form, data, at)
        if end == 0:
            return None, at + head
        if end > len(data) or end <= at or depth > 64:
            raise ModelError("the file is damaged")
        at += head
        name = bytes(data[at:at + n]).decode("ascii", "replace")
        at += n
        props = []
        for _ in range(count):
            t = data[at]
            at += 1
            if t in _SCALAR:
                f, size = _SCALAR[t]
                props.append(struct.unpack_from(f, data, at)[0])
                at += size
            elif t in _ARRAY:
                length, packed, size = struct.unpack_from("<III", data, at)
                at += 12
                dt = np.dtype(_ARRAY[t])
                want = length * dt.itemsize
                raw = data[at:at + size]
                if len(raw) != size:
                    raise ModelError("the file is cut short")
                at += size
                if packed == 1:
                    if want > MOST_ARRAY:
                        raise ModelError("it holds an array too big to read")
                    try:
                        raw = zlib.decompressobj().decompress(raw, want)
                    except zlib.error:
                        raise ModelError("the file is damaged")
                elif packed != 0:
                    raise ModelError("it is packed in a way this viewer doesn't know")
                if len(raw) != want:
                    raise ModelError("the file is damaged")
                props.append(np.frombuffer(raw, dt))
            elif t in (ord("S"), ord("R")):
                size = struct.unpack_from("<I", data, at)[0]
                at += 4
                if at + size > len(data):
                    raise ModelError("the file is cut short")
                raw = bytes(data[at:at + size])
                props.append(raw.decode("utf-8", "replace") if t == ord("S") else raw)
                at += size
            else:
                raise ModelError("the file is damaged")
        kids = []
        while at < end:
            k, at = node(at, depth + 1)
            if k is None:
                break
            kids.append(k)
        return Node(name, props, kids), end

    at, top = 27, []
    while at + head <= len(data):
        k, at = node(at, 0)
        if k is None:
            break
        top.append(k)
    return Node("", [], top), version


# ---- text ----------------------------------------------------------------------------------
_TOKEN = re.compile(rb'\s*(?:;[^\n]*\s*)*(?:("(?:[^"]*)")|([A-Za-z_|][\w|. -]*?)\s*:|(\*\d+)|([{},])|'
                    rb'([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)|([A-Za-z_][\w.]*))')


def _read_text(data):
    m = re.search(rb"FBXVersion:\s*(\d+)", data)
    version = int(m.group(1)) if m else 6100
    at, n = 0, len(data)
    root = Node("", [], [])
    stack = [root]
    cur = None  # the node whose values are being read

    while at < n:
        t = _TOKEN.match(data, at)
        if t is None:
            if data[at:].strip() == b"" or data[at:].lstrip().startswith(b";"):
                break
            raise ModelError("the file is damaged near byte %d" % at)
        at = t.end()
        s, key, star, sym, num, word = t.groups()
        if key is not None:
            cur = Node(key.decode("ascii", "replace"), [], [])
            stack[-1].kids.append(cur)
        elif star is not None:  # *24 { a: 1,2,3 }: an array, read fast
            o = data.find(b"{", at)
            c = data.find(b"}", o)
            if o < 0 or c < 0 or cur is None:
                raise ModelError("the file is damaged near byte %d" % at)
            body = data[o + 1:c]
            body = body[body.find(b":") + 1:] if b":" in body else b""
            cur.props.append(np.fromstring(body, float, sep=",") if body.strip() else np.zeros(0))
            at = c + 1
        elif sym == b"{":
            if cur is None:
                raise ModelError("the file is damaged near byte %d" % at)
            stack.append(cur)
            cur = None
        elif sym == b"}":
            if len(stack) > 1:
                stack.pop()
            cur = None
        elif sym == b",":
            pass
        elif cur is not None:
            if s is not None:
                cur.props.append(s[1:-1].decode("utf-8", "replace"))
            elif num is not None:
                cur.props.append(float(num) if re.search(rb"[.eE]", num) else int(num))  # ids need all 64 bits
            else:
                cur.props.append(word.decode("ascii", "replace"))
    return root, version


# ---- the scene -----------------------------------------------------------------------------
def _props(node):
    """Properties70 (7.x) or Properties60 (6.x) -> {name: values}."""
    out = {}
    if node is None:
        return out
    for block, skip in (("Properties70", 4), ("Properties60", 3)):
        b = node.get(block)
        if b is None:
            continue
        for p in b.kids:
            if p.props:
                out[_text(p.props[0])] = p.props[skip:]
    return out


def _vec(props, name, default):
    v = props.get(name)
    try:
        if v is not None and len(v) >= 3:
            return np.array([float(x) for x in v[:3]])
    except (TypeError, ValueError):
        pass
    return np.array(default, float)


def _num(props, name, default):
    v = props.get(name)
    try:
        return float(v[0]) if v else default
    except (TypeError, ValueError):
        return default


_ORDERS = ["XYZ", "XZY", "YZX", "YXZ", "ZXY", "ZYX", "XYZ"]


def _turn(deg, order="XYZ"):
    """Euler angles in degrees -> 3x3; the first axis of order is turned about first."""
    out = np.eye(3)
    for ax in order:
        i = "XYZ".index(ax)
        a = np.radians(deg[i])
        c, s = np.cos(a), np.sin(a)
        j, k = (i + 1) % 3, (i + 2) % 3
        r = np.eye(3)
        r[j, j], r[j, k], r[k, j], r[k, k] = c, -s, s, c
        out = r @ out
    return out


def _m(rot=None, move=None, scale=None):
    m = np.eye(4)
    if rot is not None:
        m[:3, :3] = rot
    if scale is not None:
        m[:3, :3] = m[:3, :3] * scale[None]
    if move is not None:
        m[:3, 3] = move
    return m


def _local(p):
    """A Model's place in its parent's, as the FBX SDK puts it together."""
    order = _ORDERS[int(np.clip(_num(p, "RotationOrder", 0), 0, 6))]
    T = _m(move=_vec(p, "Lcl Translation", (0, 0, 0)))
    Roff = _m(move=_vec(p, "RotationOffset", (0, 0, 0)))
    Rp = _m(move=_vec(p, "RotationPivot", (0, 0, 0)))
    Rpre = _m(_turn(_vec(p, "PreRotation", (0, 0, 0))))
    R = _m(_turn(_vec(p, "Lcl Rotation", (0, 0, 0)), order))
    Rpost = _m(_turn(_vec(p, "PostRotation", (0, 0, 0))).T)
    Soff = _m(move=_vec(p, "ScalingOffset", (0, 0, 0)))
    Sp = _m(move=_vec(p, "ScalingPivot", (0, 0, 0)))
    S = _m(scale=_vec(p, "Lcl Scaling", (1, 1, 1)))
    iRp, iSp = Rp.copy(), Sp.copy()
    iRp[:3, 3] *= -1
    iSp[:3, 3] *= -1
    return T @ Roff @ Rp @ Rpre @ R @ Rpost @ iRp @ Soff @ Sp @ S @ iSp


def _geometric(p):
    return _m(_turn(_vec(p, "GeometricRotation", (0, 0, 0))), _vec(p, "GeometricTranslation", (0, 0, 0)),
              _vec(p, "GeometricScaling", (1, 1, 1)))


class _Scene:
    def __init__(self, root, path, notes):
        self.path, self.notes = path, notes
        self.folder = os.path.dirname(os.path.abspath(path))
        self.objects = {}  # id -> Node
        objs = root.get("Objects")
        for o in (objs.kids if objs is not None else ()):
            if not o.props:
                continue
            key = o.props[0]  # a number in 7.x, the name ("Model::Cube") in 6.x
            self.objects[key] = o
            if o.name == "Model" and o.get("Vertices") is not None:  # 6.x: the mesh is in the Model itself
                self.objects[("geometry", key)] = o
        self.children, self.parents = {}, {}  # id -> [(child id, property)], id -> [(parent id, property)]
        conns = root.get("Connections")
        for c in (conns.kids if conns is not None else ()):
            if c.name not in ("C", "Connect") or len(c.props) < 3:
                continue
            kind, child, parent = _text(c.props[0]), c.props[1], c.props[2]
            prop = _text(c.props[3]) if kind == "OP" and len(c.props) > 3 else ""
            self.children.setdefault(parent, []).append((child, prop))
            self.parents.setdefault(child, []).append((parent, prop))
        for key, o in list(self.objects.items()):
            if isinstance(key, tuple):  # the 6.x mesh hangs on its Model
                self.children.setdefault(key[1], []).append((key, ""))
        self.world = {}
        self.textures, self.materials = {}, {}

    def kind(self, key):
        o = self.objects.get(key)
        return o.name if o is not None else None

    def model_world(self, key, seen=()):
        if key in self.world:
            return self.world[key]
        o = self.objects.get(key)
        if o is None or o.name != "Model" or key in seen or len(seen) > 256:
            return np.eye(4)
        up = next((p for p, _ in self.parents.get(key, ()) if self.kind(p) == "Model"), None)
        m = (self.model_world(up, seen + (key,)) if up is not None else np.eye(4)) @ _local(_props(o))
        self.world[key] = m
        return m

    def picture(self, tex_key):
        """A Texture node's picture, from the Video in the file or from a file beside the model."""
        if tex_key in self.textures:
            return self.textures[tex_key]
        t = self.objects.get(tex_key)
        out = None
        names = []
        for v, _ in self.children.get(tex_key, ()):
            vid = self.objects.get(v)
            if vid is None or vid.name != "Video":
                continue
            c = vid.get("Content")
            raw = None
            if c is not None and c.props:
                vals = [x for x in c.props if isinstance(x, (bytes, str)) and x]
                if vals and isinstance(vals[0], bytes):
                    raw = vals[0]
                elif vals:
                    try:
                        raw = base64.b64decode("".join(vals))
                    except ValueError:
                        raw = None
            if raw and len(raw) > 16:
                try:
                    out = _decode(raw, True)
                except Exception as e:
                    print("[LeiaSR] a texture in %s can't be read: %s" % (os.path.basename(self.path), e), flush=True)
            names += [_text(vid.value("RelativeFilename", "")), _text(vid.value("Filename", ""))]
        if out is None and t is not None:
            names = [_text(t.value("RelativeFilename", "")), _text(t.value("FileName", "")),
                     _text(t.value("Filename", ""))] + names
            stem = os.path.splitext(os.path.basename(self.path))[0]
            for n in names:
                if not n:
                    continue
                base = n.replace("\\", "/").rsplit("/", 1)[-1]
                p = None
                for name in (n, stem + ".fbm/" + base, "textures/" + base, "Textures/" + base, "tex/" + base):
                    p = _inside(self.folder, name)
                    if p:
                        break
                if p:
                    try:
                        out = _decode(p, True)
                    except Exception as e:
                        print("[LeiaSR] texture %s can't be read: %s" % (os.path.basename(p), e), flush=True)
                        if "some textures can't be read" not in self.notes:
                            self.notes.append("some textures can't be read")
                    break
            else:
                if any(names) and "some textures are missing" not in self.notes:
                    self.notes.append("some textures are missing")
        self.textures[tex_key] = out
        return out

    def material(self, key, loose=()):
        """A Material node -> (Material, UV scale and offset). loose: 6.x textures that hang on the Model."""
        if key in self.materials:
            return self.materials[key]
        o = self.objects.get(key)
        p = _props(o)
        names = [x for x in (o.props if o is not None else ()) if isinstance(x, str)]
        m = Material(_short(next((x for x in names if "::" in x or "\x00\x01" in x), names[0] if names else "")))
        diffuse = p.get("DiffuseColor") or p.get("Diffuse")
        if diffuse and len(diffuse) >= 3:
            m.base = tuple(float(c) for c in _to_linear([float(x) for x in diffuse[:3]])) + (1.0,)
        if "Opacity" in p:
            a = _num(p, "Opacity", 1.0)
        else:
            a = 1.0 - _num(p, "TransparencyFactor", 0.0) * float(np.mean(_vec(p, "TransparentColor", (1, 1, 1))))
        a = min(1.0, max(0.0, a))
        m.base = m.base[:3] + (a if a > 0.0 else 1.0,)
        glow = _vec(p, "EmissiveColor", (0, 0, 0)) * _num(p, "EmissiveFactor", 1.0)
        m.emissive = tuple(min(float(c), 4.0) for c in np.clip(glow, 0, None))
        shine = p.get("ShininessExponent") or p.get("Shininess")
        if shine:
            try:
                m.rough = float(np.clip((2.0 / (max(float(shine[0]), 0.0) + 2.0)) ** 0.25, 0.15, 1.0))
            except (TypeError, ValueError):
                pass
        uvs = None
        slots = [(t, prop.lower()) for t, prop in self.children.get(key, ()) if self.kind(t) == "Texture"]
        slots += [(t, "diffusecolor") for t in loose]
        for t, prop in slots:
            if "normal" in prop or "bump" in prop:
                slot = "normal"
            elif "emissive" in prop or "emission" in prop:
                slot = "emissive"
            elif "transparen" in prop or "opacity" in prop:
                m.alpha = "mask"
                continue
            elif "diffuse" in prop or "base" in prop or "albedo" in prop or prop in ("", "color"):
                slot = "base"
            else:
                continue
            if slot in m.tex:
                continue
            tex = self.picture(t)
            if tex is None:
                continue
            if slot == "normal":
                r, g, b = tex.pixels[::8, ::8, :3].reshape(-1, 3).mean(0)
                if not (b > 180 and abs(r - 128) < 40 and abs(g - 128) < 40):
                    continue  # a height map: not used
                tex.srgb = False
            m.tex[slot] = tex
            if slot == "emissive":
                m.emissive = (1.0, 1.0, 1.0)
            if uvs is None:
                tp = _props(self.objects.get(t))
                uvs = (_vec(tp, "Scaling", (1, 1, 1))[:2], _vec(tp, "Translation", (0, 0, 0))[:2])
        if "base" in m.tex:
            m.base = (1.0, 1.0, 1.0, m.base[3])  # the colour beside a texture is often grey or black
            alpha = m.tex["base"].pixels[..., 3]
            if m.alpha == "mask" and alpha.min() == 255:
                m.alpha = "opaque"
            elif m.alpha == "opaque" and alpha.min() < 128:
                m.alpha = "mask"
        if m.base[3] < 0.99:
            m.alpha = "blend"
        self.materials[key] = (m, uvs)
        return self.materials[key]


def _layer(geo, name, values, index, width, vert, poly, corners):
    """The first layer element called name -> its values (n, width) and the number of one for each
    corner, or None when the file has none or it can't be used."""
    el = geo.get(name)
    if el is None:
        return None
    vals = el.array(values)
    if vals is None or len(vals) < width:
        return None
    vals = vals[:len(vals) // width * width].reshape(-1, width)
    mapping = _text(el.value("MappingInformationType", "ByPolygonVertex"))
    ref = _text(el.value("ReferenceInformationType", "Direct"))
    if mapping == "ByPolygonVertex":
        at = np.arange(corners)
    elif mapping in ("ByVertex", "ByVertice"):
        at = vert
    elif mapping == "ByPolygon":
        at = poly
    elif mapping == "AllSame":
        at = np.zeros(corners, np.int64)
    else:  # ByEdge
        return None
    if ref in ("IndexToDirect", "Index"):
        ix = el.array(index, np.int64)
        if ix is None or not len(ix):
            return None
        at = ix[np.clip(at, 0, len(ix) - 1)]
    at = np.asarray(at, np.int64)
    bad = (at < 0) | (at >= len(vals))
    if bad.all():
        return None
    return vals, np.where(bad, 0, at)


def _mesh_parts(scene, geo, world, mats, loose, rig=None):
    """One Geometry seen through one Model -> Parts, one for each material. rig: how it moves, if it does (see
    Animation.add): its parts then keep their points as the file has them, and the bones that move each."""
    pos = geo.array("Vertices")
    pvi = geo.array("PolygonVertexIndex", np.int64)
    if pos is None or pvi is None or len(pos) < 3 or len(pvi) < 3:
        return []
    pos = pos[:len(pos) // 3 * 3].reshape(-1, 3)
    end = pvi < 0
    end[-1] = True
    vert = np.where(pvi < 0, ~pvi, pvi)
    corners = len(vert)
    ok = (vert >= 0) & (vert < len(pos))
    poly = np.concatenate([[0], np.cumsum(end)[:-1]])
    starts = np.concatenate([[0], np.flatnonzero(end)[:-1] + 1])
    sizes = np.diff(np.concatenate([starts, [corners]]))
    good = np.bincount(poly, ~ok, len(sizes)) == 0  # polygons whose corners are all real points
    vert = np.where(ok, vert, 0)

    tri, tri_poly = [], []
    for k in np.unique(sizes):
        if k < 3:
            continue  # edges
        which = np.flatnonzero((sizes == k) & good)
        if not len(which):
            continue
        c = starts[which, None] + np.arange(k)[None]
        f, corner = _triangulate(pos, vert[c])
        tri.append(c[f[:, None], corner])
        tri_poly.append(which[f])
    if not tri:
        return []
    tri, tri_poly = np.concatenate(tri), np.concatenate(tri_poly)

    normals = _layer(geo, "LayerElementNormal", "Normals", "NormalsIndex", 3, vert, poly, corners)
    uvs = _layer(geo, "LayerElementUV", "UV", "UVIndex", 2, vert, poly, corners)
    colors = _layer(geo, "LayerElementColor", "Colors", "ColorIndex", 4, vert, poly, corners)
    which_mat = np.zeros(len(sizes), np.int64)
    el = geo.get("LayerElementMaterial")
    if el is not None:
        mi = el.array("Materials", np.int64)
        if mi is not None and len(mi):
            if _text(el.value("MappingInformationType", "AllSame")) == "AllSame" or len(mi) < len(sizes):
                which_mat[:] = mi[0]
            else:
                which_mat = mi[:len(sizes)]

    a = world[:3, :3]
    p_world = pos @ a.T + world[:3, 3]
    if np.linalg.det(a) < 0:  # mirrored: keep the triangles facing out
        tri = tri[:, ::-1]
    smooth = local = None
    if normals is None:
        smooth = _smooth_normals(p_world, vert[tri].reshape(-1))
        if rig is not None:
            local = _smooth_normals(pos, vert[tri].reshape(-1))
    cof = np.stack([np.cross(a[1], a[2]), np.cross(a[2], a[0]), np.cross(a[0], a[1])])

    parts = []
    tri_mat = which_mat[tri_poly]
    for mk in np.unique(tri_mat):
        t = tri[tri_mat == mk].reshape(-1)
        key_mat = mats[mk] if 0 <= mk < len(mats) else None
        m, uvt = scene.material(key_mat, loose) if key_mat is not None else (
            scene.material(None, loose) if loose else (DEFAULT, None))
        cols = [vert[t]]
        if normals is not None:
            cols.append(normals[1][t])
        if uvs is not None and m.tex:
            cols.append(uvs[1][t])
        if colors is not None:
            cols.append(colors[1][t])
        _, first, idx = np.unique(np.stack(cols, 1), axis=0, return_index=True, return_inverse=True)
        c = t[first]
        v = vert[c]
        nrm = _unit(normals[0][normals[1][c]] @ cof.T) if normals is not None else smooth[v]
        uv = None
        if uvs is not None and m.tex:
            uv = uvs[0][uvs[1][c]].copy()
            if uvt is not None:
                uv = uv * uvt[0] + uvt[1]
            uv[:, 1] = 1.0 - uv[:, 1]  # FBX counts from the bottom of the picture
        col = None
        if colors is not None:
            cv = colors[0][colors[1][c]]
            col = (np.clip(np.nan_to_num(cv), 0, 1) * 255 + 0.5).astype(np.uint8)
        extra = None
        if rig is not None:
            extra = {"rest": pos[v], "rnrm": normals[0][normals[1][c]] if normals is not None else local[v]}
            if rig["skin"] is not None:
                extra["joints"], extra["weights"] = rig["skin"][0][v], rig["skin"][1][v]
        part = Part(p_world[v], idx.reshape(-1), nrm, uv, col, m, creased=normals is None and rig is None, extra=extra)
        part.rig = rig
        parts.append(part)
    return parts


# ---- animation -----------------------------------------------------------------------------
TICKS = 46186158000  # FBX time units in a second
MOST_BONES = 4  # bones that move one vertex; the weakest others are dropped
_CHANNELS = ("Lcl Translation", "Lcl Rotation", "Lcl Scaling")


def _matrix(node, name):
    a = node.array(name) if node is not None else None
    return a[:16].reshape(4, 4).T.copy() if a is not None and len(a) >= 16 else None  # stored by columns


def _bind(scene, key):
    """Where a Model was when its skin was bound: from the file's BindPose, else where it is."""
    for o in scene.objects.values():
        if o.name != "Pose":
            continue
        for pn in o.all("PoseNode"):
            if pn.value("Node") == key:
                m = _matrix(pn, "Matrix")
                if m is not None:
                    return m
    return scene.model_world(key)


def _skin(scene, gk, ncp, mesh_key):
    """The skeleton that bends a Geometry: (bone of each control point (n, MOST_BONES), their weights, the bones'
    Model ids, for each bone its matrix from the mesh's points to the bone's at rest), or None. The clusters' own
    Transform should be where the mesh was then, but some exporters write the bone's inverse there: the BindPose is
    the same in both kinds of file."""
    skin = next((d for d, _ in scene.children.get(gk, ()) if scene.kind(d) == "Deformer"
                 and _text(scene.objects[d].props[2] if len(scene.objects[d].props) > 2 else "") == "Skin"), None)
    if skin is None:
        return None
    mesh = _bind(scene, mesh_key)
    bones, offsets, cps, bs, ws = [], [], [], [], []
    for ck, _ in scene.children.get(skin, ()):
        cl = scene.objects.get(ck)
        if cl is None or cl.name != "Deformer":
            continue
        bone = next((b for b, _ in scene.children.get(ck, ()) if scene.kind(b) == "Model"), None)
        ix, w = cl.array("Indexes", np.int64), cl.array("Weights")
        link = _matrix(cl, "TransformLink")
        if bone is None or link is None:
            continue
        try:
            offsets.append(np.linalg.inv(link) @ mesh)
        except np.linalg.LinAlgError:
            continue
        bones.append(bone)
        if ix is not None and w is not None:
            n = min(len(ix), len(w))
            ok = (ix[:n] >= 0) & (ix[:n] < ncp) & np.isfinite(w[:n]) & (w[:n] > 0)
            cps.append(ix[:n][ok])
            ws.append(w[:n][ok])
            bs.append(np.full(ok.sum(), len(bones) - 1))
    if not bones:
        return None
    joints = np.full((ncp, MOST_BONES), len(bones), np.int32)  # one past the last: the mesh's own place
    weights = np.zeros((ncp, MOST_BONES), np.float32)
    if cps:
        cp, b, w = np.concatenate(cps), np.concatenate(bs), np.concatenate(ws)
        order = np.lexsort((-w, cp))
        cp, b, w = cp[order], b[order], w[order]
        first = np.searchsorted(cp, cp)  # where each control point's list starts
        rank = np.arange(len(cp)) - first
        keep = rank < MOST_BONES
        joints[cp[keep], rank[keep]] = b[keep]
        weights[cp[keep], rank[keep]] = w[keep]
    total = weights.sum(1, keepdims=True)
    weights = np.where(total > 1e-6, weights / np.maximum(total, 1e-6), 0.0).astype(np.float32)
    weights[total[:, 0] <= 1e-6, 0] = 1.0  # in no bone's grip: it goes with the mesh
    return joints, weights, bones, np.stack(offsets)


class Animation:
    """The takes in a file (clips), and what they move. pose(model, clip, seconds) puts the model in that pose."""

    def __init__(self, scene, unit):
        self.scene, self.unit = scene, unit
        self.clips = []  # (name, seconds long, {Model id: {channel: [(key times in s, values, steps), ...] x3}})
        self.rigs = []
        self.parts = []
        self.static = {}  # Model id -> its properties, read once
        for sk, so in scene.objects.items():
            if so.name != "AnimationStack":
                continue
            moves, lo, hi = {}, np.inf, -np.inf
            layer = next((k for k, _ in scene.children.get(sk, ()) if scene.kind(k) == "AnimationLayer"), None)
            for cn, _ in scene.children.get(layer, ()) if layer is not None else ():
                if scene.kind(cn) != "AnimationCurveNode":
                    continue
                target = next(((p, prop) for p, prop in scene.parents.get(cn, ())
                               if prop in _CHANNELS and scene.kind(p) == "Model"), None)
                if target is None:
                    continue
                dflt = _props(scene.objects[cn])
                axes = []
                for axis in "XYZ":
                    ck = next((c for c, prop in scene.children.get(cn, ()) if prop == "d|" + axis and scene.kind(c) == "AnimationCurve"), None)
                    cv = scene.objects.get(ck)
                    t, v = (cv.array("KeyTime", np.float64), cv.array("KeyValueFloat")) if cv is not None else (None, None)
                    if t is None or v is None or not len(t) or len(t) != len(v):
                        axes.append(_num(dflt, "d|" + axis, None))
                        continue
                    flags = cv.array("KeyAttrFlags", np.int64)
                    counts = cv.array("KeyAttrRefCount", np.int64)
                    step = None
                    if flags is not None and counts is not None and len(flags) == len(counts) and counts.sum() >= len(t):
                        step = (np.repeat(flags, np.clip(counts, 0, None))[:len(t)] & 0x02) != 0  # constant: no change until the next key
                        step = step if step.any() else None
                    lo, hi = min(lo, t[0]), max(hi, t[-1])
                    axes.append((t / TICKS, v.astype(np.float64), step))
                if any(isinstance(a, tuple) for a in axes):
                    moves.setdefault(target[0], {})[target[1]] = axes
            if moves:
                start = lo / TICKS if np.isfinite(lo) else 0.0
                for m in moves.values():
                    for axes in m.values():
                        for i, a in enumerate(axes):
                            if isinstance(a, tuple):
                                axes[i] = (a[0] - start, a[1], a[2])
                name = _short(so.props[1] if len(so.props) > 1 else so.props[0]) or "Take %d" % (len(self.clips) + 1)
                self.clips.append((name, max((hi - lo) / TICKS, 1e-3), moves))

    def moving(self):
        """The Models that move in any clip, with all that hang on them."""
        if not hasattr(self, "_moving"):
            keys = set(k for _, _, moves in self.clips for k in moves)
            out = set()
            for k in [k for k, o in self.scene.objects.items() if o.name == "Model"]:
                seen, at = set(), k
                while at is not None and at not in seen:
                    if at in keys:
                        out.add(k)
                        break
                    seen.add(at)
                    at = next((p for p, _ in self.scene.parents.get(at, ()) if self.scene.kind(p) == "Model"), None)
            self._moving = out
        return self._moving

    def rig(self, model_key, geometric, skin):
        """How one mesh moves -> the rig for _mesh_parts, or None if it stands still."""
        if skin is None and model_key not in self.moving():
            return None
        r = {"node": model_key, "geo": geometric, "skin": skin}
        self.rigs.append(r)
        return r

    def _local(self, key, moves, t):
        p = self.static.get(key)
        if p is None:
            p = self.static[key] = _props(self.scene.objects.get(key))
        m = moves.get(key)
        if m:
            p = dict(p)
            for ch, axes in m.items():
                have = _vec(p, ch, (1, 1, 1) if ch == "Lcl Scaling" else (0, 0, 0))
                for i, a in enumerate(axes):
                    if isinstance(a, tuple):
                        times, vals, step = a
                        if step is not None:
                            k = np.clip(np.searchsorted(times, t, "right") - 1, 0, len(vals) - 1)
                            if step[k]:
                                have[i] = vals[k]
                                continue
                        have[i] = np.interp(t, times, vals)
                    elif a is not None:
                        have[i] = a
                p[ch] = list(have)
        return _local(p)

    def pose(self, model, clip, t):
        """Moves the parts that move into their place at t seconds into the clip, looping."""
        name, length, moves = self.clips[clip % len(self.clips)]
        t = t % length
        sc, worlds = self.scene, {}

        def world(key, depth=0):
            if key in worlds:
                return worlds[key]
            up = next((p for p, _ in sc.parents.get(key, ()) if sc.kind(p) == "Model"), None) if depth < 256 else None
            w = (world(up, depth + 1) if up is not None else np.eye(4)) @ self._local(key, moves, t)
            worlds[key] = w
            return w

        mid = np.asarray(model.center, float)
        for p in self.parts:
            r = p.rig
            rest, rn = p.extra["rest"], p.extra["rnrm"]
            own = self.unit @ (world(r["node"]) if r["node"] is not None else np.eye(4)) @ r["geo"]
            if r["skin"] is None:
                a = own[:3, :3]
                pos = rest @ a.T + own[:3, 3]
                nrm = rn @ np.stack([np.cross(a[1], a[2]), np.cross(a[2], a[0]), np.cross(a[0], a[1])]).T
            else:
                _, _, bones, offsets = r["skin"]
                mats = np.concatenate([np.stack([self.unit @ world(b) for b in bones]) @ offsets, own[None]])[:, :3, :]
                j, w = p.extra["joints"], p.extra["weights"]
                blend = np.einsum("nk,nkij->nij", w, mats[j])
                pos = np.einsum("nij,nj->ni", blend[:, :, :3], rest) + blend[:, :, 3]
                nrm = np.einsum("nij,nj->ni", blend[:, :, :3], rn)
            p.pos[:len(pos)] = np.nan_to_num(pos - mid, posinf=0.0, neginf=0.0)  # a damaged take: no holes in the GPU's data
            if p.nrm is not None:
                p.nrm[:len(nrm)] = _unit(np.nan_to_num(nrm))
        model.posed += 1

    def fit(self, model, samples=12):
        """Measure the model over all its clips, so that it fits the screen however it moves, and start at the first pose."""
        old = np.asarray(model.center, float)
        lo, hi, pts = np.full(3, np.inf), np.full(3, -np.inf), []
        still = [p for p in model.parts if p not in self.parts]
        for p in still:
            used = p.pos if p.points else p.pos[p.idx]
            lo, hi = np.minimum(lo, used.min(0) + old), np.maximum(hi, used.max(0) + old)
            pts.append(used[::max(1, len(used) // 2000)] + old)
        for c, (_, length, _) in enumerate(self.clips[:16]):
            for k in range(samples):
                self.pose(model, c, length * k / samples)
                for p in self.parts:
                    lo, hi = np.minimum(lo, p.pos.min(0) + old), np.maximum(hi, p.pos.max(0) + old)
                    pts.append(p.pos[::max(1, len(p.pos) // 500)] + old)
        mid = (lo + hi) / 2.0
        shift = (old - mid).astype(np.float32)
        for p in still:
            p.pos += shift
            p.center = p.center + shift
        pts = np.concatenate(pts) - mid
        model.center, model.box = mid, np.maximum((hi - lo) / 2.0, 1e-6)
        r = float(np.sqrt((pts ** 2).sum(1).max()))
        model.radius = r if np.isfinite(r) and r > 0.0 else 1.0
        model.sample = model.sample + shift
        self.pose(model, 0, 0.0)
        for p in self.parts:
            p.center = (p.pos.min(0) + p.pos.max(0)) / 2.0


def load_fbx(path, status):
    with open(path, "rb") as f:
        data = f.read()
    status("reading the model…")
    if data[:21] == BINARY:
        root, version = _read_binary(memoryview(data))
    elif b"FBX" in data[:4096] or b"Objects:" in data:
        root, version = _read_text(data)
    else:
        raise ModelError("it isn't an FBX file")
    del data
    notes = []
    scene = _Scene(root, path, notes)
    gs = _props(root.get("GlobalSettings"))
    axis, sign = int(_num(gs, "UpAxis", 1)), _num(gs, "UpAxisSign", 1)
    up = {1: "y", 2: "z"}.get(axis, "y")
    if sign < 0 and axis in (1, 2):
        up = "-" + up
    unit = _num(gs, "UnitScaleFactor", 1.0) / 100.0  # FBX counts in centimetres times this: in metres, as glTF
    unit = np.diag([unit] * 3 + [1.0]) if np.isfinite(unit) and unit > 0 else np.eye(4)

    status("building the model…")
    parts, done = [], 0
    anim = Animation(scene, unit)
    if not anim.clips:
        anim = None
    geos = [k for k, o in scene.objects.items() if o.name in ("Geometry",) or isinstance(k, tuple)]
    if any(_text(o.props[2] if len(o.props) > 2 else "") in ("NurbsCurve", "Nurbs", "NurbsSurface", "Line")
           for o in scene.objects.values() if o.name == "Geometry"):
        notes.append("its curves and NURBS aren't shown")
    for gk in geos:
        geo = scene.objects[gk]
        if geo.get("PolygonVertexIndex") is None:
            continue
        owners = [p for p, _ in scene.parents.get(gk, ()) if scene.kind(p) == "Model"]
        if isinstance(gk, tuple):
            owners = [gk[1]]
        for mk in owners or [None]:
            if done % 20 == 0:
                status("building the model %d%%…" % (100 * done // max(len(geos), 1)))
            done += 1
            rig = None
            if mk is None:
                world, mats, loose = unit, [], []
            else:
                g = _geometric(_props(scene.objects[mk]))
                world = unit @ scene.model_world(mk) @ g
                kids = scene.children.get(mk, ())
                mats = [c for c, _ in kids if scene.kind(c) == "Material"]
                loose = [c for c, _ in kids if scene.kind(c) == "Texture"]
                if anim is not None:
                    v = geo.array("Vertices")
                    rig = anim.rig(mk, g, _skin(scene, gk, len(v) // 3 if v is not None else 0, mk))
            parts += _mesh_parts(scene, geo, world, mats, loose, rig)
    if not parts:
        raise ModelError("there is nothing to show in it: no meshes" + (" (FBX %d is too old)" % version if version < 6000 else ""))
    model = Model(path, parts, up, notes)
    if anim is not None and anim.rigs:
        anim.parts = [p for p in model.parts if getattr(p, "rig", None) is not None and p.extra and not p.points]
    if anim is not None and anim.parts:
        model.animation, model.kind = anim, "animated"
        status("measuring the animation…")
        anim.fit(model)
    elif any(o.name == "AnimationCurve" for o in scene.objects.values()):
        model.notes.append("its animations can't be played")
    return model
