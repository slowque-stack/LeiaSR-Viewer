"""Segmentation: a mask of the subject, used on both the picture and its depth map."""

import cv2
import numpy as np

MEAN, STD = np.float32([0.485, 0.456, 0.406]), np.float32([0.229, 0.224, 0.225])


class Plugin:
    def __init__(self, ctx):
        self.ctx = ctx
        self.session = self.path = None
        self.last = {}  # for videos: (stream, eye) -> the mask before, so that it doesn't flicker

    def image(self, rgb, p, info):
        """The two views of a stereo file come here only: they have no depth map."""
        if info["eye"] == "mono" or not p["model"]:
            return None  # depth() does it
        return self.behind(rgb, self.mask(rgb, None, p, info), p)

    def depth(self, rgb, depth, p, info):
        mask = self.mask(rgb, depth, p, info)
        small = cv2.resize(mask, (depth.shape[1], depth.shape[0]), interpolation=cv2.INTER_AREA)
        return self.behind(rgb, mask, p), depth * (1 - 0.7 * p["apart"] * (1 - small))

    def mask(self, rgb, depth, p, info):
        """0 (background) to 1 (subject), the size of the picture."""
        if p["model"]:
            m = self.segment(rgb, p["model"])
        else:  # the depth that parts near from far best
            d = cv2.GaussianBlur(cv2.resize(depth, (512, 512), interpolation=cv2.INTER_AREA), (0, 0), 2)
            t, _ = cv2.threshold((d * 255).astype(np.uint8), 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
            m = np.clip((d - t / 255.0) / 0.08 + 0.5, 0, 1)
        if info["video"]:
            key = (info["stream"], info["eye"])
            was = self.last.get(key)
            if was is not None and was.shape == m.shape and np.abs(m - was).mean() < 0.15:  # not after a cut
                m = 0.5 * m + 0.5 * was
            self.last.pop(key, None)
            self.last[key] = m
            while len(self.last) > 4:
                self.last.pop(next(iter(self.last)))
        return cv2.resize(m, (rgb.shape[1], rgb.shape[0]), interpolation=cv2.INTER_LINEAR)

    def segment(self, rgb, path):
        if self.path != path:
            self.session = None
            self.session = self.ctx.session(path, (1, 3, 320, 320))
            self.path = path
        i = self.session.get_inputs()[0]
        h, w = (n if isinstance(n, int) else 320 for n in i.shape[2:])
        x = cv2.resize(rgb, (w, h), interpolation=cv2.INTER_AREA).astype(np.float32) / 255
        m = self.session.run(None, {i.name: ((x - MEAN) / STD).transpose(2, 0, 1)[None].astype(np.float32)})[0]
        m = m.reshape(m.shape[-2:])
        return (m - m.min()) / max(float(m.max() - m.min()), 1e-6)

    @staticmethod
    def behind(rgb, mask, p):
        how, k = p["background"], p["amount"]
        if how == "Keep" or k == 0:
            return rgb
        if how == "Blur":
            # blurred small, which is fast; the subject is left out of it so that it doesn't bleed into the background
            s = min(1.0, 960 / max(rgb.shape[:2]))
            size = (max(1, int(rgb.shape[1] * s)), max(1, int(rgb.shape[0] * s)))
            far = 1 - cv2.resize(mask, size, interpolation=cv2.INTER_AREA)[..., None]
            part = cv2.resize(rgb, size, interpolation=cv2.INTER_AREA).astype(np.float32)
            sigma = 1 + 14 * k
            top = cv2.GaussianBlur(part * far, (0, 0), sigma)
            back = top / np.maximum(cv2.GaussianBlur(far[..., 0], (0, 0), sigma)[..., None], 1e-3)
            back = cv2.resize(back, (rgb.shape[1], rgb.shape[0]), interpolation=cv2.INTER_LINEAR)
        else:
            full = rgb.astype(np.float32)
            if how == "Grey":
                other = np.repeat(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)[..., None], 3, 2).astype(np.float32)
            else:
                other = np.zeros_like(full)
            k = 1.0 if how == "Remove" else k
            back = full * (1 - k) + other * k
        m = mask[..., None]
        return np.clip(rgb * m + back * (1 - m) + 0.5, 0, 255).astype(np.uint8)
