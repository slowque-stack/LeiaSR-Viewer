"""
Converting between 3D formats, for pictures and videos.

Any file the viewer opens (stereo side-by-side / top-bottom / crossed, MPO, JPS, L/R pairs,
image|depth, image + depth map, or plain 2D with an AI depth map) can be written as any of
OUT_FORMATS. Depth-based sources get their two eye views from the same occlusion-aware view
synthesis as the viewer's shader; stereo sources that need a depth map get one from the AI
model, estimated on the left view.

Used by the viewer's Export (E), the Batch convert window (B) and `--convert`.
"""

import os
import re
import threading
from fractions import Fraction

import cv2
import numpy as np

import media

# key, menu name, file name tag, works for videos
OUT_FORMATS = [
    ("sbs", "Side-by-side (full width)", "_SBS", True),
    ("hsbs", "Side-by-side (half width)", "_HSBS", True),
    ("sbs_rl", "Side-by-side crossed (R | L)", "_crossed", True),
    ("tb", "Top-bottom (full height)", "_TB", True),
    ("htb", "Top-bottom (half height)", "_HTB", True),
    ("anaglyph", "Anaglyph red-cyan", "_anaglyph", True),
    ("rgbd", "Image | depth (packed)", "_RGBD", True),
    ("depthmap", "Image + depth map file (16-bit PNG)", "_image", False),
    ("lr", "Left and right files (_L, _R)", "", False),
    ("mpo", "MPO stereo photo", "", False),
    ("jps", "JPS stereo photo", "", False),
    ("2d", "2D (left eye only)", "_2D", True),
]
FORMAT_KEYS = [f[0] for f in OUT_FORMATS]
FORMAT_NAMES = {f[0]: f[1] for f in OUT_FORMATS}
FORMAT_TAGS = {f[0]: f[2] for f in OUT_FORMATS}
VIDEO_FORMATS = [f[0] for f in OUT_FORMATS if f[3]]
IMAGE_OUT_EXT = [".jpg", ".png", ".webp", ".tif"]
VIDEO_OUT_EXT = [".mp4", ".mkv"]
FIXED_EXT = {"mpo": ".mpo", "jps": ".jps"}

# ffmpeg can copy these audio codecs into an .mp4; others are re-encoded as AAC
MP4_AUDIO = {"aac", "mp3", "ac3", "eac3", "opus", "flac", "alac"}


class Cancelled(Exception):
    pass


def default_opts(**kw):
    """Conversion settings; the names match the viewer's opts."""
    o = dict(depth_strength=3.0, depth_focus=0.5, swap=False, convergence=0, ref_w=3840,
             layout="auto", half=None, quality=95, pad169=True)
    o.update(kw)
    return o


# ---- reading a source ------------------------------------------------------------------
def load_still(path, choice="auto", half_choice=None, estimator=None, status=None, rgb=None, plugins=None):
    """A picture -> {"mode": "stereo"|"depth", "frames": [(a, b)], "par", "resolved"}.
    stereo: a, b are the left/right views; depth: a is the image, b a uint16 depth map.
    `estimator` is a callable returning the depth model (only called for 2D pictures).
    rgb: the file's picture, if it was read already. plugins: the plugin_host.Chain it goes through."""
    src = _read_still(path, choice, half_choice, rgb)
    a, b = src["frames"][0]
    if b is None:
        src["original"] = a  # as the file has it, for Apple SHARP
        if plugins:
            a = plugins.image(a.copy())  # it may be written to
        if status:
            status("estimating depth…")
        import depth
        b = depth.image_depth(estimator(), a)
        if plugins:
            a, b = plugins.depth(a, b)
    elif plugins:
        a, b = plugins.pair(a, b, src["mode"])
    src["frames"] = [(a, b)]
    return src


def _read_still(path, choice, half_choice, rgb):
    """load_still's result before any processing; a 2D picture has None for its depth map."""
    if choice == "auto":
        if path.lower().endswith(".mpo"):
            pair = media.read_mpo(path)
            if pair:
                return dict(frames=[pair], mode="stereo", par=(1.0, 1.0), resolved=("sbs", False))
        partner = media.find_partner(path)
        if partner and partner[0] == "pair":
            return dict(frames=[(media.read_image(partner[1]), media.read_image(partner[2]))],
                        mode="stereo", par=(1.0, 1.0), resolved=("sbs", False))
        if partner and partner[0] == "depth":
            return dict(frames=[(media.read_image(partner[1]), media.read_depth(partner[2]))],
                        mode="depth", par=(1.0, 1.0), resolved=("depth", False))
    rgb = media.read_image(path) if rgb is None else rgb
    if path.lower().endswith((".jps", ".pns")):  # JPEG/PNG stereo: crossed side-by-side
        lay, half = ("sbs_rl", False) if choice == "auto" else (choice, False)
    elif choice == "auto":
        lay, half = media.detect_layout(rgb, path)
    else:
        lay, half = choice, (media.layout_from_name(path)[1] or False)
    if half_choice is not None:
        half = half_choice
    if lay == "2d":
        return dict(frames=[(rgb, None)], mode="depth", par=(1.0, 1.0), resolved=("2d", False))
    a, b = media.split(rgb, lay)
    return dict(frames=[(a, b)], mode="depth" if lay == "depth" else "stereo",
                par=media.par_for(lay, half), resolved=(lay, half))


def video_layout(path, choice="auto", half_choice=None, f=None):
    """(layout, half) of a video: detected from a sample frame (f, if one was read already) or as chosen."""
    lay, half = choice, False
    if choice == "auto":
        f = media.video_sample(path) if f is None else f
        if f is None:
            raise RuntimeError("could not decode the video")
        lay, half = media.detect_layout(cv2.cvtColor(f, cv2.COLOR_BGR2RGB), path)
    elif choice != "2d":
        half = media.layout_from_name(path)[1] or False
    if half_choice is not None:
        half = half_choice
    return lay, half and lay not in ("2d", "depth")


# ---- view synthesis (CPU version of the viewer's shader) -------------------------------
def _shifted(d, off):
    """Depth rows sampled `off` grid pixels to the right of each pixel (linear, edge-clamped)."""
    gw = d.shape[1]
    i = int(np.floor(off))
    f = np.float32(off - i)
    j = np.arange(gw) + i
    a = d[:, np.clip(j, 0, gw - 1)]
    return a if f == 0 else a * (1 - f) + d[:, np.clip(j + 1, 0, gw - 1)] * f


def _source_offsets(d, k, focus, img_w):
    """For each output pixel of each eye, how far (uv) to the source pixel that lands there;
    the nearest surface wins and disocclusions are filled from the background side, as in the
    viewer's shader. The search samples depth at the same offsets for every pixel, so each
    shifted depth row is computed once and shared by both eyes."""
    gh, gw = d.shape
    reach = float(k) * max(focus, 1.0 - focus) + 1e-6
    n = int(min(128, max(8, np.ceil(2.0 * reach * gw))))  # about one grid pixel per step
    stp = 2.0 * reach / n
    edge = 3.0 / img_w
    big_step = np.float32(2.0 * stp / k) if k > 0 else np.float32(np.inf)  # |pd - cd| above this: an edge
    eyes = []
    pd0 = _shifted(d, -reach * gw)
    for sgn in (1.0, -1.0):
        ks = np.float32(sgn * k)
        eyes.append(dict(ks=ks, pe=np.float32(-reach) + ks * (pd0 - focus),
                         best=np.full((gh, gw), -1.0, np.float32), off=np.zeros((gh, gw), np.float32)))
    pd = pd0
    for i in range(1, n + 1):
        o = -reach + stp * i
        cd = _shifted(d, o * gw)
        rank = np.minimum(pd, cd)
        is_edge = np.abs(pd - cd) > big_step
        x_edge = np.where(pd < cd, np.float32(o - stp - edge), np.float32(o + edge))
        for e in eyes:
            ce = np.float32(o) + e["ks"] * (cd - focus)
            pe = e["pe"]
            upd = (pe * ce <= 0.0) & (rank > e["best"])
            if upd.any():
                np.copyto(e["best"], rank, where=upd)
                den = pe - ce
                den[den == 0.0] = 1.0
                x = np.float32(o - stp) + np.float32(stp) * (pe / den)
                np.copyto(e["off"], np.where(is_edge, x_edge, x), where=upd)
            e["pe"] = ce
        pd = cd
    return [e["off"] for e in eyes]


def synthesize(img, dep, strength, focus, grid_w=1280):
    """Image + depth (white = near) -> (left, right) views, same size as the image."""
    h, w = img.shape[:2]
    k = np.float32(0.5 * strength / 100.0)
    gw = min(w, grid_w)
    gh = max(1, int(round(h * gw / w)))
    scale = 65535.0 if dep.dtype == np.uint16 else 255.0
    d = cv2.resize(dep.astype(np.float32) / scale, (gw, gh), interpolation=cv2.INTER_AREA)
    map_y = np.broadcast_to(np.arange(h, dtype=np.float32)[:, None], (h, w))
    x = np.broadcast_to(np.arange(w, dtype=np.float32)[None], (h, w))
    views = []
    for off in _source_offsets(d, k, float(focus), w):
        map_x = x + cv2.resize(off * w, (w, h), interpolation=cv2.INTER_LINEAR)
        views.append(cv2.remap(img, map_x, np.ascontiguousarray(map_y), cv2.INTER_LINEAR,
                               borderMode=cv2.BORDER_CONSTANT, borderValue=0))
    return views[0], views[1]


# ---- building the output ---------------------------------------------------------------
def unsqueeze(img, par):
    """Half-width / half-height views back to their real shape."""
    if par == (1.0, 1.0):
        return img
    h, w = img.shape[:2]
    return cv2.resize(img, (int(round(w * par[0])), int(round(h * par[1]))), interpolation=cv2.INTER_CUBIC)


def _shift(img, dx):
    if not dx:
        return img
    m = np.float32([[1, 0, dx], [0, 1, 0]])
    return cv2.warpAffine(img, m, (img.shape[1], img.shape[0]), flags=cv2.INTER_LINEAR,
                          borderMode=cv2.BORDER_CONSTANT, borderValue=0)


def views(src, opts, grid_w=1280):
    """Source -> (left, right) at full size, with swap and convergence applied."""
    a, b = src["frames"][0]
    if src["mode"] == "depth":
        left, right = synthesize(a, b, opts["depth_strength"], opts["depth_focus"], grid_w)
    else:
        left, right = unsqueeze(a, src["par"]), unsqueeze(b, src["par"])
        if right.shape[:2] != left.shape[:2]:
            right = cv2.resize(right, (left.shape[1], left.shape[0]), interpolation=cv2.INTER_AREA)
    if opts.get("swap"):
        left, right = right, left
    conv = opts.get("convergence", 0)
    if conv:  # the viewer's convergence is in screen pixels; scale it to this picture
        dx = conv / 2.0 * left.shape[1] / float(opts.get("ref_w") or 3840)
        left, right = _shift(left, dx), _shift(right, -dx)
    return left, right


def image_and_depth(src, opts, depth_fn):
    """Source -> (image, uint16 depth the size of the image). Stereo sources: AI depth of the
    left view."""
    a, b = src["frames"][0]
    if src["mode"] == "depth":
        d = b if b.dtype == np.uint16 else b.astype(np.uint16) * 257
        if d.shape[:2] != a.shape[:2]:
            d = cv2.resize(d, (a.shape[1], a.shape[0]), interpolation=cv2.INTER_LINEAR)
        return a, d
    img = unsqueeze(b if opts.get("swap") else a, src["par"])
    d = depth_fn(img)
    if d.shape[:2] != img.shape[:2]:
        d = cv2.resize(d, (img.shape[1], img.shape[0]), interpolation=cv2.INTER_LINEAR)
    return img, d


# Dubois least-squares red-cyan anaglyph matrices
_ANA_L = np.float32([[0.456, 0.500, 0.176], [-0.040, -0.038, -0.016], [-0.015, -0.021, -0.005]])
_ANA_R = np.float32([[-0.043, -0.088, -0.002], [0.378, 0.734, -0.018], [-0.072, -0.113, 1.226]])


def anaglyph(left, right):
    out = cv2.transform(left.astype(np.float32), _ANA_L) + cv2.transform(right.astype(np.float32), _ANA_R)
    return np.clip(out, 0, 255).astype(np.uint8)


def _half(img, axis):
    h, w = img.shape[:2]
    size = (max(1, w // 2), h) if axis == 1 else (w, max(1, h // 2))
    return cv2.resize(img, size, interpolation=cv2.INTER_AREA)


DISPLAY_ASPECT = 16 / 9


def pad_aspect(img, aspect=DISPLAY_ASPECT, edge=False):
    """Pad a picture with black bars (or, edge=True, its own edge values: for depth maps, so the
    bars sit at the depth of the picture's border) to the display's shape, centred."""
    h, w = img.shape[:2]
    if not h or not w or abs(w / h - aspect) < 0.005:
        return img
    nw, nh = (int(round(h * aspect)), h) if w / h < aspect else (w, int(round(w / aspect)))
    top, left = (nh - h) // 2, (nw - w) // 2
    if edge:
        return cv2.copyMakeBorder(img, top, nh - h - top, left, nw - w - left, cv2.BORDER_REPLICATE)
    return cv2.copyMakeBorder(img, top, nh - h - top, left, nw - w - left, cv2.BORDER_CONSTANT,
                              value=(0,) * (img.shape[2] if img.ndim == 3 else 1))


def render(fmt, src, opts, depth_fn, grid_w=1280):
    """Source -> [(suffix, array)]: the pictures to write for this format. Depth maps are
    uint16 arrays; everything else RGB uint8. mpo/jps return the two views.
    opts["pad169"]: pad each view to 16:9 so the display shows it whole instead of stretched."""
    pad = pad_aspect if opts.get("pad169") else (lambda img, edge=False: img)
    if fmt in ("rgbd", "depthmap"):
        img, d = image_and_depth(src, opts, depth_fn)
        img, d = pad(img), pad(d, edge=True)
        if fmt == "depthmap":
            return [("", img), ("_depth", d)]
        g = (d >> 8).astype(np.uint8)
        return [("", np.hstack([img, np.dstack([g, g, g])]))]
    if fmt == "2d":
        a = src["frames"][0][0]
        if src["mode"] == "depth":
            return [("", pad(a))]
        b = src["frames"][0][1]
        return [("", pad(unsqueeze(b if opts.get("swap") else a, src["par"])))]
    left, right = views(src, opts, grid_w)
    left, right = pad(left), pad(right)
    if fmt == "sbs":
        return [("", np.hstack([left, right]))]
    if fmt == "hsbs":
        return [("", np.hstack([_half(left, 1), _half(right, 1)]))]
    if fmt in ("sbs_rl", "jps"):
        return [("", np.hstack([right, left]))]
    if fmt == "tb":
        return [("", np.vstack([left, right]))]
    if fmt == "htb":
        return [("", np.vstack([_half(left, 0), _half(right, 0)]))]
    if fmt == "anaglyph":
        return [("", anaglyph(left, right))]
    if fmt in ("lr", "mpo"):
        return [("_L", left), ("_R", right)]
    raise ValueError("unknown output format: %s" % fmt)


# ---- writing ---------------------------------------------------------------------------
def save_image(path, arr, quality=95):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".jps":
        ext = ".jpg"
    if arr.ndim == 3:
        arr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
    params = []
    if ext in (".jpg", ".jpeg"):
        params = [cv2.IMWRITE_JPEG_QUALITY, int(quality)]
    elif ext == ".webp":
        params = [cv2.IMWRITE_WEBP_QUALITY, int(quality)]
    ok, buf = cv2.imencode(ext, arr, params)
    if not ok:
        raise RuntimeError("could not encode %s" % os.path.basename(path))
    buf.tofile(path)  # works with non-ASCII paths


def save_mpo(path, left, right, quality=95):
    from PIL import Image
    Image.fromarray(left).save(path, format="MPO", save_all=True, append_images=[Image.fromarray(right)],
                               quality=int(quality))


def _with_suffix(path, suffix, ext=None):
    stem, e = os.path.splitext(path)
    return stem + suffix + (ext or e)


def output_paths(out_path, fmt):
    """Every file a conversion to out_path writes (lr: name_L / name_R; depthmap: + name_depth.png)."""
    if fmt == "lr":
        return [_with_suffix(out_path, "_L"), _with_suffix(out_path, "_R")]
    if fmt == "depthmap":
        return [out_path, _with_suffix(out_path, "_depth", ".png")]
    return [out_path]


# layout words in file names (see media.layout_from_name), and this module's own tags
_NAME_TAGS = {"sbs", "hsbs", "fsbs", "lr", "rl", "tb", "htb", "ou", "hou", "tab", "htab", "bt", "half", "h",
              "crossed", "cross", "parallel", "sidebyside", "topbottom", "overunder", "rgbd", "2d",
              "anaglyph", "image", "converted", "3dsbs", "imagedepth", "2dplusdepth", "2dz"}


def _strip_tags(stem):
    """'clip_HSBS' -> 'clip': a converted file must not keep the old layout in its name, or the
    viewer would read the old layout from it."""
    parts = re.split(r"([_\-. ]+)", stem)  # words and their separators
    while len(parts) >= 3 and parts[-1].lower() in _NAME_TAGS:
        parts = parts[:-2]
    return "".join(parts) or stem


def default_output(path, fmt, out_dir=None, image_ext=".jpg", video_ext=".mp4"):
    """Where a batch conversion writes `path` to: out_dir (default: next to it), the file's
    name with the format's tag, so the viewer recognises the layout when it opens it."""
    d, name = os.path.split(os.path.abspath(path))
    stem = os.path.splitext(name)[0]
    partner = media.find_partner(path) if media.kind(path) == "image" else None
    if partner and partner[0] == "pair":  # trip_L.jpg + trip_R.jpg -> trip
        stem = next((stem[:-len(t)] for t in media.LEFT_TAGS + media.RIGHT_TAGS
                     if stem.lower().endswith(t) and len(stem) > len(t)), stem)
    stem = _strip_tags(stem)
    if media.kind(path) == "video":
        ext = video_ext
    else:
        ext = FIXED_EXT.get(fmt) or (".png" if fmt == "depthmap" and image_ext in (".jpg", ".webp")
                                     else image_ext)
    out = os.path.join(out_dir or d, stem + FORMAT_TAGS[fmt] + ext)
    if any(os.path.normcase(p) == os.path.normcase(os.path.abspath(path)) for p in output_paths(out, fmt)):
        out = os.path.join(out_dir or d, stem + FORMAT_TAGS[fmt] + "_converted" + ext)
    return out


class Converter:
    """Converts files; the depth model is loaded on first use and shared."""

    def __init__(self, estimator, plugins=None):
        self._estimator = estimator  # callable returning a depth.DepthEstimator
        self.plugins = plugins  # a plugin_host.Manager: files go through the plugins that are on
        self.cancel = threading.Event()

    def estimator(self):
        return self._estimator()

    def _image_depth(self, rgb):
        import depth
        return depth.image_depth(self.estimator(), rgb)

    def convert(self, path, out_path, fmt, opts, progress=None, status=None, src=None):
        """Convert one file; returns the paths written. progress(fraction) is called for videos.
        src: what to save instead of reading path, as load_still returns it (a 3D model's views)."""
        if fmt not in FORMAT_KEYS:
            raise ValueError("unknown output format: %s" % fmt)
        k = "image" if src else media.kind(path)
        if k == "video":
            if fmt not in VIDEO_FORMATS:
                raise RuntimeError("%s is for pictures only" % FORMAT_NAMES[fmt])
            return self.convert_video(path, out_path, fmt, opts, progress, status)
        if k != "image":
            raise RuntimeError("not a picture or video")
        if not src:
            chain = self.plugins.chain(strict=True, path=path, status=status) if self.plugins else None
            src = load_still(path, opts.get("layout", "auto"), opts.get("half"), self.estimator, status, plugins=chain)
        if self.cancel.is_set():
            raise Cancelled()
        if status:
            status("rendering…")
        parts = render(fmt, src, opts, self._image_depth)
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        q = opts.get("quality", 95)
        if fmt == "mpo":
            save_mpo(out_path, parts[0][1], parts[1][1], q)
            return [out_path]
        written = []
        for (suffix, arr), p in zip(parts, output_paths(out_path, fmt)):
            save_image(p, arr, q)
            written.append(p)
        return written

    # ---- video ------------------------------------------------------------------------
    def convert_video(self, path, out_path, fmt, opts, progress=None, status=None):
        import av
        import depth
        lay, half = video_layout(path, opts.get("layout", "auto"), opts.get("half"))
        par = media.par_for(lay, half)
        vd = None
        if lay == "2d" or (fmt == "rgbd" and lay != "depth"):
            if status:
                status("starting AI depth…")
            vd = depth.VideoDepth(self.estimator(), short=518, max_long=1036)

        chain = self.plugins.chain(video=True, strict=True, path=path) if self.plugins else None

        def source(rgb):
            mode = "depth" if lay in ("2d", "depth") else "stereo"
            if chain:
                chain.next_frame()
            if lay == "2d":
                a = chain.image(rgb) if chain else rgb
                b = vd.depth(a)
                a, b = chain.depth(a, b) if chain else (a, b)
            else:
                a, b = media.split(rgb, lay)
                a, b = chain.pair(a, b, mode) if chain else (a, b)
            return dict(mode=mode, frames=[(a, b)], par=par)

        stem, ext = os.path.splitext(out_path)
        tmp = stem + ".partial" + ext
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        inp = av.open(path)
        out = None
        try:
            vin = inp.streams.video[0]
            vin.thread_type = "AUTO"
            ain = inp.streams.audio[0] if inp.streams.audio else None
            duration = (inp.duration / 1e6) if inp.duration else (
                float(vin.duration * vin.time_base) if vin.duration else 0.0)
            rate = vin.average_rate or vin.guessed_rate or Fraction(30)
            out = av.open(tmp, "w", format="matroska" if ext.lower() == ".mkv" else "mp4")
            vout = aout = None
            copy_audio = ain is not None and (ext.lower() == ".mkv" or ain.codec_context.name in MP4_AUDIO)
            waiting = []  # audio packets read before the first video frame fixed the output size
            last_pts = None
            n = 0

            def audio(packet):
                if packet.dts is None and copy_audio:
                    return
                if copy_audio:
                    packet.stream = aout
                    out.mux(packet)
                else:
                    for fr in packet.decode():
                        fr.pts = None
                        out.mux(aout.encode(fr))

            streams = [vin] + ([ain] if ain is not None else [])
            for packet in inp.demux(*streams):
                if self.cancel.is_set():
                    raise Cancelled()
                if packet.stream.type == "audio":
                    if vout is None:
                        waiting.append(packet)
                    else:
                        audio(packet)
                    continue
                for fr in packet.decode():
                    rgb = fr.to_ndarray(format="rgb24")
                    img = render(fmt, source(rgb), opts, vd.depth if vd else None, grid_w=960)[0][1]
                    img = img[:img.shape[0] // 2 * 2, :img.shape[1] // 2 * 2]  # yuv420p needs even sizes
                    if vout is None:
                        vout = _video_stream(out, img.shape[1], img.shape[0], rate, vin.time_base)
                        if ain is not None:
                            if copy_audio:
                                aout = out.add_stream_from_template(ain)
                            else:
                                aout = out.add_stream("aac", rate=ain.codec_context.sample_rate or 48000)
                                aout.bit_rate = 192000
                        for p in waiting:
                            audio(p)
                        waiting = []
                    elif img.shape[:2] != (vout.height, vout.width):  # a plugin gave a frame another size
                        img = cv2.resize(img, (vout.width, vout.height), interpolation=cv2.INTER_AREA)
                    pts = fr.pts if fr.pts is not None else int(n / rate / vin.time_base)
                    if last_pts is not None and pts <= last_pts:
                        pts = last_pts + 1
                    last_pts = pts
                    vf = av.VideoFrame.from_ndarray(np.ascontiguousarray(img), format="rgb24")
                    vf.pts, vf.time_base = pts, vin.time_base
                    out.mux(vout.encode(vf))
                    n += 1
                    if progress and duration > 0 and fr.time is not None:
                        progress(min(1.0, fr.time / duration))
            if vout is None:
                raise RuntimeError("no video frames could be decoded")
            out.mux(vout.encode(None))
            if aout is not None and not copy_audio:
                out.mux(aout.encode(None))
            out.close()
            out = None
        except BaseException:
            if out is not None:
                try:
                    out.close()
                except Exception:
                    pass
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        finally:
            inp.close()
        os.replace(tmp, out_path)
        return [out_path]


def _video_stream(out, w, h, rate, time_base):
    import av
    for codec, options in (("libx264", {"crf": "18", "preset": "medium"}), ("h264_mf", {}), ("mpeg4", {})):
        if codec in av.codecs_available:
            break
    s = out.add_stream(codec, rate=rate, options=options)
    s.width, s.height, s.pix_fmt = w, h, "yuv420p"
    s.time_base = time_base
    s.codec_context.time_base = time_base
    if codec != "libx264":
        s.bit_rate = int(w * h * float(rate) * 0.15)
    return s


# ---- collecting files ------------------------------------------------------------------
OUT_SUBDIR = "converted"


def out_dir_for(path, out_dir=None):
    """Batch output folder: the one chosen, or a 'converted' folder next to the file."""
    return out_dir or os.path.join(os.path.dirname(os.path.abspath(path)), OUT_SUBDIR)


def collect(paths, recursive=False, skip_dirs=(), kinds=("image", "video")):
    """Pictures and videos from files and folders (companion right-eye / depth files are
    left out: they are read with their partner; earlier output folders are skipped)."""
    skip = {os.path.normcase(os.path.abspath(d)) for d in skip_dirs if d}
    out, seen = [], set()

    def add(f):
        key = os.path.normcase(os.path.abspath(f))
        if key not in seen and media.kind(f) in kinds:
            seen.add(key)
            out.append(os.path.abspath(f))

    for p in paths:
        if os.path.isdir(p):
            for root, dirs, names in os.walk(p):
                dirs[:] = sorted((x for x in dirs if os.path.normcase(os.path.join(root, x)) not in skip
                                  and x.lower() != OUT_SUBDIR),
                                 key=media._natural) if recursive else []
                for n in sorted(names, key=media._natural):
                    f = os.path.join(root, n)
                    if media.kind(f) in kinds and not media.is_companion(f):
                        add(f)
        elif os.path.isfile(p):
            add(p)
    return out
