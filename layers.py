"""
Layers: several files or links open at once, stacked in the 3D window, each as see-through as you like.

A Layer holds everything the viewer keeps about one file: its picture or video, its 3D settings, its zoom, its place in
the folder. The viewer (app.App) works on one of them at a time, App.cur: holds() makes each of the names below an
attribute of the viewer that is kept in the layer, so that all of the viewer's code for a file works for any layer.
App.active is the layer the keys and the toolbar work on.

Stack draws them: each layer's two views into a texture of its own, drawn again only when the layer changes, and then
those over each other, from the bottom up.
"""

import itertools
import math

import picture
import world
from leiasr_core import GL, VERT, compile_program, new_texture

LIMITS = {"convergence": (-1e9, 1e9), "depth_strength": (0.0, 1e9), "depth_focus": (0.0, 1.0), "opacity": (0.0, 1.0),
          "x": (-1.4, 1.4), "y": (-1.4, 1.4), "grow": (math.log2(0.1), 1.0),
          "gx": (-world.FAR, world.FAR), "gz": (-world.FAR, world.FAR)}
SAME = "fit", "swap", "lookaround", "spin"  # linked layers get the same; the ones above change by the same amount

MAX = 8  # each takes about 70 MB of graphics memory on a 4K screen, and more for what it shows

# what belongs to a file: name -> how it starts. The others are the viewer's own.
STATE = {
    # leiasr_core.Viewer
    "mode": lambda: "stereo", "frames": list, "frame_i": int, "video": lambda: None, "title_s": lambda: -1, "fps": float,
    "playing": lambda: True, "last_step": float, "muted": lambda: False,
    "opts": lambda: dict(fit="contain", par=(1.0, 1.0), convergence=0, swap=False, depth_strength=3.0, depth_focus=0.5,
                         lookaround=True),
    "look": picture.View, "scene": lambda: None, "scene_eyes": lambda: None, "model": lambda: None, "pano": lambda: None,
    "node_opts": dict, "node_id": lambda: None, "dirty": lambda: True, "tex_dirty": lambda: False,
    "view_tex": lambda: None, "depth_tex": lambda: None, "dressed": lambda: None,
    # app.App
    "path": lambda: None, "live": lambda: None, "files": list, "in_playlist": lambda: False, "pl_gap": lambda: None,
    "layout_choice": lambda: "auto", "format_choice": lambda: "auto", "resolved": lambda: ("", False), "status": str,
    "help_shown": lambda: False, "card_args": lambda: None, "slide_ready": lambda: False, "slide_elapsed": float,
    "load_token": int, "dl_token": int, "dl_url": str, "dl_busy": lambda: None, "live_error": str, "look_id": lambda: None,
    "spin": lambda: False,
}


def holds(cls):
    """Class decorator: the names in STATE are kept in self.cur."""
    for n in STATE:
        setattr(cls, n, property(lambda self, n=n: getattr(self.cur, n), lambda self, v, n=n: setattr(self.cur, n, v)))
    return cls


class Layer:
    ids = itertools.count(1)

    def __init__(self):
        self.id = next(self.ids)
        self.visible, self.opacity = True, 1.0
        self.x = self.y = 0.0  # how far its middle is from the window's, in windows, right and down
        self.grow = 0.0        # 0: as big as the window, 1: twice as big, -1: half
        self.gx = self.gz = 0.0  # a 3D model on the ground (world.py) is moved over that instead, in its units
        self.grounded = False  # it is there
        self.linked = False  # what is done to one linked layer is done to all of them
        self.locked = False  # its look, its place and its file stay as they are
        self.wish = {}       # where a setting would be without its limits, see App.sync
        self.error = ""      # why its file can't be shown
        self.hushed = False  # muted because another layer has sound, not by anyone
        self.heard = False   # its sound was asked for: not hushed any more
        self.fb = None       # its views: (framebuffer, texture)
        self.held = False    # there is something in them
        self.through = None  # whether they were drawn with nothing behind the picture
        for n, make in STATE.items():
            setattr(self, n, make())

    @property
    def size(self):
        return 2.0 ** self.grow

    def moved(self):
        return bool(self.grow or (self.gx or self.gz if self.grounded else self.x or self.y))

    def frame(self):
        """Where it is drawn in the window: x, y, width, height, with the window as 1 x 1 and y down."""
        if self.grounded:  # the ground is everywhere: it is the model in it that is moved and sized
            return 0.0, 0.0, 1.0, 1.0
        n = self.size
        return 0.5 + self.x - n / 2, 0.5 + self.y - n / 2, n, n

    def get(self, k):
        return self.opts[k] if k in self.opts else getattr(self, k)

    def put(self, k, v):
        if k in self.opts:
            self.opts[k] = v
        else:
            setattr(self, k, v)
        if k not in ("x", "y", "grow", "gx", "gz", "opacity"):  # those are for the Stack only: its own picture stays as it is
            self.dirty = True

    def change(self, k, by):
        """Further than its limit it stops, but comes back from there as if it hadn't: linked layers stay apart as they were."""
        lo, hi = LIMITS[k]
        now = self.get(k)
        wish = self.wish.get(k, now)
        if min(hi, max(lo, wish)) != now:  # changed by itself meanwhile
            wish = now
        self.wish[k] = wish = round(wish + by, 4)
        self.put(k, min(hi, max(lo, wish)))

    def blank(self):
        return not self.path and not self.live and not self.dl_busy

    def sounds(self):
        return self.video is not None and bool(getattr(self.video, "audio", None)) and not self.muted

    def free(self):
        """Its part of the graphics memory."""
        if self.fb:
            GL.glDeleteFramebuffers(1, [self.fb[0]])
            GL.glDeleteTextures([self.fb[1]])
        self.fb, self.held = None, False

    def close(self):
        if self.video is not None:
            self.video.close()
            self.video = None
        self.free()
        if self.view_tex:
            GL.glDeleteTextures(self.view_tex + [self.depth_tex])
            self.view_tex = self.depth_tex = None
        self.frames = []
        self.load_token = self.dl_token = 0  # what is still being read for it is no longer wanted


FRAG = """
#version 130
uniform sampler2D img;
uniform float opacity;
uniform vec2 eye;  // which part of the texture is this eye's: no neighbour's colours at the edge
varying vec2 uv;
void main() { gl_FragColor = texture2D(img, vec2(clamp(uv.x, eye.x, eye.y), uv.y)) * opacity; }  // the colours have the transparency in them already
"""


class Stack:
    def __init__(self):
        self.prog = None
        self.last = None  # what was drawn last: [(layer, opacity)]
        self.count = 0    # goes up with each new picture

    @staticmethod
    def target(layer, w, h):
        if layer.fb is None:
            tex = new_texture(False)
            GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_RGBA8, w, h, 0, GL.GL_RGBA, GL.GL_UNSIGNED_BYTE, None)
            fbo = GL.glGenFramebuffers(1)
            GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, fbo)
            GL.glFramebufferTexture2D(GL.GL_FRAMEBUFFER, GL.GL_COLOR_ATTACHMENT0, GL.GL_TEXTURE_2D, tex, 0)
            ok = GL.glCheckFramebufferStatus(GL.GL_FRAMEBUFFER) == GL.GL_FRAMEBUFFER_COMPLETE
            GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, 0)
            layer.fb = (fbo, tex)
            if not ok:
                layer.free()
                raise RuntimeError("there is not enough graphics memory for another layer")
        return layer.fb[0]

    def draw(self, layers, fbo, w, h):
        """The layers' views over each other into fbo, the first at the bottom."""
        if self.prog is None:
            self.prog = compile_program(VERT, FRAG)
            self.loc = [GL.glGetUniformLocation(self.prog, n) for n in ("img", "opacity", "eye")]
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, fbo)
        GL.glViewport(0, 0, w, h)
        half = w // 2
        for cap in (GL.GL_DEPTH_TEST, GL.GL_SCISSOR_TEST, GL.GL_CULL_FACE):
            GL.glDisable(cap)
        GL.glColorMask(True, True, True, True)
        GL.glClearColor(0, 0, 0, 1)
        GL.glClear(GL.GL_COLOR_BUFFER_BIT)
        GL.glEnable(GL.GL_BLEND)
        GL.glBlendFunc(GL.GL_ONE, GL.GL_ONE_MINUS_SRC_ALPHA)
        GL.glUseProgram(self.prog)
        GL.glUniform1i(self.loc[0], 0)
        GL.glActiveTexture(GL.GL_TEXTURE0)
        for layer in layers:
            GL.glBindTexture(GL.GL_TEXTURE_2D, layer.fb[1])
            GL.glUniform1f(self.loc[1], layer.opacity)
            x0, y0, fw, fh = layer.frame()
            small = fw < 0.95
            if small:  # every pixel of it counts, or fine patterns flicker
                GL.glGenerateMipmap(GL.GL_TEXTURE_2D)
            GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER, GL.GL_LINEAR_MIPMAP_LINEAR if small else GL.GL_LINEAR)
            for i in (0, 1):  # the eyes' halves, each with the layer at the same place; what is outside is cut off
                GL.glViewport(i * half, 0, half, h)
                GL.glUniform2f(self.loc[2], i / 2 + 0.5 / w, (i + 1) / 2 - 0.5 / w)
                GL.glBegin(GL.GL_QUADS)
                for u, v in ((0, 0), (1, 0), (1, 1), (0, 1)):
                    GL.glTexCoord2f((i + u) / 2, v)
                    GL.glVertex2f((x0 + u * fw) * 2 - 1, (1 - y0 - fh + v * fh) * 2 - 1)
                GL.glEnd()
        GL.glUseProgram(0)
        GL.glDisable(GL.GL_BLEND)
        GL.glBindTexture(GL.GL_TEXTURE_2D, 0)
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, 0)
        self.count += 1
