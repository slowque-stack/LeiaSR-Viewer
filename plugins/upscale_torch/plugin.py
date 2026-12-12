"""Upscaling with PyTorch, in a Python of its own: "runtime": "process" in plugin.json."""

import numpy as np
import torch
from spandrel import ImageModelDescriptor, ModelLoader


class Plugin:
    def __init__(self, ctx):
        self.ctx = ctx
        self.device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        self.model = self.path = None

    def image(self, rgb, p, info):
        h, w = rgb.shape[:2]
        if w >= p["upto"]:
            return None  # unchanged
        if not p["model"]:
            raise ValueError("pick a model file")
        if self.path != p["model"]:
            self.model = self.path = None
            model = ModelLoader(device=self.device).load_from_file(p["model"])
            if not isinstance(model, ImageModelDescriptor):
                raise ValueError("this model does not make a picture from a picture")
            self.half = self.device.type == "cuda" and model.supports_half
            self.model = (model.half() if self.half else model).eval()
            self.path = p["model"]
            self.ctx.log("%s x%d on %s" % (model.architecture.name, model.scale, self.device))
        with torch.inference_mode():
            big = self.ctx.tiled(rgb, self.run, p["tile"], 24)
            size = (max(1, round(h * p["upto"] / w)), p["upto"])
            x = torch.from_numpy(big).to(self.device).permute(2, 0, 1)[None].float()
            x = torch.nn.functional.interpolate(x, size, mode="bicubic", antialias=True)
            return x[0].clamp(0, 255).round().byte().permute(1, 2, 0).cpu().numpy()

    def run(self, part):
        x = torch.from_numpy(part).to(self.device).permute(2, 0, 1)[None]
        x = (x.half() if self.half else x.float()) / 255
        y = self.model(x)[0].float().clamp(0, 1) * 255
        return y.round().byte().permute(1, 2, 0).cpu().numpy()
