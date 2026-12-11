"""
Open URL: downloads a picture or video from a direct link into the temp folder, so the
viewer can open it like any file.
"""

import hashlib
import mimetypes
import os
import re
import shutil
import tempfile
import time
import urllib.parse
import urllib.request

import media

USER_AGENT = "LeiaSR-Viewer"
FOLDER = os.path.join(tempfile.gettempdir(), "LeiaSR Viewer", "Downloads")
KEEP_SECONDS = 86400  # downloads older than a day are cleared
# files added to the play list from a browser are kept here, since FOLDER is cleared
KEEP_FOLDER = os.path.join(os.path.expanduser("~"), "Downloads", "LeiaSR Viewer")
TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif",
         "image/bmp": ".bmp", "image/tiff": ".tif", "image/heic": ".heic", "image/avif": ".avif",
         "image/x-mpo": ".mpo", "image/mpo": ".mpo", "video/mp4": ".mp4", "video/webm": ".webm",
         "video/quicktime": ".mov", "video/x-matroska": ".mkv", "video/x-msvideo": ".avi",
         "video/mpeg": ".mpg", "model/gltf-binary": ".glb", "model/stl": ".stl", "model/obj": ".obj"}


class NotMedia(Exception):
    pass


class Cancelled(Exception):
    pass


class IsStream(Exception):
    """The link is a live stream (HLS, MPEG-TS, MJPEG): play it live instead of downloading."""


STREAM_TYPES = ("application/vnd.apple.mpegurl", "application/x-mpegurl", "audio/mpegurl", "audio/x-mpegurl",
                "video/mp2t", "multipart/x-mixed-replace", "application/dash+xml")


def is_url(text):
    return bool(re.match(r"(?i)^https?://\S+$", (text or "").strip()))


def keep(path):
    """Copy a download into KEEP_FOLDER so it outlives the temporary folder; returns the copy.
    The same file kept earlier is reused rather than copied again."""
    import filecmp
    os.makedirs(KEEP_FOLDER, exist_ok=True)
    stem, ext = os.path.splitext(os.path.basename(path))
    n = 1
    while True:
        dest = os.path.join(KEEP_FOLDER, stem + ("" if n == 1 else " (%d)" % n) + ext)
        if not os.path.exists(dest):
            shutil.copy2(path, dest)
            return dest
        if filecmp.cmp(dest, path, shallow=False):
            return dest
        n += 1


def _clean_old():
    """Remove downloads (one folder per link) that are older than a day."""
    for f in os.listdir(FOLDER):
        p = os.path.join(FOLDER, f)
        try:
            if time.time() - os.path.getmtime(p) > KEEP_SECONDS:
                if os.path.isdir(p):
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    os.remove(p)
        except OSError:
            pass


def _name(url, content_type):
    """A file name with an extension the viewer knows, from the link or the server's type."""
    path = urllib.parse.unquote(urllib.parse.urlparse(url).path)
    stem, ext = os.path.splitext(os.path.basename(path.rstrip("/")))
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem).strip(" .")[:120] or "download"
    if not media.kind("x" + ext):
        ext = TYPES.get(content_type) or mimetypes.guess_extension(content_type or "") or ""
        if ext == ".jpe":
            ext = ".jpg"
    if not media.kind("x" + ext):
        if content_type.startswith(("text/", "application/xhtml", "application/json")):
            raise NotMedia("the link is a web page, not a picture or video. Copy the address of the "
                           "picture or video itself (right-click it, then Copy image address).")
        raise NotMedia("the link is not a picture or video this viewer knows (%s)" % (content_type or ext or "?"))
    return stem + ext.lower()


def fetch(url, progress=None, cancelled=lambda: False, referer=""):
    """Download url; returns the file's path. progress(done_bytes, total_bytes or 0).
    referer: the page the link came from, which some sites ask for before they serve a picture."""
    if not is_url(url):
        raise NotMedia("only http:// and https:// links can be opened")
    os.makedirs(FOLDER, exist_ok=True)
    _clean_old()
    headers = {"User-Agent": USER_AGENT}
    if referer and is_url(referer):
        headers["Referer"] = referer
    req = urllib.request.Request(url.strip(), headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        if resp.headers.get_content_type() in STREAM_TYPES:
            raise IsStream()
        name = _name(resp.geturl(), resp.headers.get_content_type())
        total = int(resp.headers.get("Content-Length") or 0)
        # one folder per link keeps the server's file name; opening the same link again reuses
        # a complete earlier download instead of fetching a second copy
        folder = os.path.join(FOLDER, hashlib.sha1(url.strip().encode("utf-8")).hexdigest()[:12])
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, name)
        if os.path.isfile(path) and total and os.path.getsize(path) == total:
            now = time.time()
            os.utime(path, (now, now))
            os.utime(folder, (now, now))
            return path
        part = path + ".part"
        done = 0
        try:
            with open(part, "wb") as f:
                while True:
                    if cancelled():
                        raise Cancelled()
                    chunk = resp.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    if progress:
                        progress(done, total)
            try:
                os.replace(part, path)
            except PermissionError:  # the earlier copy is open somewhere: keep both
                stem, ext = os.path.splitext(path)
                n = 2
                while os.path.exists("%s (%d)%s" % (stem, n, ext)):
                    n += 1
                path = "%s (%d)%s" % (stem, n, ext)
                os.replace(part, path)
        except BaseException:
            try:
                os.remove(part)
            except OSError:
                pass
            raise
    return path
