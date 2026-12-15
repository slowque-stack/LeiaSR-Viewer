"""Upscaling and restoration with SeedVR2, in the Python of a SeedVR folder (its venv).

It uses that folder's seedvr2_runtime.py, as its own GUI and command line do, and keeps the model loaded between
pictures; the model waits in normal memory and comes onto the graphics card for each picture.
"""

import glob
import os
import sys
import tempfile

import numpy as np

MODELS = {  # choice -> (SeedVR's config, checkpoint names, best first)
    "3B": ("configs_3b/main.yaml", ["seedvr2_ema_3b.pth", "seedvr2_ema_3b_fp16.safetensors"]),
    "7B": ("configs_7b/main.yaml", ["seedvr2_ema_7b.pth", "seedvr2_ema_7b_fp16.safetensors"]),
    "7B sharp": ("configs_7b/main.yaml", ["seedvr2_ema_7b_sharp.pth", "seedvr2_ema_7b_sharp_fp16.safetensors"]),
}
VAES = ["ema_vae.pth", "ema_vae_fp16.safetensors", "seedvr2_ema_vae_fp16.safetensors"]


class Plugin:
    def __init__(self, ctx):
        self.ctx = ctx
        self.root = seedvr_folder()
        os.chdir(self.root)  # its configs are read relative to it
        if self.root not in sys.path:
            sys.path.insert(0, self.root)
        import seedvr2_runtime as rt
        self.rt = rt
        self.own = list(rt.CKPT_SEARCH_DIRS)  # where it looks itself; load() changes its list
        self.runner = self.key = None

    def image(self, rgb, p, info):
        h, w = rgb.shape[:2]
        s = min(p["scale"], p["upto"] / w)
        if s <= 1.0 and p["scale"] > 1.0:
            return None  # wide enough already
        s = max(s, 1.0)
        out_w, out_h = max(16, round(w * s)), max(16, round(h * s))
        runner = self.load(p)
        side = (out_w * out_h) ** 0.5  # SeedVR takes an area, and keeps the shape
        with tempfile.TemporaryDirectory(dir=self.ctx.data) as tmp:
            path = os.path.join(tmp, "in.png")
            import cv2
            cv2.imwrite(path, rgb[..., ::-1])
            big, _ = self.rt.restore(runner, path, res_h=int(side), res_w=int(side), seed=p["seed"])
        big = np.ascontiguousarray(big[..., :3])
        if big.shape[:2] != (out_h, out_w):  # it crops to a multiple of 16: back to the exact shape
            import cv2
            big = cv2.resize(big, (out_w, out_h), interpolation=cv2.INTER_CUBIC)
        return big

    def load(self, p):
        key = (p["model"], p["models"].strip().strip('"'))
        if self.key == key:
            return self.runner
        self.free()
        folders = checkpoint_folders(self.root, key[1], self.own)
        config, names = MODELS[p["model"]]
        dit, vae = find(folders, names), find(folders, VAES)
        if not dit or not vae:
            raise RuntimeError("no %s for SeedVR2 %s in %s: download it with SeedVR's download_ckpts.py, or set the "
                               "checkpoints folder" % (" or ".join(names if not dit else VAES), p["model"],
                                                       ", ".join(folders) or "any folder"))
        # its own registry and search path, for this model and these files
        self.rt.MODELS["leiasr"] = (config, [os.path.basename(dit)])
        self.rt.CKPT_SEARCH_DIRS[:] = [os.path.dirname(dit)] + [d for d in [os.path.dirname(vae)] if d != os.path.dirname(dit)]
        self.rt.VAE_CANDIDATES[:] = [os.path.basename(vae)]
        self.ctx.log("loading SeedVR2 %s: %s" % (p["model"], dit))
        self.runner = self.rt.configure_runner(model="leiasr")
        self.key = key
        return self.runner

    def free(self):
        self.runner = self.key = None
        import gc
        import torch
        gc.collect()
        torch.cuda.empty_cache()

    def close(self):
        self.free()


def seedvr_folder():
    """The SeedVR folder this Python belongs to (its venv), or the one in %SEEDVR%."""
    for d in (os.path.dirname(os.path.abspath(sys.prefix)), os.environ.get("SEEDVR", "")):
        if d and os.path.isfile(os.path.join(d, "seedvr2_runtime.py")):
            return os.path.abspath(d)
    raise RuntimeError("this Python (%s) is not SeedVR's: pick the python.exe in its venv\\Scripts folder"
                       % sys.executable)


def checkpoint_folders(root, chosen, own):
    if chosen:
        if not os.path.isdir(chosen):
            raise RuntimeError("the checkpoints folder %s isn't there" % chosen)
        return [chosen]
    near = glob.glob(os.path.join(os.path.dirname(root), "ComfyUI*", "ComfyUI", "models", "SEEDVR2"))
    near += glob.glob(os.path.join(os.path.dirname(root), "ComfyUI*", "ComfyUI", "models", "vae"))
    return [d for d in [os.path.join(root, "ckpts"), *own, *sorted(near)] if os.path.isdir(d)]


def find(folders, names):
    for name in names:
        for d in folders:
            if os.path.isfile(os.path.join(d, name)):
                return os.path.join(d, name)
    return ""
