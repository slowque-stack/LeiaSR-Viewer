"""
Renders docs/images/sample_scene.png: a small ray-traced still life used as the README's
2D sample picture (original, so it can ship with the repo).

    .venv\\Scripts\\python docs\\make_sample.py
"""

import os

import numpy as np
from PIL import Image

W, H = 1920, 1080
OUT = os.path.join(os.path.dirname(__file__), "images", "sample_scene.png")

# camera
eye = np.array([0.0, 1.35, -5.2])
look = np.array([0.0, 0.75, 0.0])
fwd = look - eye
fwd /= np.linalg.norm(fwd)
right = np.cross(np.array([0.0, 1.0, 0.0]), fwd)
right /= np.linalg.norm(right)
up = np.cross(fwd, right)
fov = np.tan(np.radians(26))
ys, xs = np.mgrid[0:H, 0:W].astype(np.float32)
u = (2 * (xs + 0.5) / W - 1) * fov * W / H
v = (1 - 2 * (ys + 0.5) / H) * fov
dirs = fwd + u[..., None] * right + v[..., None] * up
dirs /= np.linalg.norm(dirs, axis=-1, keepdims=True)

spheres = [  # centre, radius, colour
    ((-1.55, 0.55, 0.6), 0.55, (0.86, 0.25, 0.20)),
    ((0.15, 0.85, 1.9), 0.85, (0.20, 0.45, 0.85)),
    ((1.25, 0.38, -0.9), 0.38, (0.95, 0.75, 0.20)),
    ((-0.35, 0.28, -1.7), 0.28, (0.30, 0.75, 0.45)),
]
box = (np.array([1.55, 0.0, 1.3]), np.array([2.45, 0.9, 2.2]), (0.80, 0.80, 0.84))
light = np.array([-0.5, 0.8, -0.45])
light /= np.linalg.norm(light)


def trace(o, d):
    """Nearest hit -> (t, normal, colour); t = inf for sky."""
    shape = d.shape[:-1]
    t = np.full(shape, np.inf, np.float32)
    n = np.zeros(d.shape, np.float32)
    c = np.zeros(d.shape, np.float32)
    # floor y = 0, checkered
    with np.errstate(divide="ignore", invalid="ignore"):
        tf = -o[..., 1] / d[..., 1]
    hit = (tf > 1e-3) & np.isfinite(tf)
    p = o + d * np.where(hit, tf, 0)[..., None]
    chk = (np.floor(p[..., 0] * 1.2) + np.floor(p[..., 2] * 1.2)) % 2
    t = np.where(hit, tf, t)
    n[hit] = (0, 1, 0)
    c[hit] = np.where(chk[hit, None] > 0, (0.78, 0.74, 0.68), (0.35, 0.33, 0.31))
    for cen, r, col in spheres:
        oc = o - np.array(cen)
        b = (oc * d).sum(-1)
        disc = b * b - ((oc * oc).sum(-1) - r * r)
        ts = -b - np.sqrt(np.maximum(disc, 0))
        h = (disc > 0) & (ts > 1e-3) & (ts < t)
        t = np.where(h, ts, t)
        q = o + d * ts[..., None]
        n[h] = ((q - np.array(cen)) / r)[h]
        c[h] = col
    lo, hi, col = box
    with np.errstate(divide="ignore", invalid="ignore"):
        t1, t2 = (lo - o) / d, (hi - o) / d
    tn = np.minimum(t1, t2).max(-1)
    tx = np.maximum(t1, t2).min(-1)
    h = (tn < tx) & (tn > 1e-3) & (tn < t)
    t = np.where(h, tn, t)
    q = o + d * tn[..., None]
    face = np.argmin(np.minimum(np.abs(q - lo), np.abs(q - hi)), axis=-1)
    nb = np.zeros(d.shape, np.float32)
    for ax in range(3):
        m = face == ax
        nb[m, ax] = np.where(np.abs(q[m, ax] - lo[ax]) < np.abs(q[m, ax] - hi[ax]), -1, 1)
    n[h] = nb[h]
    c[h] = col
    return t, n, c


o = np.broadcast_to(eye, dirs.shape).astype(np.float32)
t, n, c = trace(o, dirs)
sky = np.clip(dirs[..., 1:2], 0, 1)
img = (1 - sky) * np.array([0.92, 0.88, 0.82]) + sky * np.array([0.45, 0.62, 0.88])
hit = np.isfinite(t)
p = o + dirs * np.where(hit, t, 0)[..., None]
ts, _, _ = trace(p + n * 2e-3, np.broadcast_to(light, dirs.shape).astype(np.float32))
shadow = np.where(np.isfinite(ts), 0.35, 1.0)
diff = np.clip((n * light).sum(-1), 0, 1) * shadow
spec = np.clip((n * (light - dirs) / np.linalg.norm(light - dirs, axis=-1, keepdims=True)).sum(-1), 0, 1) ** 60
shade = c * (0.28 + 0.8 * diff[..., None]) + 0.35 * (spec * shadow)[..., None]
fog = 1 - np.exp(-np.where(hit, t, 0) * 0.035)
shade = shade * (1 - fog[..., None]) + img * fog[..., None]
img = np.where(hit[..., None], shade, img)
img = np.clip(img, 0, 1) ** (1 / 1.15)
os.makedirs(os.path.dirname(OUT), exist_ok=True)
Image.fromarray((img * 255 + 0.5).astype(np.uint8)).save(OUT)
print("wrote", OUT)
