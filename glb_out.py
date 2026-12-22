"""
Writing a scene as GLB (binary glTF 2.0), the 3D format most other programs read: the models where they stand, pictures as flat
cards, the light, and a camera that sees it as the viewer does.

write(path, items, light, camera): items are Solid and Card; all places are in the world's units.
"""

import json
import math
import os
import struct

import cv2
import numpy as np


class Solid:
    """A model3d.Model with its middle at at, turned by up and enlarged by size."""

    def __init__(self, name, model, up, size, at, opacity=1.0):
        self.name, self.model, self.up, self.size, self.at, self.opacity = name, model, up, size, at, opacity
        if getattr(model, "animation", None) is not None:  # saved as it stands now: the graphics card has the pose
            model.animation.bake(model)


class Card:
    """A picture. corners: (4, 3), left top, right top, right bottom, left bottom. pixels(): RGB uint8, called while writing."""

    def __init__(self, name, corners, pixels, opacity=1.0):
        self.name, self.corners, self.pixels, self.opacity = name, np.asarray(corners, float), pixels, opacity


_WRAPS = {"clamp": 33071, "mirror": 33648, "repeat": 10497}


def quaternion(m):
    """(x, y, z, w) of a rotation."""
    m = np.asarray(m, float)
    k = np.array([[m[0, 0] - m[1, 1] - m[2, 2], 0, 0, 0],
                  [m[0, 1] + m[1, 0], m[1, 1] - m[0, 0] - m[2, 2], 0, 0],
                  [m[0, 2] + m[2, 0], m[1, 2] + m[2, 1], m[2, 2] - m[0, 0] - m[1, 1], 0],
                  [m[2, 1] - m[1, 2], m[0, 2] - m[2, 0], m[1, 0] - m[0, 1], m[0, 0] + m[1, 1] + m[2, 2]]]) / 3.0
    q = np.linalg.eigh(k)[1][:, -1]  # it reads the lower half; the largest eigenvalue's vector
    return [float(v) for v in (q if q[3] >= 0 else -q)]


class _Writer:
    def __init__(self):
        self.j = {"asset": {"version": "2.0", "generator": "LeiaSR Viewer"}, "scene": 0, "scenes": [{"nodes": []}], "nodes": []}
        self.blocks, self.size = [], 0
        self.textures, self.materials, self.samplers = {}, {}, {}

    def add(self, name, v):
        self.j.setdefault(name, []).append(v)
        return len(self.j[name]) - 1

    def use(self, ext):
        if ext not in self.j.setdefault("extensionsUsed", []):
            self.j["extensionsUsed"].append(ext)

    def node(self, **kw):
        self.j["scenes"][0]["nodes"].append(self.add("nodes", kw))

    def view(self, data, target=None):
        data = memoryview(data).cast("B")
        v = {"buffer": 0, "byteOffset": self.size, "byteLength": len(data)}
        if target:
            v["target"] = target
        pad = -len(data) % 4
        self.blocks += [data, b"\0" * pad]
        self.size += len(data) + pad
        if self.size > 0xFFF00000:
            raise ValueError("the scene is bigger than the 4 GB a GLB file can hold")
        return self.add("bufferViews", v)

    def accessor(self, a, kind, code, index=False, normalized=False, span=False):
        a = np.ascontiguousarray(a)
        out = {"bufferView": self.view(a, 34963 if index else 34962), "componentType": code, "count": len(a), "type": kind}
        if normalized:
            out["normalized"] = True
        if span:
            out["min"], out["max"] = ([float(v) for v in f(0)] for f in (a.min, a.max))
        return self.add("accessors", out)

    def image(self, pixels, photo):
        """pixels: RGB or RGBA. photo: it may lose a little."""
        n = pixels.shape[2]
        if n == 4 and (pixels[..., 3] == 255).all():
            pixels, n = pixels[..., :3], 3
        photo = photo and n == 3
        pixels = cv2.cvtColor(np.ascontiguousarray(pixels), cv2.COLOR_RGBA2BGRA if n == 4 else cv2.COLOR_RGB2BGR)
        ok, data = cv2.imencode(".jpg" if photo else ".png", pixels,
                                [cv2.IMWRITE_JPEG_QUALITY, 95] if photo else [cv2.IMWRITE_PNG_COMPRESSION, 3])
        if not ok:
            raise ValueError("a texture can't be written")
        return self.add("images", {"bufferView": self.view(data.tobytes()), "mimeType": "image/jpeg" if photo else "image/png"})

    def texture(self, image, wrap=("clamp", "clamp")):
        if wrap not in self.samplers:
            self.samplers[wrap] = self.add("samplers", {"magFilter": 9729, "minFilter": 9987, "wrapS": _WRAPS.get(wrap[0], 10497),
                                                        "wrapT": _WRAPS.get(wrap[1], 10497)})
        return self.add("textures", {"source": image, "sampler": self.samplers[wrap]})

    def material(self, m, opacity, textured):
        key = id(m), opacity, textured
        if key in self.materials:
            return self.materials[key]
        pbr = {"baseColorFactor": [min(1.0, max(0.0, float(c))) for c in (*m.base[:3], m.base[3] * opacity)],
               "metallicFactor": min(1.0, max(0.0, m.metal)), "roughnessFactor": min(1.0, max(0.0, m.rough))}
        out = {"name": m.name or "material", "pbrMetallicRoughness": pbr, "doubleSided": True}
        for k, t in m.tex.items() if textured else ():
            if id(t) not in self.textures:
                self.textures[id(t)] = self.texture(self.image(t.pixels, t.srgb), tuple(t.wrap))
            info = {"index": self.textures[id(t)]}
            if k == "base":
                pbr["baseColorTexture"] = info
            elif k == "mr":
                pbr["metallicRoughnessTexture"] = info
            elif k == "normal":
                out["normalTexture"] = dict(info, scale=float(m.normal_scale))
            elif k == "ao":
                out["occlusionTexture"] = info
            elif k == "emissive":
                out["emissiveTexture"] = info
        glow = [max(0.0, float(c)) for c in m.emissive]
        if any(glow):
            most = max(1.0, *glow)
            out["emissiveFactor"] = [c / most for c in glow]
            if most > 1.0:
                out["extensions"] = {"KHR_materials_emissive_strength": {"emissiveStrength": most}}
                self.use("KHR_materials_emissive_strength")
        if m.alpha == "blend" or opacity < 1.0:
            out["alphaMode"] = "BLEND"
        elif m.alpha == "mask":
            out["alphaMode"], out["alphaCutoff"] = "MASK", float(m.cutoff)
        if m.unlit:
            out.setdefault("extensions", {})["KHR_materials_unlit"] = {}
            self.use("KHR_materials_unlit")
        self.materials[key] = self.add("materials", out)
        return self.materials[key]

    def solid(self, s):
        prims = []
        for p in s.model.parts:
            at = {"POSITION": self.accessor(p.pos.astype("<f4", copy=False), "VEC3", 5126, span=True)}
            if p.nrm is not None:
                n = np.nan_to_num(p.nrm.astype("<f4"))
                far = np.linalg.norm(n, axis=1, keepdims=True)
                at["NORMAL"] = self.accessor(np.where(far > 1e-6, n / np.maximum(far, 1e-6), np.float32([0, 1, 0])).astype("<f4"), "VEC3", 5126)
            if p.uv is not None:
                a, b, c, d, x, y = p.mat.uv  # moved for good: not every program knows the extension for it
                at["TEXCOORD_0"] = self.accessor((p.uv @ np.array([[a, b], [c, d]]) + (x, y)).astype("<f4"), "VEC2", 5126)
            if p.col is not None:  # glTF wants them linear
                c = p.col.astype(np.float32) / 255.0
                c[:, :3] = np.where(c[:, :3] <= 0.04045, c[:, :3] / 12.92, ((c[:, :3] + 0.055) / 1.055) ** 2.4)
                if c.shape[1] == 3:
                    c = np.concatenate([c, np.ones((len(c), 1), np.float32)], 1)
                at["COLOR_0"] = self.accessor(np.round(c * 65535).astype("<u2"), "VEC4", 5123, normalized=True)
            out = {"attributes": at, "material": self.material(p.mat, s.opacity, p.uv is not None)}
            if p.points:
                out["mode"] = 0
            else:
                out["indices"] = self.accessor(p.idx.astype("<u4", copy=False).reshape(-1), "SCALAR", 5125, index=True)
            prims.append(out)
        mesh = self.add("meshes", {"name": s.name, "primitives": prims})
        self.node(name=s.name, mesh=mesh, translation=[float(v) for v in s.at], rotation=quaternion(s.up), scale=[float(s.size)] * 3)

    def card(self, c):
        mid = c.corners.mean(0)
        n = np.cross(c.corners[3] - c.corners[0], c.corners[1] - c.corners[0])
        n /= max(float(np.linalg.norm(n)), 1e-30)
        at = {"POSITION": self.accessor((c.corners - mid).astype("<f4"), "VEC3", 5126, span=True),
              "NORMAL": self.accessor(np.tile(n, (4, 1)).astype("<f4"), "VEC3", 5126),
              "TEXCOORD_0": self.accessor(np.array([[0, 0], [1, 0], [1, 1], [0, 1]], "<f4"), "VEC2", 5126)}
        m = {"name": c.name, "doubleSided": True, "extensions": {"KHR_materials_unlit": {}}, "pbrMetallicRoughness": {
            "baseColorFactor": [1, 1, 1, c.opacity], "metallicFactor": 0, "roughnessFactor": 1,
            "baseColorTexture": {"index": self.texture(self.image(c.pixels(), True))}}}
        if c.opacity < 1.0:
            m["alphaMode"] = "BLEND"
        self.use("KHR_materials_unlit")
        mesh = self.add("meshes", {"name": c.name, "primitives": [{
            "attributes": at, "material": self.add("materials", m),
            "indices": self.accessor(np.array([0, 3, 2, 0, 2, 1], "<u4"), "SCALAR", 5125, index=True)}]})
        self.node(name=c.name, mesh=mesh, translation=[float(v) for v in mid])


def write(path, items, light=None, camera=None, progress=lambda part: None, stop=lambda: False):
    """light: (towards it, RGB strength), or of a lamp (None, RGB strength at that distance, where it is, distance). camera: (where, its rotation, height of the view in radians, width / height, how far
    it has to see)."""
    w = _Writer()
    for i, it in enumerate(items):
        if stop():
            raise InterruptedError("saving was stopped")
        progress(0.8 * i / len(items))
        (w.solid if isinstance(it, Solid) else w.card)(it)
    if light is not None and light[0] is None:
        _, color, at, reach = light
        most = max(float(np.max(color)), 1e-6)
        w.use("KHR_lights_punctual")
        w.j["extensions"] = {"KHR_lights_punctual": {"lights": [{"name": "Lamp", "type": "point", "color": [
            float(c / most) for c in color], "intensity": math.pi * most * float(reach) ** 2}]}}
        w.node(name="Lamp", translation=[float(v) for v in at], extensions={"KHR_lights_punctual": {"light": 0}})
    elif light is not None:
        way, color = np.asarray(light[0], float), np.asarray(light[1], float)
        side = np.cross((0.0, 1.0, 0.0) if abs(way[1]) < 0.99 else (0.0, 0.0, 1.0), way)
        side /= np.linalg.norm(side)
        most = max(float(color.max()), 1e-6)
        w.use("KHR_lights_punctual")
        w.j["extensions"] = {"KHR_lights_punctual": {"lights": [{
            "name": "Light", "type": "directional", "color": [float(c / most) for c in color], "intensity": math.pi * most}]}}
        w.node(name="Light", rotation=quaternion(np.stack([side, np.cross(way, side), way], 1)),
               extensions={"KHR_lights_punctual": {"light": 0}})
    if camera is not None:
        at, turn, high, aspect, far = camera
        w.add("cameras", {"name": "View", "type": "perspective", "perspective": {
            "yfov": float(high), "aspectRatio": float(aspect), "znear": float(far) * 1e-4, "zfar": float(far)}})
        w.node(name="View", camera=0, translation=[float(v) for v in at], rotation=quaternion(turn))
    w.j["buffers"] = [{"byteLength": w.size}]
    text = json.dumps(w.j, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    text += b" " * (-len(text) % 4)
    total = 12 + 8 + len(text) + 8 + w.size
    if total > 0xFFFFFFFF:
        raise ValueError("the scene is bigger than the 4 GB a GLB file can hold")
    part, done = path + ".part", 0
    try:
        with open(part, "wb") as f:
            f.write(struct.pack("<4sII", b"glTF", 2, total) + struct.pack("<I4s", len(text), b"JSON") + text)
            f.write(struct.pack("<I4s", w.size, b"BIN\0"))
            for b in w.blocks:
                if stop():
                    raise InterruptedError("saving was stopped")
                f.write(b)
                done += len(b)
                progress(0.8 + 0.2 * done / max(1, w.size))
        os.replace(part, path)
    finally:
        if os.path.exists(part):
            os.remove(part)
