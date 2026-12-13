"""The Light window (L, with a 3D model): where the light over the ground comes from, and how bright, warm and soft it is."""

import ctypes
import ctypes.wintypes as wt
import tkinter as tk

import plugin_ui
import world

user32 = ctypes.windll.user32

TIPS = {  # title, text, key
    "side": ("Direction", "From which side the light comes. It belongs to the ground: when you turn the scene, the light turns along.",
             "Ctrl and drag left or right on the picture"),
    "height": ("Height", "How high the light stands: low makes long shadows, 90° is straight above.",
               "Ctrl and drag up or down on the picture"),
    "bright": ("Brightness", "How strong the light is. At 0 there is only the light from all around, and no shadow.", ""),
    "warm": ("Warmth", "Left: cool, like an overcast sky. Right: warm, like a low sun.", ""),
    "soft": ("Soft shadows", "0 gives sharp shadows, like a small lamp; more makes them softer, the more so the further they are from "
             "what throws them.", ""),
    "around": ("Light around", "The even light from all sides. Less of it makes the shaded sides darker.", ""),
    "shadows": ("Shadows", "3D models throw shadows on the ground and on each other. Gaussian splats, glass and layers fainter than "
                "50% don't. Untick it if large models get slow.", ""),
    "reset": ("Reset", "The light as it was at first.", ""),
}
ROWS = ("side", "Direction", "°"), ("height", "Height", "°"), ("bright", "Brightness", "%"), ("warm", "Warmth", ""), \
    ("soft", "Soft shadows", "%"), ("around", "Light around", "%")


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
        self.shadows = tk.BooleanVar(top)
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
        self.rows = {}  # name: [holder, text, unit, slider, the value it shows]
        for i, (k, name, unit) in enumerate(ROWS, 1):
            ui.label(f, name).grid(row=i, column=0, sticky="w", pady=gap // 2)
            box, text = ui.frame(f), ui.label(f, "", width=5, anchor="e")
            box.grid(row=i, column=1, sticky="ew", padx=(gap, 0))
            text.grid(row=i, column=2)
            self.rows[k] = [box, text, unit, None, None]
        b = ui.frame(f)
        b.grid(row=len(ROWS) + 1, column=0, columnspan=3, sticky="ew", pady=(gap, 0))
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
        on = any(y.grounded for y in self.app.layers)
        word = "One light for all 3D models on the ground." if on else \
            "Nothing to light: open a 3D model, seen from outside." if self.app.world.mode != "off" else \
            "The light belongs to the ground. Press G to show it."
        if self.word.cget("text") != word:
            self.word.configure(text=word)
        if self.shadows.get() != light.s["shadows"]:
            self.shadows.set(light.s["shadows"])
        for k, row in self.rows.items():
            v = round(light.s[k])
            if row[4] != v:
                if row[3] is not None:
                    row[3].destroy()
                lo, hi = light.LIMITS[k]
                row[3] = self.tips.add(self.ui.slider(row[0], lo, hi, 5, v, lambda v, k=k: self.change(k, v)), k)
                row[3].pack(fill="x")
                self.say(k, v)

    def say(self, k, v):
        row = self.rows[k]
        row[4] = v
        row[1].configure(text="%d%s" % (v, row[2]))

    def change(self, k, v):
        v = int(round(v))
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
