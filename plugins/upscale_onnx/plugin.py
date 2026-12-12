"""Upscaling with any ESRGAN-type ONNX model, in the viewer's own process."""

import cv2
import numpy as np

OVERLAP = 16


class Plugin:
    def __init__(self, ctx):
        self.ctx = ctx
        self.session = self.key = None

    def image(self, rgb, p, info):
        h, w = rgb.shape[:2]
        if w >= p["upto"]:
            return None  # unchanged
        if p["model"]:
            n = p["tile"] + 2 * OVERLAP
            if self.key != (p["model"], n):
                self.session = None  # free the old one's memory first
                self.session = self.ctx.session(p["model"], (1, 3, n, n))
                self.key = (p["model"], n)
            rgb = self.ctx.tiled(rgb, self.run, p["tile"], OVERLAP, fixed=True)
        s = p["upto"] / w
        size = (p["upto"], max(1, round(h * s)))
        return cv2.resize(rgb, size, interpolation=cv2.INTER_AREA if rgb.shape[1] > size[0] else cv2.INTER_LANCZOS4)

    def run(self, part):
        x = (part.astype(np.float32) / 255.0).transpose(2, 0, 1)[None]
        y = self.session.run(None, {self.session.get_inputs()[0].name: x})[0][0]
        return (np.clip(y.transpose(1, 2, 0), 0, 1) * 255 + 0.5).astype(np.uint8)
