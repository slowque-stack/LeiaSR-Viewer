"""What the AI search window talks to: Ollama (chat and pictures), ComfyUI and the Stable Diffusion web UI (pictures),
YouTube and two picture libraries.

Only Python's standard library, so that it runs in any Python the viewer picks for the plugin. Each function blocks;
the window calls them from a thread of its own.
"""

import base64
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

# Wikimedia and Openverse ask programs to say what they are, and refuse made-up browser names
CLIENT = "LeiaSR-Viewer-AI-search/1.0 (picture viewer plugin; Python urllib)"
BROWSER = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
IMAGE_NAMES = re.compile(r"(?i)(^x/|z-image|flux|stable-diffusion|sdxl|qwen-image|imagegen)")
TIMEOUT = 30


class Failed(Exception):
    """What went wrong, in words for the user."""


def _open(url, data=None, agent=CLIENT, timeout=TIMEOUT, headers=None):
    h = {"User-Agent": agent, "Accept-Language": "en-US,en;q=0.9"}
    h.update(headers or {})
    if data is not None:
        data = json.dumps(data).encode("utf-8")
        h["Content-Type"] = "application/json"
    return urllib.request.urlopen(urllib.request.Request(url, data=data, headers=h), timeout=timeout)


def _get_json(url, **kw):
    with _open(url, **kw) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _said(e, who):
    """An error from urllib, said plainly."""
    if isinstance(e, urllib.error.HTTPError):
        try:
            body = e.read().decode("utf-8", "replace")
            msg = json.loads(body).get("error") or body
        except Exception:
            msg = e.reason
        return "%s answered %d: %s" % (who, e.code, str(msg)[:300])
    if isinstance(e, urllib.error.URLError):
        return "%s can't be reached (%s)" % (who, e.reason)
    return "%s: %s" % (who, e)


# ---- Ollama ------------------------------------------------------------------------------------------------
class Ollama:
    def __init__(self, host):
        host = (host or "").strip().rstrip("/") or "http://127.0.0.1:11434"
        self.host = host if re.match(r"(?i)^https?://", host) else "http://" + host
        self.caps = {}  # model -> its capabilities, as /api/tags says

    def models(self):
        """(chat models, picture models), each a list of names."""
        try:
            tags = _get_json(self.host + "/api/tags", timeout=8)
        except Exception as e:
            raise Failed(_said(e, "Ollama at " + self.host) + ". Is Ollama running?")
        chat, pictures = [], []
        for m in tags.get("models", []):
            name = m.get("name") or m.get("model")
            caps = m.get("capabilities")
            caps = set(caps) if isinstance(caps, list) else None
            self.caps[name] = caps or set()
            if caps is not None:
                if "image" in caps or ("completion" not in caps and IMAGE_NAMES.search(name)):
                    pictures.append(name)
                elif "completion" in caps:
                    chat.append(name)
            elif IMAGE_NAMES.search(name):
                pictures.append(name)
            elif "embed" not in name:
                chat.append(name)
        return sorted(chat, key=str.lower), sorted(pictures, key=str.lower)

    def can(self, model, cap):
        return cap in self.caps.get(model, ())

    def chat(self, model, messages, schema=None):
        """One answer to the conversation. With a JSON schema, the answer is JSON that fits it."""
        body = {"model": model, "messages": messages, "stream": False}
        if schema is not None:
            body["format"] = schema
        if self.can(model, "thinking"):
            body["think"] = False  # quicker, and the answer is what is wanted here
        try:
            out = _get_json(self.host + "/api/chat", data=body, timeout=600)
        except Exception as e:
            raise Failed(_said(e, "Ollama"))
        if out.get("error"):
            raise Failed("Ollama: %s" % out["error"])
        return (out.get("message") or {}).get("content", "")

    def picture(self, model, prompt, width, height, steps, progress):
        """A picture from words with one of Ollama's image models: PNG or JPEG bytes. progress(done, total)."""
        body = {"model": model, "prompt": prompt, "stream": True, "width": int(width), "height": int(height)}
        if steps:
            body["steps"] = int(steps)
        image = None
        try:
            with _open(self.host + "/api/generate", data=body, timeout=1800) as r:
                for line in r:
                    line = line.strip()
                    if not line:
                        continue
                    msg = json.loads(line.decode("utf-8", "replace"))
                    if msg.get("error"):
                        raise Failed("Ollama: %s" % msg["error"])
                    if msg.get("total"):
                        progress(msg.get("completed", 0), msg["total"])
                    got = msg.get("image") or (msg.get("images") or [None])[0]
                    if got:
                        image = got
        except Failed:
            raise
        except Exception as e:
            raise Failed(_said(e, "Ollama"))
        if not image:
            raise Failed("%s gave back no picture. Is it an image generation model?" % model)
        return base64.b64decode(image.split(",", 1)[-1])


def sd_webui_picture(url, prompt, width, height, steps, negative=""):
    """A picture from AUTOMATIC1111's or Forge's Stable Diffusion web UI, started with --api."""
    url = (url or "http://127.0.0.1:7860").strip().rstrip("/")
    body = {"prompt": prompt, "width": int(width), "height": int(height)}
    if negative:
        body["negative_prompt"] = negative
    if steps:
        body["steps"] = int(steps)
    try:
        out = _get_json(url + "/sdapi/v1/txt2img", data=body, timeout=1800)
    except Exception as e:
        raise Failed(_said(e, "The Stable Diffusion web UI at " + url) + " (it needs --api)")
    if not out.get("images"):
        raise Failed("The Stable Diffusion web UI gave back no picture")
    return base64.b64decode(out["images"][0].split(",", 1)[-1])


# ---- ComfyUI ---------------------------------------------------------------------------------------------------
# checkpoints in ComfyUI's list that don't make pictures from words: 3D, video, segmentation, poses
NOT_PICTURES = re.compile(r"(?i)(hunyuan[-_]?3d|hunyuan3d|^sam\d|sam\d\.|sdpose|ltx|svd|wan2|video|hy3d|trellis)")


class ComfyUI:
    """ComfyUI's own server (python main.py, or run_nvidia_gpu.bat), on its address. A picture is made either with a
    small workflow of its own around one checkpoint, or with a workflow saved from ComfyUI with Export (API)."""

    def __init__(self, url):
        url = (url or "").strip().rstrip("/") or "http://127.0.0.1:8188"
        self.url = url if re.match(r"(?i)^https?://", url) else "http://" + url

    def checkpoints(self):
        """The checkpoints that make pictures from words; Failed when ComfyUI isn't running."""
        try:
            info = _get_json(self.url + "/object_info/CheckpointLoaderSimple", timeout=4)
        except Exception as e:
            raise Failed(_said(e, "ComfyUI at " + self.url))
        names = info["CheckpointLoaderSimple"]["input"]["required"]["ckpt_name"][0]
        return [n for n in names if not NOT_PICTURES.search(os.path.basename(n))]

    @staticmethod
    def basic(ckpt, prompt, negative, width, height, steps, seed):
        """Text to picture around one checkpoint, in ComfyUI's API format. Flux takes cfg 1 and its own guidance."""
        flux = "flux" in ckpt.lower()
        wf = {
            "ckpt": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": ckpt}},
            "pos": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["ckpt", 1]}},
            "neg": {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": ["ckpt", 1]}},
            "latent": {"class_type": "EmptyLatentImage", "inputs": {"width": width, "height": height, "batch_size": 1}},
            "sample": {"class_type": "KSampler", "inputs": {
                "seed": seed, "steps": steps or (20 if flux else 28), "cfg": 1.0 if flux else 6.0,
                "sampler_name": "euler" if flux else "dpmpp_2m", "scheduler": "simple" if flux else "karras",
                "denoise": 1.0, "model": ["ckpt", 0], "positive": ["pos", 0], "negative": ["neg", 0],
                "latent_image": ["latent", 0]}},
            "decode": {"class_type": "VAEDecode", "inputs": {"samples": ["sample", 0], "vae": ["ckpt", 2]}},
            "save": {"class_type": "SaveImage", "inputs": {"filename_prefix": "LeiaSR_AI_search", "images": ["decode", 0]}},
        }
        if flux:
            wf["guide"] = {"class_type": "FluxGuidance", "inputs": {"guidance": 3.5, "conditioning": ["pos", 0]}}
            wf["sample"]["inputs"]["positive"] = ["guide", 0]
        return wf

    @staticmethod
    def from_file(path, prompt, negative, width, height, steps, seed):
        """A workflow saved with Export (API). Inputs that say %prompt%, %negative%, %width%, %height%, %steps% or %seed%
        get those; without %prompt%, the text of what goes into the sampler's "positive" gets the words, and the empty
        latent the size, and every seed a new one."""
        try:
            with open(os.path.expandvars(path.strip().strip('"')), encoding="utf-8") as f:
                wf = json.load(f)
        except (OSError, ValueError) as e:
            raise Failed("The ComfyUI workflow can't be read: %s" % e)
        if not isinstance(wf, dict) or "nodes" in wf and "links" in wf:
            raise Failed("The ComfyUI workflow is in the format ComfyUI keeps for itself. In ComfyUI, save it with "
                         "Workflow > Export (API), and pick that file")
        values = {"%prompt%": prompt, "%negative%": negative, "%width%": width, "%height%": height, "%seed%": seed,
                  "%steps%": steps or None}
        placed = False
        for node in wf.values():
            ins = node.get("inputs", {}) if isinstance(node, dict) else {}
            for k, v in list(ins.items()):
                if isinstance(v, str) and v.strip() in values and values[v.strip()] is not None:
                    ins[k] = values[v.strip()]
                    placed = placed or v.strip() == "%prompt%"
                elif isinstance(v, str) and "%prompt%" in v:
                    ins[k] = v.replace("%prompt%", prompt)
                    placed = True
        if placed:
            return wf
        texts = 0
        for node in wf.values():
            ins = node.get("inputs", {}) if isinstance(node, dict) else {}
            pos = ins.get("positive")
            if isinstance(pos, list) and texts == 0:
                texts += _set_text(wf, pos[0], prompt)
            for k in ("seed", "noise_seed"):
                if isinstance(ins.get(k), int):
                    ins[k] = seed
            if "Latent" in node.get("class_type", "") and isinstance(ins.get("width"), int):
                ins["width"], ins["height"] = width, height
        if not texts:
            raise Failed("The ComfyUI workflow has no %prompt% and no sampler with a text for its positive input: "
                         "write %prompt% in the text box where the words go, and export it again")
        return wf

    def picture(self, wf, progress, stop=lambda: False):
        """Run a workflow, and the PNG bytes of the first picture it saved. progress(seconds)."""
        try:
            out = _get_json(self.url + "/prompt", data={"prompt": wf, "client_id": "leiasr-ai-search"}, timeout=30)
        except urllib.error.HTTPError as e:
            raise Failed(_comfy_error(e))
        except Exception as e:
            raise Failed(_said(e, "ComfyUI at " + self.url) + ". Is ComfyUI running?")
        pid = out.get("prompt_id")
        if not pid:
            raise Failed("ComfyUI didn't take the workflow: %s" % str(out)[:300])
        t = time.time()
        while time.time() - t < 3600:
            time.sleep(0.8)
            if stop():
                raise Failed("Stopped")
            progress(time.time() - t)
            try:
                hist = _get_json(self.url + "/history/" + pid, timeout=15).get(pid)
            except Exception as e:
                raise Failed(_said(e, "ComfyUI"))
            if not hist:
                continue
            status = hist.get("status") or {}
            if status.get("status_str") == "error":
                why = next((m[1].get("exception_message") for m in status.get("messages", [])
                            if m and m[0] == "execution_error"), None)
                raise Failed("ComfyUI failed: %s" % (why or "see ComfyUI's window").strip())
            if not status.get("completed", True):
                continue
            images = [im for o in hist.get("outputs", {}).values() for im in o.get("images", [])]
            images.sort(key=lambda im: im.get("type") != "output")  # saved ones before previews
            if not images:
                raise Failed("The ComfyUI workflow made no picture: it needs a Save Image or Preview Image node")
            im = images[0]
            q = urllib.parse.urlencode({"filename": im["filename"], "subfolder": im.get("subfolder", ""),
                                        "type": im.get("type", "output")})
            with _open(self.url + "/view?" + q, timeout=60) as r:
                return r.read()
        raise Failed("ComfyUI took more than an hour")


def _set_text(wf, node_id, text):
    """The words into the text node behind a sampler's positive input (through nodes such as FluxGuidance)."""
    seen = set()
    while node_id in wf and node_id not in seen:
        seen.add(node_id)
        ins = wf[node_id].get("inputs", {})
        for k in ("text", "prompt", "positive", "text_g"):
            if isinstance(ins.get(k), str):
                ins[k] = text
                if "text_l" in ins and isinstance(ins["text_l"], str):
                    ins["text_l"] = text
                return 1
        link = next((v for v in ins.values() if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str)), None)
        if link is None:
            return 0
        node_id = link[0]
    return 0


def _comfy_error(e):
    """What ComfyUI said about a workflow it refused, plainly."""
    try:
        body = json.loads(e.read().decode("utf-8", "replace"))
    except Exception:
        return "ComfyUI refused the workflow (%d)" % e.code
    err = body.get("error") or {}
    msg = err.get("message", "") if isinstance(err, dict) else str(err)
    for node in (body.get("node_errors") or {}).values():
        for ne in node.get("errors", []):
            msg += "; %s: %s" % (node.get("class_type", "a node"), ne.get("details") or ne.get("message"))
            break
        break
    msg = re.sub(r"(not in) \[.*", r"\1 ComfyUI's list", msg)  # not its whole list of files
    if "ckpt_name" in msg or "not in" in msg.lower():
        msg += ". Press ↻ to get ComfyUI's list again"
    return "ComfyUI refused the workflow: " + msg


# ---- YouTube -------------------------------------------------------------------------------------------------
def youtube(query, count):
    """Videos for the words: [{"title", "url", "thumb", "sub"}]. yt-dlp when that Python has it, else YouTube's own
    results page."""
    try:
        import yt_dlp  # noqa: F401
    except ImportError:
        return _youtube_page(query, count)
    try:
        return _youtube_ytdlp(query, count)
    except Exception:
        return _youtube_page(query, count)


def _video(vid, title, sub):
    return {"title": title, "url": "https://www.youtube.com/watch?v=" + vid,
            "thumb": "https://i.ytimg.com/vi/%s/mqdefault.jpg" % vid, "sub": sub}


def _youtube_ytdlp(query, count):
    import yt_dlp
    opts = {"quiet": True, "no_warnings": True, "extract_flat": True, "skip_download": True}
    with yt_dlp.YoutubeDL(opts) as y:
        info = y.extract_info("ytsearch%d:%s" % (count, query), download=False)
    out = []
    for e in info.get("entries") or []:
        if e.get("id"):
            secs = e.get("duration")
            length = "%d:%02d" % divmod(int(secs), 60) if secs else ""
            out.append(_video(e["id"], e.get("title") or e["id"], " · ".join(
                t for t in (e.get("channel") or e.get("uploader") or "", length) if t)))
    return out


def _text(o):
    if not isinstance(o, dict):
        return ""
    return o.get("simpleText") or "".join(r.get("text", "") for r in o.get("runs", []))


def _youtube_page(query, count):
    url = "https://www.youtube.com/results?" + urllib.parse.urlencode({"search_query": query, "hl": "en"})
    try:
        with _open(url, agent=BROWSER) as r:
            html = r.read().decode("utf-8", "replace")
    except Exception as e:
        raise Failed(_said(e, "YouTube"))
    m = re.search(r"(?:var ytInitialData|window\[\"ytInitialData\"\])\s*=\s*(\{.*?\});\s*</script>", html, re.S)
    if not m:
        raise Failed("YouTube's results page has changed and can't be read; install yt-dlp in the plugin's Python")
    found, seen = [], set()

    def walk(o):
        if isinstance(o, dict):
            v = o.get("videoRenderer")
            if isinstance(v, dict) and v.get("videoId") and v["videoId"] not in seen:
                seen.add(v["videoId"])
                found.append(v)
            for x in o.values():
                walk(x)
        elif isinstance(o, list):
            for x in o:
                walk(x)
    walk(json.loads(m.group(1)))
    out = []
    for v in found[:count]:
        sub = " · ".join(t for t in (_text(v.get("ownerText")), _text(v.get("lengthText")),
                                     _text(v.get("shortViewCountText"))) if t)
        out.append(_video(v["videoId"], _text(v.get("title")) or v["videoId"], sub))
    return out


# ---- pictures on the web --------------------------------------------------------------------------------------
SOURCES = ("Openverse", "Wikimedia Commons")


def pictures(query, count, source):
    """Pictures for the words: [{"title", "url", "thumb", "sub"}], from free-to-use libraries."""
    if source == "Wikimedia Commons":
        return _commons(query, count)
    return _openverse(query, count)


def _openverse(query, count):
    url = "https://api.openverse.org/v1/images/?" + urllib.parse.urlencode(
        {"q": query, "page_size": max(1, min(count, 20)), "mature": "false"})
    try:
        data = _get_json(url)
    except Exception as e:
        raise Failed(_said(e, "Openverse"))
    out = []
    for r in data.get("results", []):
        if r.get("url"):
            lic = ("CC " + r["license"].upper()) if r.get("license") not in (None, "", "pdm", "cc0") else \
                (r.get("license") or "").upper()
            out.append({"title": r.get("title") or "picture", "url": r["url"], "thumb": r.get("thumbnail") or r["url"],
                        "sub": " · ".join(t for t in (r.get("creator") or "", lic, r.get("source") or "") if t)})
    return out


def _commons(query, count):
    url = "https://commons.wikimedia.org/w/api.php?" + urllib.parse.urlencode(
        {"action": "query", "format": "json", "generator": "search", "gsrsearch": "filetype:bitmap " + query,
         "gsrnamespace": 6, "gsrlimit": max(1, min(count, 30)), "prop": "imageinfo", "iiprop": "url|size",
         "iiurlwidth": 320})
    try:
        data = _get_json(url)
    except Exception as e:
        raise Failed(_said(e, "Wikimedia Commons"))
    pages = sorted((data.get("query") or {}).get("pages", {}).values(), key=lambda p: p.get("index", 0))
    out = []
    for p in pages:
        ii = (p.get("imageinfo") or [{}])[0]
        if ii.get("url"):
            title = re.sub(r"^File:|\.\w+$", "", p.get("title", "picture"))
            out.append({"title": title, "url": ii["url"].split("?")[0], "thumb": ii.get("thumburl") or ii["url"],
                        "sub": "%d × %d · Wikimedia Commons" % (ii.get("width", 0), ii.get("height", 0))})
    return out


def fetch(url, limit=8 << 20):
    """The bytes of a small file, such as a thumbnail."""
    agent = BROWSER if "ytimg.com" in url else CLIENT
    with _open(url, agent=agent, timeout=20) as r:
        return r.read(limit)
