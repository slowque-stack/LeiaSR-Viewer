"""
Live sources: cameras (DirectShow), network streams (RTSP, RTMP, SRT, UDP, HLS, MJPEG over HTTP)
and scanners (Windows Image Acquisition). A live source has no length and no seeking; the
viewer shows the newest frame, dropping frames that arrive while one is being processed so
the picture stays close to real time.
"""

import os
import re
import subprocess
import tempfile
import threading
import time
import urllib.parse

import av
import av.logging

import leiasr_core as core
import webvideo

CAMERA_PREFIX = "camera:"
STREAM_SCHEMES = ("rtsp", "rtsps", "rtmp", "rtmps", "srt", "udp", "tcp", "rtp", "mms", "mmsh")
STREAM_EXT = (".m3u8", ".mpd", ".ts", ".mjpg", ".mjpeg", ".cgi")
SCAN_FOLDER = os.path.join(tempfile.gettempdir(), "LeiaSR Viewer", "Scans")


# ---- what a source is -----------------------------------------------------------------
def is_stream_url(url):
    """A link to play live rather than download: a streaming protocol, or an http(s) link to
    an HLS / DASH play list, an MPEG-TS stream or an MJPEG camera."""
    u = urllib.parse.urlparse((url or "").strip())
    if u.scheme.lower() in STREAM_SCHEMES:
        return True
    return u.scheme.lower() in ("http", "https") and u.path.lower().endswith(STREAM_EXT)


def is_source(text):
    """A camera, a stream, or a video site's page (played straight from the site, see webvideo)."""
    return bool(text) and (text.startswith(CAMERA_PREFIX) or is_stream_url(text) or webvideo.is_page(text))


def is_link_source(url):
    """A link the viewer plays from the network rather than downloads."""
    return is_stream_url(url) or webvideo.is_page(url)


def camera(name):
    return CAMERA_PREFIX + name


def describe(source):
    """Short name for the title bar."""
    if source.startswith(CAMERA_PREFIX):
        return source[len(CAMERA_PREFIX):]
    if webvideo.title(source):
        return webvideo.title(source)
    u = urllib.parse.urlparse(source)
    tail = os.path.basename(urllib.parse.unquote(u.path.rstrip("/")))
    return "%s://%s%s" % (u.scheme, u.hostname or "", ("/\u2026/" + tail) if tail else "")


def list_cameras():
    """Names of the video capture devices, as DirectShow lists them."""
    av.logging.set_level(av.logging.INFO)
    try:
        with av.logging.Capture(local=False) as logs:
            try:
                av.open("dummy", format="dshow", options={"list_devices": "true"})
            except Exception:
                pass  # listing always ends with an error
    finally:
        av.logging.set_level(None)
    text = "".join(line[2] for line in logs if line[1] == "dshow")
    return list(dict.fromkeys(re.findall(r'"([^"]+)" \(video\)', text)))


def _open_args(source):
    if source.startswith(CAMERA_PREFIX):
        return "video=" + source[len(CAMERA_PREFIX):], "dshow", {"rtbufsize": "256M"}
    opts = {"fflags": "nobuffer", "flags": "low_delay"}
    scheme = urllib.parse.urlparse(source).scheme.lower()
    if scheme in ("rtsp", "rtsps"):
        opts["rtsp_transport"] = "tcp"
    elif scheme in ("udp", "rtp"):
        opts.update(fifo_size="1000000", overrun_nonfatal="1")
    return source, None, opts


def _reason(e):
    """FFmpeg's error, said plainly."""
    text = str(e).strip()
    low = text.lower()
    if "immediate exit requested" in low or "timed out" in low or "timeout" in low:
        return "no picture from the source"
    if "connection refused" in low:
        return "the server refused the connection"
    if "i/o error" in low or "input/output error" in low:
        return ("the camera is in use by another program, or unplugged" if "'video=" in low
                else "the stream could not be read")
    if "server returned 404" in low or "not found" in low:
        return "the stream was not found (404)"
    if "invalid data" in low:
        return "this is not a stream the viewer can read"
    return re.sub(r"^\[Errno -?\d+\]\s*", "", text) or type(e).__name__


# ---- the source ----------------------------------------------------------------------
class LiveSource:
    """Same interface as leiasr_core.VideoSource. Two threads: one reads frames as they come,
    one turns the newest into a view pair (split, or AI depth)."""

    live = True

    def __init__(self, source, name=""):
        self.source = source
        self.name = name or describe(source)
        self.frame_fn = None
        self.fps = 30.0
        self.duration = 0.0
        self.clock = self.shown = self.lap = 0.0
        self.audio = None
        self.error = ""       # why the source is not delivering, shown in the title
        self.raw = None       # newest decoded frame (BGR), waiting to be processed
        self.first = None     # first frame, for layout detection
        self.out = None       # newest view pair, waiting to be shown
        self.count = 0
        self.fresh = time.perf_counter()  # when there was last a new view pair
        self.failed = False
        self.cond = threading.Condition()
        self.alive = True
        self.last_clock = None
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        self.worker = None

    # -- set up --
    def first_frame(self, timeout):
        """The first frame (BGR) once the source delivers, or raises with the reason."""
        end = time.perf_counter() + timeout
        with self.cond:
            while self.first is None and self.alive and time.perf_counter() < end:
                if self.failed:
                    break  # a camera that failed to open does not come back by waiting
                self.cond.wait(0.1)
        if self.first is None:
            raise RuntimeError(self.error or "no picture arrived within %d seconds" % timeout)
        return self.first

    def start(self, frame_fn):
        self.frame_fn = frame_fn
        self.worker = threading.Thread(target=self._process, daemon=True)
        self.worker.start()

    # -- threads --
    def _read(self):
        url, fmt, opts = _open_args(self.source)
        tries = 0
        while self.alive:
            tries += 1
            c = None
            try:
                c = av.open(url, format=fmt, options=opts, timeout=(15.0, 5.0))
                s = c.streams.video[0]
                s.thread_type = "AUTO"
                rate = s.average_rate or s.guessed_rate
                if rate:
                    self.fps = float(rate)
                self.error = ""
                for frame in c.decode(s):
                    if not self.alive:
                        break
                    img = frame.to_ndarray(format="bgr24")
                    with self.cond:
                        if self.first is None:
                            self.first = img
                        self.raw = img
                        self.cond.notify_all()
                if self.alive:
                    self.error = "the stream ended"
            except Exception as e:
                if self.alive:
                    self.error = _reason(e)
                    print("[LeiaSR] live source %s: %s" % (self.name, self.error), flush=True)
            finally:
                if c is not None:
                    try:
                        c.close()
                    except Exception:
                        pass
            if self.source.startswith(CAMERA_PREFIX) and self.first is None and tries >= 4:
                self.failed = True
                break  # the camera could not be opened (in use by another program, unplugged)
            for _ in range(10 if self.first is None else 20):  # try again: a dropped stream often comes back
                if not self.alive:
                    return
                time.sleep(0.1)
            if self.alive:
                self.error = "reconnecting\u2026" if not self.error else self.error + ", reconnecting\u2026"

    def _process(self):
        while self.alive:
            with self.cond:
                while self.raw is None and self.alive:
                    self.cond.wait(0.2)
                img, self.raw = self.raw, None
            if img is None:
                continue
            try:
                pair = self.frame_fn(img)
            except Exception as e:
                print("[LeiaSR] live frame failed: %s" % e, flush=True)
                continue
            self.out = pair
            self.count += 1
            self.fresh = time.perf_counter()

    # -- the viewer's side --
    def waiting(self, playing, now):
        """What keeps the next picture from coming, or ""."""
        if self.failed or not playing or now - self.fresh < 2.0:
            return ""
        return self.error or ("waiting for the stream\u2026" if self.count else "making the 3D picture\u2026")

    def poll(self):
        paused = self.last_clock is not None and self.clock == self.last_clock
        self.last_clock = self.clock
        out, self.out = self.out, None
        if out is None or paused:  # paused: the picture on screen stays
            return None
        self.shown = self.clock
        return out

    def seek(self, t):
        pass

    def sync_audio(self, playing, now):
        pass

    def close(self):
        self.alive = False
        with self.cond:
            self.cond.notify_all()
        for t in (self.worker, self.reader):
            if t is not None:
                t.join(3.0)  # a camera is free for the next one once its reader has let go


# ---- scanner ---------------------------------------------------------------------------
_WIA_PNG = "{B96B3CAF-0728-11D3-9D7B-0000F81EF32E}"
_SCAN_PS = r"""
$ErrorActionPreference = 'Stop'
try {
    $d = New-Object -ComObject WIA.CommonDialog
    $img = $d.ShowAcquireImage(1, 1, 0, '%s', $true, $true, $false)
} catch {
    [Console]::Out.Write('ERR ' + $_.Exception.Message); exit 2
}
if ($img -eq $null) { [Console]::Out.Write('CANCEL'); exit 1 }
if ($img.FormatID -ne '%s') {
    $p = New-Object -ComObject WIA.ImageProcess
    $p.Filters.Add($p.FilterInfos.Item('Convert').FilterID)
    $p.Filters.Item(1).Properties.Item('FormatID').Value = '%s'
    $img = $p.Apply($img)
}
$img.SaveFile('%s')
[Console]::Out.Write('OK')
"""


class ScanCancelled(Exception):
    pass


def scan():
    """Windows' own scan dialog (pick the scanner, preview, scan); returns the PNG's path."""
    os.makedirs(SCAN_FOLDER, exist_ok=True)
    for f in os.listdir(SCAN_FOLDER):  # scans older than a day are cleared
        p = os.path.join(SCAN_FOLDER, f)
        try:
            if time.time() - os.path.getmtime(p) > 86400:
                os.remove(p)
        except OSError:
            pass
    path = os.path.join(SCAN_FOLDER, time.strftime("Scan %Y-%m-%d %H.%M.%S.png"))
    script = _SCAN_PS % (_WIA_PNG, _WIA_PNG, _WIA_PNG, path.replace("'", "''"))
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-STA", "-Command", script],
                       capture_output=True, text=True, creationflags=0x08000000)  # CREATE_NO_WINDOW
    out = (r.stdout or "").strip()
    if out == "CANCEL":
        raise ScanCancelled()
    if not out.startswith("OK") or not os.path.isfile(path):
        msg = out[4:] if out.startswith("ERR ") else (r.stderr or out or "the scan failed").strip()
        if "0x80210015" in msg or "No WIA device" in msg:
            msg = "no scanner was found. Connect one and switch it on, then try again."
        raise RuntimeError(msg)
    return path


def split_fn(layout, invert=False):
    return lambda f: core.split_frame(f, layout, invert)
