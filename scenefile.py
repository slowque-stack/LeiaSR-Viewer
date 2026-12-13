"""
Scene files (.leiascene): what is open in every layer, where it is and how it is seen, to go on with it later.

A scene is JSON with the paths of its files, relative to the scene and absolute, or a ZIP with that and the files themselves
("packed"). It may come from anyone, so nothing in it is trusted: values are checked, a packed file can only be a picture,
a video, a 3D model or what belongs to one, and is only written below the folder for unpacked scenes.

describe() and restore() turn a Layer into what the file holds and back; app.App does the opening.
"""

import hashlib
import json
import math
import os
import re
import shutil
import time
import zipfile

import layers
import media
import world

EXT = ".leiascene"
VERSION = 1
KEEP_DAYS = 14  # unpacked scenes that weren't opened for so long are cleared
PARTS = {".mtl", ".bin"}  # what else a model can consist of, besides pictures
PLACE = "opacity", "x", "y", "z", "grow", "gx", "gy", "gz"
OPTS = {"fit": ("contain", "cover", "stretch"), "swap": bool, "lookaround": bool, "convergence": (-1e5, 1e5),
        "depth_strength": (0.0, 1e3), "depth_focus": (0.0, 1.0)}


class SceneError(Exception):
    """A scene that can't be opened, with a message for the user."""


def is_scene(path):
    return os.path.splitext(path)[1].lower() == EXT


# ---- checking ---------------------------------------------------------------------------
def number(v, lo, hi, other):
    ok = isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
    return min(hi, max(lo, float(v))) if ok else other


def numbers(v, n, lo, hi):
    """A tuple of n numbers, or None."""
    out = [number(x, lo, hi, None) for x in v] if isinstance(v, (list, tuple)) and len(v) == n else [None]
    return None if None in out else tuple(out)


def dic(v):
    return v if isinstance(v, dict) else {}


# ---- a layer ----------------------------------------------------------------------------
def camera(v):
    """How a 3D model's view (model_view.View) is turned, moved and zoomed."""
    return {"yaw": v.yaw, "pitch": v.pitch, "roll": v.roll, "zoom": v.zoom / v.fit, "away": v.away,
            "range": v.range and list(v.range), "pivot": [float(p) for p in v.pivot], "radius": float(v.body.radius)}


def set_camera(v, c):
    c, big = dic(c), float(v.body.radius)
    v.gliding = v.after = v.settled = None
    v.yaw, v.pitch, v.roll = (number(c.get(k), -180.0, 180.0, getattr(v, k)) for k in ("yaw", "pitch", "roll"))
    v.zoom = v.fit * number(c.get("zoom"), 1e-3, 1e3, 1.0)
    was = number(c.get("radius"), 1e-30, 1e30, 0.0)
    if abs(was - big) > 0.01 * big:  # something is missing, or the file has changed: only from the same side
        v.zoom, v.away, v.range = v.fit, None, None
        return
    pivot = numbers(c.get("pivot"), 3, -1e3 * big, 1e3 * big)
    if pivot:
        v.pivot = v.pivot * 0.0 + pivot
    v.range = numbers(c.get("range"), 2, 1e-9 * big, 1e6 * big)
    v.away = number(c.get("away"), 1e-9 * big, 1e6 * big, None) if v.range else None


def describe(y, pano_kind="auto"):
    """What to remember of a layer, without its file."""
    d = {k: getattr(y, k) for k in PLACE}
    d.update(turned=list(y.turned), visible=y.visible, linked=y.linked, locked=y.locked, layout=y.layout_choice,
             format=y.format_choice, playing=y.playing, muted=y.muted and not y.hushed, hushed=y.hushed, spin=y.spin,
             opts={k: y.opts[k] for k in OPTS if k in y.opts})
    if y.tie is not None:
        d["world"] = [y.tie["yaw"], *y.tie["by"], y.tie["grow"]]
    if pano_kind != "auto":
        d["panorama"] = pano_kind
    if y.mode == "model" and y.model is not None:
        v = y.model
        d["model"] = {"up": v.up, "inside": v.inside, "points": v.point_scale}
        if not y.grounded:
            d["model"]["camera"] = camera(v)
    elif y.pano is not None:
        v = y.pano
        d["look"] = {"view": v.proj, "yaw": v.yaw, "pitch": v.pitch, "roll": v.roll, "zoom": v.zoom}
    elif y.look.on():
        d["look"] = {"zoom": y.look.z, "x": y.look.x, "y": y.look.y}
    if y.video is not None and not getattr(y.video, "live", False):
        d["time"] = round(float(y.video.position()), 3)
    return d


def prepare(y, d):
    """Before its file is opened: where the layer is, and how the file is to be read."""
    for k in PLACE:
        setattr(y, k, number(d.get(k), *layers.LIMITS[k], getattr(y, k)))
    y.turned = numbers(d.get("turned"), 3, -180.0, 180.0) or y.turned
    y.hung = numbers(d.get("world"), 5, -1e4, 1e4)
    y.visible = d.get("visible") is not False
    y.layout_choice = d.get("layout") if d.get("layout") in media.LAYOUTS else "auto"
    y.format_choice = d.get("format") if d.get("format") in ("auto", "half", "full") else "auto"
    put_opts(y, d)


def put_opts(y, d):
    for k, what in OPTS.items():
        v = dic(d.get("opts")).get(k)
        if what is bool:
            v = v if isinstance(v, bool) else None
        elif isinstance(what[0], str):
            v = v if v in what else None
        else:
            v = number(v, *what, None)
        if v is not None and k in y.opts:
            y.opts[k] = int(round(v)) if k == "convergence" else v


def restore(y, d, aspect):
    """Once its file is there: how it was looked at."""
    import model_view
    import pano
    put_opts(y, d)
    y.playing, y.spin = d.get("playing") is not False, d.get("spin") is True
    m, look = dic(d.get("model")), dic(d.get("look"))
    if y.mode == "model" and y.model is not None:
        v = y.model
        v.up = m["up"] if m.get("up") in model_view.UPS else v.up
        v.set_inside(m["inside"] if isinstance(m.get("inside"), bool) else v.inside, aspect)
        v.point_scale = number(m.get("points"), 0.125, 8.0, 1.0)
        if "camera" in m:
            set_camera(v, m["camera"])
    elif y.pano is not None:
        v = y.pano
        if look.get("view") in pano.VIEWS:
            v.proj = look["view"]
            v.reset(aspect)
        v.yaw, v.pitch, v.roll = (number(look.get(k), -180.0, 180.0, getattr(v, k)) for k in ("yaw", "pitch", "roll"))
        v.zoom = number(look.get("zoom"), 0.01, 100.0, v.zoom)
        v._keep()
    elif look:
        y.look.z = number(look.get("zoom"), 1.0, 32.0, 1.0)
        y.look.x, y.look.y = (number(look.get(k), 0.0, 1.0, 0.5) for k in ("x", "y"))
    if y.video is not None and not getattr(y.video, "live", False) and number(d.get("time"), 0.0, 1e7, 0.0) > 0.05:
        y.video.seek(number(d["time"], 0.0, 1e7, 0.0))
    y.dirty = True


# ---- writing ----------------------------------------------------------------------------
def belongs(path, used=()):
    """The files that a file needs: itself first, then the other eye or depth map, or a model's textures and so on
    (used: model3d.Model.files)."""
    out = [os.path.abspath(path)]
    if media.kind(path) == "image":
        pair = media.find_partner(path)
        out += [os.path.abspath(p) for p in pair[1:]] if pair else []
    out += [os.path.abspath(p) for p in used]
    seen = set()
    return [p for p in out if not (os.path.normcase(p) in seen or seen.add(os.path.normcase(p)))]


def relative(path, folder):
    try:
        return os.path.relpath(path, folder).replace("\\", "/")
    except ValueError:  # another drive
        return None


def write(path, scene, files, packed, progress=lambda part: None, stop=lambda: False):
    """scene["layers"][i] has no file yet: files[i] is (its path, what its model used) or a link."""
    scene = dict(scene, app="LeiaSR Viewer", version=VERSION, layers=[dict(d) for d in scene["layers"]])
    folder, inside = os.path.dirname(os.path.abspath(path)), {}  # path: its name in the ZIP
    for i, (d, f) in enumerate(zip(scene["layers"], files)):
        if isinstance(f, str):
            d["link"] = f
        elif packed:
            main, *more = belongs(*f)
            if os.path.normcase(main) not in inside:
                root = os.path.dirname(main)
                for p in [main] + more:
                    rel = relative(p, root)
                    if rel and not rel.startswith("../"):
                        inside.setdefault(os.path.normcase(p), (p, "files/%d/%s" % (i, rel)))
            d["packed"] = inside[os.path.normcase(main)][1]
        else:
            d["file"], d["at"] = relative(f[0], folder), os.path.abspath(f[0])
    text = json.dumps(scene, indent=1, ensure_ascii=False, allow_nan=False).encode("utf-8")
    part = path + ".part"
    try:
        if not packed:
            with open(part, "wb") as out:
                out.write(text)
        else:
            total, done = max(1, sum(os.path.getsize(p) for p, _ in inside.values())), 0
            with zipfile.ZipFile(part, "w", zipfile.ZIP_STORED) as z:
                z.writestr("scene.json", text, zipfile.ZIP_DEFLATED)
                for p, name in inside.values():
                    info = zipfile.ZipInfo(name, time.localtime(max(315619200.0, os.path.getmtime(p)))[:6])
                    with open(p, "rb") as src, z.open(info, "w", force_zip64=True) as out:
                        while block := src.read(1 << 22):
                            if stop():
                                raise SceneError("saving was stopped")
                            out.write(block)
                            done += len(block)
                            progress(done / total)
        os.replace(part, path)
    finally:
        if os.path.exists(part):
            os.remove(part)


# ---- reading ----------------------------------------------------------------------------
def network(path):
    return path.replace("/", "\\").startswith("\\\\")


def from_internet(path):
    """Whether Windows marked the file as downloaded."""
    try:
        with open(path + ":Zone.Identifier", "rb") as f:
            return bool(re.search(rb"ZoneId\s*=\s*[34]", f.read(4096)))
    except OSError:
        return False


def _find(d, folder, careful):
    """Where a layer's file is now: beside the scene as it was, where it was on the PC, or just beside the scene."""
    rel, at = (d.get(k) if isinstance(d.get(k), str) and "\0" not in d[k] else "" for k in ("file", "at"))
    for p in (os.path.join(folder, rel) if rel else "", at, os.path.join(folder, re.split(r"[\\/]", at or rel)[-1])):
        if p and not (careful and network(p) and not network(folder)) and os.path.isabs(p) and os.path.isfile(p):
            return os.path.abspath(p)  # a downloaded scene doesn't make the PC sign in to some server
    return None


def _safe(name):
    """The path below the unpacked scene for a name in the ZIP, or None."""
    parts = name.split("/")
    ok = len(parts) >= 3 and parts[0] == "files" and parts[1].isdigit() and len(name) < 400 and all(
        p.strip(" .") and not p.endswith((" ", ".")) and not re.search(r'[\x00-\x1f<>:"\\|?*]', p) and
        not re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", p) for p in parts)
    known = media.kind(name) or os.path.splitext(name)[1].lower() in PARTS
    return os.path.join(*parts) if ok and known else None


def read(path, unpacked, progress=lambda part: None):
    """-> the scene; every layer that has a "link", or a "path" that exists; the names of what is missing."""
    try:
        with open(path, "rb") as f:
            packed = f.read(4) == b"PK\3\4"
        if packed:
            with zipfile.ZipFile(path) as z:
                if z.getinfo("scene.json").file_size > 1 << 24:
                    raise ValueError("too big")
                text = z.read("scene.json")
                root = _unpack(z, unpacked, progress)
        else:
            if os.path.getsize(path) > 1 << 24:
                raise ValueError("too big")
            with open(path, "rb") as f:
                text = f.read()
        scene = json.loads(text.decode("utf-8-sig"))
        items = scene["layers"]
        if not isinstance(items, list) or not all(isinstance(d, dict) for d in items):
            raise ValueError("no layers")
    except (ValueError, KeyError, TypeError, RecursionError, zipfile.BadZipFile, NotImplementedError, RuntimeError) as e:
        raise SceneError("it is damaged or not a scene of this viewer (%s)" % e) from e
    if number(scene.get("version"), 0, 1e6, 0) > VERSION:
        raise SceneError("it was made with a newer LeiaSR Viewer")
    good, missing = [], []
    careful, folder = from_internet(path), os.path.dirname(os.path.abspath(path))
    for d in items[:layers.MAX]:
        d = {k: v for k, v in d.items() if k != "path"}
        if isinstance(d.get("link"), str):
            good.append(d)
            continue
        name = d.get("packed")
        if isinstance(name, str):
            rel = _safe(name) if packed else None
            p = os.path.join(root, rel) if rel else None
            p = p if p and os.path.isfile(p) else None
        else:
            p, name = _find(d, folder, careful), d.get("at") or d.get("file")
        if p and media.kind(p):
            good.append(dict(d, path=p))
        else:
            missing.append(re.sub(r"[\x00-\x1f]", "", re.split(r"[\\/]", str(name or "?"))[-1])[:80])
    return scene, good, missing


def _unpack(z, unpacked, progress):
    infos = [(i, _safe(i.filename)) for i in z.infolist()]
    infos = [(i, rel) for i, rel in infos if rel]
    key = hashlib.sha1(repr([(i.filename, i.file_size, i.CRC) for i, _ in infos]).encode()).hexdigest()[:20]
    root = os.path.join(unpacked, key)
    if os.path.isdir(root) and all(os.path.isfile(os.path.join(root, r)) and os.path.getsize(os.path.join(root, r)) == i.file_size
                                   for i, r in infos):
        os.utime(root)
        return root
    total, done = sum(i.file_size for i, _ in infos), 0
    os.makedirs(unpacked, exist_ok=True)
    if total + (1 << 28) > shutil.disk_usage(unpacked).free:
        raise SceneError("there is not enough room on the disk to unpack it")
    part = root + ".part%d" % os.getpid()
    shutil.rmtree(part, ignore_errors=True)
    try:
        for i, rel in infos:
            to, size = os.path.join(part, rel), 0
            os.makedirs(os.path.dirname(to), exist_ok=True)
            with z.open(i) as src, open(to, "wb") as out:
                while block := src.read(1 << 22):
                    size += len(block)
                    if size > i.file_size:
                        raise ValueError("damaged")
                    out.write(block)
                    done += len(block)
                    progress(done / max(1, total))
        shutil.rmtree(root, ignore_errors=True)
        if not os.path.isdir(part):  # only links in it
            os.makedirs(part)
        os.replace(part, root)
    finally:
        shutil.rmtree(part, ignore_errors=True)
    return root


def clean(unpacked):
    """Clear what was unpacked long ago."""
    try:
        for f in os.listdir(unpacked):
            p = os.path.join(unpacked, f)
            if time.time() - os.path.getmtime(p) > KEEP_DAYS * 86400:
                shutil.rmtree(p, ignore_errors=True)
    except OSError:
        pass


def ground(scene):
    return scene.get("ground") if scene.get("ground") in world.MODES else "stand"
