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

import numpy as np

import picture
import world
from leiasr_core import GL, VERT, compile_program, new_texture

LIMITS = {"convergence": (-1e9, 1e9), "depth_strength": (0.0, 1e9), "depth_focus": (0.0, 1.0), "opacity": (0.0, 1.0),
          "x": (-1.4, 1.4), "y": (-1.4, 1.4), "grow": (math.log2(0.1), 1.0),
          "z": (-1.0, 1.0), "gy": (-world.FAR, world.FAR),
          "gx": (-world.FAR, world.FAR), "gz": (-world.FAR, world.FAR)}
SAME = "fit", "swap", "lookaround", "spin"  # linked layers get the same; the ones above change by the same amount

EYES, APART = 1.5, 0.05  # how far the eyes are from turned pictures, and from each other, in windows
DEPTH = 0.03  # between the two views of a layer moved all the way out of the screen, in windows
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


class Plane:
    """Where a picture that is in the world is, in view units, as the models are seen. middle, across, up: its frame. hw, hh: half of
    the screen, dist: from that to the eyes."""

    def __init__(self, middle, across, up, hw, hh, dist):
        self.middle, self.across, self.up, self.hw, self.hh, self.dist = middle, across, up, hw, hh, dist
        self.key = tuple(np.round((*middle, *across, *up, hw, hh), 5))

    def at(self, u, v):
        return self.middle + (u - 0.5) * self.across + (0.5 - v) * self.up

    def point(self, u, v):
        q = self.at(u, v)
        far = max(0.05, 1.0 - q[2] / self.dist)
        return 0.5 + q[0] / far / self.hw / 2, 0.5 - q[1] / far / self.hh / 2, far

    def place_at(self, x, y):
        way = np.array([(2 * x - 1) * self.hw, (1 - 2 * y) * self.hh, -self.dist])
        a = np.stack([self.across, self.up, -way], 1)
        if abs(np.linalg.det(a)) < 1e-9 * np.linalg.norm(self.across) * np.linalg.norm(self.up):  # seen from its edge
            return -1.0, -1.0
        u, v, t = np.linalg.solve(a, np.array([0.0, 0.0, self.dist]) - self.middle)
        return (0.5 + u, 0.5 - v) if t > 0 else (-1.0, -1.0)

    def flattened(self):
        """As Layer.flattened()."""
        x, y, _ = self.across / np.linalg.norm(self.across)
        return x <= 0.0 or abs(y) > 0.17


class Layer:
    ids = itertools.count(1)

    def __init__(self):
        self.id = next(self.ids)
        self.visible, self.opacity = True, 1.0
        self.x = self.y = 0.0  # how far its middle is from the window's, in windows, right and down
        self.grow = 0.0        # 0: as big as the window, 1: twice as big, -1: half
        self.z = 0.0             # how far it is before the screen (up to 1) or behind it (down to -1)
        self.gx = self.gy = self.gz = 0.0  # a 3D model on the ground (world.py) is moved over and above that instead, in its units
        self.turned = 0.0, 0.0, 0.0  # turned around the vertical, tilted towards you, leaning left, in degrees
        self.grounded = False  # it is there
        self.linked = False  # what is done to one linked layer is done to all of them
        self.tie = None      # a linked picture among 3D models: where it is in their world, see App.tie_step
        self.plane = None    # and where that is from here: Plane
        self.hung = None     # from a scene: what tie was
        self.locked = False  # its look, its place and its file stay as they are
        self.wish = {}       # where a setting would be without its limits, see App.sync
        self.error = ""      # why its file can't be shown
        self.hushed = False  # muted because another layer has sound, not by anyone
        self.heard = False   # its sound was asked for: not hushed any more
        self.fb = None       # its views: (framebuffer, texture)
        self.seen = None     # of one in the world: the same, as seen from here
        self.held = False    # there is something in them
        self.saved = None    # from a scene: how it was looked at, for when its file is there (scenefile.restore)
        self.through = None  # whether they were drawn with nothing behind the picture
        for n, make in STATE.items():
            setattr(self, n, make())

    @property
    def size(self):
        return 2.0 ** self.grow

    def moved(self):
        return bool(self.grow or any(self.turned) or (self.gx or self.gy or self.gz if self.grounded else self.x or self.y or self.z))

    def frame(self):
        """Where it is drawn in the window: x, y, width, height, with the window as 1 x 1 and y down."""
        if self.grounded:  # the ground is everywhere: it is the model in it that is moved and sized
            return 0.0, 0.0, 1.0, 1.0
        n = self.size
        return 0.5 + self.x - n / 2, 0.5 + self.y - n / 2, n, n

    def card(self):
        """Whether its picture is turned as a whole, like a card: models and panoramas are turned themselves."""
        return self.plane is None and not self.grounded and self.mode != "model" and self.pano is None and any(self.turned)

    def point(self, u, v, aspect, eye=0.0):
        """Where a place in the layer's frame (0 to 1, right and down) is in the window, and how far away it is, the screen
        being at 1. eye: how far the eye is right of the middle, in windows."""
        if self.plane is not None:
            return self.plane.point(u, v)
        x0, y0, w, h = self.frame()
        if not self.card():
            return x0 + u * w, y0 + v * h, 1.0
        x, y, z = world.turn(*self.turned) @ ((u - 0.5) * w, (0.5 - v) * h / aspect, 0.0)
        x, y, far = x + x0 + w / 2 - 0.5, y - (y0 + h / 2 - 0.5) / aspect, max(0.05, 1.0 - z / EYES)
        return 0.5 + eye + (x - eye) / far, 0.5 - y / far * aspect, far

    def place_at(self, x, y, aspect):
        """The other way round: the place in its frame at a place in the window."""
        if self.plane is not None:
            return self.plane.place_at(x, y)
        x0, y0, w, h = self.frame()
        if not self.card():
            return (x - x0) / w, (y - y0) / h
        m = world.turn(*self.turned)
        way = np.array([x - 0.5, (0.5 - y) / aspect, -EYES])
        a = np.stack([m[:, 0], m[:, 1], -way], 1)
        if abs(np.linalg.det(a)) < 1e-6:  # seen from its edge
            return -1.0, -1.0
        u, v, t = np.linalg.solve(a, (-(x0 + w / 2 - 0.5), (y0 + h / 2 - 0.5) / aspect, EYES))
        return (0.5 + u / w, 0.5 - v * aspect / h) if t > 0 else (-1.0, -1.0)

    def flattened(self):
        """Leaning far, or seen from behind: its two views would lie over, not beside each other. Both eyes get one."""
        m = world.turn(*self.turned)
        return self.card() and (m[0][0] <= 0.0 or abs(m[1][0]) > 0.17)

    def nearer(self):
        """How far each eye's view is moved inwards, in windows: that brings all of it before the screen."""
        return 0.0 if self.grounded else self.z * DEPTH / 2.0

    def get(self, k):
        return self.opts[k] if k in self.opts else getattr(self, k)

    def put(self, k, v):
        if k in self.opts:
            self.opts[k] = v
        else:
            setattr(self, k, v)
        if k not in ("x", "y", "z", "grow", "gx", "gy", "gz", "opacity"):  # those are for the Stack only: its own picture stays as it is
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

    def flat(self):
        """A picture or video that isn't looked around in."""
        return self.mode != "model" and self.pano is None and bool(self.frames) and not self.card_args

    def blank(self):
        return not self.path and not self.live and not self.dl_busy

    def sounds(self):
        return self.video is not None and bool(getattr(self.video, "audio", None)) and not self.muted

    def free(self):
        """Its part of the graphics memory."""
        for fb in (self.fb, self.seen):
            if fb:
                GL.glDeleteFramebuffers(1, [fb[0]])
                GL.glDeleteTextures([fb[1]])
        self.fb, self.seen, self.held = None, None, False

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
uniform float soft;  // 1: it is turned, and its edges need smoothing
uniform vec2 eye;  // which part of the texture is this eye's: no neighbour's colours at the edge
varying vec2 uv;
void main() {
    vec2 e = min(vec2(uv.x - eye.x, uv.y), vec2(eye.y - uv.x, 1.0 - uv.y)) / max(fwidth(uv), vec2(1e-6));
    float edge = mix(1.0, clamp(min(e.x, e.y) + 0.5, 0.0, 1.0), soft);
    gl_FragColor = texture2D(img, vec2(clamp(uv.x, eye.x, eye.y), uv.y)) * opacity * edge;  // the colours have the transparency in them already
}
"""


class Stack:
    def __init__(self):
        self.prog = None
        self.last = None  # what was drawn last: [(layer, opacity)]
        self.count = 0    # goes up with each new picture

    @staticmethod
    def target(layer, w, h, name="fb"):
        if getattr(layer, name) is None:
            tex = new_texture(False)
            GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_RGBA8, w, h, 0, GL.GL_RGBA, GL.GL_UNSIGNED_BYTE, None)
            fbo = GL.glGenFramebuffers(1)
            GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, fbo)
            GL.glFramebufferTexture2D(GL.GL_FRAMEBUFFER, GL.GL_COLOR_ATTACHMENT0, GL.GL_TEXTURE_2D, tex, 0)
            ok = GL.glCheckFramebufferStatus(GL.GL_FRAMEBUFFER) == GL.GL_FRAMEBUFFER_COMPLETE
            GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, 0)
            setattr(layer, name, (fbo, tex))
            if not ok:
                layer.free()
                raise RuntimeError("there is not enough graphics memory for another layer")
        return getattr(layer, name)[0]

    def draw(self, layers, fbo, w, h, flat=False, aspect=16 / 9):
        """The layers' views over each other into fbo, the first at the bottom. flat: both eyes get the same."""
        if self.prog is None:
            self.prog = compile_program(VERT, FRAG)
            self.loc = [GL.glGetUniformLocation(self.prog, n) for n in ("img", "opacity", "eye", "soft")]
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
            hung = layer.plane is not None  # drawn as seen from here already
            GL.glBindTexture(GL.GL_TEXTURE_2D, (layer.seen if hung else layer.fb)[1])
            GL.glUniform1f(self.loc[1], layer.opacity)
            card, one = layer.card(), layer.flattened()
            small = layer.size < 0.95 and not layer.grounded and not hung or card
            GL.glUniform1f(self.loc[3], 1.0 if card else 0.0)
            if small:  # every pixel of it counts, or fine patterns flicker
                GL.glGenerateMipmap(GL.GL_TEXTURE_2D)
            GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER, GL.GL_LINEAR_MIPMAP_LINEAR if small else GL.GL_LINEAR)
            near = 0.0 if flat or hung else layer.nearer()
            for i in (0, 1):  # the eyes' halves, each with the layer at the same place; what is outside is cut off
                GL.glViewport(i * half, 0, half, h)
                n = 0 if one else i
                GL.glUniform2f(self.loc[2], n / 2 + 0.5 / w, (n + 1) / 2 - 0.5 / w)
                eye = 0.0 if flat else (i - 0.5) * APART
                GL.glBegin(GL.GL_QUADS)
                for u, v in ((0, 0), (1, 0), (1, 1), (0, 1)):
                    x, y, far = (u, 1 - v, 1.0) if hung else layer.point(u, 1 - v, aspect, eye)
                    GL.glTexCoord2f((n + u) / 2, v)
                    GL.glVertex4f(((x + (-near if i else near)) * 2 - 1) * far, (1 - y * 2) * far, 0.0, far)
                GL.glEnd()
        GL.glUseProgram(0)
        GL.glDisable(GL.GL_BLEND)
        GL.glBindTexture(GL.GL_TEXTURE_2D, 0)
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, 0)
        self.count += 1
