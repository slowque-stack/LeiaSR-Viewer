"""
Record: writes what the viewer shows, in a stereo format (side-by-side, top-bottom, anaglyph,
...), to a video file or to a live stream (RTMP, SRT, UDP, TCP, RTSP). Frames carry the time
they were shown, so pictures held on screen and paused videos keep their real length.
"""

import os
import queue
import threading
import time
import urllib.parse
from fractions import Fraction

import av
import cv2
import numpy as np

import convert

FORMATS = ["sbs", "hsbs", "sbs_rl", "tb", "htb", "anaglyph", "rgbd", "2d"]
FILE_EXT = [".mp4", ".mkv"]
MAX_W, MAX_H = 3840, 2160
STREAM_MUX = {"rtmp": "flv", "rtmps": "flv", "srt": "mpegts", "udp": "mpegts", "tcp": "mpegts",
              "rtp": "rtp_mpegts", "rtsp": "rtsp", "rtsps": "rtsp"}


def is_stream_target(target):
    return urllib.parse.urlparse(target or "").scheme.lower() in STREAM_MUX


def _even_size(w, h):
    s = min(1.0, MAX_W / float(w), MAX_H / float(h))
    return max(2, int(w * s) // 2 * 2), max(2, int(h * s) // 2 * 2)


def _fit(img, w, h):
    """img letterboxed into w x h (the first frame's size sets the video's size)."""
    ih, iw = img.shape[:2]
    if (iw, ih) == (w, h):
        return img
    s = min(w / float(iw), h / float(ih))
    nw, nh = max(1, int(iw * s)), max(1, int(ih * s))
    small = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR)
    out = np.zeros((h, w, 3), np.uint8)
    x, y = (w - nw) // 2, (h - nh) // 2
    out[y:y + nh, x:x + nw] = small
    return out


def _smaller(src, max_w=1920):
    """Views wider than max_w are drawn at max_w: the video is at most 3840 wide for two views,
    and making views from depth costs in proportion to their size."""
    a, b = src["frames"][0]
    w = a.shape[1] * (src["par"][0] if src["mode"] == "stereo" else 1.0)
    if w <= max_w:
        return src
    s = max_w / float(w)
    size = (max(2, int(a.shape[1] * s)), max(2, int(a.shape[0] * s)))
    a = cv2.resize(a, size, interpolation=cv2.INTER_AREA)
    if src["mode"] == "stereo":
        b = cv2.resize(b, (max(2, int(b.shape[1] * s)), max(2, int(b.shape[0] * s))), interpolation=cv2.INTER_AREA)
    return dict(src, frames=[(a, b)])  # a depth map is resized to the picture by the view maker


class Recorder:
    def __init__(self, target, fmt, depth_fn=None):
        self.target, self.fmt, self.depth_fn = target, fmt, depth_fn
        self.stream = is_stream_target(target)
        self.name = target if self.stream else os.path.basename(target)
        self.q = queue.Queue(maxsize=2)
        self.t0 = None
        self.frames = self.dropped = 0
        self.error = ""
        self.done = False
        self.codec = ""
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def seconds(self):
        return 0.0 if self.t0 is None else time.perf_counter() - self.t0

    def push(self, src, opts, grid_w=640):
        """A new picture on screen: src as convert.render takes it, opts the view settings.
        grid_w: detail of views made from depth (640 keeps up with video; 1280 for pictures)."""
        now = time.perf_counter()
        if self.t0 is None:
            self.t0 = now
        item = (src, opts, now - self.t0, grid_w)
        try:
            self.q.put_nowait(item)
        except queue.Full:  # the encoder is behind: keep the newest picture
            try:
                self.q.get_nowait()
                self.dropped += 1
            except queue.Empty:
                pass
            try:
                self.q.put_nowait(item)
            except queue.Full:
                self.dropped += 1

    def stop(self):
        """Ends the recording; the file is finished on the recorder's thread."""
        end = self.seconds()
        while True:
            try:
                self.q.put(("end", None, end, 0), timeout=0.5)
                return
            except queue.Full:
                try:
                    self.q.get_nowait()
                except queue.Empty:
                    pass

    # ---- thread ----------------------------------------------------------------------
    ENCODERS = (("h264_nvenc", {"preset": "p4", "rc": "vbr", "cq": "21"}),
                ("h264_amf", {"quality": "balanced", "rc": "cqp", "qp_i": "20", "qp_p": "22"}),
                ("h264_qsv", {"preset": "faster", "global_quality": "22"}),
                ("libx264", {"preset": "veryfast", "crf": "20"}),
                ("h264_mf", {}), ("mpeg4", {}))

    def _container(self):
        if self.stream:
            scheme = urllib.parse.urlparse(self.target).scheme.lower()
            return av.open(self.target, "w", format=STREAM_MUX[scheme], timeout=(10.0, 10.0),
                           options={"rtsp_transport": "tcp"} if scheme.startswith("rtsp") else {})
        os.makedirs(os.path.dirname(os.path.abspath(self.target)), exist_ok=True)
        mkv = self.target.lower().endswith(".mkv")
        return av.open(self.target, "w", format="matroska" if mkv else "mp4",
                       options={} if mkv else {"movflags": "+faststart"})

    def _open(self, w, h):
        """Container and H.264 stream: a GPU encoder when there is one, else the CPU's."""
        last = None
        for codec, options in self.ENCODERS:
            if codec not in av.codecs_available:
                continue
            if self.stream and codec == "libx264":
                options = dict(options, tune="zerolatency")
            out = self._container()
            try:  # a GPU encoder is listed even without its GPU: opening it tells
                s = out.add_stream(codec, rate=30, options=options)
                s.width, s.height, s.pix_fmt = w, h, "yuv420p"
                s.time_base = s.codec_context.time_base = Fraction(1, 1000)
                s.codec_context.gop_size = 60
                if codec in ("h264_mf", "mpeg4") or (self.stream and codec != "libx264"):
                    s.bit_rate = int(min(w * h * 30 * 0.12, 40e6))
                s.codec_context.open()
                self.codec = codec
                return out, s
            except Exception as e:
                last = e
                try:
                    out.close()
                except Exception:
                    pass
        raise RuntimeError("no video encoder could be opened: %s" % last)

    def _run(self):
        out = s = None
        size = None
        last_pts, last_img = -1, None

        def write(img, t):
            nonlocal last_pts
            pts = max(int(t * 1000), last_pts + 1)
            last_pts = pts
            f = av.VideoFrame.from_ndarray(img, format="rgb24")
            f.pts = pts
            f.time_base = Fraction(1, 1000)
            for p in s.encode(f):
                out.mux(p)

        try:
            while True:
                src, opts, t, grid_w = self.q.get()
                if src == "end":
                    if last_img is not None:  # the last picture lasts until the recording stops
                        write(last_img, t)
                    break
                img = convert.render(self.fmt, _smaller(src), opts, self.depth_fn, grid_w)[0][1]
                if img.ndim == 2:
                    img = np.dstack([img, img, img])
                if size is None:
                    size = _even_size(img.shape[1], img.shape[0])
                    out, s = self._open(*size)
                img = np.ascontiguousarray(_fit(img, *size))
                write(img, t)
                last_img = img
                self.frames += 1
            if s is not None:
                for p in s.encode(None):
                    out.mux(p)
        except Exception as e:
            self.error = str(e).strip() or type(e).__name__
            print("[LeiaSR] recording to %s failed: %s" % (self.name, self.error), flush=True)
        finally:
            if out is not None:
                try:
                    out.close()
                except Exception:
                    pass
            self.done = True
