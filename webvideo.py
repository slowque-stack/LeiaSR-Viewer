"""
Video site links (YouTube): a watch page is not a video file, so yt-dlp reads the page and
returns the addresses of the video and its sound, which the player then streams like a file
(seeking and sound work). A live broadcast returns its HLS address and plays live.

yt-dlp is imported only when such a link is opened: it is large and takes a moment to load.
"""

import re
import threading
import time
import urllib.parse

HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com")
MAX_HEIGHT = 1080  # more is slow to decode, and AI depth works on a smaller picture anyway
# H.264 decodes fastest and everywhere; VP9 and AV1 are the fallback when a video has no H.264
FORMAT = ("bv*[vcodec^=avc1][height<={h}]+ba[ext=m4a]/bv*[height<={h}]+ba/b[height<={h}]/b"
          .format(h=MAX_HEIGHT))
KEEP = 1800  # seconds a resolved link is reused (YouTube's addresses last a few hours)

_cache = {}   # page url -> (time, info)
_titles = {}  # page url -> video title, for the title bar
_lock = threading.Lock()


class NotPlayable(Exception):
    pass


class _Log:
    """yt-dlp writes to the console even when quiet; the built app has none. Errors come back as
    exceptions anyway, said plainly by _reason."""

    def debug(self, msg):
        pass

    info = warning = error = debug


def is_page(url):
    """A link to a video on a site the viewer reads with yt-dlp."""
    u = urllib.parse.urlparse((url or "").strip())
    if u.scheme.lower() not in ("http", "https"):
        return False
    host = (u.hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in HOSTS)


def title(url):
    return _titles.get(url.strip(), "")


def _reason(e):
    """yt-dlp's error, said plainly."""
    text = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).strip()
    text = re.sub(r"^ERROR:\s*(\[[^\]]+\]\s*)?([\w-]+:\s*)?", "", text)
    low = text.lower()
    if "sign in to confirm your age" in low or "age-restricted" in low:
        return "the video is age-restricted, and only plays when signed in on YouTube"
    if "private video" in low:
        return "the video is private"
    if "members-only" in low or "join this channel" in low:
        return "the video is for channel members only"
    if "not available in your country" in low or ("geo" in low and "restrict" in low):
        return "the video is not available in this country"
    if "premieres in" in low or "live event will begin" in low:
        return "the video has not started yet"
    if "video unavailable" in low or "has been removed" in low:
        return "the video is unavailable"
    if "sign in to confirm you" in low and "bot" in low:
        return "YouTube is asking to confirm this is not a bot; try again later"
    if "getaddrinfo" in low or "urlopen error" in low or "timed out" in low:
        return "YouTube could not be reached; check the internet connection"
    return text.splitlines()[0] if text else type(e).__name__


def resolve(url):
    """{"title", "live", "video", "audio", "duration", "fps", "height"} for a video page.
    live: "video" is an HLS address to play live and "audio" is None. Otherwise "video" and
    "audio" are direct addresses (the same one when the site serves picture and sound together)."""
    url = url.strip()
    with _lock:
        hit = _cache.get(url)
        if hit and time.time() - hit[0] < KEEP:
            return hit[1]
    try:
        import yt_dlp
    except ImportError:
        raise NotPlayable("yt-dlp is not installed (pip install yt-dlp)")
    opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "skip_download": True,
            "format": FORMAT, "socket_timeout": 20, "logger": _Log(),
            # a JavaScript runtime, when one is installed, lets yt-dlp see every format
            "js_runtimes": {"deno": {}, "node": {}, "bun": {}}}
    try:
        with yt_dlp.YoutubeDL(opts) as y:
            info = y.extract_info(url, download=False)
    except Exception as e:
        raise NotPlayable(_reason(e))
    if info.get("_type") == "playlist":
        raise NotPlayable("this is a play list; open one of its videos")
    live = bool(info.get("is_live"))
    picked = info.get("requested_formats") or [info]
    v = next((f for f in picked if f.get("vcodec") not in (None, "none")), picked[0])
    a = next((f for f in picked if f.get("acodec") not in (None, "none")), None)
    if not v.get("url"):
        raise NotPlayable("YouTube gave no address for the video")
    out = {"title": info.get("title") or "", "live": live,
           "video": (info.get("manifest_url") or v["url"]) if live else v["url"],
           "audio": None if live or a is None else a["url"],
           "duration": float(info.get("duration") or 0), "fps": float(v.get("fps") or 0),
           "height": v.get("height") or 0}
    with _lock:
        _cache[url] = (time.time(), out)
        _titles[url] = out["title"]
    return out
