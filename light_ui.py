"""The Light window (L, with a 3D model): where the light comes from, as a sun or a lamp, and how bright, warm and soft it is."""

import ctypes
import ctypes.wintypes as wt
import math
import tkinter as tk

import plugin_ui
import world

user32 = ctypes.windll.user32

TIPS = {  # title, text, key
    "side": ("Direction", "From which side the light comes. It belongs to the ground: when you turn the scene, the light turns along. "
             "Inside a model and without a ground, it stays with you.",
             "Ctrl and drag left or right on the picture"),
    "height": ("Height", "How high the light stands: low makes long shadows, 90° is straight above.",
               "Ctrl and drag up or down on the picture"),
    "lamp": ("Lamp", "A lamp at a place you choose, also inside a model, instead of a sun. It shines to all sides and gets weaker with "
             "the distance. Its sign shows on the picture while this window is open: drag it to move it.", "Shift+L"),
    "here": ("Put it here", "Put the lamp in front of you, where you look now. Use it when you went into a model, or lost the lamp.",
             "Shift+L"),
    "away": ("Distance", "How far the lamp is from you: left is nearer, right is deeper in the picture. To the sides and up and "
             "down, drag the lamp itself.", "mouse wheel on the lamp, or Ctrl and the wheel"),
    "reach": ("Reach", "How far the lamp shines. At this distance it is as strong as the sun; 100% is about the size of a model "
              "on the ground.", ""),
    "bright": ("Brightness", "How strong the light is. At 0 there is only the light from all around, and no shadow.", ""),
    "warm": ("Warmth", "Left: cool, like an overcast sky. Right: warm, like a low sun.", ""),
    "soft": ("Soft shadows", "0 gives sharp shadows, like a small lamp; more makes them softer, the more so the further they are from "
             "what throws them.", ""),
    "around": ("Light around", "The even light from all sides. Less of it makes the shaded sides darker.", ""),
    "shadows": ("Shadows", "3D models throw shadows on the ground and on each other. Gaussian splats, glass and layers fainter than "
                "50% don't. Untick it if large models get slow.", ""),
    "reset": ("Reset", "The light as it was at first.", ""),
}
ROWS = ("side", "Direction", "°"), ("height", "Height", "°"), ("away", "Distance", ""), ("reach", "Reach", "%"), ("bright", "Brightness", "%"), ("warm", "Warmth", ""), \
    ("soft", "Soft shadows", "%"), ("around", "Light around", "%")


SUN, LAMP = ("side", "height"), ("away", "reach")  # rows for only one of them


class LightWindow:
    def __init__(self, panels):
        self.panels, self.app = panels, panels.app
        px = self.px = panels.px
        self.poll_job = None
        self.top = top = tk.Toplevel(panels._tk())
        top.withdraw()
        top.title("Light - " + panels.name)
        top.protocol("WM_DELETE_WINDOW", self.hide)
        top.minsize(int(420 * px), int(300 * px))
        top.bind("<Escape>", lambda e: self.hide())
        for keys, back in (("Control-z", True), ("Control-y", False), ("Control-Z", False)):
            top.bind("<%s>" % keys, lambda e, back=back: self.app.undo(back))
        self.shadows, self.lamp = tk.BooleanVar(top), tk.BooleanVar(top)
        self.tips = plugin_ui.Tips(self, TIPS, "LeiaSRViewerLightBubble")
        self.build()
        panels.own(top)
        self.title_bar()

    title_bar = plugin_ui.PluginsWindow.title_bar
    button = plugin_ui.PluginsWindow.button

    def build(self):
        top, px = self.top, self.px
        self.tips.off()
        for w in top.winfo_children():
            w.destroy()
        ui = self.ui = plugin_ui.Look(self.app.theme, px)
        ui.skip = self.tips.was_held
        top.configure(bg=ui.bg)
        f = ui.frame(top)
        f.pack(fill="both", expand=True, padx=int(14 * px), pady=int(12 * px))
        f.columnconfigure(1, weight=1)
        gap = int(8 * px)
        self.word = ui.label(f, "", ui.dim, anchor="w", justify="left")
        self.word.grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, gap // 2))
        b = ui.frame(f)
        b.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(0, gap // 2))
        self.tips.add(ui.check(b, "Lamp", self.lamp, self.lamp_changed), "lamp").pack(side="left")
        self.button(b, "Put it here", self.app.lamp_here, "here", width=12).pack(side="right")
        self.rows = {}  # name: [holder, text, unit, slider, the value it shows]
        for i, (k, name, unit) in enumerate(ROWS, 2):
            label = ui.label(f, name)
            label.grid(row=i, column=0, sticky="w", pady=gap // 2)
            box, text = ui.frame(f), ui.label(f, "", width=5, anchor="e")
            box.grid(row=i, column=1, sticky="ew", padx=(gap, 0))
            text.grid(row=i, column=2)
            self.rows[k] = [box, text, unit, None, None, label]
        b = ui.frame(f)
        b.grid(row=len(ROWS) + 2, column=0, columnspan=3, sticky="ew", pady=(gap, 0))
        self.tips.add(ui.check(b, "Shadows", self.shadows, self.shadows_changed), "shadows").pack(side="left")
        self.button(b, "Reset", self.reset, "reset", width=9).pack(side="right")
        self.refresh()

    def visible(self):
        return bool(self.top.winfo_viewable())

    def show(self):
        top = self.top
        self.follow_theme()
        self.refresh()
        top.deiconify()
        top.update_idletasks()
        if not getattr(self, "placed", False):  # at the left of the 3D window, to leave the picture in sight
            self.placed = True
            r = wt.RECT()
            user32.GetWindowRect(self.app.hwnd, ctypes.byref(r))
            top.geometry("+%d+%d" % (r.left + int(40 * self.px), r.top + int(120 * self.px)))
        top.lift()
        top.focus_force()
        self.poll()

    def hide(self):
        self.tips.off()
        self.top.withdraw()

    def follow_theme(self):
        if self.ui.theme != self.app.theme:
            self.build()
            self.title_bar()

    def poll(self):
        """What a drag on the picture changed, and whether there is a model to light."""
        if self.poll_job is not None:
            self.top.after_cancel(self.poll_job)
            self.poll_job = None
        if self.visible():
            self.follow_theme()
            self.refresh()
            self.poll_job = self.top.after(200, self.poll)

    def refresh(self):
        light = self.app.world.light
        word = "Nothing to light: open a 3D model." if not any(y.mode == "model" for y in self.app.layers) else \
            "Drag the lamp on the picture to move it." if light.s["lamp"] else "One light for all 3D models."
        if self.word.cget("text") != word:
            self.word.configure(text=word)
        if self.shadows.get() != light.s["shadows"]:
            self.shadows.set(light.s["shadows"])
        if self.lamp.get() != light.s["lamp"]:
            self.lamp.set(light.s["lamp"])
        pressed = user32.GetKeyState(1) < 0 or user32.GetAsyncKeyState(1) < 0
        for k, row in self.rows.items():
            off = k in (SUN if light.s["lamp"] else LAMP)
            if off != (not row[0].winfo_manager()):
                for w in (row[0], row[1], row[5]):
                    w.grid_remove() if off else w.grid()
            if off or k == "away" and pressed and row[3] is not None:  # in hand
                continue
            v = self.distance() if k == "away" else round(light.s[k])
            if row[4] != v:
                if row[3] is not None:
                    row[3].destroy()
                lo, hi = (0, 100) if k == "away" else light.LIMITS[k]
                row[3] = self.tips.add(self.ui.slider(row[0], lo, hi, 5, v, lambda v, k=k: self.change(k, v)), k)
                row[3].pack(fill="x")
                self.say(k, v)

    def say(self, k, v):
        row = self.rows[k]
        row[4] = v
        row[1].configure(text="%d%s" % (v, row[2]))

    # from 1/20 of the way to the screen to 20 times that
    def distance(self):
        at = self.app.lamp_spot()
        y = self.app.lamp_layer()
        if at is None:
            return self.rows["away"][4] or 0
        f = y.model.frame(self.app._aspect(), y.opts)
        return round(min(100.0, max(0.0, 50.0 + 50.0 * math.log((f.dist - at[2][2]) / f.dist, 20.0))))

    def lamp_changed(self):
        light = self.app.world.light
        if self.lamp.get() and light.s["at"] is None:
            self.app.lamp_here()
        else:
            light.s["lamp"] = self.lamp.get()
        self.refresh()

    def change(self, k, v):
        v = int(round(v))
        if k == "away":
            self.app.push_lamp(20.0 ** ((v - self.distance()) / 50.0))
            self.say(k, v)
            return v
        if k == "warm" and abs(v) < 4:
            v = 0
        self.app.world.light.set(k, v)
        self.say(k, v)
        return v

    def shadows_changed(self):
        self.app.world.light.s["shadows"] = self.shadows.get()

    def reset(self):
        self.app.world.light = world.Light()
        self.refresh()
