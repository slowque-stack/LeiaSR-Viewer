"""The Layers window (F7): what is open, over each other, and how see-through each of it is."""

import ctypes
import ctypes.wintypes as wt
import tkinter as tk

import layers
import plugin_ui

user32 = ctypes.windll.user32

TIPS = {  # title, text, key
    "eye": ("Show", "Show or hide the layer picked in the list. A hidden video waits where it is.",
            "Space in the list, or double-click"),
    "sound": ("Sound", "Let this layer be heard. A new layer starts silent when another one has sound.", "M"),
    "linked": ("Link", "What you do to one linked layer happens to all of them: zoom, move, turn, 3D settings, opacity, show, "
               "play, go to another time, and the order. Settings change by the same amount, so layers keep their differences. "
               "Opening, removing and sound stay for one layer.", "K in the list"),
    "locked": ("Lock", "Keep this layer as it is: it can't be zoomed, moved, turned, faded, reordered, replaced or removed, nor "
               "by a layer linked to it. You can still show, play and hear it. A 3D model keeps its place on the ground, but is "
               "seen from another side when you turn the others there.", "L in the list"),
    "opacity": ("Opacity", "How much of this layer you see: 100% hides what is below it, less lets that shine through, 0% is "
                "invisible. Around its picture a layer is always see-through.", "Left and Right, when the slider is picked"),
    "size": ("Size", "How big this layer is in the 3D window, or a 3D model on the ground. Drag its tab there, or the picture itself, "
             "to move it.",
             "mouse wheel on its tab"),
    "lift": ("Depth, height", "How far this layer comes out of the screen, towards you (right), or lies behind it (left). For a 3D "
             "model on the ground: how high it is above it, or below.", "Alt and the mouse wheel on the picture"),
    "yaw": ("Turn", "Turn the picture or the 3D model around, to its left or right. A linked layer turns as far.",
            "Alt and the middle mouse button on the picture"),
    "tilt": ("Tilt", "Tilt the top of it towards you, or away.", "Alt and the middle mouse button on the picture"),
    "lean": ("Lean", "Turn it to the left or right like the hands of a clock. A picture that leans far is shown flat, because its "
             "two views would no longer lie beside each other.", "Mouse wheel on the turn arrows of its tab"),
    "back": ("Put back", "Let this layer, and those linked to it, fill the 3D window again, in the middle. A 3D model on the ground goes "
             "back to its place there.", "Double-click its tab"),
    "up": ("Move up", "Put the layer picked in the list over the one above it.", ""),
    "down": ("Move down", "Put the layer picked in the list under the one below it.", ""),
    "files": ("Add files", "Open pictures, videos or 3D models, each in a layer of its own over the one picked. You can also "
              "hold Ctrl while you drop files on the 3D window.", ""),
    "new": ("Empty layer", "Add a layer with nothing in it, and pick it. What you open next goes there: with Open, Link, Paste, "
            "History or by dropping it on the 3D window.", ""),
    "remove": ("Remove", "Close the layer picked in the list. The file itself stays where it is.", "Delete in the list"),
    "scene": ("Save scene", "Save all layers with their places, the light and your view, to open them again later; or as a 3D file (GLB) for other "
              "programs.", "Ctrl+S in the 3D window"),
    "link": ("Add address", "Open a web or stream address in a layer of its own. A path, or camera: and the camera's name, works too.", "Enter"),
    "play": ("Play all", "Let all videos and animated 3D models play on.", ""),
    "pause": ("Pause all", "Stop all videos and animated 3D models where they are.", ""),
    "a_play": ("Play / pause", "Play the animation of the 3D model picked in the list, or stop it where it is. It loops.",
               "Space in the 3D window"),
    "a_back": ("Frame back", "Pause, and go one frame (a thirtieth of a second) back.", ", in the 3D window"),
    "a_on": ("Frame on", "Pause, and go one frame (a thirtieth of a second) on.", ". in the 3D window"),
    "a_prev": ("Previous animation", "When the file holds more than one animation (take): the one before, from its start.",
               "[ in the 3D window"),
    "a_next": ("Next animation", "When the file holds more than one animation (take): the next one, from its start.",
               "] in the 3D window"),
    "a_time": ("Time", "Where the animation is. Drag to go to another moment.", "Left and Right, when the slider is picked"),
}


class LayersWindow:
    def __init__(self, panels):
        self.panels, self.app = panels, panels.app
        px = self.px = panels.px
        self.poll_job = None
        self.shown = None  # the rows as they are in the list: [(id, text, state)]
        self.top = top = tk.Toplevel(panels._tk())
        top.withdraw()
        top.title("Layers - " + panels.name)
        top.protocol("WM_DELETE_WINDOW", self.hide)
        top.minsize(int(560 * px), int(420 * px))
        top.bind("<Escape>", lambda e: self.hide())
        for keys, back in (("Control-z", True), ("Control-y", False), ("Control-Z", False)):
            top.bind("<%s>" % keys, lambda e, back=back: self.app.undo(back))
        top.bind("<F7>", lambda e: self.hide())
        self.eye, self.sound, self.linked, self.locked = (tk.BooleanVar(top) for _ in range(4))
        self.link = tk.StringVar(top)
        self.tips = plugin_ui.Tips(self, TIPS, "LeiaSRViewerLayersBubble")
        self.build()
        panels.own(top)
        self.title_bar()

    title_bar = plugin_ui.PluginsWindow.title_bar

    def build(self):
        """All of the window, in the viewer's theme. Again when Windows changes it."""
        top, px = self.top, self.px
        self.tips.off()
        for w in top.winfo_children():
            w.destroy()
        ui = self.ui = plugin_ui.Look(self.app.theme, px)
        ui.skip = self.tips.was_held
        self.shown = None
        top.configure(bg=ui.bg)
        f = ui.frame(top)
        f.pack(fill="both", expand=True, padx=int(14 * px), pady=int(12 * px))
        f.columnconfigure(0, weight=1)
        f.rowconfigure(1, weight=1)
        gap = int(8 * px)
        ui.label(f, "The top one covers the others. Keys and buttons work on the one picked (Tab picks the next).", ui.dim).grid(
            row=0, column=0, sticky="w", pady=(0, int(4 * px)))
        t = self.tree = ui.tree(f, columns=("state", "how", "opacity"), height=6)
        t.column("#0", width=int(340 * px))
        t.column("state", width=int(130 * px), stretch=False)
        t.column("how", width=int(120 * px), stretch=False)
        t.column("opacity", width=int(60 * px), anchor="e", stretch=False)
        t.grid(row=1, column=0, sticky="nsew")
        t.bind("<<TreeviewSelect>>", lambda e: self.select())
        t.bind("<Double-1>", lambda e: self.toggle_eye())
        t.bind("<space>", lambda e: self.toggle_eye())
        t.bind("<Delete>", lambda e: self.remove())
        for keys, change in (("kK", self.toggle_link), ("lL", self.toggle_lock)):
            for k in keys:
                t.bind("<%s>" % k, lambda e, change=change: change())

        b = ui.frame(f)
        b.grid(row=2, column=0, sticky="ew", pady=(gap, 0))
        self.tips.add(ui.check(b, "Show", self.eye, self.eye_changed), "eye").pack(side="left")
        self.tips.add(ui.check(b, "Sound", self.sound, self.sound_changed), "sound").pack(side="left", padx=gap)
        self.tips.add(ui.check(b, "Link", self.linked, self.toggle_link), "linked").pack(side="left")
        self.tips.add(ui.check(b, "Lock", self.locked, self.toggle_lock), "locked").pack(side="left", padx=gap)
        ui.label(b, "Opacity").pack(side="left", padx=(gap, 0))
        self.percent = ui.label(b, "100%", width=5, anchor="e")
        self.percent.pack(side="right")
        self.holder = ui.frame(b)
        self.holder.pack(side="left", fill="x", expand=True, padx=(gap, 0))
        self.slider = self.slider_for = None

        b = ui.frame(f)
        b.grid(row=3, column=0, sticky="ew", pady=(gap, 0))
        ui.label(b, "Size").pack(side="left")
        self.buttons = {"back": self.button(b, "Put back", self.put_back, "back", width=11)}
        self.buttons["back"].pack(side="right")
        self.size_text = ui.label(b, "100%", width=5, anchor="e")
        self.size_text.pack(side="right", padx=(0, gap))
        self.size_holder = ui.frame(b)
        self.size_holder.pack(side="left", fill="x", expand=True, padx=(gap, 0))
        self.sizer = self.sizer_for = None

        b = ui.frame(f)
        b.grid(row=4, column=0, sticky="ew", pady=(gap, 0))
        self.lift_name = ui.label(b, "Depth", width=6, anchor="w")
        self.lift_name.pack(side="left")
        self.lift_text = ui.label(b, "0", width=5, anchor="e")
        self.lift_text.pack(side="right")
        self.lift_holder = ui.frame(b)
        self.lift_holder.pack(side="left", fill="x", expand=True, padx=(gap, 0))
        self.lifter = self.lifter_for = None

        b = ui.frame(f)
        b.grid(row=5, column=0, sticky="ew", pady=(gap, 0))
        self.turners = []  # for each angle: [holder, text, slider, what it is made for]
        for i, name in enumerate(("Turn", "Tilt", "Lean")):
            b.columnconfigure(3 * i + 1, weight=1, uniform="turn")
            ui.label(b, name).grid(row=0, column=3 * i, padx=(gap if i else 0, gap // 2))
            box, text = ui.frame(b), ui.label(b, "0°", width=5, anchor="e")
            box.grid(row=0, column=3 * i + 1, sticky="ew")
            text.grid(row=0, column=3 * i + 2)
            self.turners.append([box, text, None, None])

        b = self.anim_row = ui.frame(f)  # only for an animated 3D model
        b.grid(row=6, column=0, sticky="ew", pady=(gap, 0))
        b.columnconfigure(6, weight=1)
        ui.label(b, "Animation").grid(row=0, column=0, columnspan=7, sticky="w")
        self.anim_name = ui.label(b, "", ui.dim)
        self.anim_name.grid(row=0, column=0, columnspan=8, sticky="e")
        for i, (text, cmd, tip) in enumerate((("⏮", lambda: self.app.animation("clip", -1), "a_prev"),
                                              ("◀", lambda: self.app.animation("step", -1), "a_back"),
                                              ("Play", lambda: self.app.animation("play"), "a_play"),
                                              ("▶", lambda: self.app.animation("step", 1), "a_on"),
                                              ("⏭", lambda: self.app.animation("clip", 1), "a_next"))):
            self.buttons[tip] = self.button(b, text, cmd, tip, width=6 if tip == "a_play" else 3)
            self.buttons[tip].grid(row=1, column=i, padx=(0, int(4 * px)), pady=(int(4 * px), 0))
        self.time_holder = ui.frame(b)
        self.time_holder.grid(row=1, column=6, sticky="ew", padx=(gap, 0), pady=(int(4 * px), 0))
        self.time_text = ui.label(b, "0.0 s", width=11, anchor="e")
        self.time_text.grid(row=1, column=7, pady=(int(4 * px), 0))
        self.timer = self.timer_for = None

        b = ui.frame(f)
        b.grid(row=7, column=0, sticky="w", pady=(gap, 0))
        for i, what in enumerate((("Add files…", self.add_files, "files"), ("Empty layer", self.app.add_layer, "new"),
                                              ("Remove", self.remove, "remove"), ("Save scene…", self.app.save_scene, "scene"),
                                              ("Move up", lambda: self.move(1), "up"), ("Move down", lambda: self.move(-1), "down"),
                                              ("Play all", lambda: self.app.play_layers(True), "play"),
                                              ("Pause all", lambda: self.app.play_layers(False), "pause"))):
            (text, cmd, tip), (row, col) = what, divmod(i, 4)
            self.buttons[tip] = self.button(b, text, cmd, tip, width=11)
            self.buttons[tip].grid(row=row, column=col, padx=(0, int(4 * px)), pady=(0, int(4 * px)))

        b = ui.frame(f)
        b.grid(row=8, column=0, sticky="ew", pady=(int(4 * px), 0))
        b.columnconfigure(1, weight=1)
        ui.label(b, "Address").grid(row=0, column=0, padx=(0, gap))
        e = ui.entry(b, self.link)
        e.grid(row=0, column=1, sticky="ew")
        e.bind("<Return>", lambda _: self.add_link())
        self.buttons["link"] = self.button(b, "Add address", self.add_link, "link", width=11)
        self.buttons["link"].grid(row=0, column=2, padx=(gap, 0))
        self.refresh()

    button = plugin_ui.PluginsWindow.button

    # ---- showing ----
    def visible(self):
        return bool(self.top.winfo_viewable())

    def show(self):
        top = self.top
        self.follow_theme()
        self.refresh()
        top.deiconify()
        top.update_idletasks()
        if not getattr(self, "placed", False):  # at the top right of the 3D window, to leave the picture in sight
            self.placed = True
            r = wt.RECT()
            user32.GetWindowRect(self.app.hwnd, ctypes.byref(r))
            w = max(int(560 * self.px), top.winfo_reqwidth())
            top.geometry("+%d+%d" % (max(r.left, r.right - w - int(40 * self.px)), r.top + int(120 * self.px)))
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
        """Loading, failures, and what the keys changed."""
        if self.poll_job is not None:
            self.top.after_cancel(self.poll_job)
            self.poll_job = None
        if self.visible():
            self.follow_theme()
            self.refresh()
            self.poll_job = self.top.after(100 if self.app.animated() and self.app.model.playing else 300, self.poll)

    @staticmethod
    def state(y):
        if y.error:
            return "can't be shown"
        if y.blank():
            return "empty"
        if y.dl_busy:
            return "downloading"
        if not y.slide_ready:
            return "loading…"
        if y.mode == "model" and y.model is not None and y.model.model.animation is not None:
            return "animated" if y.model.playing else "animation paused"
        kind = "3D model" if y.mode == "model" else "live" if y.live else "picture" if y.video is None else \
            "video" if y.playing else "paused"
        return kind + (", sound" if y.sounds() else "")

    def refresh(self):
        app = self.app
        rows = [(str(y.id), ("☑  " if y.visible else "☐  ") + app.layer_title(y), self.state(y),
                 ", ".join(t for t, on in (("linked", y.linked), ("locked", y.locked)) if on), "%d%%" % round(y.opacity * 100))
                for y in reversed(app.layers)]
        if rows != self.shown:
            if [r[0] for r in rows] != [r[0] for r in self.shown or ()]:
                self.tree.delete(*self.tree.get_children())
                for r in rows:
                    self.tree.insert("", "end", iid=r[0])
            for id_, text, *values in rows:
                self.tree.item(id_, text=text, values=values)
            self.shown = rows
        y = app.active
        if self.tree.selection() != (str(y.id),):
            self.tree.selection_set(str(y.id))
            self.tree.focus(str(y.id))
            self.tree.see(str(y.id))
        for var, value in ((self.eye, y.visible), (self.sound, not y.muted), (self.linked, y.linked), (self.locked, y.locked)):
            if var.get() != value:
                var.set(value)
        if self.slider_for != (y.id, round(y.opacity * 100)):
            if self.slider is not None:
                self.slider.destroy()
            self.slider_for = y.id, round(y.opacity * 100)
            self.slider = self.tips.add(self.ui.slider(self.holder, 0, 100, 5, y.opacity * 100, self.fade), "opacity")
            self.slider.pack(fill="x")
            self.percent.configure(text="%d%%" % round(y.opacity * 100))
        if self.sizer_for != (y.id, round(y.size * 100)):
            if self.sizer is not None:
                self.sizer.destroy()
            self.sizer_for = y.id, round(y.size * 100)
            self.sizer = self.tips.add(self.ui.slider(self.size_holder, 10, 200, 5, y.size * 100, self.resize), "size")
            self.sizer.pack(fill="x")
            self.size_text.configure(text="%d%%" % round(y.size * 100))
        now = self.lift_now(y)
        if self.lifter_for != now:
            if self.lifter is not None:
                self.lifter.destroy()
            self.lifter_for = now
            most = 200 if y.grounded else 100
            self.lifter = self.tips.add(self.ui.slider(self.lift_holder, -most, most, 5, min(most, max(-most, now[2])), self.lift), "lift")
            self.lifter.pack(fill="x")
            self.lift_name.configure(text="Height" if y.grounded else "Depth")
            self.lift_text.configure(text="%+d" % now[2] if now[2] else "0")
        for i, (v, t) in enumerate(zip(app.layer_angles(), self.turners)):
            most = 90 if i == 1 else 180
            if t[3] != (y.id, round(v)):
                if t[2] is not None:
                    t[2].destroy()
                t[2] = self.tips.add(self.ui.slider(t[0], -most, most, 5, min(most, max(-most, round(v))), lambda v, i=i: self.wind(i, v)),
                                     ("yaw", "tilt", "lean")[i])
                t[2].configure(width=1)  # as wide as there is room
                t[2].pack(fill="x", expand=True)
                t[1].configure(text="%d°" % round(v))
                t[3] = y.id, round(v)
        self.refresh_animation()
        n = len(app.layers)
        full = "There are %d layers, which is the most. Remove one first." % layers.MAX if n >= layers.MAX and not y.blank() else ""
        lock = "This layer is locked." if y.locked and not y.blank() else ""
        many = len(app.together()) > 1
        for key, why in (("up", lock or ("" if app.can_move(y, 1) else "A linked layer is on top already." if many else "It is on top already.")),
                         ("down", lock or ("" if app.can_move(y, -1) else "A linked layer is at the bottom already." if many
                                           else "It is at the bottom already.")),
                         ("back", (lock or "It is at its place already.") if lock or not any(y.moved() for y in app.together()) else ""),
                         ("files", full), ("link", full),
                         ("new", full or ("The layer picked is empty: open something in it." if y.blank() else "")),
                         ("remove", lock or ("There is nothing open." if n == 1 and y.blank() else ""))):
            if self.tips.off_why.get(key) != why:
                self.tips.off_why[key] = why
                self.buttons[key].configure(state="disabled" if why else "normal", cursor="" if why else "hand2")

    def refresh_animation(self):
        """The Animation row: shown for an animated 3D model, its time following the animation."""
        app = self.app
        if not app.animated():
            if self.anim_row.winfo_manager():
                self.anim_row.grid_remove()
                self.timer_for = None
            return
        if not self.anim_row.winfo_manager():
            self.anim_row.grid()
        m = app.model
        a = m.model.animation
        name, length, _ = a.clips[m.clip]
        key = (app.active.id, m.clip, len(a.clips))
        if self.timer_for != key:
            if self.timer is not None:
                self.timer.destroy()
            self.timer_for = key
            self.timer = self.tips.add(self.ui.slider(self.time_holder, 0.0, length, 1 / 30.0, m.clip_t, self.seek), "a_time")
            self.timer.pack(fill="x")
            many = "" if len(a.clips) > 1 else "The file holds only this animation."
            for k in ("a_prev", "a_next"):
                if self.tips.off_why.get(k) != many:
                    self.tips.off_why[k] = many
                    self.buttons[k].configure(state="disabled" if many else "normal", cursor="" if many else "hand2")
        else:
            self.timer.put(m.clip_t)
        label = "Pause" if m.playing else "Play"
        if self.buttons["a_play"]["text"] != label:
            self.buttons["a_play"].configure(text=label)
        text = "%.1f / %.1f s" % (m.clip_t, length)
        if self.time_text["text"] != text:
            self.time_text.configure(text=text)
        title = name + (" (%d of %d)" % (m.clip + 1, len(a.clips)) if len(a.clips) > 1 else "")
        if self.anim_name["text"] != title:
            self.anim_name.configure(text=title)

    def seek(self, v):
        self.app.animation("seek", v)
        m = self.app.model
        self.time_text.configure(text="%.1f / %.1f s" % (m.clip_t, m.model.animation.clips[m.clip][1]))
        return m.clip_t

    # ---- changes ----
    def select(self):
        got = self.tree.selection()
        y = next((y for y in self.app.layers if got and str(y.id) == got[0]), None)
        if y is not None and y is not self.app.active:
            self.app.select_layer(y)

    def fade(self, v):
        y, v = self.app.active, int(round(v))
        if self.app.refuse():
            return y.opacity * 100
        y.opacity = v / 100.0
        self.app.sync()  # the linked ones at once
        self.slider_for = y.id, v
        self.percent.configure(text="%d%%" % v)
        self.refresh()
        return v

    def resize(self, v):
        y, v = self.app.active, int(round(v))
        if self.app.refuse():
            return y.size * 100
        self.app.size_layer(v / 100.0 / y.size)
        self.sizer_for = y.id, round(y.size * 100)
        self.size_text.configure(text="%d%%" % round(y.size * 100))
        self.refresh()
        return v

    @staticmethod
    def lift_now(y):
        return y.id, y.grounded, round((y.gy if y.grounded else y.z) * 100)

    def lift(self, v):
        y = self.app.active
        if self.app.refuse():
            return self.lift_now(y)[2]
        self.app.set_lift(v / 100.0, 0.04)
        self.lifter_for = now = self.lift_now(y)
        self.lift_text.configure(text="%+d" % now[2] if now[2] else "0")
        self.refresh()
        return now[2]

    def wind(self, i, v):
        app = self.app
        v = round(v / 45.0) * 45 if abs(v - round(v / 45.0) * 45) < 3 else int(round(v))
        app.set_angle(i, v)
        now = round(app.layer_angles()[i])
        self.turners[i][3] = app.active.id, now
        self.turners[i][1].configure(text="%d°" % now)
        self.refresh()
        return v if (v - now) % 360 == 0 else now

    def put_back(self):
        self.app.put_back()
        self.refresh()

    def eye_changed(self):
        self.app.active.visible = self.eye.get()
        self.app.sync()
        self.refresh()

    def toggle_link(self):
        self.app.switch_layer("link")
        self.refresh()

    def toggle_lock(self):
        self.app.switch_layer("lock")
        self.refresh()

    def toggle_eye(self):
        self.app.switch_layer("show")
        self.refresh()
        return "break"

    def sound_changed(self):
        if self.sound.get() == self.app.muted:
            self.app.toggle_mute()
        self.refresh()

    def move(self, d):
        self.app.move_layer(self.app.active, d)
        self.refresh()

    def remove(self):
        if len(self.app.layers) > 1 or not self.app.active.blank():
            self.app.remove_layer(self.app.active)
            self.refresh()

    def add_files(self):
        self.panels.add_layer_files(self.top)
        self.refresh()

    def add_link(self):
        text = self.link.get().strip().strip('"')
        if text and not self.app.open_layers([text]):
            self.link.set("")
        self.refresh()
