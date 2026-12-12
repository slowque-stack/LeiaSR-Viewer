"""
3D scenes from 2D photos with Apple SHARP, drawn with head-tracked look-around.

SHARP (Sharp Monocular View Synthesis, Apple 2025) turns one photo into about a million 3D
Gaussian splats. It needs PyTorch with CUDA, which the viewer doesn't ship, so the prediction
runs in a separate Python that has it (sharp_worker.py); Stereo3D Studio's install is found
on its own. The viewer only draws the splats, here, with OpenGL.

Each eye's view is drawn from where that eye is, as the LeiaSR eye tracker reports it: the
screen becomes a window into the scene, and moving your head looks around the objects in it.
SHARP only knows what the photo shows, so the look-around is convincing for head-sized moves;
further out, the hidden sides of objects show as holes and stretched splats.
"""

import glob
import hashlib
import json
import os
import subprocess
import sys
import threading
import time

import numpy as np

GL = None  # PyOpenGL, loaded with the renderer: the app looks for SHARP before OpenGL starts

FROZEN = getattr(sys, "frozen", False)
APP_DIR = os.path.dirname(sys.executable if FROZEN else os.path.abspath(__file__))
WORKER = os.path.join(getattr(sys, "_MEIPASS", APP_DIR), "sharp_worker.py")
CACHE_KEEP = 30  # scenes kept on disk (about 50 MB each), newest first

# Where Stereo3D Studio may be installed; it brings Python with PyTorch, SHARP's code and the model
STUDIO_DIRS = [r"C:\Apps\Stereo3DStudio",
               os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Stereo3DStudio"),
               os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Stereo3DStudio")]
CHECKPOINT_GLOBS = [os.path.join("models", "iw3", "pretrained_models", "hub", "checkpoints", "sharp_*.pt"),
                    os.path.join("models", "sharp_*.pt")]

NEUTRAL_MM = np.array([0.0, 0.0, 600.0])  # straight in front of the screen centre: the photo's own view
IPD_MM = 63.0


# ---- finding SHARP ------------------------------------------------------------------------
def find_config(settings):
    """{"python", "code", "checkpoint"} for the SHARP worker, or None. settings["sharp"] wins; any key
    left out there is filled from a Stereo3D Studio install."""
    own = settings.get("sharp") if isinstance(settings.get("sharp"), dict) else {}
    cfg = {k: own.get(k) for k in ("python", "code", "checkpoint")}
    for d in [own.get("studio")] + STUDIO_DIRS:
        if not d or not os.path.isdir(d):
            continue
        py = os.path.join(d, "runtime", "Scripts", "python.exe")
        if not cfg["python"] and os.path.isfile(py):
            cfg["python"] = py
        code = os.path.join(d, "thirdparty")
        if not cfg["code"] and os.path.isfile(os.path.join(code, "sharp", "models", "__init__.py")):
            cfg["code"] = code
        if not cfg["checkpoint"]:
            hits = sorted(h for g in CHECKPOINT_GLOBS for h in glob.glob(os.path.join(d, g)))
            if hits:
                cfg["checkpoint"] = hits[0]
    if not cfg["checkpoint"]:
        hub = os.path.join(os.path.expanduser("~"), ".cache", "torch", "hub", "checkpoints", "sharp_2572gikvuh.pt")
        if os.path.isfile(hub):
            cfg["checkpoint"] = hub
    cfg["code"] = cfg["code"] or ""  # empty: SHARP is pip-installed in that Python
    if cfg["python"] and cfg["checkpoint"] and os.path.isfile(cfg["python"]) and os.path.isfile(cfg["checkpoint"]):
        return cfg
    return None


MISSING_TEXT = ("Apple SHARP was not found. It needs a Python with PyTorch (CUDA) and SHARP's code, "
                "and the model file sharp_2572gikvuh.pt. Stereo3D Studio's install is found on its own; "
                "otherwise put \"sharp\": {\"python\": ..., \"code\": ..., \"checkpoint\": ...} in settings.json.")


class SharpService:
    """The worker process, started on first use and kept running; scenes are cached on disk."""

    def __init__(self, cfg, cache_dir):
        self.cfg = cfg
        self.cache_dir = cache_dir
        self.proc = None
        self.device = ""
        self.lock = threading.Lock()

    def _start(self, status):
        status("starting Apple SHARP (loading the model)\u2026")
        os.makedirs(self.cache_dir, exist_ok=True)
        log = open(os.path.join(self.cache_dir, "worker.log"), "w", encoding="utf-8", errors="replace")
        cmd = [self.cfg["python"], "-u", WORKER, "--code", self.cfg["code"], "--checkpoint", self.cfg["checkpoint"]]
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        for k in ("PYTHONPATH", "PYTHONHOME"):
            env.pop(k, None)
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                                     env=env, text=True, encoding="utf-8", bufsize=1,
                                     creationflags=0x08000000)  # CREATE_NO_WINDOW
        r = self._read()
        if not r.get("ready"):
            raise RuntimeError(r.get("error", "SHARP did not start"))
        self.device = r.get("device", "")
        print("[SHARP] model loaded in %d ms on %s" % (r.get("ms", 0), self.device), flush=True)

    def _read(self):
        line = self.proc.stdout.readline()
        if not line:
            self.proc = None
            raise RuntimeError("the SHARP process stopped; see %s" % os.path.join(self.cache_dir, "worker.log"))
        return json.loads(line)

    def cache_path(self, image, guide_name=""):
        st = os.stat(image)
        key = "%s|%d|%d|%s" % (os.path.abspath(image).lower(), st.st_size, st.st_mtime_ns,
                               os.path.basename(self.cfg["checkpoint"]))
        if guide_name:
            key += "|" + guide_name
        return os.path.join(self.cache_dir, hashlib.sha1(key.encode()).hexdigest()[:20] + ".npz")

    def scene(self, image, status=lambda text: None, guide=None, guide_name=""):
        """The Scene for a photo: from the cache, or made now (a few seconds).
        guide: a callable giving the photo's inverse depth from another model (Depth Pro 2), called only
        when the scene isn't cached yet; SHARP then takes its shapes. guide_name tells such scenes apart."""
        out = self.cache_path(image, guide_name if guide else "")
        if not os.path.isfile(out):
            with self.lock:
                if not os.path.isfile(out):
                    if self.proc is None or self.proc.poll() is not None:
                        self._start(status)
                    req = {"image": image, "out": out}
                    if guide:
                        status("%s: depth for the 3D scene\u2026" % guide_name)
                        req["guide"] = out + ".guide.npy"
                        np.save(req["guide"], np.asarray(guide(), np.float32))
                    status("Apple SHARP: making the 3D scene\u2026")
                    self.proc.stdin.write(json.dumps(req) + "\n")
                    self.proc.stdin.flush()
                    try:
                        r = self._read()
                    finally:
                        if guide and os.path.isfile(req["guide"]):
                            os.remove(req["guide"])
                    if not r.get("ok"):
                        raise RuntimeError("SHARP: %s" % r.get("error"))
                    fit = r.get("fit")
                    print("[SHARP] %d splats for %s in %d ms%s" % (
                        r["n"], os.path.basename(image), r["ms"],
                        ", shaped by %s (fit error %.1f %%)" % (guide_name, 100 * fit["rel_err"]) if fit else ""),
                        flush=True)
                    self._trim()
        os.utime(out)  # most recently used
        return Scene(out)

    def _trim(self):
        files = sorted(glob.glob(os.path.join(self.cache_dir, "*.npz")), key=os.path.getmtime, reverse=True)
        for f in files[CACHE_KEEP:]:
            try:
                os.remove(f)
            except OSError:
                pass

    def close(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.stdin.close()
                self.proc.wait(3)
            except Exception:
                self.proc.kill()
        self.proc = None


class Scene:
    """The splats of one photo, in metres with OpenCV axes (x right, y down, z into the picture)."""

    def __init__(self, path):
        d = np.load(path)
        self.means = d["means"]
        self.cov = d["cov"]
        self.rgba = d["rgba"]
        self.f_px = float(d["f_px"])
        self.width, self.height = int(d["width"]), int(d["height"])
        z = self.means[:, 2]
        self.z_near, self.z_far = (float(v) for v in np.percentile(z, [2, 98]))
        self.z_far = max(self.z_far, self.z_near * 1.05)
        self.uploaded = None  # GL buffers, made by SceneRenderer.upload

    def __len__(self):
        return len(self.means)


# ---- drawing ------------------------------------------------------------------------------
SPLAT_VERT = """
#version 330
uniform samplerBuffer tA;  // x y z cxx
uniform samplerBuffer tB;  // cxy cxz cyy cyz
uniform samplerBuffer tC;  // czz
uniform samplerBuffer tD;  // rgba
uniform vec3 eye;          // the eye, in scene units
uniform vec2 focal;        // pixels per unit of x/z and y/z
uniform vec2 center;       // where the eye's straight-ahead ray lands, in pixels (y down)
uniform vec2 vp;           // viewport size in pixels
out vec4 col;
out vec2 off;
out vec3 conic;
const vec2 CORNERS[6] = vec2[](vec2(-1, -1), vec2(1, -1), vec2(1, 1), vec2(-1, -1), vec2(1, 1), vec2(-1, 1));

void main() {
    int i = gl_VertexID / 6;
    vec4 a = texelFetch(tA, i);
    vec3 d = a.xyz - eye;
    gl_Position = vec4(0.0, 0.0, 2.0, 1.0);  // culled unless it is drawn below
    if (d.z < 0.02)
        return;
    vec4 b = texelFetch(tB, i);
    mat3 S = mat3(a.w, b.x, b.y, b.x, b.z, b.w, b.y, b.w, texelFetch(tC, i).r);
    float iz = 1.0 / d.z;
    vec2 p = focal * d.xy * iz + center;
    // EWA splatting: the 3D Gaussian's footprint on the screen, through the projection's Jacobian
    vec3 j0 = vec3(focal.x * iz, 0.0, -focal.x * d.x * iz * iz);
    vec3 j1 = vec3(0.0, focal.y * iz, -focal.y * d.y * iz * iz);
    float cxx = dot(j0, S * j0) + 0.3;
    float cxy = dot(j0, S * j1);
    float cyy = dot(j1, S * j1) + 0.3;
    float det = cxx * cyy - cxy * cxy;
    if (det <= 0.0)
        return;
    col = texelFetch(tD, i);
    // Quad along the ellipse's axes, out to where the splat fades below 1/255: thin and faint
    // splats get small quads, which matters a lot for the fill rate
    float k = sqrt(2.0 * log(max(255.0 * col.a, 1.0001)));
    k = min(k, 3.0);
    float mid = 0.5 * (cxx + cyy);
    float disc = sqrt(max(mid * mid - det, 0.0));
    float l1 = mid + disc, l2 = max(mid - disc, 0.0);
    vec2 v1 = abs(cxy) > 1e-6 ? normalize(vec2(cxy, l1 - cxx)) : (cxx >= cyy ? vec2(1, 0) : vec2(0, 1));
    vec2 v2 = vec2(-v1.y, v1.x);
    float lim = 0.5 * max(vp.x, vp.y);  // a splat right at the eye would cover everything
    float r1 = min(k * sqrt(l1), lim), r2 = min(k * sqrt(l2), lim);
    if (r1 < 0.3)
        return;  // smaller than a pixel's worth of coverage
    float r = max(r1, r2);
    if (p.x + r < 0.0 || p.x - r > vp.x || p.y + r < 0.0 || p.y - r > vp.y)
        return;
    conic = vec3(cyy, -cxy, cxx) / det;
    vec2 c = CORNERS[gl_VertexID % 6];
    off = c.x * r1 * v1 + c.y * r2 * v2;
    vec2 q = p + off;
    gl_Position = vec4(q.x / vp.x * 2.0 - 1.0, 1.0 - q.y / vp.y * 2.0, 0.0, 1.0);
}
"""

SPLAT_FRAG = """
#version 330
in vec4 col;
in vec2 off;
in vec3 conic;
out vec4 frag;

void main() {
    float power = -0.5 * (conic.x * off.x * off.x + conic.z * off.y * off.y) - conic.y * off.x * off.y;
    if (power > 0.0)
        discard;
    float alpha = min(0.99, col.a * exp(power));
    if (alpha < 1.0 / 255.0)
        discard;
    frag = vec4(col.rgb * alpha, alpha);  // premultiplied, drawn far to near
}
"""


class SceneRenderer:
    def __init__(self):
        global GL
        from OpenGL import GL
        from leiasr_core import compile_program
        self.prog = compile_program(SPLAT_VERT, SPLAT_FRAG)
        self.loc = {n: GL.glGetUniformLocation(self.prog, n)
                    for n in ("tA", "tB", "tC", "tD", "eye", "focal", "center", "vp")}
        self.vao = GL.glGenVertexArrays(1)

    def upload(self, scene):
        if scene.uploaded:
            return
        n = len(scene)
        c = scene.cov
        arrays = [(np.ascontiguousarray(np.concatenate([scene.means, c[:, :1]], 1), np.float32), GL.GL_RGBA32F),
                  (np.ascontiguousarray(c[:, 1:5], np.float32), GL.GL_RGBA32F),
                  (np.ascontiguousarray(c[:, 5], np.float32), GL.GL_R32F),
                  (np.ascontiguousarray(scene.rgba, np.uint8), GL.GL_RGBA8)]
        bufs = GL.glGenBuffers(4)
        texs = GL.glGenTextures(4)
        for buf, tex, (arr, fmt) in zip(bufs, texs, arrays):
            GL.glBindBuffer(GL.GL_TEXTURE_BUFFER, buf)
            GL.glBufferData(GL.GL_TEXTURE_BUFFER, arr.nbytes, arr, GL.GL_STATIC_DRAW)
            GL.glBindTexture(GL.GL_TEXTURE_BUFFER, tex)
            GL.glTexBuffer(GL.GL_TEXTURE_BUFFER, fmt, buf)
        GL.glBindBuffer(GL.GL_TEXTURE_BUFFER, 0)
        GL.glBindTexture(GL.GL_TEXTURE_BUFFER, 0)
        scene.uploaded = (list(bufs), list(texs), n)

    def release(self, scene):
        if scene is not None and scene.uploaded:
            bufs, texs, _ = scene.uploaded
            GL.glDeleteTextures(texs)
            GL.glDeleteBuffers(len(bufs), bufs)
            scene.uploaded = None

    def draw(self, scene, eyes, vp_w, vp_h, opts, aspect=None):
        """Both eye views, side by side into the bound framebuffer. eyes: two (x, y, z) in scene units.
        aspect: the shape the views are shown at (the window's), when not the viewport's."""
        bufs, texs, n = scene.uploaded
        GL.glUseProgram(self.prog)
        GL.glBindVertexArray(self.vao)
        for unit, (tex, name) in enumerate(zip(texs, ("tA", "tB", "tC", "tD"))):
            GL.glActiveTexture(GL.GL_TEXTURE0 + unit)
            GL.glBindTexture(GL.GL_TEXTURE_BUFFER, tex)
            GL.glUniform1i(self.loc[name], unit)
        GL.glEnable(GL.GL_BLEND)
        GL.glBlendFunc(GL.GL_ONE, GL.GL_ONE_MINUS_SRC_ALPHA)
        GL.glEnable(GL.GL_SCISSOR_TEST)
        wx, wy, zf = window(scene, aspect or vp_w / vp_h, opts)
        zoom, mx, my = opts.get("zoom", (1.0, 0.5, 0.5))  # enlarged around this place of the window
        for i, e in enumerate(eyes):
            GL.glViewport(i * vp_w, 0, vp_w, vp_h)
            GL.glScissor(i * vp_w, 0, vp_w, vp_h)
            GL.glClear(GL.GL_COLOR_BUFFER_BIT)
            dist = zf - e[2]  # eye to the screen plane
            fx, fy = zoom * dist * vp_w / (2 * wx), zoom * dist * vp_h / (2 * wy)
            GL.glUniform3f(self.loc["eye"], *e)
            GL.glUniform2f(self.loc["focal"], fx, fy)
            GL.glUniform2f(self.loc["center"], vp_w * (((wx + e[0]) / wx / 2 - mx) * zoom + 0.5),
                           vp_h * (((wy + e[1]) / wy / 2 - my) * zoom + 0.5))
            GL.glUniform2f(self.loc["vp"], vp_w, vp_h)
            GL.glDrawArrays(GL.GL_TRIANGLES, 0, 6 * n)
        GL.glDisable(GL.GL_SCISSOR_TEST)
        GL.glDisable(GL.GL_BLEND)
        for unit in range(4):
            GL.glActiveTexture(GL.GL_TEXTURE0 + unit)
            GL.glBindTexture(GL.GL_TEXTURE_BUFFER, 0)
        GL.glActiveTexture(GL.GL_TEXTURE0)
        GL.glBindVertexArray(0)
        GL.glUseProgram(0)


# ---- geometry: the screen as a window into the scene ---------------------------------------
def screen_depth(scene, opts):
    """The scene depth that sits on the screen: focus 1 puts the nearest things there, 0 the farthest."""
    f = min(max(float(opts.get("depth_focus", 0.5)), 0.0), 1.0)
    return 1.0 / (1.0 / scene.z_far + f * (1.0 / scene.z_near - 1.0 / scene.z_far))


def window(scene, aspect, opts):
    """Half width, half height and depth of the screen's rectangle in the scene."""
    zf = screen_depth(scene, opts)
    hw = zf * scene.width / (2 * scene.f_px)
    hh = zf * scene.height / (2 * scene.f_px)
    fit = opts.get("fit", "contain")
    if fit != "stretch":
        if (aspect > hw / hh) == (fit == "contain"):
            hw = hh * aspect
        else:
            hh = hw / aspect
    return hw, hh, zf


def mm_to_scene(scene, opts):
    """Scene units per millimetre of eye movement: set so the 3D strength (in % of the picture width)
    is the disparity between the nearest and the farthest things, as with depth maps."""
    zf = screen_depth(scene, opts)
    width = zf * scene.width / scene.f_px
    span = zf * (1.0 / scene.z_near - 1.0 / scene.z_far)
    baseline = float(opts.get("depth_strength", 3.0)) / 100.0 * width / max(span, 1e-6)
    return baseline / opts.get("zoom", (1.0,))[0] / IPD_MM  # zoomed in, the depth on the screen stays the same


def eye_positions(scene, eyes_mm, opts):
    """The two eyes (tracked, in mm in front of the screen; None when no face is seen) in scene units."""
    if eyes_mm is None:
        eyes_mm = (NEUTRAL_MM - (IPD_MM / 2, 0, 0), NEUTRAL_MM + (IPD_MM / 2, 0, 0))
    left, right = (np.asarray(e, float) for e in eyes_mm)
    head = (left + right) / 2
    look = 1.0 if opts.get("lookaround", True) else 0.0
    g = mm_to_scene(scene, opts)
    out = []
    for e in (left, right):
        m = (head - NEUTRAL_MM) * look + (e - head)
        out.append((m[0] * g, -m[1] * g, -m[2] * g))  # tracker: y up, z towards you; scene: y down, z away
    if opts.get("swap"):
        out.reverse()
    return out
