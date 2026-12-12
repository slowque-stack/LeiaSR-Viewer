"""
Makes the example files in assets: the village and the still life of make_sample_3d.py in the formats the viewer
opens. They are original, so they can ship with the repo. Takes a few minutes on all processor cores.

    .venv\\Scripts\\python docs\\make_assets.py [NAME ...]

With names, such as video_SBS.mp4, it makes only those.
"""

import json
import os
import struct
import sys
from concurrent.futures import ProcessPoolExecutor
from functools import partial

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import make_sample_3d as s3d  # noqa: E402

ROOT = os.path.dirname(HERE)
ASSETS = os.path.join(ROOT, "assets")
EYES = 0.20  # metres between the eyes of the stereo photo and video: wider than a person's, for a far scene
SCREEN = 7.0  # metres to what sits on the screen
FPS, FRAMES = 24, 120


def camera_rays(x, y, yaw=0.0, at=(0.0, 1.7, 0.0), eye=0.0, aspect=16 / 9, wide=75.0):
    """Rays of an ordinary camera. eye: metres it is moved right, with its picture shifted so that things SCREEN
    away stay in the same place."""
    half = np.tan(np.radians(wide / 2))
    a = np.radians(yaw)
    right, ahead = np.array([np.cos(a), 0, np.sin(a)]), np.array([np.sin(a), 0, -np.cos(a)])
    u, v = (2 * x - 1) * half - eye / SCREEN, (1 - 2 * y) * half / aspect + 0.12
    d = ahead + u[:, None] * right + v[:, None] * np.array([0, 1, 0])
    return np.broadcast_to(np.array(at) + right * eye, d.shape), d / np.linalg.norm(d, axis=1, keepdims=True)


PHOTO = dict(yaw=48.0, at=(-1.5, 1.7, 1.5))


def photo(eye=0.0, w=1920, h=1080):
    return s3d.render(partial(camera_rays, eye=eye, **PHOTO), w, h)


def pair(one, *args):
    """The left and the right eye's picture."""
    return one(-EYES / 2, *args), one(EYES / 2, *args)


def save(name, picture, **how):
    how = how or dict(quality=92)
    Image.fromarray(picture).save(os.path.join(ASSETS, name), **how)


def photo_2d():
    save("photo_2D.jpg", photo())


def stereo_sbs():
    save("stereo_SBS.jpg", np.hstack(pair(photo)))


def stereo_mpo():
    left, right = (Image.fromarray(p) for p in pair(photo))
    left.save(os.path.join(ASSETS, "stereo_camera.mpo"), format="MPO", save_all=True, append_images=[right], quality=92)


def depth_pair():
    """A photo and its exact depth map, white = near."""
    w, h = 1920, 1080
    y, x = (a.ravel() for a in np.meshgrid((np.arange(h) + 0.5) / h, (np.arange(w) + 0.5) / w, indexing="ij"))
    o, d = (a.astype(np.float32) for a in camera_rays(x, y, **PHOTO))
    t = np.concatenate([s3d.shade(o[i:i + 100000], d[i:i + 100000], s3d.village())[1] for i in range(0, len(o), 100000)])
    a = np.radians(PHOTO["yaw"])
    near = np.where(np.isfinite(t), 1 / np.maximum(t * (d @ np.array([np.sin(a), 0, -np.cos(a)])), 0.1), 0.0)
    near = (near / near.max() * 65535 + 0.5).astype(np.uint16).reshape(h, w)
    save("depth_pair.jpg", photo())
    Image.fromarray(near).save(os.path.join(ASSETS, "depth_pair_depth.png"), optimize=True)


def panorama_360():
    save("panorama_360.jpg", s3d.render(s3d.sphere_rays, 4096, 2048))


def panorama_360_tb():
    save("panorama_360_TB.jpg", np.vstack([s3d.render(partial(s3d.sphere_rays, eye=e), 3072, 1536)
                                           for e in (-0.06, 0.06)]), quality=90)


def panorama_vr180():
    save("panorama_VR180_SBS.jpg", np.hstack([s3d.render(partial(s3d.sphere_rays, eye=e, span=180.0), 1600, 1600)
                                              for e in (-0.06, 0.06)]), quality=90)


def face_rays(x, y, face):
    right, down, ahead = face
    d = ahead + (2 * x - 1)[:, None] * right + (2 * y - 1)[:, None] * down
    return np.broadcast_to(np.array([0, 1.7, 0]), d.shape), d / np.linalg.norm(d, axis=1, keepdims=True)


def panorama_cubemap():
    """Right, left and up over down, front and back."""
    sys.path.insert(0, ROOT)
    import pano
    f = [s3d.render(partial(face_rays, face=face), 896, 896) for face in pano.FACES]
    save("panorama_cubemap.jpg", np.vstack([np.hstack(f[:3]), np.hstack(f[3:])]))


def cylinder_rays(x, y, wide=200.0, tall=60.0):
    a = np.radians((x - 0.5) * wide)
    d = np.stack([np.sin(a), (1 - 2 * y) * np.tan(np.radians(tall / 2)), -np.cos(a)], -1)
    return np.broadcast_to(np.array([0, 1.7, 0]), d.shape), d / np.linalg.norm(d, axis=1, keepdims=True)


def panorama_cylindrical():
    """A phone's sweep: 200 degrees round, 60 high."""
    h = 1200
    save("panorama_cylindrical.jpg", s3d.render(cylinder_rays, int(h * np.radians(200) / (2 * np.tan(np.radians(30)))), h))


def sbs_frame(i):
    a = 2 * np.pi * i / FRAMES
    how = dict(yaw=48 + 22 * np.sin(a), at=(-1.5 + 1.2 * np.cos(a), 1.7 + 0.2 * np.sin(a), 1.5))
    return np.hstack([s3d.render(partial(camera_rays, eye=e, **how), 1280, 720) for e in (-EYES / 2, EYES / 2)])


def round_frame(i):
    a = 2 * np.pi * i / FRAMES
    return s3d.render(partial(s3d.sphere_rays, at=(1.2 * np.sin(a), 1.7, 1.2 * np.cos(a) - 1.2)), 2048, 1024)


def video(name, frame, pool):
    import av
    with av.open(os.path.join(ASSETS, name), "w", options={"movflags": "faststart"}) as out:
        stream = None
        for picture in pool.map(frame, range(FRAMES)):
            if stream is None:
                stream = out.add_stream("libx264", rate=FPS)
                stream.height, stream.width = picture.shape[:2]
                stream.pix_fmt, stream.options = "yuv420p", {"crf": "22", "preset": "slow"}
            out.mux(stream.encode(av.VideoFrame.from_ndarray(picture, "rgb24")))
        out.mux(stream.encode())


def model_obj():
    s3d.make_model(ASSETS, "model")


def model_glb():
    """The still life as one binary glTF file."""
    blob, views, accessors, prims = bytearray(), [], [], []
    names = list(s3d.COLOURS)

    def add(a, kind, target, **more):
        views.append(dict(buffer=0, byteOffset=len(blob), byteLength=a.nbytes, target=target))
        blob.extend(a.tobytes() + b"\0" * (-a.nbytes % 4))
        accessors.append(dict(bufferView=len(views) - 1, componentType=5126 if a.dtype == np.float32 else 5125,
                              count=a.size if kind == "SCALAR" else len(a), type=kind, **more))
        return len(accessors) - 1
    for name in names:
        meshes, base, idx = [m for m in s3d.still_life() if m[0] == name], 0, []
        for _, points, _, faces in meshes:
            idx.append(faces[:, [0, 1, 2, 0, 2, 3]].ravel() + base)
            base += len(points)
        pos, nrm = (np.concatenate([m[k] for m in meshes]).astype(np.float32) for k in (1, 2))
        prims.append(dict(attributes=dict(
            POSITION=add(pos, "VEC3", 34962, min=pos.min(0).tolist(), max=pos.max(0).tolist()),
            NORMAL=add(nrm, "VEC3", 34962)),
            indices=add(np.concatenate(idx).astype(np.uint32), "SCALAR", 34963), material=names.index(name)))
    linear = {k: [round(float(c) ** 2.2, 4) for c in v] + [1.0] for k, v in s3d.COLOURS.items()}
    doc = dict(asset=dict(version="2.0", generator="LeiaSR Viewer docs/make_assets.py"), scene=0,
               scenes=[dict(nodes=[0])], nodes=[dict(mesh=0, name="Still life")], meshes=[dict(primitives=prims)],
               materials=[dict(name=k, pbrMetallicRoughness=dict(
                   baseColorFactor=linear[k], metallicFactor=0.0,
                   roughnessFactor=0.9 if k in ("light", "dark") else 0.3)) for k in names],
               accessors=accessors, bufferViews=views, buffers=[dict(byteLength=len(blob))])
    js = json.dumps(doc, separators=(",", ":")).encode()
    js += b" " * (-len(js) % 4)
    with open(os.path.join(ASSETS, "model.glb"), "wb") as f:
        f.write(struct.pack("<4sII", b"glTF", 2, 28 + len(js) + len(blob)))
        f.write(struct.pack("<I4s", len(js), b"JSON") + js + struct.pack("<I4s", len(blob), b"BIN\0") + blob)


def points_ply(count=200000):
    """The village as a scanner sees it: points with colours, from places around and above it."""
    rng = np.random.default_rng(1)
    a = rng.integers(0, 16, count * 2) * np.pi / 8
    o = np.stack([22 * np.sin(a), np.where(rng.random(len(a)) < 0.5, 7.0, 20.0), 22 * np.cos(a)], 1)
    inner = rng.random(len(a)) < 0.35
    o[inner] = (0, 1.7, 0)
    to = np.stack([rng.uniform(-13, 13, len(a)), rng.uniform(0, 8, len(a)), rng.uniform(-13, 13, len(a))], 1)
    d = to - o
    d /= np.linalg.norm(d, axis=1, keepdims=True)
    o, d = o.astype(np.float32), d.astype(np.float32)
    c, t, _ = s3d.shade(o, d, s3d.village())
    p = o + d * np.where(np.isfinite(t), t, 0)[:, None]
    ok = np.nonzero(np.isfinite(t) & (np.abs(p[:, [0, 2]]).max(1) < 14))[0][:count]
    v = np.empty(len(ok), [("p", "<f4", 3), ("c", "u1", 3)])
    v["p"], v["c"] = p[ok], c[ok] * 255
    with open(os.path.join(ASSETS, "points.ply"), "wb") as f:
        f.write(("ply\nformat binary_little_endian 1.0\nelement vertex %d\nproperty float x\nproperty float y\n"
                 "property float z\nproperty uchar red\nproperty uchar green\nproperty uchar blue\nend_header\n"
                 % len(ok)).encode() + v.tobytes())


def scene_splat(count=150000):
    """The village as Gaussian splats around the one who stands in its square: a flat disc on each surface."""
    i = np.arange(count) + 0.5
    y, a = 1 - 2 * i / count, i * np.pi * (1 + 5 ** 0.5)
    r = np.sqrt(1 - y * y)
    d = np.stack([r * np.sin(a), y, -r * np.cos(a)], 1).astype(np.float32)
    o = np.broadcast_to(np.array([0, 1.7, 0], np.float32), d.shape)
    c, t, n = s3d.shade(o, d, s3d.village())
    far = ~np.isfinite(t) | (t > 60)
    t[far], n[far] = 60.0, -d[far]
    size = 0.6 * np.sqrt(4 * np.pi / count) * t
    facing = np.abs((n * d).sum(1))
    long = d - n * (n * d).sum(1, keepdims=True)  # along the surface, away from the eye
    flat = np.linalg.norm(long, axis=1) < 1e-3
    long[flat] = np.cross(n[flat], [0.3, 0.5, 0.8])
    long /= np.linalg.norm(long, axis=1, keepdims=True)
    axes = np.stack([long, np.cross(n, long), n], 2)  # columns
    turn = np.array([1, -1, -1])  # splat files have y down and z ahead
    m = axes * turn[None, :, None]
    q = _quaternions(m)
    out = np.empty(count, [("p", "<f4", 3), ("s", "<f4", 3), ("c", "u1", 4), ("q", "u1", 4)])
    out["p"] = d * t[:, None] * turn
    out["s"] = np.stack([size / np.maximum(facing, 0.3), size, size * 0.1], 1)
    out["c"][:, :3], out["c"][:, 3] = c * 255, 250
    out["q"] = np.clip(q * 128 + 128, 0, 255).round()
    with open(os.path.join(ASSETS, "scene.splat"), "wb") as f:
        f.write(out.tobytes())


def _quaternions(m):
    """Rotation matrices (n, 3, 3) -> w, x, y, z. The column of 4 q q' with the largest diagonal is q, scaled."""
    a, b, c = m[:, 0, 0], m[:, 1, 1], m[:, 2, 2]
    wx, wy, wz = m[:, 2, 1] - m[:, 1, 2], m[:, 0, 2] - m[:, 2, 0], m[:, 1, 0] - m[:, 0, 1]
    xy, xz, yz = m[:, 0, 1] + m[:, 1, 0], m[:, 0, 2] + m[:, 2, 0], m[:, 1, 2] + m[:, 2, 1]
    k = np.stack([np.stack(r, 1) for r in ((1 + a + b + c, wx, wy, wz), (wx, 1 + a - b - c, xy, xz),
                                           (wy, xy, 1 - a + b - c, yz), (wz, xz, yz, 1 - a - b + c))], 1)
    best = np.argmax(np.einsum("nii->ni", k), 1)
    q = k[np.arange(len(m)), best]
    return q / np.linalg.norm(q, axis=1, keepdims=True)


FILES = {"photo_2D.jpg": photo_2d, "stereo_SBS.jpg": stereo_sbs, "stereo_camera.mpo": stereo_mpo,
         "depth_pair.jpg": depth_pair, "panorama_360.jpg": panorama_360, "panorama_360_TB.jpg": panorama_360_tb,
         "panorama_VR180_SBS.jpg": panorama_vr180, "panorama_cubemap.jpg": panorama_cubemap,
         "panorama_cylindrical.jpg": panorama_cylindrical, "model.obj": model_obj, "model.glb": model_glb,
         "points.ply": points_ply, "scene.splat": scene_splat}
VIDEOS = {"video_SBS.mp4": sbs_frame, "video_360.mp4": round_frame}

if __name__ == "__main__":
    wanted = sys.argv[1:] or [*FILES, *VIDEOS]
    os.makedirs(ASSETS, exist_ok=True)
    with ProcessPoolExecutor(max(1, (os.cpu_count() or 2) - 2)) as pool:
        for job in [pool.submit(FILES[n]) for n in wanted if n in FILES]:
            job.result()
        for n in wanted:
            if n in VIDEOS:
                video(n, VIDEOS[n], pool)
    print("made", ", ".join(wanted))
