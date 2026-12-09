"""
Apple SHARP helper process: turns a photo into a scene of 3D Gaussian splats.

It runs in a separate Python that has PyTorch with CUDA and Apple's SHARP code (for example the
one that comes with Stereo3D Studio), so the viewer itself needs neither. The viewer starts it
once and keeps it running, so the 2.8 GB model loads only once.

    python sharp_worker.py --code <folder holding the 'sharp' package> --checkpoint sharp_2572gikvuh.pt

Requests come one per line on stdin as JSON: {"image": "photo.jpg", "out": "scene.npz"}, with
"guide": "depth.npy" to shape the scene with another model's depth (Apple Depth Pro 2): a float32
inverse depth map (bigger = nearer) of the photo, any size with the photo's shape.
Each gets one JSON line on stdout: {"ok": true, "n": splats, "ms": time} or {"ok": false, "error": ...}.
The .npz holds the splats sorted far to near (as seen from the photo's camera), in metres with
OpenCV axes (x right, y down, z forward):
    means (N,3) f32, cov (N,6) f32 = xx xy xz yy yz zz, rgba (N,4) u8 (sRGB colour, opacity),
    f_px, width, height.
"""

import argparse
import json
import math
import os
import sys
import time
import traceback
import types

INTERNAL = 1536  # SHARP's input size
DEFAULT_FOCAL_MM = 30.0  # SHARP's own guess when a photo has no focal length (35 mm equivalent)


def reply(**kw):
    sys.stdout.write(json.dumps(kw) + "\n")
    sys.stdout.flush()


def no_plyfile():
    """sharp.utils.gaussians imports plyfile only to save .ply files, which aren't needed here."""
    if "plyfile" not in sys.modules:
        stub = types.ModuleType("plyfile")
        stub.PlyData = stub.PlyElement = None
        sys.modules["plyfile"] = stub


def focal_px(img, w, h):
    """Focal length in pixels from the photo's EXIF, as SHARP does it, else 30 mm (35 mm equivalent)."""
    f35 = None
    try:
        exif = img.getexif().get_ifd(0x8769)  # Exif IFD
        f35 = exif.get(0xA405)  # FocalLengthIn35mmFilm
        if not f35 or f35 < 1:
            f = exif.get(0x920A)  # FocalLength (lens mm)
            if f:
                f35 = float(f) * (8.4 if float(f) < 10.0 else 1.0)  # phone lenses: crop factor guess
    except Exception:
        f35 = None
    f35 = float(f35) if f35 else DEFAULT_FOCAL_MM
    return f35 * math.sqrt(w * w + h * h) / math.sqrt(36 ** 2 + 24 ** 2)


def predict(net, x, dfac, guide=None):
    """SHARP's RGBGaussianPredictor.forward, with its learned depth alignment fed a guide depth.

    SHARP was trained to bend its own depth to match a given depth map ("depth" in forward), with a
    learned local scale map. The guide is first fitted to SHARP's own disparity (scale and offset,
    ignoring the worst 10 % of pixels), so the scene keeps SHARP's size in metres and takes the guide's
    shapes and edges. Returns (gaussians, fit or None)."""
    import torch
    import torch.nn.functional as F
    mo = net.monodepth_model(x)
    disp = mo.disparity
    d = dfac[:, None, None, None]
    mono = d / disp.clamp(min=1e-4, max=1e4)
    fit = None
    if guide is not None:
        g = F.interpolate(guide[None, None], size=disp.shape[-2:], mode="bilinear", align_corners=True)
        src = disp[:, 0:1].float()
        ok = torch.isfinite(g) & (g > 0) & torch.isfinite(src)
        gv, sv = g[ok].double(), src[ok].double()
        A = torch.stack([gv, torch.ones_like(gv)], 1)
        sol = torch.linalg.lstsq(A, sv[:, None]).solution[:, 0]
        res = (A @ sol - sv).abs()
        keep = res <= torch.quantile(res[:: max(1, len(res) // 200000)], 0.9)
        sol = torch.linalg.lstsq(A[keep], sv[keep][:, None]).solution[:, 0]
        a, b = float(sol[0]), float(sol[1])
        if a > 0:
            target = (a * g + b).clamp(min=float(sv.min()) * 0.5, max=1e4)  # no negative or zero disparity
            mono, _ = net.depth_alignment(mono, d / target.to(mono.dtype), mo.decoder_features)
            r = A[keep] @ sol - sv[keep]
            fit = dict(scale=a, offset=b, rel_err=float(r.abs().mean() / sv[keep].abs().mean()))
    init = net.init_model(x, mono)
    feats = net.feature_model(init.feature_input, encodings=mo.output_features)
    delta = net.prediction_head(feats)
    g3 = net.gaussian_composer(delta=delta, base_values=init.gaussian_base_values, global_scale=init.global_scale)
    return g3, fit


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--code", required=True)
    ap.add_argument("--checkpoint", required=True)
    ap.add_argument("--half", action="store_true", help="run the network in FP16")
    a = ap.parse_args()

    sys.path.insert(0, a.code)
    no_plyfile()
    import numpy as np
    import torch
    import torch.nn.functional as F
    from PIL import Image, ImageOps
    from sharp.models import PredictorParams, create_predictor
    from sharp.utils.gaussians import get_unprojection_matrix
    from sharp.utils.color_space import linearRGB2sRGB

    dev = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    t = time.perf_counter()
    net = create_predictor(PredictorParams())
    net.load_state_dict(torch.load(a.checkpoint, map_location="cpu", weights_only=True))
    net.eval().to(dev)
    name = torch.cuda.get_device_name(dev) if dev.type == "cuda" else "CPU"
    reply(ready=True, device=name, ms=round((time.perf_counter() - t) * 1000))

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            t = time.perf_counter()
            with Image.open(req["image"]) as im:
                f_px = focal_px(im, *im.size)  # from the diagonal, so turning the photo doesn't change it
                im = ImageOps.exif_transpose(im).convert("RGB")
                W, H = im.size
                rgb = np.asarray(im)
            with torch.inference_mode():
                x = torch.from_numpy(rgb.copy()).to(dev).permute(2, 0, 1).float() / 255.0
                x = F.interpolate(x[None], size=(INTERNAL, INTERNAL), mode="bilinear", align_corners=True)
                guide = None
                if req.get("guide"):
                    guide = torch.from_numpy(np.load(req["guide"]).astype(np.float32)).to(dev)
                with torch.autocast("cuda", dtype=torch.float16, enabled=a.half and dev.type == "cuda"):
                    g, fit = predict(net, x, torch.tensor([f_px / W], device=dev, dtype=torch.float32), guide)
                means, sv, q, colors, op = (t_.float()[0] for t_ in g)
                K = torch.tensor([[f_px, 0, W / 2, 0], [0, f_px, H / 2, 0], [0, 0, 1, 0], [0, 0, 0, 1]],
                                 device=dev, dtype=torch.float32)
                K[0] *= INTERNAL / W
                K[1] *= INTERNAL / H
                M = get_unprojection_matrix(torch.eye(4, device=dev), K, (INTERNAL, INTERNAL))[:3]
                A, o = M[:3, :3], M[:3, 3]
                # Splat shapes as covariance matrices (rotation and scales), moved from SHARP's NDC space
                q = q / q.norm(dim=-1, keepdim=True).clamp(min=1e-12)
                w, qx, qy, qz = q.unbind(-1)
                R = torch.stack([
                    1 - 2 * (qy * qy + qz * qz), 2 * (qx * qy - w * qz), 2 * (qx * qz + w * qy),
                    2 * (qx * qy + w * qz), 1 - 2 * (qx * qx + qz * qz), 2 * (qy * qz - w * qx),
                    2 * (qx * qz - w * qy), 2 * (qy * qz + w * qx), 1 - 2 * (qx * qx + qy * qy),
                ], dim=-1).reshape(-1, 3, 3)
                cov = (R * sv.square()[:, None, :]) @ R.transpose(-1, -2)
                cov = A @ cov @ A.T
                means = means @ A.T + o
                op = op.reshape(-1)
                keep = (op > 1.0 / 255.0) & (means[:, 2] > 1e-3)
                means, cov, colors, op = means[keep], cov[keep], colors[keep], op[keep]
                order = torch.argsort(means.norm(dim=-1), descending=True)  # far to near
                means, cov, colors, op = means[order], cov[order], colors[order], op[order]
                srgb = linearRGB2sRGB(colors.clamp(0, 1)).clamp(0, 1)
                rgba = torch.cat([srgb, op[:, None]], -1).mul(255).round().to(torch.uint8)
                cov6 = cov.reshape(-1, 9)[:, [0, 1, 2, 4, 5, 8]]
                out = dict(means=means.cpu().numpy(), cov=cov6.cpu().numpy(), rgba=rgba.cpu().numpy(),
                           f_px=np.float32(f_px), width=np.int32(W), height=np.int32(H))
            tmp = req["out"] + ".part.npz"
            np.savez(tmp, **out)
            os.replace(tmp, req["out"])
            reply(ok=True, n=int(len(out["means"])), ms=round((time.perf_counter() - t) * 1000), fit=fit)
        except Exception as e:
            traceback.print_exc(file=sys.stderr)
            reply(ok=False, error="%s: %s" % (type(e).__name__, e))


if __name__ == "__main__":
    main()
