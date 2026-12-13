"""
The world the 3D models stand in: one ground plane and one origin for all of them, seen with one camera.

World units: x right, y up, -z ahead; the ground is y = 0. A point p of a model (model3d: with the model's middle at 0)
is at size * up @ p + at. Either each model stands on the ground, all at the same size, the first one at the origin and
the next ones beside it ("stand"), or it is where its file has it, with the file's 0 at the origin and one scale for
all ("file"). Sizing and moving a model (layers.Layer.grow, gx, gy, gz) comes on top of that.

Each layer keeps a model_view.View of its own. Those in the world look at the same Body, all that stands there
together, and App.ground_step() keeps them alike.
"""

import math

import numpy as np

MODES = ["stand", "file", "off"]
NAMES = {"stand": "Ground", "file": "File places", "off": "No ground"}
GAP = 0.3  # between models set down beside each other
FAR = 10.0  # a model can't be moved further than this


def turn(yaw, tilt, lean):
    """The turn by these degrees: around the vertical, then towards you, then to the left."""
    (a, b, c), (d, e, f) = ([fn(math.radians(v)) for v in (yaw, tilt, lean)] for fn in (math.cos, math.sin))
    return np.array([[a, 0, d], [0, 1, 0], [-d, 0, a]]) @ np.array([[1, 0, 0], [0, b, -e], [0, e, b]]) @ \
        np.array([[c, -f, 0], [f, c, 0], [0, 0, 1]])


def angles(m):
    """What turn() made m from."""
    tilt = math.degrees(math.asin(max(-1.0, min(1.0, -m[1][2]))))
    if abs(m[1][2]) > 0.999999:  # straight up or down: yaw and lean do the same
        return math.degrees(math.atan2(-m[2][0], m[0][0])), tilt, 0.0
    return math.degrees(math.atan2(m[0][2], m[2][2])), tilt, math.degrees(math.atan2(m[1][0], m[1][1]))


class Light:
    """The one light. Like the sun: from which side (degrees around the vertical, 0: where you are at the start) and how high it
    comes. Or a lamp, which is somewhere in the world (at) and gets weaker with the distance: at reach, in % of a world unit,
    it is as strong as the sun. And how bright and how warm it is, how soft its shadows are, and the light from all around."""

    LIMITS = {"side": (-180, 180), "height": (15, 90), "bright": (0, 200), "warm": (-100, 100), "soft": (0, 100), "around": (0, 200),
              "reach": (10, 500)}
    START = {"side": -40, "height": 50, "bright": 100, "warm": 10, "soft": 30, "around": 100, "shadows": True,
             "reach": 100, "lamp": False, "at": None}
    FAR = 20.0  # a lamp can't be further from the origin, to each side

    def __init__(self, saved=None):
        self.s = dict(self.START)
        for k, v in (saved if isinstance(saved, dict) else {}).items():
            if k in self.LIMITS and isinstance(v, (int, float)) and math.isfinite(v):
                self.set(k, v)
            elif k in ("shadows", "lamp"):
                self.s[k] = bool(v)
            elif k == "at" and isinstance(v, (list, tuple)) and len(v) == 3 and all(
                    isinstance(c, (int, float)) and math.isfinite(c) for c in v):
                self.put(v)
        self.s["lamp"] = self.s["lamp"] and self.s["at"] is not None

    def set(self, k, v):
        lo, hi = self.LIMITS[k]
        self.s[k] = (v + 180.0) % 360.0 - 180.0 if k == "side" and not lo <= v <= hi else min(hi, max(lo, v))

    def put(self, at):
        """The lamp's place in the world."""
        self.s["at"] = tuple(min(self.FAR, max(-self.FAR, float(c))) for c in at)

    def key(self):
        return tuple(self.s.values())

    def way(self):
        """Towards the sun, in the world."""
        a, b = math.radians(self.s["side"]), math.radians(self.s["height"])
        return np.array([math.sin(a) * math.cos(b), math.sin(b), math.cos(a) * math.cos(b)])

    def fill(self):
        """A weak one from the other side keeps what is in the shade in shape."""
        a = math.radians(self.s["side"] + 130.0)
        return np.array([math.sin(a), 0.25, math.cos(a)]) / math.hypot(1.0, 0.25)

    def color(self):
        w = self.s["warm"] / 100.0
        return np.array([1.0 + 0.10 * w, 1.0 + 0.02 * w, 1.0 - 0.32 * w]) * self.s["bright"] / 100.0

    def spread(self):
        """How much wider a shadow's edge gets with the distance from what throws it."""
        return 0.005 + 0.25 * self.s["soft"] / 100.0


class Place:
    """Where one model is in the world."""

    def __init__(self, size, up, at):
        self.size, self.up, self.at = float(size), np.asarray(up, float), np.asarray(at, float)
        self.key = (self.size, self.up.tobytes(), tuple(self.at))


class Body:
    """What a View turns and zooms, with the same names as a Model's: here all the models in the world. Its points are
    relative to center, which is in world units."""

    inside = False

    def __init__(self, models, places):
        lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
        for m, p in zip(models, places):
            half = np.abs(p.up) @ m.box * p.size
            lo, hi = np.minimum(lo, p.at - half), np.maximum(hi, p.at + half)
        self.center, self.box = (lo + hi) / 2.0, (hi - lo) / 2.0
        self.radius = max(float(np.linalg.norm(p.at - self.center)) + m.radius * p.size for m, p in zip(models, places))
        n = max(1, 40000 // len(models))
        self.sample = np.concatenate([(m.sample[::max(1, math.ceil(len(m.sample) / n))] * p.size) @ p.up.T + (p.at - self.center)
                                      for m, p in zip(models, places)])


def nice(v):
    """The round number (1, 2, 5, 10, ...) nearest below v."""
    e = 10.0 ** math.floor(math.log10(v))
    return next(k * e for k in (5.0, 2.0, 1.0) if v >= k * e * 0.999999)


class World:
    def __init__(self, mode, light=None):
        self.light = Light(light)
        self.mode = mode if mode in MODES else "stand"
        self.cell = 0.5      # from one line on the ground to the next
        self.unit = 1.0      # world units in one of the files' units, with "file"
        self.members = None  # what Body was made for: [(layer, model, up)]
        self.placed = None   # where they were then
        self.body = None
        self.feet = {}

    def _foot(self, y, up, own):
        """From the model's middle down to its lowest point, in its units."""
        m = y.model.model
        if not (y.turned[1] or y.turned[2]):
            return (np.abs(own) @ m.box)[1]
        key = y.id, id(m), up[1].tobytes()
        if key not in self.feet:
            if len(self.feet) > 50:
                self.feet.clear()
            self.feet[key] = -float((m.sample @ up[1]).min())
        return self.feet[key]

    def places(self, layers):
        """The Place of each of these layers' models."""
        views = [y.model for y in layers]
        out = []
        if self.mode == "file":
            self.unit = 1.0 / max(v.model.radius for v in views)
            for y, v in zip(layers, views):
                up, m, size = v.own_up(), v.model, self.unit * y.size
                half = (np.abs(up) @ m.box)[1]
                own, up = up, turn(*y.turned) @ up
                at = own @ np.asarray(m.center, float) * self.unit
                at[1] += half * (size - self.unit)  # it grows from its foot
                out.append(Place(size, up, at + (y.gx, y.gy, y.gz)))
            self.cell = nice(0.5 / self.unit) * self.unit
            return out
        right = left = None
        by_age = sorted(range(len(layers)), key=lambda i: layers[i].id)
        for i in by_age:
            y, v = layers[i], views[i]
            up, m = v.own_up(), v.model
            size = 1.0 / m.radius
            half = np.abs(up) @ m.box * size
            if right is None:
                x, left, right = 0.0, -half[0], half[0]
            elif right <= -left:  # on the side with more room
                x, right = right + GAP + half[0], right + GAP + 2 * half[0]
            else:
                x, left = left - GAP - half[0], left - GAP - 2 * half[0]
            own, up = up, turn(*y.turned) @ up
            out.append((i, Place(size * y.size, up, (x + y.gx, self._foot(y, up, own) * size * y.size + y.gy, y.gz))))
        self.cell = 0.5
        return [p for _, p in sorted(out, key=lambda t: t[0])]

    def update(self, layers, first):
        """Put the models of these layers into the world. first: the one whose view counts when they differ."""
        who = sorted((y.id, id(y.model), y.model.up) for y in layers)
        places = self.places(layers)
        placed = sorted((y.id, p.key) for y, p in zip(layers, places)), self.mode
        if who == self.members and placed == self.placed and all(y.model.body is self.body for y in layers):
            return False
        body = Body([y.model.model for y in layers], places)
        known = first.model.body is not first.model.model  # it was in the world before
        fresh = who != self.members and (len(who) > 1 or known) or \
            self.placed is not None and self.placed[1] != self.mode and known
        for y, p in zip(layers, places):
            y.model.enter(body, p)
        if fresh:  # others than before: show all of them, from the side they were seen from
            first.model.show_all()
        self.members, self.placed, self.body = who, placed, body
        return True

    def leave(self, view):
        if view.body is not view.model:
            view.enter(None, None)

    def forget(self):
        self.members = self.placed = self.body = None
