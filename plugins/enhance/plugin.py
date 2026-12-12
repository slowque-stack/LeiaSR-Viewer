"""Plain image processing with OpenCV: the simplest kind of plugin."""

import cv2
import numpy as np


class Plugin:
    def __init__(self, ctx):
        pass

    def image(self, rgb, p, info):
        if p["denoise"] > 0:
            # only small differences are smoothed, so edges stay
            rgb = cv2.bilateralFilter(rgb, 5, 8 + 40 * p["denoise"], 3)
        lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB)
        light = lab[..., 0]
        if p["clarity"] > 0:
            local = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(light)
            light = cv2.addWeighted(light, 1 - p["clarity"], local, p["clarity"], 0)
        if p["sharpen"] > 0:
            soft = cv2.GaussianBlur(light, (0, 0), max(0.8, rgb.shape[1] / 2500))
            light = cv2.addWeighted(light, 1 + p["sharpen"], soft, -p["sharpen"], 0)
        if p["brightness"]:
            light = cv2.LUT(light, (255 * (np.arange(256) / 255.0) ** (2.0 ** -p["brightness"])).astype(np.uint8))
        lab[..., 0] = light
        if p["saturation"] != 1:
            lab[..., 1:] = cv2.LUT(lab[..., 1:], np.clip((np.arange(256) - 128) * p["saturation"] + 128, 0, 255)
                                   .astype(np.uint8))
        return cv2.cvtColor(lab, cv2.COLOR_LAB2RGB)
