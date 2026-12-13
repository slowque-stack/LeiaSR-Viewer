"""
Undo and redo (Ctrl+Z, Ctrl+Y): what was done to the layers, the ground and the light.

Nothing has to tell what it changes: poll() looks every frame, and once a change is finished (nothing is being dragged and it
has been still for a moment) it is kept as one step. A step holds only what differs, before and after, so undoing it leaves
everything else as it is now. How things are looked at (turning the view, zooming) is no step, nor is another file in a layer.
"""

import scenefile
from leiasr_core import user32

MOST = 100   # steps that are kept
STILL = 0.4  # seconds
OPTS = tuple(scenefile.OPTS)
WORDS = (("turned", "turn"), ("grow", "size"), ("tie", "move"), ("x", "move"), ("y", "move"), ("gx", "move"), ("gz", "move"),
         ("z", "depth"), ("gy", "height"), ("opacity", "opacity"), ("visible", "show or hide"), ("linked", "link"),
         ("locked", "lock"), ("up", "up axis"), ("fit", "fit"), ("swap", "swap eyes"), ("lookaround", "look-around"),
         ("convergence", "convergence"), ("depth_strength", "3D strength"), ("depth_focus", "focus"))


class History:
    def __init__(self, app):
        self.app = app
        self.clear()

    def clear(self):
        self.past, self.future = [], []
        self.specs = {}  # id: what brings a layer back
        self.base = self.next = None  # how everything was after the last step; what may become the next one
        self.since = 0.0

    # ---- looking ----
    def shot(self):
        app, own, src = self.app, {}, {}
        on = [y for y in app.layers if not y.blank()]
        for y in on:
            d = own[y.id] = {k: y.get(k) for k in (*scenefile.PLACE, "turned", "visible", "linked", "locked", *OPTS)}
            if y.tie is not None:  # it goes with the models when they are looked at in another way: that is no change
                del d["x"], d["y"], d["grow"]
                d["tie"] = y.tie["to"].id, y.tie["by"], y.tie["grow"], y.tie["yaw"]
            if y.mode == "model" and y.model is not None:
                d["up"] = y.model.up
            src[y.id] = y.path, y.live, y.mode, bool(y.frames), y.saved is None, id(y.model), y.grounded
        light = app.world.light.s
        return {"order": tuple(y.id for y in on), "own": own, "src": src, "world": {"ground": app.world.mode, **light}}

    @staticmethod
    def diff(a, b):
        """The step from a to b, or None."""
        own = [(i, k, a["own"][i][k], v) for i in b["own"] if i in a["own"] and a["src"][i] == b["src"][i]  # else its file came
               for k, v in b["own"][i].items() if k in a["own"][i] and a["own"][i][k] != v]
        w = [(k, a["world"][k], v) for k, v in b["world"].items() if a["world"][k] != v]
        order = (a["order"], b["order"]) if a["order"] != b["order"] else None
        return {"order": order, "own": own, "world": w} if own or w or order else None

    def busy(self):
        a = self.app
        return a.drag is not None or a.tabs is not None and a.tabs.held is not None or user32.GetAsyncKeyState(1) < 0

    def poll(self, now):
        s = self.shot()
        if self.base is None or not self.past and not self.future and not self.base["order"]:
            self.base, self.next = s, None  # there was nothing before
            return
        if self.diff(self.base, s) is None:
            self.base, self.next = s, None
        elif self.next is None or self.diff(self.next, s) is not None:
            self.next, self.since = s, now
        elif now - self.since > STILL and not self.busy():
            self.keep(s)

    def keep(self, s):
        step = self.diff(self.base, s)
        self.base, self.next = s, None
        if step is not None:
            step["name"] = self.name(step)
            self.past = (self.past + [step])[-MOST:]
            self.future = []

    def name(self, step):
        if step["order"]:
            a, b = step["order"]
            if not b:
                return "clear"
            return "add layer" if set(b) - set(a) else "remove layer" if set(a) - set(b) else "layer order"
        if step["own"]:
            keys = {k for _, k, _, _ in step["own"]}
            which = {i for i, _, _, _ in step["own"]}
            y = next((y for y in [self.app.active] + self.app.layers if y.id in which), None)
            return "%s%s" % (next((w for k, w in WORDS if k in keys), "change"), " of " + self.app.layer_title(y) if y else "")
        keys = {k for k, _, _ in step["world"]}
        return "ground" if "ground" in keys else "lamp" if keys & {"at", "lamp"} else "light"

    def leaving(self, y):
        """This layer is about to be removed: what would bring it back."""
        if not y.blank():
            self.specs[y.id] = self.app.layer_spec(y)

    # ---- going back and forth ----
    def can(self, back=True):
        return bool(self.past) or self.next is not None if back else bool(self.future) and self.next is None

    def go(self, back=True):
        """Undo, or do again. -> the name of the step, or None."""
        s = self.shot()
        if self.base is not None and self.diff(self.base, s):  # not kept yet
            self.keep(s)
        ours, other = (self.past, self.future) if back else (self.future, self.past)
        if not ours:
            return None
        step = ours.pop()
        other.append(step)
        self.apply(step, 0 if back else 1)
        self.base = self.next = None  # from here on
        return step["name"]

    def apply(self, step, side):
        app = self.app
        app.mark = app.grabbed = None  # not again to the linked ones
        if step["order"]:
            want = step["order"][side]
            if not want:
                app.wipe()
            for y in [y for y in app.layers if y.id not in want and not y.blank()]:
                y.locked = False
                app.remove_layer(y)
            for i in want:
                if not any(y.id == i for y in app.layers) and i in self.specs:
                    app.bring_back(i, self.specs[i])
            app.layers.sort(key=lambda y: want.index(y.id) if y.id in want else len(want))
        by_id = {y.id: y for y in app.layers}
        for i, k, *v in step["own"]:
            y, v = by_id.get(i), v[side]
            if y is None:
                continue
            if k == "tie":
                y.tie = {"to": by_id.get(v[0]), "by": v[1], "grow": v[2], "yaw": v[3], "at": None, "new": True}
            elif k == "up":
                if y.model is not None:
                    y.model.up = v
                    y.dirty = True
            else:
                y.put(k, v)
        for k, *v in step["world"]:
            if k == "ground":
                app.world.mode = app.settings["ground"] = v[side]
            else:
                app.world.light.s[k] = v[side]
        for y in app.layers:
            y.dirty = True
        app.mark = None
