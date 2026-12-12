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
MAX_SIDE = 1080  # the short side (a vertical video too): more is slow to decode, and AI depth works smaller
SPHERE_SIDE = 1440  # 360 and 180 degree videos: you see only a part at a time, so that part needs more
FORMAT = "bv*+ba/b"
# up to 1080 first, then H.264, which decodes fastest; VP9 and AV1 when a video has no H.264 that big
SORT = ["res:%d" % MAX_SIDE, "vcodec:h264", "acodec:aac"]
# YouTube refuses the addresses of some videos from one of its clients but not another (it wants a
# token yt-dlp can't make): each is tried in turn until the video's addresses answer
CLIENTS = (None, ["visionos"], ["mweb", "web_embedded", "android_vr"])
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


def _answers(url):
    """The address serves the file to a plain request, as FFmpeg makes it (no cookies or headers), and for
    all of it: now and then YouTube gives an address that serves a few bytes but refuses the whole file."""
    import urllib.request
    try:
        req = urllib.request.Request(url, headers={"Range": "bytes=0-"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status in (200, 206)
    except Exception:
        return False


def _extract(url, clients):
    import yt_dlp
    opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "skip_download": True,
            "format": FORMAT, "format_sort": SORT, "socket_timeout": 20, "logger": _Log(),
            # a JavaScript runtime, when one is installed, lets yt-dlp see every format
            "js_runtimes": {"deno": {}, "node": {}, "bun": {}}}
    if clients:
        opts["extractor_args"] = {"youtube": {"player_client": clients}}
    with yt_dlp.YoutubeDL(opts) as y:
        return y.extract_info(url, download=False)


def _sphere(info):
    """The best stream of a 360 or 180 degree video that says how it holds it, or None. YouTube marks these
    "equi" (the whole sphere as one map) or "mesh" (a layout of its own); its other streams of the same video
    may be a flat part of it, and say nothing."""
    def side(f):
        return min(f.get("width") or 0, f.get("height") or 0)
    # https: those played in pieces (m3u8) carry no marks
    found = [f for f in info.get("formats") or [] if f.get("url") and f.get("vcodec") not in (None, "none") and
             f.get("protocol") == "https" and re.search(r"\b(equi\w*|mesh)\b", f.get("format_note") or "")]
    most = SPHERE_SIDE if (info.get("fps") or 30) <= 35 else MAX_SIDE
    fits = [f for f in found if side(f) <= most]
    if fits:  # H.264 decodes fastest, then VP9
        order = ["avc1", "vp9", "vp09"]
        return max(fits, key=lambda f: (side(f), -next((i for i, c in enumerate(order) if f["vcodec"].startswith(c)), 9)))
    return min(found, key=side, default=None)


def _head(url):
    """The start of a stream, where its notes are."""
    import urllib.request
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Range": "bytes=0-262143"}), timeout=15) as r:
            return r.read(262144)
    except Exception:
        return b""


def _pick(info):
    live = bool(info.get("is_live"))
    picked = info.get("requested_formats") or [info]
    v = next((f for f in picked if f.get("vcodec") not in (None, "none")), picked[0])
    a = next((f for f in picked if f.get("acodec") not in (None, "none")), None)
    ball = None if live else _sphere(info)
    if ball is not None:
        v = ball
        if a is None or a.get("protocol") != "https":
            a = max((f for f in info["formats"] if f.get("url") and f.get("vcodec") == "none" and
                     f.get("acodec") not in (None, "none") and f.get("protocol") == "https"),
                    key=lambda f: ("drc" not in f["format_id"], f.get("abr") or 0), default=a)
    if not v.get("url"):
        raise NotPlayable("YouTube gave no address for the video")
    return {"title": info.get("title") or "", "live": live,
            "video": (info.get("manifest_url") or v["url"]) if live else v["url"],
            "audio": None if live or a is None else a["url"],
            "sphere": None if ball is None else "mesh" if "mesh" in ball["format_note"] else "equi",
            "duration": float(info.get("duration") or 0), "fps": float(v.get("fps") or 0),
            "height": min(v.get("width") or 0, v.get("height") or 0) or v.get("height") or 0}


def _keep(url, out):
    with _lock:
        _cache[url] = (time.time(), out)
        _titles[url] = out["title"]
    return out


def resolve(url):
    """{"title", "live", "video", "audio", "duration", "fps", "height", "sphere"} for a video page.
    live: "video" is an HLS address to play live and "audio" is None. Otherwise "video" and
    "audio" are direct addresses (the same one when the site serves picture and sound together).
    height: the picture's short side. sphere: "equi" or "mesh" when the site marks it as a 360 or
    180 degree video; the start of the stream is then in "head"."""
    url = url.strip()
    with _lock:
        hit = _cache.get(url)
        if hit and time.time() - hit[0] < KEEP:
            return hit[1]
    try:
        import yt_dlp  # noqa: F401
    except ImportError:
        raise NotPlayable("yt-dlp is not installed (pip install yt-dlp)")
    why = big = None
    for clients in CLIENTS * 2:  # asked again, YouTube gives other addresses
        try:
            info = _extract(url, clients)
        except Exception as e:
            why = _reason(e)
            if big:
                break
            if "requested format is not available" in why.lower():
                continue  # this client has nothing playable: try the next
            raise NotPlayable(why)  # private, removed, age-restricted...: the same for every client
        if info.get("_type") == "playlist":
            raise NotPlayable("this is a play list; open one of its videos")
        out = _pick(info)
        if out["live"] or (_answers(out["video"]) and (out["audio"] is None or _answers(out["audio"]))):
            if out["sphere"]:
                out["head"] = _head(out["video"])
                if out["height"] > SPHERE_SIDE:  # this client marks only the biggest: the next may offer less
                    big = big or out
                    continue
            elif big:
                continue
            return _keep(url, out)
        why = "YouTube refused to send the video (403)"
    if big:
        return _keep(url, big)
    raise NotPlayable(why or "YouTube gave no playable format")
