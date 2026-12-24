"""
Drawing 3D models (model3d.Model) in glasses-free 3D, with OpenGL.

As with SHARP scenes, the screen is a window: each eye's view is drawn from where the LeiaSR eye
tracker sees that eye, so moving your head looks around the model. The mouse turns, moves and
zooms the model behind (and a little in front of) that window. A scene can also be seen from inside.

Units: the model is scaled so that its radius is 1, the screen is the plane z = 0 with z towards
you, and the eyes are normally EYE_DIST in front of it.
"""

import ctypes
import math

import numpy as np

from model3d import _unit

GL = None  # PyOpenGL, loaded with the renderer

NEUTRAL_MM = np.array([0.0, 0.0, 600.0])  # straight in front of the screen centre
IPD_MM = 63.0
MARGIN = 1.1  # half the screen's smaller side: the model with a little room around it
EYE_DIST = 3.57 * MARGIN  # 60 cm in front of a 27" 16:9 screen, in the same units
INSIDE_DIST = MARGIN * 16 / 9 / math.tan(math.radians(35.0))  # inside a scene the screen shows 70 degrees
FRONT = 0.35 * EYE_DIST  # nothing comes further out of the screen than this: it would be hard to look at
ZOOM_MIN, ZOOM_MAX = 0.1, 200.0
CLOSE = 7.3  # zoomed in by more than this, the eyes go on towards the middle, through the front if need be
UPS = ["y", "z", "-y", "-z"]
UP_NAMES = {"y": "Y", "z": "Z", "-y": "−Y", "-z": "−Z"}
_UP = {"y": [[1, 0, 0], [0, 1, 0], [0, 0, 1]], "z": [[1, 0, 0], [0, 0, 1], [0, -1, 0]],
       "-y": [[1, 0, 0], [0, -1, 0], [0, 0, -1]], "-z": [[1, 0, 0], [0, 0, -1], [0, 1, 0]]}
SPIN_SPEED = 20.0  # degrees per second of the turntable (Space)
GLIDE = 0.35  # seconds a view picked with the navigation tools takes to get there
TRAVEL = 1.0  # the same for Go to: slow enough to see where you are going
PICK = 15     # pixels each way that are looked at to find the surface under the mouse


class Frame:
    """Where the model is for one picture: a point p of it is at rot * (p - pivot) * scale + (0, 0, shift) in
    view units. The eyes are dist in front of the screen, which is 2 hw wide and 2 hh high; what is nearer
    to the eyes than nearest isn't drawn."""

    def __init__(self, **kw):
        self.__dict__.update(kw)
        # rounded: a saved picture's shape differs from the window's by part of a pixel
        self.key = (self.scale, self.shift, self.dist, round(self.hw, 2), round(self.hh, 2), self.nearest,
                    tuple(self.pivot), self.rot.tobytes())


class View:
    """How the model is turned, moved and zoomed. Seen from outside, it turns around the middle of the
    screen. Inside, you stand in it: you look around from one place, and zooming walks you forward.
    Zoomed in far from outside (away is set), you come up to what is in the middle of the screen, through
    walls in front of it, while it still turns around the middle."""

    away = after = body = place = None
    spot = None     # where it is in the world for the lamp, also when it isn't on the ground (world.Place)
    lit_key = None  # the light it was last drawn with

    def __init__(self, model, aspect=16 / 9):
        self.model = model
        self.body = model  # what is turned and zoomed: the model, or all that stands on the ground with it (world.Body)
        self.place = None  # where the model is then (world.Place)
        self.up = model.up
        self.inside = model.inside
        self.point_scale = 1.0
        self.gliding = None  # on the way to another view: [from, to, how far along (0 to 1), seconds it takes]
        # an animated model plays as soon as it is open: which clip, how far into it, and whether it goes on
        self.clip, self.clip_t, self.playing = 0, 0.0, model.animation is not None
        self.shown = aspect, {}  # the window's shape and the settings it was last drawn with
        self.reset(aspect)

    def reset(self, aspect=16 / 9):
        """Back to the start: inside, the place the scene was made from, or the middle; outside, a little
        from the side and above, as big as fits a window of this shape however it is turned around."""
        self.gliding = None
        self.away = None  # close up: how far the eyes are from the pivot, in the model's units
        self.yaw, self.pitch = (0.0, 0.0) if self.inside else (-30.0, 15.0)
        self.roll = 0.0  # anticlockwise, about the line of sight
        self.settled = None  # the view that range was last found right for
        self.range = None  # inside: how far away the near and the far things in view are, in the model's units
        self.fit = self.zoom = self._fit(aspect)
        # the point of the model at the screen's centre (inside: where you stand), in the model's units
        self.pivot = np.zeros(3)
        if self.inside and self.body.inside:
            self.pivot = -np.asarray(self.body.center, float)  # the model's own 0

    def _fit(self, aspect):
        """The zoom at which all of it fits a window of this shape."""
        box = np.abs(self.upright()) @ self.body.box / self.body.radius
        hw, hh = window(aspect, {})
        p = math.radians(15.0)
        wide, tall = math.hypot(box[0], box[2]), box[1]
        lo, hi = 0.5, 4.0
        for _ in range(20):
            z = (lo + hi) / 2
            fits = wide * z <= hw * 0.92
            for a in (-wide, wide):  # the front and back edges of the drum it turns in
                for b in (-tall, tall):
                    depth = (b * math.sin(p) + a * math.cos(p)) * z
                    y = (b * math.cos(p) - a * math.sin(p)) * z
                    fits = fits and depth < EYE_DIST * 0.8 and abs(y) * EYE_DIST / (EYE_DIST - depth) <= hh * 0.95
            lo, hi = (z, hi) if fits else (lo, z)
        return lo

    def own_up(self):
        """Turns the model upright."""
        return np.array(_UP[self.up], float)

    def upright(self):
        """The same for the body: the world is upright already."""
        return self.own_up() if self.place is None else np.eye(3)

    def axes(self):
        """How the axes of the model's file are turned."""
        return self.rotation() @ (np.eye(3) if self.place is None else self.own_up())

    # ---- in the world, see world.py ------------------------------------------------------------
    CAMERA = ("yaw", "pitch", "roll", "zoom", "fit", "away", "after", "range", "settled", "gliding", "pivot")

    def camera(self):
        """Changes when it is looked at in another way."""
        return (self.yaw, self.pitch, self.roll, self.zoom, self.away, tuple(self.pivot), self.range)

    def follow(self, other):
        """See the same body the same way."""
        for k in self.CAMERA:
            setattr(self, k, getattr(other, k))

    def enter(self, body, place):
        """Look at this body from now on, the model being at place in it, or at the model alone (None, None). It
        stays where it is on the screen."""
        old, new, to = self.body, body or self.model, place or self.place
        if self.place is None and place is not None:  # p -> size * up @ p + at - center
            k, turn, by = to.size, to.up, to.at - new.center
        elif self.place is not None and place is None:
            k, turn, by = 1.0 / to.size, to.up.T, to.up.T @ (old.center - to.at) / to.size
        elif place is not None:
            k, turn, by = 1.0, np.eye(3), old.center - new.center
        else:
            return
        grown = new.radius / (old.radius * k)
        self.pivot = k * (turn @ self.pivot) + by
        self.zoom *= grown
        self.range = self.range and tuple(v * k for v in self.range)
        self.away = self.away and self.away * k
        self.after = self.after and self.after * k
        self.gliding = self.settled = None
        self.body, self.place = new, place
        self.fit = self._fit(self.shown[0])

    def show_all(self):
        """As reset(), but seen from the same side."""
        turned = self.yaw, self.pitch, self.roll
        self.reset(self.shown[0])
        self.yaw, self.pitch, self.roll = turned

    def ground(self, f, world):
        """Where the ground is in frame f: (turn, scale, what is at the turning point, middle and reach of what
        stands on it, from one line to the next, the file's axes)."""
        b = self.body
        return (self.rotation(), f.scale / self.place.size, self.pivot + b.center, b.center, b.radius, world.cell,
                self.own_up())

    def from_world(self, p, f):
        """A place in the world, such as the lamp's, in view units. f: frame()."""
        s = self.place or self.spot
        return f.rot @ (s.up.T @ (np.asarray(p, float) - s.at) / s.size - f.pivot) * f.scale + (0.0, 0.0, f.shift)

    def to_world(self, q, f):
        s = self.place or self.spot
        return s.up @ (f.rot.T @ (np.asarray(q, float) - (0.0, 0.0, f.shift)) / f.scale + f.pivot) * s.size + s.at

    def ahead(self, aspect, opts):
        """How far from the eyes the near things in the middle of the picture are, in view units."""
        f = self._frame(aspect, opts)
        p = (self.body.sample - self.pivot) @ f.rot.T * f.scale + (0.0, 0.0, f.shift)
        z = f.dist - p[:, 2]
        hit = z[(z > 0.5 * f.nearest) & (np.abs(p[:, 0]) * f.dist < 0.5 * z * f.hw) & (np.abs(p[:, 1]) * f.dist < 0.5 * z * f.hh)]
        return float(np.percentile(hit, 15)) if len(hit) >= 8 else f.dist

    def first_hit(self, q, f):
        """How far along the way from the eyes to q (view units) the first surface of the model is, 1 being at q; or None."""
        eye = f.rot.T @ np.array([0.0, 0.0, f.dist - f.shift]) / f.scale + f.pivot
        way = f.rot.T @ (np.asarray(q, float) - (0.0, 0.0, f.dist)) / f.scale
        best = None
        for p in self.model.parts:
            if p.points or p.mat.alpha == "blend":
                continue
            for i in range(0, len(p.idx), 3 << 18):  # Moeller and Trumbore, many triangles at once
                a, b, c = (p.pos[p.idx[i + k:i + (3 << 18):3]].astype(np.float64) for k in range(3))
                b, c, s = b - a, c - a, eye - a
                h = np.cross(way, c)
                with np.errstate(all="ignore"):
                    d = 1.0 / np.einsum("ij,ij->i", b, h)
                    u, g = np.einsum("ij,ij->i", s, h) * d, np.cross(s, b)
                    v, t = g @ way * d, np.einsum("ij,ij->i", c, g) * d
                    t = t[(u >= 0) & (v >= 0) & (u + v <= 1) & (t > 1e-6) & np.isfinite(t)]
                if len(t) and (best is None or t.min() < best):
                    best = float(t.min())
        return best

    def screen_box(self, aspect, opts):
        """Where the model is in the window: left, top, right, bottom, from 0 to 1."""
        f = self.frame(aspect, opts)
        corners = np.array([[x, y, z] for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)]) * self.model.box
        p = (corners - f.pivot) @ f.rot.T * f.scale + (0.0, 0.0, f.shift)
        k = f.dist / np.maximum(f.dist - p[:, 2], 0.05 * f.dist) / 2.0
        x, y = 0.5 + p[:, 0] * k / f.hw, 0.5 - p[:, 1] * k / f.hh
        return tuple(float(min(1.0, max(0.0, v))) for v in (x.min(), y.min(), x.max(), y.max()))

    def _window_there(self, aspect, opts):
        """How wide and high the window is where the model stands, in world units."""
        rot, f = self.rotation(), self.frame(aspect, opts)
        scale = f.scale / self.place.size
        at = rot @ (self.place.at - self.body.center - self.pivot) * scale
        unit = 2.0 * max(f.dist - at[2] - f.shift, 0.1 * f.dist) / f.dist / scale
        return f.hw * unit, f.hh * unit

    def lift(self, up, aspect, opts):
        """How much higher over the ground the model gets with a drag up the screen, in windows."""
        return up * self._window_there(aspect, opts)[1] / max(math.cos(math.radians(self.pitch)), 0.35)

    def slide(self, dx, dy, aspect, opts):
        """How far over the ground, x and z, the model goes with a drag across the screen, in windows (right and
        down)."""
        w, h = self._window_there(aspect, opts)
        dx, dy = self._unroll(dx * w, dy * h)
        y, p = math.radians(self.yaw), math.sin(math.radians(self.pitch))
        dy /= math.copysign(max(abs(p), 0.35), p)  # flat on the ground, a step towards you looks short
        return math.cos(y) * dx - math.sin(y) * dy, math.sin(y) * dx + math.cos(y) * dy

    def key(self):
        """Changes whenever the picture does."""
        return (id(self.model), self.up, self.inside, self.yaw, self.pitch, self.roll, self.zoom,
                self.away, tuple(self.pivot), self.range, self.point_scale, self.place and self.place.key, self.model.posed)

    def rotation(self):
        y, p, r = math.radians(self.yaw), math.radians(self.pitch), math.radians(self.roll)
        turn = np.array([[math.cos(y), 0, math.sin(y)], [0, 1, 0], [-math.sin(y), 0, math.cos(y)]])
        tilt = np.array([[1, 0, 0], [0, math.cos(p), -math.sin(p)], [0, math.sin(p), math.cos(p)]])
        lean = np.array([[math.cos(r), -math.sin(r), 0], [math.sin(r), math.cos(r), 0], [0, 0, 1]])
        return lean @ tilt @ turn @ self.upright()

    def dist(self):
        """From the eyes to the screen. Inside, the screen shows a wider angle than it really has."""
        return INSIDE_DIST if self.inside else EYE_DIST

    # ---- what the mouse and the keys do ----------------------------------------------------
    def turn(self, yaw, pitch=0.0):
        self.gliding = None
        self.yaw = (self.yaw + yaw + 180.0) % 360.0 - 180.0
        self.pitch = min(90.0, max(-90.0, self.pitch + pitch))

    def drag(self, dx, dy, aspect, opts):
        """Turn by a drag, in window heights (right and down). Inside, the scene stays under the mouse."""
        dx, dy = self._unroll(dx, dy)
        if self.inside:
            angle = 2.0 * math.degrees(math.atan(window(aspect, opts)[1] / INSIDE_DIST))
            self.turn(-dx * angle, -dy * angle)
        else:
            self.turn(dx * 200.0, dy * 200.0)

    def _unroll(self, dx, dy):
        """A drag (right and down) as it would be if the view weren't rolled."""
        c, s = math.cos(math.radians(self.roll)), math.sin(math.radians(self.roll))
        return c * dx - s * dy, s * dx + c * dy

    def turn_ball(self, dx, dy):
        """Turn by dragging the front of the axis ball, in its radii (right and down)."""
        dx, dy = self._unroll(dx, dy)
        self.turn(math.degrees(dx), math.degrees(dy))

    def set_roll(self, roll):
        self.gliding = None
        self.roll = (roll + 180.0) % 360.0 - 180.0

    def _look(self, way):
        """Turn so that this direction, with Y up, goes straight into the screen."""
        flat = math.hypot(way[0], way[2])
        if flat > 1e-6:
            self.yaw = math.degrees(math.atan2(way[0], -way[2]))
        else:  # straight up or down: square with the sides
            self.yaw = round(self.yaw / 90.0) * 90.0
        self.pitch = -math.degrees(math.atan2(way[1], flat))

    def look_along(self, axis, sign):
        """From outside: see the model from the side its axis (0 to 2: X, Y, Z) points to; again: from the
        opposite side. Inside: look that way."""
        self.gliding = None
        way = self.own_up()[:, axis] * (sign if self.inside else -sign)
        now = self.axes() @ np.array([float(i == axis) for i in range(3)]) * (sign if self.inside else -sign)
        self._look(-way if now[2] < -0.9999 else way)
        self.roll = 0.0

    def _state(self):
        return self.yaw, self.pitch, self.roll, math.log(self.zoom), self.pivot, self.away

    def glide(self, change, secs=GLIDE):
        """Do change(), but let the view get there smoothly, in secs: glide_on() moves it along."""
        a, far = self._state(), None if self.inside else self._away()
        change()
        b = self._state()
        if not self.inside and (a[5] is None) != (b[5] is None):  # close up all the way, and as b says at its end
            a, b = (*a[:5], far), (*b[:5], self._away())
            self.after = self.away
        else:
            self.after = b[5]
        turns = [x + (y - x + 180.0) % 360.0 - 180.0 for x, y in zip(a[:3], b[:3])]  # the short way round
        self._set_state(a)
        self.gliding = [a, (*turns, *b[3:]), 0.0, secs]

    def _set_state(self, s):
        self.yaw, self.pitch, self.roll = ((v + 180.0) % 360.0 - 180.0 for v in s[:3])
        self.zoom, self.pivot, self.away = math.exp(s[3]), np.array(s[4], float), s[5]
        if self.away is not None and self.range is None:
            self._come_close()

    def glide_on(self, secs):
        """True while it is on its way."""
        if self.gliding is None:
            return False
        a, b, t, whole = self.gliding
        t = min(1.0, t + secs / whole)
        k = t * t * (3.0 - 2.0 * t)
        away = None if b[5] is None else math.exp(math.log(a[5]) + (math.log(b[5]) - math.log(a[5])) * k)
        self._set_state([p + (q - p) * k for p, q in zip(a[:5], b[:5])] + [away])
        self.gliding = [a, b, t, whole] if t < 1.0 else None
        if t >= 1.0 and self.away is not None and self.after is None:
            self._go_back()
        return True

    def animate(self, secs):
        """Plays the model's animation on by secs. True if it moved."""
        a = self.model.animation
        if a is None or not self.playing or secs <= 0.0:
            return False
        self.clip_t = (self.clip_t + secs) % a.clips[self.clip][1]
        try:
            a.pose(self.model, self.clip, self.clip_t)
        except Exception as e:  # numbers in the file that can't be used: it stands still
            print("[LeiaSR] the animation stopped: %s" % e, flush=True)
            self.playing = False
            return False
        return True

    def step(self, frames):
        """Pauses, and goes this many frames (of 30 a second) on or back."""
        a = self.model.animation
        if a is not None:
            self.playing = False
            self.clip_t = (self.clip_t + frames / 30.0) % a.clips[self.clip][1]
            a.pose(self.model, self.clip, self.clip_t)

    def seek(self, secs):
        """Goes to this time in the take, keeping it playing or paused."""
        a = self.model.animation
        if a is not None:
            self.clip_t = min(max(secs, 0.0), a.clips[self.clip][1]) % a.clips[self.clip][1]
            a.pose(self.model, self.clip, self.clip_t)

    def next_clip(self, step=1):
        """The next take in the file, from its start."""
        a = self.model.animation
        if a is not None:
            self.clip, self.clip_t = (self.clip + step) % len(a.clips), 0.0
            a.pose(self.model, self.clip, 0.0)

    def clip_name(self):
        a = self.model.animation
        if a is None:
            return ""
        name, length, _ = a.clips[self.clip]
        return "%s%s, %.1f s" % (name, " (%d/%d)" % (self.clip + 1, len(a.clips)) if len(a.clips) > 1 else "", length)

    def spin(self, secs):
        self.turn(SPIN_SPEED * secs * (0.4 if self.inside else 1.0))

    def set_inside(self, inside, aspect=16 / 9):
        self.inside = inside
        self.reset(aspect)

    def zoom_by(self, factor):
        self.gliding = None
        if self.inside:
            self._walk(self.rotation().T @ np.array([0.0, 0.0, -self._step(factor)]))
        elif self.away is not None or factor > 1.0 and self.zoom * factor > max(CLOSE, 1.5 * self.fit):
            self._approach(factor)
        else:
            self.zoom = min(ZOOM_MAX, max(ZOOM_MIN, self.zoom / self.fit * factor)) * self.fit

    def _step(self, factor):
        """Inside: how far zooming by this walks, a part of the way to what is in view."""
        near, far = self.range or (0.1 * self.body.radius, self.body.radius)
        return math.log(factor) / math.log(1.1) * 0.06 * near ** (2 / 3) * far ** (1 / 3)

    def _away(self):
        """How far the eyes are from the pivot, in the model's units."""
        if self.away is not None:
            return self.away
        return (EYE_DIST - self.depth_shift(self.shown[1])) * self.body.radius / self.zoom

    def _come_close(self):
        """From here on, away says where the eyes are. The depth starts out as it was."""
        if self.range is None:
            near = max(self._away() - self._front(), 0.02 * self.body.radius)
            self.range = near, 3.35 * near
        self.settled = None

    def _go_back(self):
        self.away = self.range = self.settled = None

    def _approach(self, factor):
        """Zoom in or out close up: each step is a part of the way to what is in the middle of the picture,
        but never so small that you can't get through it, and no more than that part of the way to the pivot."""
        big = self.body.radius
        if self.away is None:
            away = self._away()
            self._come_close()
            self.away = away
        hw, hh = window(*self.shown)
        p = (self.body.sample - self.pivot) @ self.rotation().T
        z = self.away - p[:, 2]
        ahead = z[(z > 1e-3 * big) & (np.abs(p[:, 0]) < 0.2 * z * hw / EYE_DIST) &
                  (np.abs(p[:, 1]) < 0.2 * z * hh / EYE_DIST)]
        there = float(np.percentile(ahead, 10)) if len(ahead) >= 8 else self.away
        part = abs(1.0 - 1.0 / factor)
        step = min(self.away * part, max(there * part, 0.025 * big * abs(math.log(factor)) / math.log(1.1)))
        least = 0.02 * big
        if factor > 1.0:
            if self.away - step < least:  # at the pivot: take it along, up to what is ahead
                self._walk(self.rotation().T @ np.array([0.0, 0.0, -there * part]))
            self.away = max(least, self.away - step)
            return
        self.away += step
        lo, hi = ZOOM_MIN * self.fit, max(CLOSE, 1.5 * self.fit)
        away, self.away, self.zoom = self.away, None, hi
        if away < self._away():
            self.away = away
            return
        for _ in range(40):  # far enough: the ordinary view again, from the same place
            self.zoom = math.sqrt(lo * hi)
            lo, hi = (self.zoom, hi) if self._away() > away else (lo, self.zoom)
        self._go_back()

    def _walk(self, by):
        home = np.abs(self.body.center) if self.body.inside else 0.0  # it may be outside the box
        lim = np.maximum(np.maximum(self.body.box * 1.2, home) + 0.02 * self.body.radius, np.abs(self.pivot))
        self.pivot = np.clip(self.pivot + by, -lim, lim)

    def next_up(self, aspect=16 / 9):
        self.up = UPS[(UPS.index(self.up) + 1) % len(UPS)]
        self.reset(aspect)

    def move(self, dx, dy, opts):
        """Slide the model by a part of the screen plane (x right, y up). From outside, it then turns
        around what is in the middle of the screen."""
        self.gliding = None
        if self.inside:
            self._walk(-(self.rotation().T @ np.array([dx, dy, 0.0])) * self._screen_at(opts) / INSIDE_DIST)
            return
        if self.away is not None:
            self._walk(-(self.rotation().T @ np.array([dx, dy, 0.0])) * self._screen_at(opts) / EYE_DIST)
            return
        at = self.depth_shift(opts)
        s = self.zoom / self.body.radius * EYE_DIST / (EYE_DIST - at)
        pivot = self.pivot - self.rotation().T @ np.array([dx, dy, 0.0]) / s
        self.pivot = np.clip(pivot, -self._reach(), self._reach())  # never lost off the side

    def _reach(self):
        """How far the pivot may be from the middle: in the box, or no further out than it is, having turned around a place."""
        return np.maximum(np.maximum(self.body.box, self.body.radius * 0.5), np.abs(self.pivot))

    def zoom_to(self, x0, y0, x1, y1, aspect, opts):
        """Fill the window with a part of the picture, given in parts of the window from its top left. From
        outside, the model then turns around what was there; inside, you turn and walk towards it."""
        self.gliding = None
        hw, hh = window(aspect, opts)
        wide, tall = max(abs(x1 - x0), 0.02), max(abs(y1 - y0), 0.02)
        x, y = (x0 + x1 - 1.0) * hw, (1.0 - y0 - y1) * hh
        factor = max(1.0, min(1.0 / wide, 1.0 / tall))
        f = self._frame(aspect, opts)
        p = (self.body.sample - self.pivot) @ f.rot.T * f.scale + (0.0, 0.0, f.shift)
        away = f.dist - p[:, 2]  # how far from the eyes
        ok = away > f.nearest * 0.5
        with np.errstate(all="ignore"):
            u = np.abs(p[:, 0] * f.dist / away - x) / (wide * hw)
            v = np.abs(p[:, 1] * f.dist / away - y) / (tall * hh)
        for part in (0.5, 1.0):  # what is in the middle of it, or else anywhere in it
            hit = away[ok & (u < part) & (v < part)]
            if len(hit) >= 8:
                break
        there = float(np.percentile(hit, 15)) if len(hit) else f.dist - f.shift if not self.inside else \
            f.scale * (self.range or self._measure(aspect, opts))[1]  # its front; nothing there: the far things
        spot = np.array([x, y, -f.dist]) * there / f.dist  # seen from the eyes
        if self.inside:
            way = f.rot.T @ spot / f.scale
            self._look(self.upright() @ way)
            self._walk(way * (1.0 - 1.0 / factor))
            return
        spot[2] += f.dist - f.shift
        lim = np.maximum(self.body.box, self.body.radius * 0.05)
        self.pivot = np.clip(self.pivot + f.rot.T @ spot / f.scale, -lim, lim)
        if self.away is not None:
            self.away = max(0.02 * self.body.radius, there / f.scale / factor)
            return
        # its size on the screen, wherever depth focus puts it
        self._zoom_for(self.zoom * f.dist / there * factor, ZOOM_MAX * self.fit, opts)

    def _zoom_for(self, want, hi, opts):
        """Set the zoom, up to hi, at which what is at the pivot is this big on the screen."""
        lo = self.zoom * 0.2

        def size(zoom):
            self.zoom = zoom
            return zoom * EYE_DIST / (EYE_DIST - self.depth_shift(opts))

        want = min(want, 0.9 * size(hi))  # what is far behind the model's front can't come all the way
        for _ in range(40):
            mid = math.sqrt(lo * hi)
            lo, hi = (mid, hi) if size(mid) < want else (lo, mid)

    # ---- steering by a place on the model: what the mouse has hold of stays under it -------------
    def _deep(self, opts):
        """From the eyes to the pivot, in the body's units."""
        if self.inside:
            return 0.0
        return self.away if self.away is not None else (EYE_DIST - self.depth_shift(opts)) * self.body.radius / self.zoom

    def hold(self, place, opts):
        """Where a place is in the picture, for pin(): (right, up: how far aside for each step ahead; how far before the
        pivot), or None if it is behind you."""
        c = self.rotation() @ (np.asarray(place, float) - self.pivot)
        d = self._deep(opts) - c[2]
        return None if d < 1e-4 * self.body.radius else (c[0] / d, c[1] / d, c[2])

    def pin(self, place, at, opts, within=False):
        """Move so that the place is there in the picture again, however the view was turned or zoomed since hold().
        within: but not further off the model than it may be moved."""
        lim, back = self._reach(), self.rotation().T
        self.pivot = np.asarray(place, float) - back @ np.array([0.0, 0.0, at[2]])
        d = self._deep(opts) - at[2]  # moving sideways doesn't change it
        self.pivot = self.pivot - back @ np.array([at[0] * d, at[1] * d, 0.0])
        if within:
            self.pivot = np.clip(self.pivot, -lim, lim)

    def around(self):
        """Whether it turns around the place that was grabbed: close up. As long as all of it is in view, around the middle."""
        return not self.inside and (self.away is not None or self.zoom > 1.3 * self.fit)

    def zoom_at(self, factor, place, normal, opts):
        """Zoom, or walk, towards a place (None: the middle), which stays where it is in the picture. True while it is still
        ahead. Zooming out until all of it is in view brings the model back to the middle."""
        if factor < 1.0 and not self.inside and self.away is None and self.zoom < 2.0 * self.fit:
            was = self.zoom
            self.zoom_by(factor)
            if was > self.fit:
                self.pivot = self.pivot * min(1.0, max(0.5, math.log(max(self.zoom / self.fit, 1.0)) / math.log(was / self.fit)))
            return False
        at = None if place is None else self.hold(place, opts)
        if at is None:
            self.zoom_by(factor)
            return False
        if self.inside:
            self.gliding = None
            way, up = np.asarray(place, float) - self.pivot, self.upright()[1]
            if abs(normal @ up) > 0.6:  # over the floor, not into it
                flat = way - up * (way @ up)
                if np.linalg.norm(flat) > 0.3 * abs(way @ up):
                    way = flat
            far, step = float(np.linalg.norm(way)), self._step(factor)
            self._walk(way * (step / far))
            return step < far
        deep, pivot = self._deep(opts), self.pivot
        self.zoom_by(factor)
        now = self._deep(opts)
        if self.pivot is not pivot:  # it was taken along, through what is ahead
            z = float((self.rotation() @ (np.asarray(place, float) - self.pivot))[2])
        else:  # the turning point comes to the place with you
            z = at[2] * min(1.0, now / deep)
        if now - z < 1e-3 * self.body.radius:
            return False
        self.pin(place, (at[0], at[1], z), opts, factor < 1.0)
        return True

    def fly(self, right, up, ahead, secs, place, normal, opts):
        """Go on for secs with the keys held (each -1 to 1). Inside, you walk level with the floor, whichever way you look.
        From outside, ahead is towards the place, None: the middle."""
        self.gliding = None
        if self.inside:
            near, far = self.range or (0.1 * self.body.radius, self.body.radius)
            y = math.radians(self.yaw)
            way = np.array([right * math.cos(y) + ahead * math.sin(y), up, right * math.sin(y) - ahead * math.cos(y)])
            self._walk(self.upright().T @ way * secs * 0.8 * near ** (2 / 3) * far ** (1 / 3))
            return
        if right or up:
            self.move(-0.9 * right * secs, -0.9 * up * secs, opts)
        if ahead:
            self.zoom_at(math.exp(1.2 * ahead * secs), place, normal, opts)

    # ---- Go to: a place that was clicked ------------------------------------------------------
    def body_point(self, q, f):
        """A place in view units as one in the body. f: _frame()."""
        return f.rot.T @ (np.asarray(q, float) - (0.0, 0.0, f.shift)) / f.scale + self.pivot

    def go_to(self, point, normal, drop, opts):
        """Go to a place on a surface, looking the same way and zoomed in as much as now. From outside, it comes to the
        middle of the screen and the model turns around it. Inside, you walk: to stand on it, as high above it as you are
        above the floor now (drop, None if there is none), or up to it if it is a wall or a thing. All in the body's units."""
        self.gliding = None
        point = np.asarray(point, float)
        if self.inside:
            up = self.upright()[1]
            way = point - self.pivot
            below = -float(way @ up)
            if normal @ up > 0.6 and below > 0.0:
                self._walk(way + up * (drop or below))
                return
            if drop:  # on your feet: not up the wall
                way = way - up * (way @ up)
            far = float(np.linalg.norm(way))
            if far > 0.0:
                self._walk(way * (1.0 - min(0.5, (drop or 0.15 * self.body.radius) / far)))
            return
        size = self.zoom * EYE_DIST / (EYE_DIST - self.depth_shift(opts))
        lim = np.maximum(self.body.box, self.body.radius * 0.05)
        self.pivot = np.clip(point, -lim, lim)
        if self.away is None:  # far behind the model's front it would look smaller
            self._zoom_for(size, 3.0 * self.zoom, opts)

    # ---- inside: the depth of what is in view -----------------------------------------------
    def _measure(self, aspect, opts):
        hw, hh = window(aspect, opts)
        p = (self.body.sample - self.pivot) @ self.rotation().T
        z = (self.away or 0.0) - p[:, 2]
        seen = (z > 1e-4 * self.body.radius) & (np.abs(p[:, 0]) < z * hw / self.dist()) & \
               (np.abs(p[:, 1]) < z * hh / self.dist())
        if seen.sum() < 30:
            return self.range or (0.2 * self.body.radius, self.body.radius)
        near, far = np.percentile(z[seen], [4, 96])
        return float(near), float(max(far, near * 1.25))

    def settle(self, secs, aspect, opts):
        """Inside and close up, the depth follows what comes into view, smoothly. True if the picture changed."""
        if not self.inside and self.away is None:
            return False
        view = (self.yaw, self.pitch, self.roll, self.up, self.away, tuple(self.pivot), window(aspect, opts))
        if view == self.settled:
            return False
        want, have = self._measure(aspect, opts), self.range
        if have is None:
            self.range = want
            return True
        k = 1.0 - math.exp(-secs / 0.35)
        new = tuple(math.exp(math.log(h) + (math.log(w) - math.log(h)) * k) for h, w in zip(have, want))
        if max(abs(math.log(w / h)) for h, w in zip(have, want)) < 0.003:
            self.settled = view
            return False
        self.range = new
        return True

    def _screen_at(self, opts):
        """Inside: how far away what sits on the screen is, in the model's units. Depth focus 1: the near
        things, 0: the far ones."""
        near, far = self.range or (0.2 * self.body.radius, self.body.radius)
        f = min(max(float(opts.get("depth_focus", 0.5)), 0.0), 1.0)
        return 1.0 / (1.0 / far + f * (1.0 / near - 1.0 / far))

    # ---- for drawing --------------------------------------------------------------------------
    def _front(self):
        """How far the front of the box around the model is before the pivot, in the model's units."""
        r = self.rotation()[2]
        return float(np.abs(r) @ self.body.box - r @ self.pivot)

    def depth_shift(self, opts):
        """How far the pivot sits in front of the screen: depth focus 0.5 puts it on the screen, 1 the
        model's front, 0 its back. A model zoomed until its front would touch you is moved back."""
        front = self.zoom / self.body.radius * self._front()
        f = min(max(float(opts.get("depth_focus", 0.5)), 0.0), 1.0)
        at = -(2.0 * f - 1.0) * min(self.zoom, max(front, 0.0))
        return at - max(0.0, at + front - FRONT)

    def frame(self, aspect, opts):
        """For the model's own points."""
        f, p = self._frame(aspect, opts), self.place
        if p is None:
            return f
        f.__dict__.update(rot=f.rot @ p.up, scale=f.scale * p.size,
                          pivot=p.up.T @ (f.pivot + self.body.center - p.at) / p.size)
        return Frame(**{k: v for k, v in f.__dict__.items() if k != "key"})

    def _frame(self, aspect, opts):
        """For the body's."""
        hw, hh = window(aspect, opts)
        self.shown = aspect, opts
        if self.away is not None:
            scale = EYE_DIST / self._screen_at(opts)
            return Frame(rot=self.rotation(), scale=scale, pivot=self.pivot, hw=hw, hh=hh, dist=EYE_DIST,
                         shift=EYE_DIST - self.away * scale, nearest=0.5 * self.range[0] * scale)
        if not self.inside:
            return Frame(rot=self.rotation(), scale=self.zoom / self.body.radius, pivot=self.pivot, hw=hw, hh=hh,
                         shift=self.depth_shift(opts), dist=EYE_DIST, nearest=EYE_DIST - 1.3 * FRONT)
        if self.range is None:
            self.range = self._measure(aspect, opts)
        scale = INSIDE_DIST / self._screen_at(opts)
        return Frame(rot=self.rotation(), scale=scale, pivot=self.pivot, hw=hw, hh=hh, shift=INSIDE_DIST,
                     dist=INSIDE_DIST, nearest=0.5 * self.range[0] * scale)

    def eyes(self, eyes_mm, aspect, opts):
        """The two eyes in view units. eyes_mm: as tracked, in mm in front of the screen; None: straight
        in front. The 3D strength is the disparity, in % of the picture width, between the front and the
        back of the model (inside: of what is in view); looking around is scaled with it, so shapes stay
        solid."""
        if eyes_mm is None:
            eyes_mm = (NEUTRAL_MM - (IPD_MM / 2, 0, 0), NEUTRAL_MM + (IPD_MM / 2, 0, 0))
        left, right = (np.asarray(e, float) for e in eyes_mm)
        head = (left + right) / 2
        look = 1.0 if opts.get("lookaround", True) else 0.0
        d = self.dist()
        width = float(opts.get("depth_strength", 3.0)) / 100.0 * 2 * window(aspect, opts)[0]
        if self.inside or self.away is not None:
            near, far = self.range or self._measure(aspect, opts)
            base, closest = width / (self._screen_at(opts) * (1.0 / near - 1.0 / far)), 0.6 * d
        else:
            r = min(self.fit, 0.5 * d)  # how far the model reaches to the front and the back
            base, closest = width * (d * d - r * r) / (2 * r * d), FRONT + 0.2 * d
        out = []
        for e in (left, right):
            m = ((head - NEUTRAL_MM) * look + (e - head)) * base / IPD_MM
            out.append((m[0], m[1], max(d + m[2], closest)))
        if opts.get("swap"):
            out.reverse()
        return out


def window(aspect, opts):
    """Half width and half height of the screen in view units, for a window of this shape."""
    if (aspect >= 1.0) == (opts.get("fit") != "cover"):
        return MARGIN * aspect, MARGIN
    return MARGIN, MARGIN / aspect

# An animated part (anim.py): pos and nrm are as the file has them, and each vertex goes with up to four bones, whose
# matrices (three rows each) are in the bones texture. Drawn without, skinned is 0 and they are where they are.
SKIN = """
layout(location = 4) in vec4 joints;
layout(location = 5) in vec4 weights;
uniform int skinned;
uniform sampler2D bones;
void bend(out vec4 r0, out vec4 r1, out vec4 r2) {
    r0 = vec4(0.0); r1 = vec4(0.0); r2 = vec4(0.0);
    for (int i = 0; i < 4; i++) {
        float w = weights[i];
        if (w == 0.0) continue;
        int k = int(joints[i] + 0.5) * 3;
        r0 += w * texelFetch(bones, ivec2(k, 0), 0);
        r1 += w * texelFetch(bones, ivec2(k + 1, 0), 0);
        r2 += w * texelFetch(bones, ivec2(k + 2, 0), 0);
    }
}
vec3 bentPos(vec3 p) {
    if (skinned == 0) return p;
    vec4 r0, r1, r2;
    bend(r0, r1, r2);
    vec4 q = vec4(p, 1.0);
    return vec3(dot(r0, q), dot(r1, q), dot(r2, q));
}
vec3 bentNrm(vec3 n) {
    if (skinned == 0) return n;
    vec4 r0, r1, r2;
    bend(r0, r1, r2);
    return vec3(dot(r0.xyz, n), dot(r1.xyz, n), dot(r2.xyz, n));
}
"""


VERT = """
#version 330
//SKIN
layout(location = 0) in vec3 pos;
layout(location = 1) in vec3 nrm;
layout(location = 2) in vec2 uv;
layout(location = 3) in vec4 col;
uniform mat3 rot;       // turns the model
uniform float scale;
uniform vec3 pivot;
uniform vec3 eye;       // the eye; the model is at (0, 0, shift)
uniform float shift;
uniform mat4 proj;
uniform vec4 uvm;       // texture transform
uniform vec2 uvo;
uniform float pointPx;  // a point's size in pixels at distance 1
out vec3 P;             // relative to the eye
out vec3 N;
out vec2 T;
out vec4 C;

void main() {
    P = rot * (bentPos(pos) - pivot) * scale + vec3(0.0, 0.0, shift) - eye;
    N = rot * bentNrm(nrm);
    T = mat2(uvm.xy, uvm.zw) * uv + uvo;
    C = col;
    gl_Position = proj * vec4(P, 1.0);
    gl_PointSize = clamp(pointPx / max(-P.z, 0.01), 1.5, 64.0);
}
"""

# How much of the light over the ground gets to a place: its shadow map is seen from the light. The places looked at are
# always the same ones, not random: the two eyes must see the same shadow.
SHADOW = """
uniform int shadows;           // 0: none, 1: of the sun, 2: of the lamp
uniform mat4 toLight;          // from the place (as the shader has it) to the shadow map, 0 to 1
uniform sampler2DShadow tShade;
uniform sampler2D tNear;       // the same map, as plain depth
uniform float spread;          // a shadow's edge in the map for each unit of depth there
uniform float texel;
uniform samplerCubeShadow cShade;  // the lamp's map, all around it: how far away things are. toLight then gives the place
uniform samplerCube cNear;         // as seen from the lamp, 1 being the furthest; spread is how big the lamp is there

float before(vec3 d, vec3 s, float h, float z) {  // how far the lamp sees the surface itself in direction d, or nearer
    float c = dot(s, d);
    return min(clamp(c * h > 0.0 ? h / c : z, 0.5 * z, z), 0.99999);
}

float lampLit(vec3 at, vec3 flat_) {
    vec3 q = (toLight * vec4(at, 1.0)).xyz;
    float z = length(q);
    if (z < 1e-6)
        return 1.0;
    vec3 d = q / z, s = normalize(mat3(toLight) * flat_);
    float h = dot(s, q);
    vec3 u = normalize(cross(d, abs(d.y) < 0.9 ? vec3(0.0, 1.0, 0.0) : vec3(1.0, 0.0, 0.0))), v = cross(d, u);
    float wide = clamp(spread * 3.0 / z, 2.0 * texel, 0.12), sum = 0.0, n = 0.0;
    for (int i = 0; i < 16; i++) {
        float a = float(i) * 2.39996323, r = wide * sqrt((float(i) + 0.5) / 16.0);
        vec3 w = normalize(d + r * (cos(a) * u + sin(a) * v));
        float k = texture(cNear, w).r;
        if (k < before(w, s, h, z)) {
            sum += k;
            n += 1.0;
        }
    }
    if (n < 0.5)
        return 1.0;
    wide = clamp(spread * (n / max(sum, 1e-5) - 1.0 / z), 1.2 * texel, 0.12);
    sum = 0.0;
    for (int i = 0; i < 40; i++) {
        float a = float(i) * 2.39996323, r = wide * sqrt((float(i) + 0.5) / 40.0);
        vec3 w = normalize(d + r * (cos(a) * u + sin(a) * v));
        sum += texture(cShade, vec4(w, before(w, s, h, z)));
    }
    return sum / 40.0;
}

float lit(vec3 at, vec3 flat_) {  // flat_: the surface's own direction there
    if (shadows == 0)
        return 1.0;
    if (shadows == 2)
        return lampLit(at, flat_);
    vec3 q = (toLight * vec4(at, 1.0)).xyz;
    if (any(lessThan(q.xy, vec2(0.0))) || any(greaterThan(q.xy, vec2(1.0))))
        return 1.0;
    vec3 s = normalize(mat3(toLight) * flat_);
    s = s.z > 0.0 ? -s : s;
    vec2 slope = clamp(s.xy / max(-s.z, 0.05), -8.0, 8.0);  // how much deeper the surface itself is beside the place
    q.z = min(q.z, 1.0);
    float wide = clamp(q.z * spread, 2.0 * texel, 0.05), sum = 0.0, n = 0.0;
    for (int i = 0; i < 16; i++) {  // what is in the way, and how near
        float a = float(i) * 2.39996323;
        vec2 o = wide * sqrt((float(i) + 0.5) / 16.0) * vec2(cos(a), sin(a));
        float z = texture(tNear, q.xy + o).r;
        if (z < q.z + min(dot(o, slope), 0.0)) {
            sum += z;
            n += 1.0;
        }
    }
    if (n < 0.5)
        return 1.0;
    wide = clamp((q.z - sum / n) * spread, 1.2 * texel, 0.05);
    sum = 0.0;
    for (int i = 0; i < 40; i++) {
        float a = float(i) * 2.39996323;
        vec2 o = wide * sqrt((float(i) + 0.5) / 40.0) * vec2(cos(a), sin(a));
        sum += texture(tShade, vec3(q.xy + o, q.z + min(dot(o, slope), 0.0)));
    }
    return sum / 40.0;
}
"""
SHADE_VERT = """
#version 330
//SKIN
layout(location = 0) in vec3 pos;
layout(location = 2) in vec2 uv;
layout(location = 3) in vec4 col;
uniform mat4 toMap, toLamp;
uniform vec4 uvm;
uniform vec2 uvo;
uniform float pointPx;
out vec2 T;
out float A;
out vec3 Q;  // seen from the lamp
void main() {
    vec3 at = bentPos(pos);
    Q = (toLamp * vec4(at, 1.0)).xyz;
    T = mat2(uvm.xy, uvm.zw) * uv + uvo;
    A = col.a;
    gl_Position = toMap * vec4(at, 1.0);
    gl_PointSize = clamp(pointPx / max(gl_Position.w, 1e-4), 1.5, 256.0);
}
"""
SHADE_FRAG = """
#version 330
in vec2 T;
in float A;
in vec3 Q;
uniform float alpha, cutoff;
uniform bool hasBase;
uniform sampler2D tBase;
void main() {
    if (alpha * A * (hasBase ? texture(tBase, T).a : 1.0) < cutoff)
        discard;
    //DEPTH
}
"""
# A flat picture at a place in the world
PAPER_VERT = """
#version 130
varying vec2 uv;
void main() { uv = gl_MultiTexCoord0.xy; gl_Position = gl_Vertex; }
"""

PAPER_FRAG = """
#version 130
uniform sampler2D img;
uniform vec2 eye;  // which part of the texture is this eye's
varying vec2 uv;
void main() { gl_FragColor = texture2D(img, vec2(clamp(uv.x, eye.x, eye.y), uv.y)); }
"""

# The lamp where it is, to take hold of: a small disc as big at any distance
LAMP_VERT = """
#version 330
uniform mat4 proj;
uniform vec3 at;
uniform float size;
out vec2 c;
void main() {
    c = vec2(gl_VertexID & 1, gl_VertexID >> 1) * 2.0 - 1.0;
    gl_Position = proj * vec4(at + vec3(c * size, 0.0), 1.0);
}
"""
LAMP_FRAG = """
#version 330
in vec2 c;
uniform vec3 color;
uniform float alpha;
out vec4 frag;
void main() {
    float r = length(c), w = fwidth(r);
    float core = 1.0 - smoothstep(0.34 - w, 0.34 + w, r), rim = 1.0 - smoothstep(0.44 - w, 0.44 + w, r);
    float glow = 0.5 * (1.0 - smoothstep(0.4, 1.0, r));
    vec3 k = mix(mix(color, vec3(0.10, 0.09, 0.07), rim), color, core);
    frag = vec4(k, alpha * max(rim, glow));
}
"""

# The line to where Go to leads, and the ring there: bands with soft, dark edges
GUIDE_VERT = """
#version 330
layout(location = 0) in vec4 at;
layout(location = 1) in vec3 how;  // across the band (-1 to 1), alpha, how many dashes from the end
out vec3 c;
void main() { c = how; gl_Position = at; }
"""
GUIDE_FRAG = """
#version 330
in vec3 c;
uniform float alpha;
out vec4 frag;
void main() {
    if (fract(c.z) > 0.64)
        discard;
    float r = abs(c.x), w = max(fwidth(c.x), 1e-4);
    vec3 k = mix(vec3(0.25, 0.88, 1.0), vec3(0.02, 0.07, 0.10), smoothstep(0.62 - w, 0.62 + w, r));
    frag = vec4(k, alpha * c.y * (1.0 - smoothstep(1.0 - w, 1.0, r)));
}
"""

FRAG = """
#version 330
in vec3 P;
in vec3 N;
in vec2 T;
in vec4 C;
uniform vec4 base;
uniform vec2 metalRough;
uniform vec3 emissive;
uniform float normalScale;
uniform float cutoff;
uniform int alphaMode;   // 0 opaque, 1 cut out, 2 see-through
uniform int shading;     // 0 unlit, 1 flat facets, 2 the model's normals, 3 averaged normals
uniform bool isPoint;
uniform bool hasBase, hasNormal, hasMR, hasEmissive, hasAO;
uniform sampler2D tBase, tNormal, tMR, tEmissive, tAO;
uniform vec3 up, key, keyColor, fill, box;  // which way is up and where the lights are, seen from the eye
uniform float around;    // the light from all around
uniform vec3 eyeAt;
uniform float offset;    // how far from a surface its shadow is looked for; with a lamp, for each unit of distance to it
uniform bool lamp;       // the light is at a place, and is as strong as keyColor at reach
uniform vec3 lampAt;
uniform float reach;
out vec4 frag;
"""+SHADOW+"""

vec3 linear(vec3 c) { return mix(c / 12.92, pow((c + 0.055) / 1.055, vec3(2.4)), step(0.04045, c)); }
vec3 srgb(vec3 c) { c = clamp(c, 0.0, 1.0);
                    return mix(c * 12.92, 1.055 * pow(c, vec3(1.0 / 2.4)) - 0.055, step(0.0031308, c)); }

// A studio: bright above, darker below, a soft light in front
vec3 room(vec3 d, float rough) {
    vec3 c = mix(vec3(0.20, 0.19, 0.18), vec3(0.62, 0.64, 0.68), smoothstep(-0.8, 0.9, dot(d, up)));
    float b = smoothstep(0.55 - 0.5 * rough, 0.75 + 0.25 * rough, dot(d, box));
    return c + b * mix(1.1, 0.25, rough);
}

vec3 light(vec3 L, vec3 c, vec3 n, vec3 v, vec3 diff, vec3 f0, float a2) {
    float nl = max(dot(n, L), 0.0);
    vec3 h = normalize(L + v);
    float nh = max(dot(n, h), 0.0), d = nh * nh * (a2 - 1.0) + 1.0;
    float hl = max(dot(h, L), 0.1);
    vec3 spec = f0 * a2 / (4.0 * d * d * hl * hl * (2.0 * sqrt(a2) + 1.0));
    return (diff + min(spec, vec3(4.0))) * c * nl;
}

void main() {
    if (isPoint) {
        vec2 q = gl_PointCoord * 2.0 - 1.0;
        if (dot(q, q) > 1.0)
            discard;
    }
    vec4 c = base * vec4(linear(C.rgb), C.a);
    if (hasBase)
        c *= texture(tBase, T);
    float alpha = 1.0;
    if (alphaMode == 1) {
        alpha = (c.a - cutoff) / max(fwidth(c.a), 1e-4) + 0.5;
        if (alpha <= 0.0)
            discard;
    } else if (alphaMode == 2) {
        alpha = c.a;
        if (alpha < 0.004)
            discard;
    }
    if (shading == 0) {
        frag = vec4(srgb(c.rgb), clamp(alpha, 0.0, 1.0));
        return;
    }
    vec3 v = normalize(-P);
    vec3 n = N, plane;
    if (isPoint) {
        n = normalize(n);
        n = dot(n, v) < 0.0 ? -n : n;
        plane = n;
    } else {
        vec3 dx = dFdx(P), dy = dFdy(P);
        vec3 g = cross(dx, dy);  // the triangle's own normal, towards you
        g = dot(g, g) > 0.0 ? normalize(g) : v;
        g = dot(g, v) < 0.0 ? -g : g;
        plane = g;
        float len = length(n);
        n = shading == 1 || len < 1e-4 ? g : n / len;
        n = dot(n, g) < 0.0 ? -n : n;  // files often have triangles the wrong way round: light both sides
        if (shading == 3)
            n = normalize(mix(g, n, smoothstep(0.64, 0.80, dot(n, g))));  // keep sharp edges sharp
        if (hasNormal) {  // tangents from the texture coordinates (Mikkelsen's cotangent frame)
            vec2 tx = dFdx(T), ty = dFdy(T);
            vec3 a = cross(dy, n), b = cross(n, dx);
            vec3 t = a * tx.x + b * ty.x, s = -(a * tx.y + b * ty.y);
            float m = max(dot(t, t), dot(s, s));
            if (m > 0.0) {
                vec3 k = texture(tNormal, T).xyz * 2.0 - 1.0;
                k.xy *= normalScale;
                float r = inversesqrt(m);
                n = normalize(t * r * k.x + s * r * k.y + n * max(k.z, 0.05));
            }
        }
    }
    float metal = metalRough.x, rough = metalRough.y;
    if (hasMR) {
        vec3 m = texture(tMR, T).rgb;
        metal *= m.b;
        rough *= m.g;
    }
    rough = clamp(rough, 0.08, 1.0);
    float ao = hasAO ? texture(tAO, T).r : 1.0;
    vec3 diff = c.rgb * (1.0 - metal), f0 = mix(vec3(0.04), c.rgb, metal);
    float nv = max(dot(n, v), 0.0), a2 = rough * rough * rough * rough;
    vec3 fres = f0 + (max(vec3(1.0 - rough), f0) - f0) * pow(1.0 - nv, 5.0);
    vec3 o = ao * around * (diff * mix(vec3(0.26, 0.25, 0.24), vec3(0.52, 0.54, 0.57), dot(n, up) * 0.5 + 0.5)
                   + fres * room(reflect(-v, n), rough));
    vec3 L = key, strong = keyColor;
    float off = offset;
    if (lamp) {
        L = lampAt - P - eyeAt;
        float d = max(length(L), 1e-5);
        L /= d;
        strong *= 2.0 / (1.0 + d * d / (reach * reach));
        off *= d;
    }
    float nl = dot(n, L);
    if (nl > 0.0)  // where the surface itself faces away, the light can't get, however round it is meant to look
        o += light(L, strong, n, v, diff, f0, a2) * lit(P + eyeAt + plane * off * (1.5 - abs(dot(plane, L))), plane);
    o += light(fill, vec3(0.17, 0.18, 0.20) * around, n, v, diff, f0, a2);
    o += hasEmissive ? emissive * texture(tEmissive, T).rgb : emissive;
    if (alphaMode == 2)  // glass still shines
        alpha = clamp(alpha + (1.0 - alpha) * max(fres.r, max(fres.g, fres.b)), 0.0, 1.0);
    frag = vec4(srgb(o), clamp(alpha, 0.0, 1.0));
}
"""

# Behind the model: it only changes from top to bottom, so both eyes see the same at any depth, and
# it isn't black, which would show the ghost of the other eye's picture more
BACK_VERT = """
#version 330
out float y;
void main() {
    vec2 p = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2);
    y = p.y;
    gl_Position = vec4(p * 2.0 - 1.0, 0.0, 1.0);
}
"""
BACK_FRAG = """
#version 330
in float y;
out vec4 frag;
void main() {
    float n = fract(52.9829189 * fract(dot(gl_FragCoord.xy, vec2(0.06711056, 0.00583715)))) - 0.5;
    frag = vec4(mix(vec3(0.125, 0.130, 0.145), vec3(0.235, 0.245, 0.270), smoothstep(0.0, 1.0, y)) + n / 255.0, 1.0);
}
"""
# The ground: lines that fade away with the distance, and the two axes through the origin in the axis ball's colours
GROUND_VERT = """
#version 330
uniform mat3 rot;
uniform float scale;
uniform vec3 at;      // the middle of the ground, from what is in the middle of the picture
uniform float reach;
uniform float shift;
uniform vec3 eye;
uniform mat4 proj;
out vec3 P;
out vec2 L;           // from the middle of the ground
void main() {
    L = (vec2(gl_VertexID & 1, gl_VertexID >> 1) * 2.0 - 1.0) * reach * 2.6;
    P = rot * (at + vec3(L.x, 0.0, L.y)) * scale + vec3(0.0, 0.0, shift) - eye;
    gl_Position = proj * vec4(P, 1.0);
}
"""
GROUND_FRAG = """
#version 330
in vec3 P;
in vec2 L;
uniform float reach, cell, front;
uniform vec3 eye;
uniform vec2 phase;   // from a crossing of lines to the middle
uniform vec2 origin;  // from the origin to the middle
uniform vec3 colX, colZ;
uniform vec2 sgn;     // which way the axes point
uniform vec3 middle;  // in the world
uniform float dark;   // how dark a shadow is
uniform float fade;   // of a lamp: how fast that gets less with the distance
out vec4 frag;
"""+SHADOW+"""
void main() {
    vec2 wide = max(fwidth(L), 1e-9);
    vec2 g = (L + phase) / cell, w = wide / cell;
    vec2 line = (1.0 - clamp(abs(fract(g - 0.5) - 0.5) / w - 0.25, 0.0, 1.0)) * (1.0 - smoothstep(0.25, 0.6, w));
    vec4 c = vec4(0.66, 0.70, 0.76, 0.06 + 0.34 * max(line.x, line.y));
    vec2 o = L + origin;
    vec2 near = 1.0 - clamp(abs(o) / wide - 1.0, 0.0, 1.0);
    vec2 way = mix(vec2(0.4), vec2(0.9), step(0.0, o * sgn));
    c = mix(c, vec4(colX, 1.0), near.y * way.x);
    c = mix(c, vec4(colZ, 1.0), near.x * way.y);
    float d = length(o), dw = max(fwidth(d), 1e-9);
    c = mix(c, vec4(0.95, 0.96, 0.98, 1.0), 0.9 * (1.0 - clamp(abs(d - 0.06) / dw - 1.0, 0.0, 1.0)));
    float s = dark * (1.0 - lit(middle + vec3(L.x, 0.0, L.y), vec3(0.0, 1.0, 0.0)));
    if (shadows == 2) {
        float far = length((toLight * vec4(middle + vec3(L.x, 0.0, L.y), 1.0)).xyz) * fade;
        s *= min(1.0, 2.0 / (1.0 + far * far));
    }
    float a = c.a + s * (1.0 - c.a);
    c = vec4(c.rgb * c.a / max(a, 1e-4), a);
    c.a *= 1.0 - smoothstep(1.2, 2.5, length(L) / reach);
    c.a *= 1.0 - smoothstep(0.3 * front, 0.9 * front, P.z + eye.z);  // not out of the screen at you
    if (c.a < 0.003)
        discard;
    frag = c;
}
"""
_AXIS_COLORS = np.array([[0.90, 0.36, 0.36], [0.48, 0.76, 0.36], [0.36, 0.58, 0.95]])  # X, Y, Z
_UNIFORMS = ["rot", "scale", "pivot", "eye", "shift", "proj", "uvm", "uvo", "pointPx", "base", "metalRough", "emissive",
             "normalScale", "cutoff", "alphaMode", "shading", "isPoint", "hasBase", "hasNormal", "hasMR", "hasEmissive",
             "hasAO", "tBase", "tNormal", "tMR", "tEmissive", "tAO", "up", "key", "keyColor", "fill", "box", "around", "eyeAt",
             "offset", "lamp", "lampAt", "reach", "skinned", "bones"]
_SHADOW = ["shadows", "toLight", "tShade", "tNear", "spread", "texel", "cShade", "cNear"]
LAMP_SIZE = 0.11  # of half the picture's height
_MAP = ["toMap", "toLamp", "uvm", "uvo", "pointPx", "alpha", "cutoff", "hasBase", "tBase", "skinned", "bones"]
BONES_UNIT = 9  # the texture unit of the bones (5 to 8 are the shadows')
# The six sides of the lamp's map: where each looks, and which way is up there
_SIDES = [((1, 0, 0), (0, -1, 0)), ((-1, 0, 0), (0, -1, 0)), ((0, 1, 0), (0, 0, 1)), ((0, -1, 0), (0, 0, -1)),
          ((0, 0, 1), (0, -1, 0)), ((0, 0, -1), (0, -1, 0))]
_STUDIO = dict(up=(0.0, 1.0, 0.0), key=_unit([-0.45, 0.65, 0.62]), keyColor=(0.62, 0.60, 0.57), fill=_unit([0.75, 0.10, 0.65]),
               box=_unit([-0.35, 0.6, 0.72]), around=1.0)  # without a ground: lamps that stay where they are when the model turns
_SLOTS = [("base", "hasBase", "tBase"), ("normal", "hasNormal", "tNormal"), ("mr", "hasMR", "tMR"),
          ("emissive", "hasEmissive", "tEmissive"), ("ao", "hasAO", "tAO")]


class ModelRenderer:
    def __init__(self):
        global GL
        from OpenGL import GL
        from leiasr_core import compile_program
        self.prog = compile_program(VERT.replace("//SKIN", SKIN), FRAG)
        self.loc = {n: GL.glGetUniformLocation(self.prog, n) for n in _UNIFORMS + _SHADOW}
        self.back = compile_program(BACK_VERT, BACK_FRAG)
        self.floor = compile_program(GROUND_VERT, GROUND_FRAG)
        self.floor_loc = {n: GL.glGetUniformLocation(self.floor, n) for n in
                          ("rot", "scale", "at", "reach", "shift", "eye", "proj", "cell", "front", "phase", "origin",
                           "colX", "colZ", "sgn", "middle", "dark", "fade", *_SHADOW)}
        shade_vert = SHADE_VERT.replace("//SKIN", SKIN)
        self.shade = compile_program(shade_vert, SHADE_FRAG)
        self.shade_all = compile_program(shade_vert, SHADE_FRAG.replace("//DEPTH", "gl_FragDepth = min(length(Q), 1.0);"))
        self.shade_loc, self.all_loc = ({n: GL.glGetUniformLocation(p, n) for n in _MAP} for p in (self.shade, self.shade_all))
        self.lamp = compile_program(LAMP_VERT, LAMP_FRAG)
        self.lamp_loc = {n: GL.glGetUniformLocation(self.lamp, n) for n in ("proj", "at", "size", "color", "alpha")}
        self.guide_prog = compile_program(GUIDE_VERT, GUIDE_FRAG)
        self.guide_alpha = GL.glGetUniformLocation(self.guide_prog, "alpha")
        self.guide_vao = self.guide_buf = None  # made on first use
        self.picker = None  # the small framebuffer pick() draws in: (framebuffer, textures)
        self.paper = compile_program(PAPER_VERT, PAPER_FRAG)
        self.paper_loc = {n: GL.glGetUniformLocation(self.paper, n) for n in ("img", "eye")}
        self.vao = GL.glGenVertexArrays(1)
        self.max_tex = int(GL.glGetIntegerv(GL.GL_MAX_TEXTURE_SIZE))
        self.samples = min(4, int(GL.glGetIntegerv(GL.GL_MAX_SAMPLES)))
        self.splat_r = None  # the Gaussian splat renderer in use, made on first use
        self.splat_rs = []  # all of them: one for each model of splats that is open
        self.hole = False  # draw no background: what is around the model stays see-through
        self.world = None  # draw its ground (world.World)
        self.lit = None    # the world whose light shines on the model
        self.sheets = []   # the corners of pictures that lie under this layer, as before
        self.casters = []  # views of all that throws shadows there
        self.maps = {}         # the shadow maps of the sun (False) and the lamp (True): (framebuffer, texture, samplers, size)
        self.drawn = {}        # for each of them: (what it was drawn for, from the world to it: -1 to 1)
        self.to_map = None     # the one in use now, if there are shadows
        self.by_lamp = False   # it is the lamp's
        self.mark_lamp = False  # show where the lamp is
        self.guide = None  # the way Go to leads, to be drawn: (from, to, the surface's normal there), in the body's units
        self.before = []  # views of other models on that ground, already drawn: what is behind those stays away
        self.target = None  # ((w, h), framebuffers, textures), remade when the size changes

    # ---- models on the graphics card -----------------------------------------------------
    def _resend(self, model):
        """An animated model was put in another pose: its rigs' matrices go to the graphics card."""
        for r in model.animation.rigs:
            pal = r["palette"]
            if pal is None or r.get("tex") is None:
                continue
            GL.glBindTexture(GL.GL_TEXTURE_2D, r["tex"])
            GL.glTexSubImage2D(GL.GL_TEXTURE_2D, 0, 0, 0, 3 * len(pal), 1, GL.GL_RGBA, GL.GL_FLOAT, pal)
        GL.glBindTexture(GL.GL_TEXTURE_2D, 0)
        model.sent = model.posed

    @staticmethod
    def _bend(L, p):
        """The bones a part is bent with as it is drawn, if it moves."""
        r = getattr(p, "rig", None)
        tex = r.get("tex") if r is not None and p.extra else None
        GL.glUniform1i(L["skinned"], tex is not None)
        if tex is not None:
            GL.glUniform1i(L["bones"], BONES_UNIT)
            GL.glActiveTexture(GL.GL_TEXTURE0 + BONES_UNIT)
            GL.glBindTexture(GL.GL_TEXTURE_2D, tex)
            GL.glActiveTexture(GL.GL_TEXTURE0)
        return tex is not None

    @staticmethod
    def _unbend(L):
        GL.glUniform1i(L["skinned"], 0)
        GL.glActiveTexture(GL.GL_TEXTURE0 + BONES_UNIT)
        GL.glBindTexture(GL.GL_TEXTURE_2D, 0)
        GL.glActiveTexture(GL.GL_TEXTURE0)

    def upload(self, model):
        if model.splats is not None:
            rs = self.splat_rs
            self.splat_r = next((r for r in rs if r.splats is model.splats), None) or next((r for r in rs if r.splats is None), None)
            if self.splat_r is None:
                import splat_view
                self.splat_r = splat_view.SplatRenderer()
                rs.append(self.splat_r)
            self.splat_r.upload(model.splats)
            return
        if model.uploaded:
            if model.animation is not None and model.sent != model.posed:
                self._resend(model)
            return
        bufs, texs, vaos, made = [], [], [], {}
        model.uploaded = (bufs, texs, vaos)  # first, so release() frees what was made if this fails
        model.sent = model.posed

        def buffer(target, a, moves=False):
            b = GL.glGenBuffers(1)
            bufs.append(b)
            GL.glBindBuffer(target, b)
            GL.glBufferData(target, a.nbytes, a, GL.GL_DYNAMIC_DRAW if moves else GL.GL_STATIC_DRAW)
            return b

        GL.glPixelStorei(GL.GL_UNPACK_ALIGNMENT, 1)
        while GL.glGetError():  # left by the weaver or earlier drawing: not this model's
            pass
        for p in model.parts:
            p.draw_tex = {}
            for k, t in p.mat.tex.items():
                if id(t) not in made:
                    made[id(t)] = self._texture(t)
                    texs.append(made[id(t)])
                p.draw_tex[k] = made[id(t)]
            vao = GL.glGenVertexArrays(1)
            vaos.append(vao)
            p.vao = vao
            GL.glBindVertexArray(vao)
            moves = model.animation is not None and p in model.animation.parts
            pos, nrm, more = p.pos, p.nrm, ()
            if moves:  # at rest, bent by the graphics card
                e = p.extra
                pos = np.ascontiguousarray(e["rest"], np.float32)
                nrm = None if p.nrm is None else np.ascontiguousarray(e["rnrm"], np.float32)
                more = ((4, np.ascontiguousarray(e["joints"], np.float32), GL.GL_FLOAT, False),
                        (5, np.ascontiguousarray(e["weights"], np.float32), GL.GL_FLOAT, False))
            for at, a, kind, norm in ((0, pos, GL.GL_FLOAT, False), (1, nrm, GL.GL_FLOAT, False),
                                      (2, p.uv, GL.GL_FLOAT, False), (3, p.col, GL.GL_UNSIGNED_BYTE, True), *more):
                if a is None:
                    continue
                buffer(GL.GL_ARRAY_BUFFER, a)
                GL.glEnableVertexAttribArray(at)
                GL.glVertexAttribPointer(at, a.shape[1], kind, norm, 0, ctypes.c_void_p(0))
            if not p.points:
                buffer(GL.GL_ELEMENT_ARRAY_BUFFER, p.idx)
        GL.glBindVertexArray(0)
        GL.glBindBuffer(GL.GL_ARRAY_BUFFER, 0)
        for r in model.animation.rigs if model.animation is not None else ():  # each rig's matrices, a texture
            r["tex"] = GL.glGenTextures(1)
            texs.append(r["tex"])
            GL.glBindTexture(GL.GL_TEXTURE_2D, r["tex"])
            for k in (GL.GL_TEXTURE_MIN_FILTER, GL.GL_TEXTURE_MAG_FILTER):
                GL.glTexParameteri(GL.GL_TEXTURE_2D, k, GL.GL_NEAREST)
            GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_RGBA32F, 3 * (len(r["bones"]) + 1), 1, 0, GL.GL_RGBA, GL.GL_FLOAT, None)
        GL.glBindTexture(GL.GL_TEXTURE_2D, 0)
        if model.animation is not None:
            model.sent = -1
            self._resend(model)
        if GL.glGetError() == GL.GL_OUT_OF_MEMORY:
            raise MemoryError("the model is too big for the graphics card's memory")

    def _texture(self, t):
        a = t.pixels
        while max(a.shape[:2]) > self.max_tex:
            a = np.ascontiguousarray(a[::2, ::2])
        tex = GL.glGenTextures(1)
        GL.glBindTexture(GL.GL_TEXTURE_2D, tex)
        GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_SRGB8_ALPHA8 if t.srgb else GL.GL_RGBA8, a.shape[1], a.shape[0], 0,
                        GL.GL_RGBA, GL.GL_UNSIGNED_BYTE, a)
        GL.glGenerateMipmap(GL.GL_TEXTURE_2D)
        GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER, GL.GL_LINEAR_MIPMAP_LINEAR)
        GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MAG_FILTER, GL.GL_LINEAR)
        for axis, w in zip((GL.GL_TEXTURE_WRAP_S, GL.GL_TEXTURE_WRAP_T), t.wrap):
            GL.glTexParameteri(GL.GL_TEXTURE_2D, axis, {"clamp": GL.GL_CLAMP_TO_EDGE,
                                                        "mirror": GL.GL_MIRRORED_REPEAT}.get(w, GL.GL_REPEAT))
        try:
            GL.glTexParameterf(GL.GL_TEXTURE_2D, 0x84FE, 8.0)  # anisotropic filtering, where there is any
        except GL.GLError:
            pass
        GL.glBindTexture(GL.GL_TEXTURE_2D, 0)
        return tex

    def news(self):
        """A new order of the splats is ready: the picture needs drawing again."""
        return any([r.update() for r in self.splat_rs])

    def version(self):
        """Changes when the splats were put in a new order."""
        return sum(r.orders for r in self.splat_rs)

    def release(self, model):
        for r in self.splat_rs:
            if model is not None and model.splats is not None and r.splats is model.splats:
                r.release()
        if model is None or not model.uploaded:
            return
        bufs, texs, vaos = model.uploaded
        model.uploaded = None
        if vaos:
            GL.glDeleteVertexArrays(len(vaos), vaos)
        if texs:
            GL.glDeleteTextures(texs)
        if bufs:
            GL.glDeleteBuffers(len(bufs), bufs)

    # ---- drawing -------------------------------------------------------------------------
    def _target(self, w, h):
        """A smoothed (multisampled) framebuffer to draw one eye in, and a plain one to resolve it to."""
        if self.target and self.target[0] == (w, h):
            return self.target[1]
        self.free_target()
        fbos, texs = list(GL.glGenFramebuffers(2)), list(GL.glGenTextures(4))
        self.target = ((w, h), fbos, texs)
        for i, fbo in enumerate(fbos):
            GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, fbo)
            kind = GL.GL_TEXTURE_2D_MULTISAMPLE if i == 0 else GL.GL_TEXTURE_2D
            for tex, fmt, at in ((texs[2 * i], GL.GL_RGBA8, GL.GL_COLOR_ATTACHMENT0),
                                 (texs[2 * i + 1], GL.GL_DEPTH_COMPONENT32F, GL.GL_DEPTH_ATTACHMENT)):
                GL.glBindTexture(kind, tex)
                if i == 0:
                    GL.glTexImage2DMultisample(kind, self.samples, fmt, w, h, True)
                else:
                    color = at == GL.GL_COLOR_ATTACHMENT0
                    GL.glTexImage2D(kind, 0, fmt, w, h, 0, GL.GL_RGBA if color else GL.GL_DEPTH_COMPONENT,
                                    GL.GL_UNSIGNED_BYTE if color else GL.GL_FLOAT, None)
                    GL.glTexParameteri(kind, GL.GL_TEXTURE_MIN_FILTER, GL.GL_LINEAR if color else GL.GL_NEAREST)
                    GL.glTexParameteri(kind, GL.GL_TEXTURE_MAG_FILTER, GL.GL_LINEAR if color else GL.GL_NEAREST)
                GL.glFramebufferTexture2D(GL.GL_FRAMEBUFFER, at, kind, tex, 0)
                GL.glBindTexture(kind, 0)
            if GL.glCheckFramebufferStatus(GL.GL_FRAMEBUFFER) != GL.GL_FRAMEBUFFER_COMPLETE:
                self.free_target()
                raise RuntimeError("the graphics card can't make a %dx%d picture to draw the model in" % (w, h))
        return fbos

    def free_target(self):
        if self.target:
            _, fbos, texs = self.target
            self.target = None
            GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, 0)
            GL.glDeleteFramebuffers(len(fbos), fbos)
            GL.glDeleteTextures(texs)

    def _light(self, L, view, f):
        """The light of the world for a model's shader. Without a ground, the sun stays where it is when the model turns."""
        place, light = view.place or view.spot, self.lit.light if self.lit is not None else None
        lamp = light is not None and light.s["lamp"] and place is not None
        at, m = _STUDIO, None
        if light is not None:
            rot = f.rot @ place.up.T if place is not None and (lamp or view.place is not None) else np.eye(3)
            key = rot @ light.way()
            at = dict(up=rot[:, 1], key=key, keyColor=light.color() * 0.72, fill=rot @ light.fill(),
                      box=_STUDIO["box"] if lamp else key, around=light.s["around"] / 100.0)
        for k in ("up", "key", "keyColor", "fill", "box"):
            GL.glUniform3f(L[k], *at[k])
        GL.glUniform1f(L["around"], at["around"])
        GL.glUniform1i(L["lamp"], lamp)
        if lamp:
            GL.glUniform3f(L["lampAt"], *view.from_world(light.s["at"], f))
            GL.glUniform1f(L["reach"], light.s["reach"] / 100.0 * f.scale / place.size)
        if light is not None and (lamp or view.place is not None):  # from where things are before the eye, back to the world
            m = np.eye(4)
            m[:3, :3] = place.size / f.scale * place.up @ f.rot.T
            m[:3, 3] = view.to_world((0.0, 0.0, 0.0), f)
        self._shadows(L, m)

    def _shadows(self, L, m):
        on = m is not None and self.to_map is not None
        GL.glUniform1i(L["shadows"], (2 if self.by_lamp else 1) if on else 0)
        for k, name in enumerate(("tShade", "tNear", "cShade", "cNear"), 5):  # two kinds of map can't share a unit
            GL.glUniform1i(L[name], k)
        if not on:
            return
        _, tex, samplers, size = self.maps[self.by_lamp]
        light, m = self.lit.light, self.to_map @ m
        if self.by_lamp:  # the map has no size of its own: far is how many world units 1 is there
            far = 1.0 / np.linalg.norm(self.to_map[0, :3])
            big = (0.004 + 0.15 * light.s["soft"] / 100.0) * min(1.0, light.s["reach"] / 100.0)
            GL.glUniform1f(L["spread"], big / far)
            GL.glUniform1f(L["texel"], 2.0 / size)
        else:
            m = np.array([[0.5, 0, 0, 0.5], [0, 0.5, 0, 0.5], [0, 0, 0.5, 0.5], [0, 0, 0, 1]]) @ m
            GL.glUniform1f(L["spread"], light.spread())  # the map is as deep as it is wide
            GL.glUniform1f(L["texel"], 1.0 / size)
        GL.glUniformMatrix4fv(L["toLight"], 1, True, m.astype(np.float32))
        for unit, s in zip((7, 8) if self.by_lamp else (5, 6), samplers):
            GL.glActiveTexture(GL.GL_TEXTURE0 + unit)
            GL.glBindTexture(GL.GL_TEXTURE_CUBE_MAP if self.by_lamp else GL.GL_TEXTURE_2D, tex)
            GL.glBindSampler(unit, s)
        GL.glActiveTexture(GL.GL_TEXTURE0)

    def _shadows_off(self):
        """The weaver and the other shaders find the texture units as they left them."""
        for lamp in self.maps:
            for unit in (7, 8) if lamp else (5, 6):
                GL.glActiveTexture(GL.GL_TEXTURE0 + unit)
                GL.glBindTexture(GL.GL_TEXTURE_CUBE_MAP if lamp else GL.GL_TEXTURE_2D, 0)
                GL.glBindSampler(unit, 0)
        if self.maps:
            GL.glActiveTexture(GL.GL_TEXTURE0)

    def _make_map(self, lamp):
        size = 2048 if b"Intel" in (GL.glGetString(GL.GL_RENDERER) or b"") else min(4096, self.max_tex)
        if lamp:
            size //= 2
        fbo, tex, samplers = GL.glGenFramebuffers(1), GL.glGenTextures(1), list(GL.glGenSamplers(2))
        self.maps[lamp] = fbo, tex, samplers, size
        kind = GL.GL_TEXTURE_CUBE_MAP if lamp else GL.GL_TEXTURE_2D
        sides = [GL.GL_TEXTURE_CUBE_MAP_POSITIVE_X + i for i in range(6)] if lamp else [GL.GL_TEXTURE_2D]
        GL.glBindTexture(kind, tex)
        for side in sides:
            GL.glTexImage2D(side, 0, GL.GL_DEPTH_COMPONENT32F, size, size, 0, GL.GL_DEPTH_COMPONENT, GL.GL_FLOAT, None)
        GL.glTexParameteri(kind, GL.GL_TEXTURE_MIN_FILTER, GL.GL_NEAREST)
        GL.glTexParameteri(kind, GL.GL_TEXTURE_MAG_FILTER, GL.GL_NEAREST)
        GL.glBindTexture(kind, 0)
        for s, how in zip(samplers, (GL.GL_LINEAR, GL.GL_NEAREST)):
            for k, v in ((GL.GL_TEXTURE_MIN_FILTER, how), (GL.GL_TEXTURE_MAG_FILTER, how), (GL.GL_TEXTURE_WRAP_S, GL.GL_CLAMP_TO_EDGE),
                         (GL.GL_TEXTURE_WRAP_T, GL.GL_CLAMP_TO_EDGE), (GL.GL_TEXTURE_WRAP_R, GL.GL_CLAMP_TO_EDGE)):
                GL.glSamplerParameteri(s, k, v)
        GL.glSamplerParameteri(samplers[0], GL.GL_TEXTURE_COMPARE_MODE, GL.GL_COMPARE_REF_TO_TEXTURE)
        GL.glSamplerParameteri(samplers[0], GL.GL_TEXTURE_COMPARE_FUNC, GL.GL_LEQUAL)
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, fbo)
        GL.glFramebufferTexture2D(GL.GL_FRAMEBUFFER, GL.GL_DEPTH_ATTACHMENT, sides[0], tex, 0)
        GL.glDrawBuffer(GL.GL_NONE)
        GL.glReadBuffer(GL.GL_NONE)
        if GL.glCheckFramebufferStatus(GL.GL_FRAMEBUFFER) != GL.GL_FRAMEBUFFER_COMPLETE:
            raise RuntimeError("the graphics card can't make a shadow map")

    def _draw_map(self, view):
        """Everything that throws a shadow, as the light sees it. Only when one of them or the light has changed."""
        world, self.to_map = self.lit, None
        if world is None or not world.light.s["shadows"] or not bool(GL.glGenSamplers):
            return
        light, lamp = world.light, world.light.s["lamp"]
        stands = [(v, v.place or v.spot) for v in self.casters if v.model.splats is None]
        stands = [(v, p) for v, p in stands if p is not None]
        if not stands or view.place is None and not (lamp and view.spot is not None):
            return
        self.by_lamp, body, at = lamp, view.body, light.s["at"]
        key = [(id(v.model), p.key, v.point_scale, v.model.posed) for v, p in stands], at if lamp else (
            tuple(light.way()), tuple(body.center), body.radius)
        if lamp in self.maps and lamp in self.drawn and self.drawn[lamp][0] == key:
            self.to_map = self.drawn[lamp][1]
            return
        for v, _ in stands:
            self.upload(v.model)
        m = np.eye(4)
        if lamp:
            far = 1.02 * max(float(np.linalg.norm(p.at - at)) + v.model.radius * p.size for v, p in stands)
            m[:3, :3], m[:3, 3] = np.eye(3) / far, -np.asarray(at) / far
            near = 5e-4
            looks = []
            for way, up in _SIDES:
                side = np.eye(4)
                side[:3, :3] = np.stack([np.cross(way, up), up, -np.array(way)])
                looks.append(np.array([[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, -(2 + near) / (2 - near), -4 * near / (2 - near)],
                                       [0, 0, -1, 0]]) @ side)
        else:
            way, far = light.way(), body.radius * 1.02
            right = _unit(np.cross((0.0, 1.0, 0.0) if abs(way[1]) < 0.99 else (0.0, 0.0, 1.0), way))
            turn = np.stack([right, np.cross(way, right), -way]) / far
            m[:3, :3], m[:3, 3] = turn, -turn @ body.center
            looks = [np.eye(4)]
        if lamp not in self.maps:
            self._make_map(lamp)
        fbo, tex, _, size = self.maps[lamp]
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, fbo)
        GL.glViewport(0, 0, size, size)
        for cap in (GL.GL_BLEND, GL.GL_SCISSOR_TEST, GL.GL_CULL_FACE, GL.GL_STENCIL_TEST):
            GL.glDisable(cap)
        GL.glPolygonMode(GL.GL_FRONT_AND_BACK, GL.GL_FILL)
        GL.glEnable(GL.GL_DEPTH_TEST)
        GL.glDepthFunc(GL.GL_LEQUAL)
        GL.glDepthMask(True)
        GL.glClearDepth(1.0)
        GL.glEnable(GL.GL_POLYGON_OFFSET_FILL)
        GL.glPolygonOffset(2.0, 2.0)
        GL.glEnable(GL.GL_PROGRAM_POINT_SIZE)
        L = self.all_loc if lamp else self.shade_loc
        GL.glUseProgram(self.shade_all if lamp else self.shade)
        GL.glUniform1i(L["tBase"], 0)
        GL.glActiveTexture(GL.GL_TEXTURE0)
        GL.glBindSampler(0, 0)
        for i, look in enumerate(looks):
            if lamp:
                GL.glFramebufferTexture2D(GL.GL_FRAMEBUFFER, GL.GL_DEPTH_ATTACHMENT, GL.GL_TEXTURE_CUBE_MAP_POSITIVE_X + i, tex, 0)
            GL.glClear(GL.GL_DEPTH_BUFFER_BIT)
            for v, p in stands:
                self._cast(L, v, p, look, m, size / far)
        GL.glBindTexture(GL.GL_TEXTURE_2D, 0)
        GL.glBindVertexArray(0)
        GL.glUseProgram(0)
        for cap in (GL.GL_POLYGON_OFFSET_FILL, GL.GL_PROGRAM_POINT_SIZE, GL.GL_DEPTH_TEST):
            GL.glDisable(cap)
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, 0)
        self.drawn[lamp], self.to_map = (key, m), m

    def _cast(self, L, view, place, look, m, px):
        """A model into the shadow map. m: from the world to what look sees, px: pixels in two world units there."""
        own = np.eye(4)
        own[:3, :3], own[:3, 3] = place.size * place.up, place.at
        own = m @ own
        GL.glUniformMatrix4fv(L["toMap"], 1, True, (look @ own).astype(np.float32))
        if self.by_lamp:
            GL.glUniformMatrix4fv(L["toLamp"], 1, True, own.astype(np.float32))
        for p in view.model.parts:
            a = p.mat
            if a.alpha == "blend":  # glass
                continue
            if self.by_lamp and not p.extra and self._beside(p, look @ own):
                continue
            tex = p.draw_tex.get("base") if a.alpha == "mask" and p.uv is not None else None
            GL.glUniform4f(L["uvm"], *a.uv[:4])
            GL.glUniform2f(L["uvo"], *a.uv[4:])
            GL.glUniform1f(L["alpha"], a.base[3])
            GL.glUniform1f(L["cutoff"], a.cutoff if a.alpha == "mask" else -1.0)
            GL.glUniform1i(L["hasBase"], tex is not None)
            GL.glBindTexture(GL.GL_TEXTURE_2D, tex or 0)
            bent = self._bend(L, p)
            GL.glBindVertexArray(p.vao)
            if p.col is None:
                GL.glVertexAttrib4f(3, 1.0, 1.0, 1.0, 1.0)
            if p.points:
                wide = view.point_scale * 3.0 / math.sqrt(max(len(p.pos), 1)) * place.size * view.model.radius
                GL.glUniform1f(L["pointPx"], wide * px / 2)
                GL.glDrawArrays(GL.GL_POINTS, 0, len(p.pos))
            else:
                GL.glDrawElements(GL.GL_TRIANGLES, len(p.idx), GL.GL_UNSIGNED_INT, ctypes.c_void_p(0))
            if bent:
                self._unbend(L)

    @staticmethod
    def _beside(p, m):
        """Whether none of this part is on that side of the lamp."""
        if getattr(p, "span", None) is None:
            lo, hi = p.pos.min(0), p.pos.max(0)
            p.span = np.array([[x, y, z, 1.0] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
        x, y, _, w = (p.span @ m.T).T
        return bool((x > w).all() or (x < -w).all() or (y > w).all() or (y < -w).all() or (w < 0).all())

    def _lamp(self, view, f, eye, proj, behind):
        """Where the lamp is: to be seen also through what is before it, but faintly."""
        at = view.from_world(self.lit.light.s["at"], f) - np.asarray(eye)
        if at[2] > -0.02 * eye[2]:
            return
        L, c = self.lamp_loc, self.lit.light.color()
        GL.glUseProgram(self.lamp)
        GL.glUniformMatrix4fv(L["proj"], 1, True, proj.astype(np.float32))
        GL.glUniform3f(L["at"], *at)
        GL.glUniform1f(L["size"], LAMP_SIZE * f.hh * -at[2] / eye[2])
        GL.glUniform3f(L["color"], *np.sqrt((1.0, 0.72, 0.16)))
        GL.glUniform1f(L["alpha"], 0.4 if behind else 1.0)
        GL.glEnable(GL.GL_BLEND)
        GL.glBlendFuncSeparate(GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA, GL.GL_ONE, GL.GL_ONE_MINUS_SRC_ALPHA)
        GL.glDepthMask(False)
        GL.glDepthFunc(GL.GL_GREATER if behind else GL.GL_LEQUAL)
        GL.glBindVertexArray(self.vao)
        GL.glEnable(GL.GL_DEPTH_CLAMP)  # also where things are too near to be drawn
        GL.glDrawArrays(GL.GL_TRIANGLE_STRIP, 0, 4)
        GL.glDisable(GL.GL_DEPTH_CLAMP)
        GL.glDepthFunc(GL.GL_LEQUAL)
        GL.glDepthMask(True)
        GL.glDisable(GL.GL_BLEND)

    # ---- Go to -----------------------------------------------------------------------------
    @staticmethod
    def _band(p, eye, wide, alpha, dash=0.0):
        """Corners (n - 1, 4, 6: place, across, alpha, dash) of a band along the points p that faces the eye, wide (half, at
        the screen) at any distance."""
        way = np.gradient(p, axis=0)
        side = np.cross(way, p - eye)
        side /= np.maximum(np.linalg.norm(side, axis=1), 1e-12)[:, None]
        side *= (wide * (eye[2] - p[:, 2]) / eye[2])[:, None]
        a, d = (np.broadcast_to(v, len(p))[:, None] for v in (alpha, dash))
        left, right = (np.concatenate([p + s * side, np.full((len(p), 1), s), a, d], 1) for s in (-1.0, 1.0))
        return np.stack([left[:-1], right[:-1], left[1:], right[1:]], 1)

    def guide_bands(self, view, f, eye, h):
        """The dashed line from where you are to the place, and the ring on the surface there, in view units."""
        start, to, normal = self.guide
        eye = np.asarray(eye, float)
        a, b = (f.rot @ (np.asarray(p, float) - view.pivot) * f.scale + (0.0, 0.0, f.shift) for p in (start, to))
        n = f.rot @ np.asarray(normal, float)
        unit = f.hh / 540.0 * max(1.0, 540.0 / h)  # a pixel of a 1080 lines high picture, where the screen is
        nearest = max(f.nearest, 0.12 * f.dist)
        out = []
        far = float(np.linalg.norm(b - a))
        if far > 1e-6:
            t = np.linspace(0.0, 1.0, 193)[:, None]
            bulge = f.rot @ view.upright()[1] * 0.05 if view.inside else np.array([0.0, 0.0, 0.18])
            p = a + (b - a) * t + bulge * far * 4.0 * t * (1.0 - t)
            away = eye[2] - p[:, 2]
            seen = np.clip(away / nearest - 1.0, 0.0, 1.0)  # not right before your eyes
            p[:, 2] = np.minimum(p[:, 2], eye[2] - 0.5 * nearest)
            # dashes about equally long on the screen, the last one ending at the place
            step = np.linalg.norm(np.diff(p, axis=0), axis=1) * eye[2] / np.maximum(away[1:], nearest)
            along = np.concatenate([[0.0], np.cumsum(step)])
            out.append(self._band(p, eye, 6.5 * unit, seen, (along[-1] - along) / (34.0 * unit)))
        away = eye[2] - b[2]
        if away > nearest:
            u = _unit(np.cross(n, (0.0, 1.0, 0.0) if abs(n[1]) < 0.9 else (1.0, 0.0, 0.0)))
            v, size = np.cross(n, u), away / eye[2] * unit
            t = np.linspace(0.0, 2.0 * math.pi, 49)[:, None]
            for r, wide in ((32.0, 6.5), (7.0, 7.0)):
                ring = b + (u * np.cos(t) + v * np.sin(t)) * r * size + n * 2.0 * size
                out.append(self._band(ring, eye, wide * unit, 1.0))
        return np.concatenate(out) if out else np.zeros((0, 4, 6))

    def _guide(self, view, eye, proj, w, h, solid):
        """solid: there are depths; what is behind something is drawn faintly."""
        if self.guide is None:
            return
        q = self.guide_bands(view, view._frame(self.aspect, self.opts), eye, h)
        if not len(q):
            return
        q = q[:, (0, 1, 2, 2, 1, 3)].reshape(-1, 6)
        at = np.concatenate([q[:, :3] - np.asarray(eye), np.ones((len(q), 1))], 1) @ proj.T
        data = np.ascontiguousarray(np.concatenate([at, q[:, 3:]], 1), np.float32)
        if self.guide_vao is None:
            self.guide_vao, self.guide_buf = GL.glGenVertexArrays(1), GL.glGenBuffers(1)
        GL.glBindVertexArray(self.guide_vao)
        GL.glBindBuffer(GL.GL_ARRAY_BUFFER, self.guide_buf)
        GL.glBufferData(GL.GL_ARRAY_BUFFER, data.nbytes, data, GL.GL_STREAM_DRAW)
        for i, (n, off) in enumerate(((4, 0), (3, 16))):
            GL.glEnableVertexAttribArray(i)
            GL.glVertexAttribPointer(i, n, GL.GL_FLOAT, False, 28, ctypes.c_void_p(off))
        GL.glBindBuffer(GL.GL_ARRAY_BUFFER, 0)
        GL.glUseProgram(self.guide_prog)
        GL.glDisable(GL.GL_SAMPLE_ALPHA_TO_COVERAGE)
        GL.glEnable(GL.GL_BLEND)
        GL.glBlendFuncSeparate(GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA, GL.GL_ONE, GL.GL_ONE_MINUS_SRC_ALPHA)
        GL.glDepthMask(False)
        GL.glEnable(GL.GL_DEPTH_CLAMP)
        for how, alpha in ((GL.GL_GREATER, 0.4), (GL.GL_LEQUAL, 1.0)) if solid else ((None, 0.95),):
            if how is not None:
                GL.glDepthFunc(how)
            GL.glUniform1f(self.guide_alpha, alpha)
            GL.glDrawArrays(GL.GL_TRIANGLES, 0, len(data))
        GL.glDisable(GL.GL_DEPTH_CLAMP)
        GL.glDepthFunc(GL.GL_LEQUAL)
        GL.glDepthMask(True)
        GL.glDisable(GL.GL_BLEND)
        GL.glBindVertexArray(self.vao)

    def _pick_target(self):
        if self.picker is None:
            fbo, texs = GL.glGenFramebuffers(1), list(GL.glGenTextures(2))
            GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, fbo)
            for tex, fmt, kind, at in ((texs[0], GL.GL_RGBA16F, GL.GL_RGBA, GL.GL_COLOR_ATTACHMENT0),
                                       (texs[1], GL.GL_DEPTH_COMPONENT32F, GL.GL_DEPTH_COMPONENT, GL.GL_DEPTH_ATTACHMENT)):
                GL.glBindTexture(GL.GL_TEXTURE_2D, tex)
                GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, fmt, PICK, PICK, 0, kind, GL.GL_FLOAT, None)
                GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER, GL.GL_NEAREST)
                GL.glFramebufferTexture2D(GL.GL_FRAMEBUFFER, at, GL.GL_TEXTURE_2D, tex, 0)
            GL.glBindTexture(GL.GL_TEXTURE_2D, 0)
            self.picker = fbo, texs
        return self.picker[0]

    def _near(self, views, frame, eye, x, y, w, h):
        """1 / distance of what these views show in the PICK x PICK pixels whose lower left one is x, y (0: nothing).
        Only those pixels are drawn, which is quick. frame(view): where it is."""
        fbo, inv = self._pick_target(), np.zeros((PICK, PICK))
        hole, self.hole, lit, self.lit, self.to_map = self.hole, True, self.lit, None, None

        def read(kind, n):
            return np.frombuffer(GL.glReadPixels(0, 0, PICK, PICK, kind, GL.GL_FLOAT, outputType=bytes),
                                 np.float32).reshape(PICK, PICK, *n).astype(float)
        try:
            for v in views:
                self.upload(v.model)
                f = frame(v)
                self._start(fbo, w, h)
                if v.model.splats is not None:
                    self.splat_r.draw(f, eye, w, h, depth=True, at=(-x, -y))
                    a = read(GL.GL_RGBA, (4,))
                    inv = np.maximum(inv, np.where(a[..., 3] > 0.3, a[..., 0] / np.maximum(a[..., 3], 1e-6), 0.0))
                    GL.glBindVertexArray(self.vao)
                    continue
                proj, near, far = self._proj(v, f, eye)
                GL.glViewport(-x, -y, w, h)
                for cap in (GL.GL_DEPTH_TEST, GL.GL_PROGRAM_POINT_SIZE, GL.GL_POINT_SPRITE):
                    GL.glEnable(cap)
                GL.glDepthFunc(GL.GL_LEQUAL)
                self._parts(v, f, eye, proj, h, [p for p in v.model.parts if p.mat.alpha != "blend"])
                z = read(GL.GL_DEPTH_COMPONENT, ())
                inv = np.maximum(inv, np.where(z < 1.0, (1.0 - z * (1.0 - near / far)) / near, 0.0))
        finally:
            self.hole, self.lit = hole, lit
            for cap in (GL.GL_BLEND, GL.GL_SAMPLE_ALPHA_TO_COVERAGE, GL.GL_DEPTH_TEST, GL.GL_PROGRAM_POINT_SIZE,
                        GL.GL_POINT_SPRITE):
                GL.glDisable(cap)
            GL.glDepthMask(True)
            GL.glActiveTexture(GL.GL_TEXTURE0)
            GL.glBindTexture(GL.GL_TEXTURE_2D, 0)
            GL.glBindVertexArray(0)
            GL.glUseProgram(0)
            GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, 0)
        return inv

    def pick(self, view, views, x, y, eye, aspect, opts, world=None):
        """The surface seen at a place in the picture (0 to 1, right and down): (place, normal towards you) in the body's
        units, or None. views: all that can be hit, this one's body being theirs too; world: its ground can be hit."""
        self.opts, self.aspect = opts, aspect
        eye = np.asarray(eye, float)
        h = 1080
        w = max(PICK, int(round(h * aspect)))
        f = view._frame(aspect, opts)
        c = PICK // 2
        x0, y0 = int(x * w) - c, int((1.0 - y) * h) - c
        inv = self._near(views, lambda v: v.frame(aspect, opts), eye, x0, y0, w, h)
        i, j = np.mgrid[0:PICK, 0:PICK]
        # the ways from the eye through the pixels, 1 deep
        ways = np.stack([(((x0 + j + 0.5) / w * 2 - 1) * f.hw - eye[0]) / eye[2],
                         (((y0 + i + 0.5) / h * 2 - 1) * f.hh - eye[1]) / eye[2], -np.ones(i.shape)], -1)
        off = np.where(inv > 0.0, np.hypot(i - c, j - c), np.inf)
        k = np.unravel_index(np.argmin(off), off.shape)
        there = 1.0 / inv[k] if off[k] <= 5.0 else None
        n = None
        if there is not None:  # a plane is 1 / distance = n . way: the one that fits the pixels around it best
            ok = np.abs(inv * there - 1.0) < 0.2
            for _ in range(3):
                if ok.sum() < 12:
                    n = None
                    break
                n = np.linalg.lstsq(ways[ok], inv[ok], rcond=None)[0]
                miss = np.abs(ways @ n - inv) * there
                ok = (inv > 0.0) & (miss <= max(1e-5, 2.0 * float(np.median(miss[ok]))))
        q = eye + ways[k] * there if there is not None else None
        n = -n / np.linalg.norm(n) if n is not None and np.linalg.norm(n) > 0.0 else np.array([0.0, 0.0, 1.0])
        if world is not None and view.place is not None:
            floor = self._floor_hit(view.ground(f, world), f, eye, ways[c, c])
            if floor is not None and (there is None or floor < there):
                q, n = eye + ways[c, c] * floor, f.rot @ view.upright()[1]
                n = n if n @ ways[c, c] < 0.0 else -n
        return None if q is None else (view.body_point(q, f), f.rot.T @ n)

    @staticmethod
    def _floor_hit(g, f, eye, way):
        """How deep along the way the ground is, where it is drawn; or None."""
        rot, scale, pivot, middle, reach = g[:5]
        start, to = rot.T @ (eye - (0.0, 0.0, f.shift)) / scale + pivot, rot.T @ way / scale
        if abs(to[1]) < 1e-9:
            return None
        t = -start[1] / to[1]
        at = start + t * to - middle
        return t if t > 0.0 and math.hypot(at[0], at[2]) < 2.0 * reach else None

    def floor_below(self, view, aspect, opts):
        """Inside: how far below your eyes the floor is, in the body's units, or None."""
        s, up = view.model.splats, view.upright()[1]
        big = view.body.radius
        if s is not None:  # their order is for the way you look: from the numbers, those in a cone below you
            p = s.pos[s.alpha > 90] - view.pivot.astype(np.float32)
            down = -(p @ up.astype(np.float32))
            aside = np.einsum("ij,ij->i", p, p) - down * down
            d = down[(down > 0.01 * big) & (aside < (0.4 * down) ** 2)]
            return float(np.median(d)) if len(d) >= 20 else None
        self.opts, self.aspect = opts, aspect
        f = view._frame(aspect, opts)
        f.rot = np.array([[1.0, 0, 0], [0, 0, -1.0], [0, 1.0, 0]]) @ view.upright()  # looking straight down
        f.nearest = 0.01 * big * f.scale
        h = 1080
        w = max(PICK, int(round(h * aspect)))
        inv = self._near([view], lambda v: f, np.array([0.0, 0.0, f.dist]), w // 2 - PICK // 2, h // 2 - PICK // 2, w, h)
        hit = inv[inv > 0.0]
        return 1.0 / float(np.median(hit)) / f.scale if len(hit) else None

    def _ground(self, g, f, eye, proj):
        rot, scale, pivot, middle, reach, cell, up = g
        L = self.floor_loc
        GL.glUseProgram(self.floor)
        GL.glUniformMatrix3fv(L["rot"], 1, True, rot.astype(np.float32))
        GL.glUniformMatrix4fv(L["proj"], 1, True, proj.astype(np.float32))
        GL.glUniform1f(L["scale"], scale)
        GL.glUniform3f(L["at"], middle[0] - pivot[0], -0.002 - pivot[1], middle[2] - pivot[2])  # just under their feet
        GL.glUniform1f(L["reach"], reach)
        GL.glUniform1f(L["shift"], f.shift)
        GL.glUniform3f(L["eye"], *eye)
        GL.glUniform1f(L["cell"], cell)
        GL.glUniform1f(L["front"], FRONT)
        GL.glUniform2f(L["phase"], middle[0] % cell, middle[2] % cell)
        GL.glUniform2f(L["origin"], middle[0], middle[2])
        x, z = (int(np.argmax(np.abs(up[i]))) for i in (0, 2))
        GL.glUniform3f(L["colX"], *_AXIS_COLORS[x])
        GL.glUniform3f(L["colZ"], *_AXIS_COLORS[z])
        GL.glUniform2f(L["sgn"], up[0][x], up[2][z])
        GL.glUniform3f(L["middle"], middle[0], 0.0, middle[2])
        bright = self.lit.light.s["bright"] / 100.0 if self.lit is not None else 0.0
        GL.glUniform1f(L["dark"], 0.65 * min(1.0, bright) ** 0.7)
        if self.to_map is not None and self.by_lamp:
            GL.glUniform1f(L["fade"], 100.0 / self.lit.light.s["reach"] / np.linalg.norm(self.to_map[0, :3]))
        self._shadows(L, np.eye(4) if self.lit is not None else None)
        GL.glEnable(GL.GL_BLEND)
        GL.glBlendFuncSeparate(GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA, GL.GL_ONE, GL.GL_ONE_MINUS_SRC_ALPHA)
        GL.glDepthMask(False)
        GL.glBindVertexArray(self.vao)
        GL.glDrawArrays(GL.GL_TRIANGLE_STRIP, 0, 4)
        GL.glDepthMask(True)
        GL.glDisable(GL.GL_BLEND)

    def _parts(self, view, f, eye, proj, h, parts):
        """Draw these parts of the view's model."""
        model, scale, d = view.model, f.scale, eye[2]
        L = self.loc
        GL.glUseProgram(self.prog)
        GL.glUniformMatrix3fv(L["rot"], 1, True, f.rot.astype(np.float32))
        GL.glUniform1f(L["scale"], scale)
        GL.glUniform3f(L["pivot"], *f.pivot)
        GL.glUniform3f(L["eye"], *eye)
        GL.glUniform1f(L["shift"], f.shift)
        GL.glUniformMatrix4fv(L["proj"], 1, True, proj.astype(np.float32))
        GL.glUniform3f(L["eyeAt"], *eye)
        world = scale / view.place.size if view.place is not None else scale
        self._light(L, view, f)
        off = 0.0 if self.to_map is None else 4.0 / self.maps[True][3] if self.by_lamp else \
            3.0 * view.body.radius / self.maps[False][3] * world
        GL.glUniform1f(L["offset"], off)
        for i, (_, _, name) in enumerate(_SLOTS):
            GL.glUniform1i(L[name], i)
            if bool(GL.glBindSampler):
                GL.glBindSampler(i, 0)
        for p in parts:
            m = p.mat
            blend = m.alpha == "blend"
            (GL.glEnable if blend else GL.glDisable)(GL.GL_BLEND)
            (GL.glEnable if m.alpha == "mask" else GL.glDisable)(GL.GL_SAMPLE_ALPHA_TO_COVERAGE)
            GL.glDepthMask(not blend)
            GL.glUniform4f(L["base"], *m.base)
            GL.glUniform2f(L["metalRough"], m.metal, m.rough)
            GL.glUniform3f(L["emissive"], *m.emissive)
            GL.glUniform1f(L["normalScale"], m.normal_scale)
            GL.glUniform1f(L["cutoff"], m.cutoff)
            GL.glUniform1i(L["alphaMode"], {"mask": 1, "blend": 2}.get(m.alpha, 0))
            GL.glUniform4f(L["uvm"], *m.uv[:4])
            GL.glUniform2f(L["uvo"], *m.uv[4:])
            lit = not m.unlit and not (p.points and p.nrm is None)
            GL.glUniform1i(L["shading"], 0 if not lit else 1 if p.nrm is None else 3 if p.creased else 2)
            GL.glUniform1i(L["isPoint"], p.points)
            for i, (k2, flag, _) in enumerate(_SLOTS):
                tex = p.draw_tex.get(k2) if p.uv is not None else None
                GL.glUniform1i(L[flag], tex is not None)
                if tex is not None:
                    GL.glActiveTexture(GL.GL_TEXTURE0 + i)
                    GL.glBindTexture(GL.GL_TEXTURE_2D, tex)
            bent = self._bend(L, p)
            GL.glBindVertexArray(p.vao)
            if p.nrm is None:
                GL.glVertexAttrib3f(1, 0.0, 0.0, 0.0)
            if p.col is None:
                GL.glVertexAttrib4f(3, 1.0, 1.0, 1.0, 1.0)
            if p.points:  # about the distance between points on a surface, so that they close up
                size = view.point_scale * 3.0 / math.sqrt(max(len(p.pos), 1)) * scale * model.radius
                GL.glUniform1f(L["pointPx"], size * h / (2 * f.hh) * d)
                GL.glDrawArrays(GL.GL_POINTS, 0, len(p.pos))
            else:
                GL.glDrawElements(GL.GL_TRIANGLES, len(p.idx), GL.GL_UNSIGNED_INT, ctypes.c_void_p(0))
            if bent:
                self._unbend(L)

    def _start(self, fbo, w, h):
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, fbo)
        GL.glViewport(0, 0, w, h)
        for cap in (GL.GL_BLEND, GL.GL_SCISSOR_TEST, GL.GL_CULL_FACE, GL.GL_STENCIL_TEST, GL.GL_FRAMEBUFFER_SRGB,
                    GL.GL_DEPTH_TEST):  # the weaver owns GL state between our passes
            GL.glDisable(cap)
        GL.glPolygonMode(GL.GL_FRONT_AND_BACK, GL.GL_FILL)
        GL.glColorMask(True, True, True, True)
        GL.glDepthMask(True)
        GL.glClearDepth(1.0)
        GL.glClear(GL.GL_DEPTH_BUFFER_BIT)
        GL.glBindVertexArray(self.vao)
        if self.hole:
            GL.glClearColor(0, 0, 0, 0)
            GL.glClear(GL.GL_COLOR_BUFFER_BIT)
        else:
            GL.glUseProgram(self.back)
            GL.glDrawArrays(GL.GL_TRIANGLES, 0, 3)

    def _proj(self, view, f, eye):
        """How one eye sees what is in view units around it, and the near and far distance."""
        hw, hh, scale, shift, d, model = f.hw, f.hh, f.scale, f.shift, eye[2], view.model
        near = 0.4 * f.nearest if view.inside or view.away is not None else 0.1 * EYE_DIST
        if view.place is None:
            reach = float(np.linalg.norm(model.box) + np.linalg.norm(f.pivot)) * scale
        else:  # the same for all that is on the ground
            reach = float(np.linalg.norm(view.body.box) + np.linalg.norm(view.pivot)) * scale / view.place.size
            reach += 2.6 * view.body.radius * scale / view.place.size
        far = max(d - shift + reach * 1.5, near * 4.0)
        if self.mark_lamp and self.lit is not None and model.splats is None:
            far = max(far, 1.1 * (d - view.from_world(self.lit.light.s["at"], f)[2]))
        k = near / d
        x0, x1, y0, y1 = (-hw - eye[0]) * k, (hw - eye[0]) * k, (-hh - eye[1]) * k, (hh - eye[1]) * k
        proj = np.array([[2 * near / (x1 - x0), 0, (x1 + x0) / (x1 - x0), 0],
                         [0, 2 * near / (y1 - y0), (y1 + y0) / (y1 - y0), 0],
                         [0, 0, -(far + near) / (far - near), -2 * far * near / (far - near)], [0, 0, -1, 0]])
        return proj, near, far

    def _before(self, f, eye, proj, w, h):
        """What lies under this layer and is solid hides what is behind it: only its depth is drawn."""
        if not self.before and not self.sheets:
            return
        GL.glColorMask(False, False, False, False)
        for v in self.before:
            self._parts(v, v.frame(w / h, self.opts), eye, proj, h, [p for p in v.model.parts if p.mat.alpha != "blend"])
        for q in self.sheets:
            self._sheet(q, ((0, 0),) * 4, eye, proj)
        GL.glColorMask(True, True, True, True)

    def _sheet(self, q, uv, eye, proj):
        """A flat picture with these corners, in view units."""
        GL.glUseProgram(self.paper)
        GL.glBindVertexArray(0)
        GL.glEnable(GL.GL_DEPTH_CLAMP)  # it may reach further than the models
        GL.glBegin(GL.GL_QUADS)
        for (u, v), p in zip(uv, q):
            GL.glTexCoord2f(u, v)
            GL.glVertex4f(*(proj @ (*(np.asarray(p) - eye), 1.0)))
        GL.glEnd()
        GL.glDisable(GL.GL_DEPTH_CLAMP)
        GL.glBindVertexArray(self.vao)

    def draw_sheet(self, view, q, part, tex, one, eyes, fbo, eye_w, eye_h, scale, aspect, opts):
        """A picture that is at a place in the world, for both eyes as draw(). view: of any model there. q: its corners in view units,
        part: those in its own views, which are beside each other in the texture tex. one: both eyes get the left view."""
        self.opts = opts
        for v in self.before:
            self.upload(v.model)
        self._draw_map(view)
        f = view.frame(aspect, opts)
        w, h = max(16, int(eye_w * scale)), max(16, int(eye_h * scale))
        GL.glActiveTexture(GL.GL_TEXTURE0)
        for i, e in enumerate(eyes):
            fbos = self._target(w, h)
            self._start(fbos[0], w, h)
            proj = self._proj(view, f, e)[0]
            GL.glEnable(GL.GL_DEPTH_TEST)
            GL.glDepthFunc(GL.GL_LEQUAL)
            GL.glEnable(GL.GL_MULTISAMPLE)
            GL.glEnable(GL.GL_PROGRAM_POINT_SIZE)
            GL.glEnable(GL.GL_POINT_SPRITE)
            self._before(f, e, proj, w, h)
            for cap in (GL.GL_PROGRAM_POINT_SIZE, GL.GL_POINT_SPRITE, GL.GL_SAMPLE_ALPHA_TO_COVERAGE, GL.GL_CULL_FACE):
                GL.glDisable(cap)
            GL.glActiveTexture(GL.GL_TEXTURE0)
            GL.glBindTexture(GL.GL_TEXTURE_2D, tex)
            n = 0 if one else i
            GL.glUseProgram(self.paper)
            GL.glUniform1i(self.paper_loc["img"], 0)
            GL.glUniform2f(self.paper_loc["eye"], n / 2 + 0.5 / (2 * eye_w), (n + 1) / 2 - 0.5 / (2 * eye_w))
            GL.glEnable(GL.GL_BLEND)
            GL.glBlendFunc(GL.GL_ONE, GL.GL_ONE_MINUS_SRC_ALPHA)
            self._sheet(q, [((n + u) / 2, 1.0 - v) for u, v in part], e, proj)
            for cap in (GL.GL_BLEND, GL.GL_DEPTH_TEST):
                GL.glDisable(cap)
            GL.glBindTexture(GL.GL_TEXTURE_2D, 0)
            GL.glBindVertexArray(0)
            GL.glUseProgram(0)
            for src, dst, size in ((fbos[0], fbos[1], (0, 0, w, h)), (fbos[1], fbo, (i * eye_w, 0, (i + 1) * eye_w, eye_h))):
                GL.glBindFramebuffer(GL.GL_READ_FRAMEBUFFER, src)
                GL.glBindFramebuffer(GL.GL_DRAW_FRAMEBUFFER, dst)
                GL.glBlitFramebuffer(0, 0, w, h, *size, GL.GL_COLOR_BUFFER_BIT, GL.GL_NEAREST if dst == fbos[1] else GL.GL_LINEAR)
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, 0)

    def draw_eye(self, view, f, eye, w, h, depth=True):
        """One eye's view into the plain framebuffer, which is returned with the near and far distance.
        f: view.frame(). depth: its depths too, which integrated graphics take longer for than for the drawing."""
        model = view.model
        self._draw_map(view)
        fbos = self._target(w, h)
        self._start(fbos[0 if model.splats is None else 1], w, h)
        rot, scale, shift, d = f.rot, f.scale, f.shift, eye[2]
        proj, near, far = self._proj(view, f, eye)
        ground = self.world is not None and view.place is not None
        if model.splats is not None:  # they have no depth: the ground is behind or before all of them
            g = view.ground(f, self.world) if ground else None
            above = not ground or (g[0].T @ (np.asarray(eye) - (0.0, 0.0, shift)) / g[1] + g[2])[1] > 0.0
            if ground and above:
                self._ground(g, f, eye, proj)
            self.splat_r.draw(f, eye, w, h)
            if not above:
                self._ground(g, f, eye, proj)
            self._guide(view, eye, proj, w, h, False)
            self._shadows_off()
            return fbos[1], 0.0, 0.0
        GL.glEnable(GL.GL_DEPTH_TEST)
        GL.glDepthFunc(GL.GL_LEQUAL)
        GL.glEnable(GL.GL_MULTISAMPLE)
        GL.glEnable(GL.GL_PROGRAM_POINT_SIZE)
        GL.glEnable(GL.GL_POINT_SPRITE)  # gl_PointCoord needs it in a compatibility context
        GL.glBlendFuncSeparate(GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA, GL.GL_ONE, GL.GL_ONE_MINUS_SRC_ALPHA)

        self._before(f, eye, proj, w, h)
        order = [p for p in model.parts if p.mat.alpha != "blend"]
        clear = [p for p in model.parts if p.mat.alpha == "blend"]
        clear.sort(key=lambda p: rot[2] @ p.center)  # far to near
        self._parts(view, f, eye, proj, h, order)
        if ground:
            self._ground(view.ground(f, self.world), f, eye, proj)
        self._parts(view, f, eye, proj, h, clear)
        if self.mark_lamp and self.lit is not None:
            for behind in (True, False):
                self._lamp(view, f, eye, proj, behind)
        self._guide(view, eye, proj, w, h, True)
        self._shadows_off()
        for i in range(len(_SLOTS)):
            GL.glActiveTexture(GL.GL_TEXTURE0 + i)
            GL.glBindTexture(GL.GL_TEXTURE_2D, 0)
        GL.glActiveTexture(GL.GL_TEXTURE0)
        for cap in (GL.GL_BLEND, GL.GL_SAMPLE_ALPHA_TO_COVERAGE, GL.GL_DEPTH_TEST, GL.GL_PROGRAM_POINT_SIZE,
                    GL.GL_POINT_SPRITE):
            GL.glDisable(cap)
        GL.glDepthMask(True)
        GL.glBindVertexArray(0)
        GL.glUseProgram(0)
        GL.glBindFramebuffer(GL.GL_READ_FRAMEBUFFER, fbos[0])
        GL.glBindFramebuffer(GL.GL_DRAW_FRAMEBUFFER, fbos[1])
        GL.glBlitFramebuffer(0, 0, w, h, 0, 0, w, h, GL.GL_COLOR_BUFFER_BIT | (GL.GL_DEPTH_BUFFER_BIT if depth else 0),
                             GL.GL_NEAREST)
        return fbos[1], near, far

    def draw(self, view, eyes, fbo, eye_w, eye_h, scale, aspect, opts):
        """Both eyes' views, side by side into fbo, drawn at `scale` of its size."""
        self.upload(view.model)
        self.opts, self.aspect = opts, aspect
        for v in self.before:
            self.upload(v.model)
        f = view.frame(aspect, opts)
        if view.model.splats is not None:
            self.splat_r.prepare(view.model.splats, f)
        w, h = max(16, int(eye_w * scale)), max(16, int(eye_h * scale))
        for i, e in enumerate(eyes):
            if i == 0 or tuple(e) != tuple(eyes[0]):
                src, _, _ = self.draw_eye(view, f, e, w, h, depth=False)
            GL.glBindFramebuffer(GL.GL_READ_FRAMEBUFFER, src)
            GL.glBindFramebuffer(GL.GL_DRAW_FRAMEBUFFER, fbo)
            GL.glBlitFramebuffer(0, 0, w, h, i * eye_w, 0, (i + 1) * eye_w, eye_h, GL.GL_COLOR_BUFFER_BIT, GL.GL_LINEAR)
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, 0)

    def picture(self, view, eye, w, h, opts, depth=False, now=True):
        """One eye's view as an RGB array; depth=True: (picture, uint16 depth map, white = near).
        now=False: splats may be in the order for a moment ago, as on screen, which is quicker."""
        self.upload(view.model)
        self.opts = opts
        f, splats = view.frame(w / h, opts), view.model.splats
        if splats is not None:
            self.splat_r.prepare(splats, f, now)
        fbo, near, far = self.draw_eye(view, f, eye, w, h, depth)
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, fbo)
        GL.glPixelStorei(GL.GL_PACK_ALIGNMENT, 1)
        img = np.frombuffer(GL.glReadPixels(0, 0, w, h, GL.GL_RGB, GL.GL_UNSIGNED_BYTE, outputType=bytes),
                            np.uint8).reshape(h, w, 3)
        img = np.ascontiguousarray(img[::-1])
        d = None
        if depth:
            if splats is None:
                z = np.frombuffer(GL.glReadPixels(0, 0, w, h, GL.GL_DEPTH_COMPONENT, GL.GL_FLOAT, outputType=bytes),
                                  np.float32).reshape(h, w)[::-1]
                hit = z < 1.0
                inv = (1.0 - z.astype(np.float64) * (1.0 - near / far)) / near  # 1 / distance
            else:
                inv, hit = self._splat_depth(f, eye, w, h)
            if self.world is not None and view.place is not None:
                floor = self._ground_depth(view.ground(f, self.world), f, eye, w, h)
                inv = np.where(hit, np.maximum(inv, floor), floor)
                hit = hit | (floor > 0.0)
            d = np.zeros((h, w), np.uint16)
            if hit.any():
                lo, hi = np.percentile(inv[hit][::16], [0.5, 99.9])
                lo -= 0.05 * max(hi - lo, 1e-6)  # the model's back stays in front of the background
                d[hit] = (np.clip((inv[hit] - lo) / max(hi - lo, 1e-9), 0, 1) * 65535).astype(np.uint16)
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, 0)
        return (img, d) if depth else img

    @staticmethod
    def _ground_depth(g, f, eye, w, h):
        """1 / distance of the ground at each pixel, 0 where it isn't seen."""
        rot, scale, pivot, middle, reach = g[:5]
        e = np.asarray(eye, float)
        x = ((np.arange(w) + 0.5) / w * 2 - 1) * f.hw - e[0]
        y = (1 - (np.arange(h) + 0.5) / h * 2)[:, None] * f.hh - e[1]
        start = rot.T @ (e - (0.0, 0.0, f.shift)) / scale + pivot  # the eye, in the world
        to = [(rot[0, i] * x + rot[1, i] * y - rot[2, i] * e[2]) / scale for i in range(3)]
        with np.errstate(all="ignore"):
            t = -start[1] / to[1]
            far = np.hypot(start[0] + t * to[0] - middle[0], start[2] + t * to[2] - middle[2])
            return np.where((t > 0) & (far < 2.3 * reach) & (t < 1e6), 1.0 / np.maximum(t * e[2], e[2] - 0.8 * FRONT), 0.0)

    def _splat_depth(self, f, eye, w, h):
        """1 / distance at each pixel, the mean of its splats as they cover each other, and where there are any."""
        tex, fbo = GL.glGenTextures(1), GL.glGenFramebuffers(1)
        try:
            GL.glBindTexture(GL.GL_TEXTURE_2D, tex)
            GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_RGBA16F, w, h, 0, GL.GL_RGBA, GL.GL_FLOAT, None)
            GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER, GL.GL_NEAREST)
            GL.glBindTexture(GL.GL_TEXTURE_2D, 0)
            GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, fbo)
            GL.glFramebufferTexture2D(GL.GL_FRAMEBUFFER, GL.GL_COLOR_ATTACHMENT0, GL.GL_TEXTURE_2D, tex, 0)
            GL.glClearBufferfv(GL.GL_COLOR, 0, np.zeros(4, np.float32))
            self.splat_r.draw(f, eye, w, h, depth=True)
            a = np.frombuffer(GL.glReadPixels(0, 0, w, h, GL.GL_RGBA, GL.GL_FLOAT, outputType=bytes),
                              np.float32).reshape(h, w, 4)[::-1]
        finally:
            GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, 0)
            GL.glDeleteFramebuffers(1, [fbo])
            GL.glDeleteTextures([tex])
        hit = a[..., 3] > 0.3
        return np.where(hit, a[..., 0] / np.maximum(a[..., 3], 1e-6), 0.0).astype(np.float64), hit
