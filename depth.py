"""
Monocular depth for ordinary 2D photos and videos: Depth Anything V2 Small (Apache-2.0)
through ONNX Runtime with DirectML, so any DirectX 12 GPU works without CUDA.

Output convention matches the viewer: white = near.
"""

import os
import threading

import cv2
import numpy as np
import onnxruntime as ort

MEAN = np.array([0.485, 0.456, 0.406], np.float32)
STD = np.array([0.229, 0.224, 0.225], np.float32)

ort.set_default_logger_severity(3)  # errors only; DirectML is chatty about shape overrides


def _shape(h, w, short, max_long):
    """Model input size: short side `short`, aspect kept, long side capped, both multiples of 14."""
    s = short / min(h, w)
    if max(h, w) * s > max_long:
        s = max_long / max(h, w)
    return max(14, int(round(h * s / 14)) * 14), max(14, int(round(w * s / 14)) * 14)


class DepthEstimator:
    def __init__(self, model_path):
        if not os.path.isfile(model_path):
            raise RuntimeError("Depth model not found: %s" % model_path)
        self.model_path = model_path
        self.sessions = {}  # one session per input shape: DirectML is ~10x faster on fixed shapes
        self.lock = threading.Lock()
        # DirectML does not support concurrent Run calls (a video playing while another is
        # exported crashes the process), so inference is one call at a time.
        self.run_lock = threading.Lock()
        avail = ort.get_available_providers()
        self.providers = [p for p in ("DmlExecutionProvider", "CPUExecutionProvider") if p in avail]
        self.device = "GPU (DirectML)" if "DmlExecutionProvider" in self.providers else "CPU"

    def _session(self, h, w):
        key = (h, w)
        with self.lock:
            s = self.sessions.get(key)
            if s is None:
                so = ort.SessionOptions()
                so.add_free_dimension_override_by_name("batch_size", 1)
                so.add_free_dimension_override_by_name("height", h)
                so.add_free_dimension_override_by_name("width", w)
                s = ort.InferenceSession(self.model_path, so, providers=self.providers)
                if len(self.sessions) >= 6:  # bound GPU memory when browsing mixed sizes
                    self.sessions.pop(next(iter(self.sessions)))
                self.sessions[key] = s
            return s

    def predict(self, rgb, short=518, max_long=1036):
        """RGB uint8 (H, W, 3) -> relative inverse depth float32 at model resolution (bigger = nearer)."""
        h, w = _shape(rgb.shape[0], rgb.shape[1], short, max_long)
        x = cv2.resize(rgb, (w, h), interpolation=cv2.INTER_AREA if w < rgb.shape[1] else cv2.INTER_CUBIC)
        x = (x.astype(np.float32) / 255.0 - MEAN) / STD
        x = np.ascontiguousarray(x.transpose(2, 0, 1)[None])
        with self.run_lock:  # creating a session counts too: it uploads to the GPU
            return self._session(h, w).run(None, {"pixel_values": x})[0][0]


def normalize(d, lo=None, hi=None):
    """Depth float -> 0..1 using robust percentiles (or given bounds)."""
    if lo is None:
        lo, hi = np.percentile(d, (1.0, 99.5))
    return np.clip((d - lo) / max(hi - lo, 1e-6), 0.0, 1.0)


def to_u16(d01, size=None):
    """0..1 depth -> uint16 map, optionally resized to (w, h) for the viewer's depth texture."""
    if size is not None and (d01.shape[1], d01.shape[0]) != size:
        d01 = cv2.resize(d01, size, interpolation=cv2.INTER_LINEAR)
    return np.ascontiguousarray((d01 * 65535.0 + 0.5).astype(np.uint16))


def image_depth(est, rgb):
    """Depth map for a still image, sized to the image (capped at 4096 px wide)."""
    short, max_long = getattr(est, "still_size", (518, 1036))  # a model may prefer another size
    d = normalize(est.predict(rgb, short=short, max_long=max_long))
    h, w = rgb.shape[:2]
    if w > 4096:
        h, w = int(h * 4096 / w), 4096
    return to_u16(d, (w, h))


class VideoDepth:
    """Per-frame depth for a 2D video, with the normalization range smoothed over time so
    the 3D strength does not pump from frame to frame."""

    def __init__(self, est, short=392, max_long=784):
        self.est, self.short, self.max_long = est, short, max_long
        self.lo = self.hi = None
        # Depth Pro 2 keeps a cache of the video's last frames, which steadies its depth over time
        self.stream = est.new_stream() if hasattr(est, "new_stream") else None

    def __call__(self, bgr):
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        return rgb, self.depth(rgb)

    def depth(self, rgb):
        """Depth map (uint16, at most 1920 px wide) for the next RGB frame."""
        if self.stream is not None:
            d = self.est.predict(rgb, self.short, self.max_long, stream=self.stream)
        else:
            d = self.est.predict(rgb, self.short, self.max_long)
        lo, hi = np.percentile(d, (1.0, 99.5))
        if self.lo is None or abs(hi - lo) > 3 * abs(self.hi - self.lo) + 1e-6:  # first frame or cut
            self.lo, self.hi = lo, hi
        else:
            self.lo += 0.15 * (lo - self.lo)
            self.hi += 0.15 * (hi - self.hi)
        h, w = rgb.shape[:2]
        if w > 1920:
            h, w = int(h * 1920 / w), 1920
        return to_u16(normalize(d, self.lo, self.hi), (w, h))
