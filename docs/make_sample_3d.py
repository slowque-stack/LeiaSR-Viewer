"""
Makes the samples for the README's 3D model and panorama pictures (original, so they can be shown there):
sample_model.obj, the still life of make_sample.py as a 3D model, and sample_360.jpg, a ray-traced village as
an equirectangular panorama. capture_3d.py calls this; by hand:

    .venv\\Scripts\\python docs\\make_sample_3d.py FOLDER
"""

import os
import sys

import numpy as np
from PIL import Image

COLOURS = {"light": (0.78, 0.74, 0.68), "dark": (0.35, 0.33, 0.31), "red": (0.86, 0.25, 0.20),
           "blue": (0.20, 0.45, 0.85), "yellow": (0.95, 0.75, 0.20), "green": (0.30, 0.75, 0.45),
           "grey": (0.80, 0.80, 0.84)}


def still_life():
    """Four balls and a block on a checkered board: [(colour, points, normals, faces)], faces of 4 corners."""
    meshes = []

    def mesh(colour, points, normals, faces):
        meshes.append((colour, np.array(points), np.array(normals), np.array(faces)))

    def box(colour, lo, hi):
        lo, hi = np.array(lo, float), np.array(hi, float)
        points, normals, faces = [], [], []
        for axis in range(3):
            a, b = (axis + 1) % 3, (axis + 2) % 3
            for side in (0, 1):
                corners = [(0, 0), (1, 0), (1, 1), (0, 1)] if side else [(0, 0), (0, 1), (1, 1), (1, 0)]
                faces.append([len(points) + i for i in range(4)])
                for s, t in corners:
                    p = np.zeros(3)
                    p[axis], p[a], p[b] = (lo, hi)[side][axis], (lo, hi)[s][a], (lo, hi)[t][b]
                    n = np.zeros(3)
                    n[axis] = 2 * side - 1
                    points.append(p)
                    normals.append(n)
        mesh(colour, points, normals, faces)

    def ball(colour, centre, r, n=48):
        lat, lon = np.meshgrid(np.linspace(0, np.pi, n + 1), np.linspace(0, 2 * np.pi, 2 * n + 1), indexing="ij")
        d = np.stack([np.sin(lat) * np.sin(lon), np.cos(lat), np.sin(lat) * np.cos(lon)], -1).reshape(-1, 3)
        w = 2 * n + 1
        mesh(colour, d * r + centre, d, [(i * w + j, (i + 1) * w + j, (i + 1) * w + j + 1, i * w + j + 1)
                                         for i in range(n) for j in range(2 * n)])

    for i in range(6):
        for j in range(6):
            box("light" if (i + j) % 2 else "dark", (i - 3, -0.2, j - 3), (i - 2, 0.0, j - 2))
    ball("red", (-1.55, 0.6, 0.3), 0.6)
    ball("blue", (0.1, 0.95, -1.2), 0.95)
    ball("yellow", (1.45, 0.45, 1.3), 0.45)
    ball("green", (-0.35, 0.35, 1.7), 0.35)
    box("grey", (1.4, 0.0, -1.6), (2.4, 1.0, -0.6))
    return meshes


def make_model(folder, name="sample_model"):
    """The still life as an OBJ file with its colours in an MTL file."""
    out, count = ["mtllib %s.mtl" % name], 0
    for colour, points, normals, faces in still_life():
        out.append("usemtl " + colour)
        out.extend("v %.4f %.4f %.4f" % tuple(p) for p in points)
        out.extend("vn %.4f %.4f %.4f" % tuple(n) for n in normals)
        out.extend("f " + " ".join("%d//%d" % (i, i) for i in f) for f in faces + count + 1)
        count += len(points)
    with open(os.path.join(folder, name + ".mtl"), "w") as f:
        for colour, c in COLOURS.items():
            f.write("newmtl %s\nKd %.3f %.3f %.3f\nKs 0.3 0.3 0.3\nNs 80\n" % ((colour,) + c))
    path = os.path.join(folder, name + ".obj")
    with open(path, "w") as f:
        f.write("\n".join(out) + "\n")
    return path


def village():
    """(boxes: lo, hi, colour), (cylinders: x, z, radius, height, colour), (balls: centre, radius, colour)"""
    rng = np.random.default_rng(7)
    boxes, posts, balls = [], [], []
    walls = [(0.86, 0.36, 0.28), (0.95, 0.78, 0.35), (0.35, 0.58, 0.85), (0.93, 0.90, 0.84), (0.55, 0.75, 0.62),
             (0.90, 0.58, 0.40)]
    for i in range(12):
        a = 2 * np.pi * (i + 0.5) / 12
        d, w, h = 10.5 + rng.uniform(-1, 1.5), rng.uniform(1.3, 1.9), rng.uniform(3.0, 8.5)
        x, z = d * np.sin(a), -d * np.cos(a)
        boxes.append(((x - w, 0, z - w), (x + w, h, z + w), walls[i % 6]))
        boxes.append(((x - w - 0.2, h, z - w - 0.2), (x + w + 0.2, h + 0.3, z + w + 0.2), (0.42, 0.30, 0.27)))
    for i in range(14):
        a = 2 * np.pi * (i + rng.uniform(-0.2, 0.2)) / 14
        d, h = rng.uniform(5.0, 7.0), rng.uniform(1.3, 2.1)
        x, z = d * np.sin(a), -d * np.cos(a)
        posts.append((x, z, 0.13, h, (0.42, 0.29, 0.19)))
        g = rng.uniform(0.8, 1.15)
        for dx, dy, dz, r in ((0, 0.45, 0, 0.8), (0.4, 0.1, 0.25, 0.55), (-0.4, 0.15, -0.2, 0.6)):
            balls.append(((x + dx, h + dy, z + dz), r, (0.22 * g, 0.52 * g, 0.20 * g)))
    return boxes, posts, balls


def _in_reach(o, d, scene):
    """The things in the scene that some of these rays may hit: those whose bounding sphere meets the cone that
    holds all the rays."""
    if not len(o):
        return [], [], []
    start = (o.min(0) + o.max(0)) / 2
    loose = np.linalg.norm(o - start, axis=1).max()
    way = d.mean(0)
    way = way / max(np.linalg.norm(way), 1e-9)
    spread = np.arccos(np.clip((d @ way).min(), -1, 1))

    def near(centre, radius):
        v = np.array(centre) - start
        far = np.linalg.norm(v)
        if far <= radius + loose:
            return True
        return np.arccos(np.clip(v @ way / far, -1, 1)) <= spread + np.arcsin((radius + loose) / far) + 1e-3
    boxes, posts, balls = scene
    return ([b for b in boxes if near((np.array(b[0]) + b[1]) / 2, np.linalg.norm(np.array(b[1]) - b[0]) / 2)],
            [q for q in posts if near((q[0], q[3] / 2, q[1]), np.hypot(q[2], q[3] / 2))],
            [b for b in balls if near(b[0], b[1])])


def _trace(o, d, village):
    """Nearest hit of the rays o + t * d: (t, normal, colour); t = inf for the sky."""
    boxes, posts, balls = _in_reach(o, d, village)
    n, c = np.zeros_like(d), np.zeros_like(d)
    with np.errstate(divide="ignore", invalid="ignore"):
        inv = 1.0 / d
        t = -o[:, 1] * inv[:, 1]
        hit = (t > 1e-3) & np.isfinite(t)
        t = np.where(hit, t, np.inf).astype(np.float32)
        p = o + d * np.where(hit, t, 0)[:, None]
        r = np.hypot(p[:, 0], p[:, 2])
        lawn = np.where(((np.floor(p[:, 0]) + np.floor(p[:, 2])) % 2)[:, None] > 0, (0.45, 0.66, 0.30), (0.39, 0.60, 0.27))
        paved = np.where(((np.floor(p[:, 0] * 2) + np.floor(p[:, 2] * 2)) % 2)[:, None] > 0,
                         (0.80, 0.75, 0.66), (0.66, 0.61, 0.54))
        road = (r < 2.5) | (np.abs(p[:, 0]) < 0.7) | (np.abs(p[:, 2]) < 0.7)
        c[hit] = np.where(road[:, None], paved, lawn)[hit]
        n[hit] = (0, 1, 0)
        for lo, hi, col in boxes:
            lo, hi = np.array(lo, np.float32), np.array(hi, np.float32)
            a, b = (lo - o) * inv, (hi - o) * inv
            near = np.minimum(a, b)
            tn, tx = near.max(-1), np.maximum(a, b).min(-1)
            h = np.nonzero((tn < tx) & (tn > 1e-3) & (tn < t))[0]
            if len(h):
                t[h] = tn[h]
                axis = near[h].argmax(-1)
                n[h] = 0
                n[h, axis] = -np.sign(d[h, axis])
                q = o[h] + d[h] * tn[h, None]
                along = np.where(axis == 0, q[:, 2] - lo[2], q[:, 0] - lo[0]) / (hi[0] - lo[0]) * 3 % 1
                window = (axis != 1) & (np.abs(along - 0.5) < 0.24) & (np.abs(q[:, 1] % 1.2 - 0.65) < 0.33) & \
                    (hi[1] - lo[1] > 1) & (q[:, 1] < hi[1] - 0.2)
                c[h] = np.where(window[:, None], (0.20, 0.27, 0.36), col)
        for x, z, rad, top, col in posts:
            ox, oz = o[:, 0] - x, o[:, 2] - z
            a = d[:, 0] ** 2 + d[:, 2] ** 2
            b = ox * d[:, 0] + oz * d[:, 2]
            disc = b * b - a * (ox * ox + oz * oz - rad * rad)
            ts = (-b - np.sqrt(np.maximum(disc, 0))) / a
            y = o[:, 1] + d[:, 1] * ts
            h = np.nonzero((disc > 0) & (ts > 1e-3) & (ts < t) & (y > 0) & (y < top))[0]
            t[h] = ts[h]
            n[h] = np.stack([ox[h] + d[h, 0] * ts[h], 0 * ts[h], oz[h] + d[h, 2] * ts[h]], -1) / rad
            c[h] = col
        for cen, rad, col in balls:
            oc = o - np.array(cen, np.float32)
            b = (oc * d).sum(-1)
            disc = b * b - ((oc * oc).sum(-1) - rad * rad)
            ts = -b - np.sqrt(np.maximum(disc, 0))
            h = np.nonzero((disc > 0) & (ts > 1e-3) & (ts < t))[0]
            t[h] = ts[h]
            n[h] = (oc[h] + d[h] * ts[h, None]) / rad
            c[h] = col
    return t, n, c


def shade(o, d, scene):
    """What the rays o + t * d see: (colour 0 to 1, t, normal); t = inf for the sky."""
    sun = np.array([-0.55, 0.75, -0.35], np.float32)
    sun /= np.linalg.norm(sun)
    t, n, c = _trace(o, d, scene)
    up = np.clip(d[:, 1:2], 0, 1) ** 0.6
    out = (1 - up) * np.array([0.86, 0.92, 0.97]) + up * np.array([0.25, 0.50, 0.86])
    puff = sum(np.sin(d @ np.array(k) + s) / (i + 2) for i, (k, s) in enumerate(
        (((5, 9, 3), 1), ((-7, 11, 6), 2), ((13, 8, -11), 0), ((-19, 14, 17), 4), ((31, 22, 25), 1))))
    cloud = np.clip(puff * 1.3 - 0.25, 0, 1)[:, None] * np.clip(d[:, 1:2] * 5 - 0.3, 0, 1) * 0.85
    out = out * (1 - cloud) + cloud
    hit = np.nonzero(np.isfinite(t))[0]
    p = o[hit] + d[hit] * t[hit, None] + n[hit] * 2e-3
    light = np.zeros(len(hit))
    lit = np.nonzero((n[hit] * sun).sum(-1) > 0)[0]
    blocked = np.isfinite(_trace(p[lit], np.broadcast_to(sun, (len(lit), 3)).copy(), scene)[0])
    light[lit] = (n[hit] * sun).sum(-1)[lit] * ~blocked
    colour = c[hit] * (0.42 + 0.12 * n[hit, 1:2] + 0.68 * light[:, None])
    haze = (1 - np.exp(-np.maximum(t[hit] - 12, 0) * 0.02))[:, None]
    out[hit] = colour * (1 - haze) + np.array([0.86, 0.92, 0.97]) * haze
    return np.clip(out, 0, 1) ** (1 / 1.1), t, n


def render(rays, width, height, fine=2):
    """A picture with fine x fine rays in each pixel. rays(x, y) takes flat arrays of places in the picture, 0 to 1
    from the left and the top, and gives where the rays start and where they go (unit length)."""
    scene, tile = village(), 48  # in small tiles, which see only a few things each
    out = np.empty((height, width, 3), np.uint8)
    for top in range(0, height, tile):
        for left in range(0, width, tile):
            h, w = min(tile, height - top), min(tile, width - left)
            ys = (np.arange(top * fine, (top + h) * fine) + 0.5) / (height * fine)
            xs = (np.arange(left * fine, (left + w) * fine) + 0.5) / (width * fine)
            v, u = (a.ravel() for a in np.meshgrid(ys, xs, indexing="ij"))
            o, d = (a.astype(np.float32) for a in rays(u, v))
            c = shade(o, d, scene)[0].reshape(h, fine, w, fine, 3).mean((1, 3))
            out[top:top + h, left:left + w] = c * 255 + 0.5
    return out


def sphere_rays(x, y, span=360.0, eye=0.0, at=(0.0, 1.7, 0.0)):
    """Rays of an equirectangular panorama, span degrees wide. eye: metres to the right of the middle between the
    eyes, whichever way you look; none straight up and down."""
    lon, lat = np.radians((x - 0.5) * span), (0.5 - y) * np.pi
    d = np.stack([np.cos(lat) * np.sin(lon), np.sin(lat), -np.cos(lat) * np.cos(lon)], -1)
    side = np.stack([np.cos(lon), 0 * lon, np.sin(lon)], -1) * (eye * np.cos(lat))[:, None]
    return np.array(at) + side, d


def make_panorama(folder, width=4096):
    """The village seen from its square, width x width / 2."""
    path = os.path.join(folder, "sample_360.jpg")
    Image.fromarray(render(sphere_rays, width, width // 2)).save(path, quality=94)
    return path


if __name__ == "__main__":
    print("wrote", make_model(sys.argv[1]))
    print("wrote", make_panorama(sys.argv[1]))
