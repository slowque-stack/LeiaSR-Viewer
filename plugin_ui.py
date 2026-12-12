"""
The Plugins window (J): which plugins are on, in which order, and their settings. One of the
viewer's tkinter windows, see panels.py. A change shows in the picture a moment after it is made.
It has the toolbar's colours, dark or light as Windows is set; Look makes its controls.
"""

import ctypes
import ctypes.wintypes as wt
import os
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import panels as pn
import plugin_host
import toolbar

user32 = ctypes.WinDLL("user32", use_last_error=True)
WARNING = ("%s%s\n\nA plugin is a program. Once it is on, it can do anything on this PC that you can. Turn on only plugins "
           "from people you trust.\n\nIts files are in:\n%s\n\nTurn it on?")


class Look:
    """The window's controls in the colours of the toolbar and the bottom bar. ttk's own follow the light Windows theme
    whatever the viewer's is."""

    def __init__(self, theme, px):
        self.theme, self.px = theme, px
        rgb = ["#%02x%02x%02x" % tuple(c) for c in toolbar.COLORS.get(theme, toolbar.COLORS["dark"])]
        self.bg, self.btn, self.btn_hi, self.on, self.fg, self.off, self.accent = rgb
        _, self.field, _, _, self.on_fg, self.track, self.played, self.dim = pn.BAR_COLORS.get(theme, pn.BAR_COLORS["dark"])
        self.bad = "#ff8a80" if theme == "dark" else "#b00020"

    def frame(self, box):
        return tk.Frame(box, bg=self.bg)

    def label(self, box, text="", color=None, **kw):
        return tk.Label(box, text=text, bg=self.bg, fg=color or self.fg, padx=0, **kw)

    def button(self, box, text, command, **kw):
        b = tk.Button(box, text=text, command=command, relief="flat", bd=0, padx=int(10 * self.px), pady=int(4 * self.px),
                      bg=self.btn, fg=self.fg, activebackground=self.btn_hi, activeforeground=self.fg, cursor="hand2",
                      highlightthickness=1, highlightbackground=self.track, highlightcolor=self.accent, **kw)
        b.bind("<Enter>", lambda e: b.configure(bg=self.btn_hi))
        b.bind("<Leave>", lambda e: b.configure(bg=self.btn))
        return b

    def entry(self, box, var):
        return tk.Entry(box, textvariable=var, relief="flat", bd=int(4 * self.px), bg=self.field, fg=self.fg,
                        insertbackground=self.fg, selectbackground=self.on, selectforeground=self.on_fg,
                        highlightthickness=1, highlightbackground=self.track, highlightcolor=self.accent)

    def check(self, box, text, var, command, enabled=True):
        """A tick box; its variable can be set from elsewhere."""
        f = tk.Frame(box, bg=self.bg, takefocus=enabled, highlightthickness=1, highlightbackground=self.bg,
                     highlightcolor=self.accent, cursor="hand2" if enabled else "")
        mark = tk.Label(f, font=("Segoe Fluent Icons", 13), bg=self.bg)
        mark.pack(side="left")
        words = tk.Label(f, text=text, bg=self.bg, fg=self.fg if enabled else self.off, padx=int(6 * self.px))
        words.pack(side="left")

        def draw(*_):
            if mark.winfo_exists():
                mark.configure(text="\uE73A" if var.get() else "\uE739",
                               fg=self.off if not enabled else self.accent if var.get() else self.dim)

        def press(e):
            var.set(not var.get())
            command()
            return "break"
        var.trace_add("write", draw)
        draw()
        if enabled:
            for w in (f, mark, words):
                w.bind("<ButtonRelease-1>", press)
            f.bind("<space>", press)
        return f

    def choice(self, box, var, choices, command):
        b = tk.Menubutton(box, textvariable=var, relief="flat", bd=0, anchor="w", width=max(map(len, choices)) + 4,
                          padx=int(10 * self.px), pady=int(5 * self.px), bg=self.btn, fg=self.fg, cursor="hand2",
                          activebackground=self.btn_hi, activeforeground=self.fg, indicatoron=False, takefocus=True,
                          highlightthickness=1, highlightbackground=self.track, highlightcolor=self.accent)
        arrow = tk.Label(b, text="\uE70D", font=("Segoe Fluent Icons", 8), bg=self.btn, fg=self.dim)
        arrow.place(relx=1.0, rely=0.5, x=-int(8 * self.px), anchor="e")
        menu = b["menu"] = tk.Menu(b, tearoff=False, bg=self.field, fg=self.fg, activebackground=self.on,
                                   activeforeground=self.on_fg, selectcolor=self.accent, relief="flat", bd=1)
        for c in choices:
            menu.add_radiobutton(label=c, variable=var, value=c, command=command)
        arrow.bind("<Button-1>", lambda e: menu.tk_popup(b.winfo_rootx(), b.winfo_rooty() + b.winfo_height()))
        return b

    def slider(self, box, low, high, step, value, command):
        """As the bottom bar's timeline. command(value) gets a wish and returns the value it made of it."""
        px, at = self.px, [value]
        c = tk.Canvas(box, height=int(24 * px), bg=self.bg, highlightthickness=1, highlightbackground=self.bg,
                      highlightcolor=self.accent, cursor="hand2", takefocus=True)
        r = int(7 * px)

        def draw(*_):
            c.delete("all")
            w, y = c.winfo_width(), c.winfo_height() // 2
            x = r + 2 + (at[0] - low) / (high - low) * (w - 2 * r - 4)
            c.create_line(r, y, w - r, y, width=int(4 * px), fill=self.track, capstyle="round")
            c.create_line(r, y, x, y, width=int(4 * px), fill=self.played, capstyle="round")
            c.create_oval(x - r, y - r, x + r, y + r, fill=self.played, outline="")

        def to(v):
            at[0] = command(min(high, max(low, v)))
            draw()

        def drag(e):
            c.focus_set()
            to(low + (e.x - r - 2) / max(1, c.winfo_width() - 2 * r - 4) * (high - low))
        c.bind("<Configure>", draw)
        c.bind("<ButtonPress-1>", drag)
        c.bind("<B1-Motion>", drag)
        for key, d in (("<Left>", -1), ("<Down>", -1), ("<Right>", 1), ("<Up>", 1)):
            c.bind(key, lambda e, d=d: to(at[0] + d * step))
        return c

    def tree(self, box, **kw):
        style, name = ttk.Style(box), "Plugins.Treeview"
        if "Plugins.field" not in style.element_names():  # the light theme's own can't change colour
            style.element_create("Plugins.field", "from", "clam", "Treeview.field")
        style.layout(name, [("Plugins.field", {"sticky": "nswe", "border": 1, "children": [
            ("Treeview.treearea", {"sticky": "nswe"})]})])
        style.configure(name, rowheight=int(30 * self.px), background=self.field, fieldbackground=self.field,
                        foreground=self.fg, bordercolor=self.track, lightcolor=self.field, darkcolor=self.field)
        style.map(name, background=[("selected", self.on)], foreground=[("selected", self.on_fg)])
        return ttk.Treeview(box, style=name, show="tree", selectmode="browse", **kw)


class PluginsWindow:
    def __init__(self, panels):
        self.panels, self.app = panels, panels.app
        self.mgr = panels.app.plugins
        self.cur = None       # the plugin whose settings are shown
        self.change_job = self.poll_job = None
        self.filling = False  # the widgets are being set, not used
        px = self.px = panels.px
        self.top = top = tk.Toplevel(panels._tk())
        top.title("Plugins - " + panels.name)
        top.protocol("WM_DELETE_WINDOW", self.hide)
        size = int(960 * px), int(500 * px)  # room for any plugin's settings, so that it doesn't grow off the screen
        top.minsize(*size)
        self.size = size
        self.on = tk.BooleanVar(top)
        top.bind("<Escape>", lambda e: self.hide())
        self.build()
        panels.own(top)
        self.title_bar()

    def title_bar(self):
        dark = ctypes.c_int(self.ui.theme == "dark")
        ctypes.windll.dwmapi.DwmSetWindowAttribute(wt.HWND(int(self.top.wm_frame(), 16)), 20, ctypes.byref(dark), 4)

    def build(self):
        """All of the window, in the viewer's theme. Again when Windows changes it."""
        top, px = self.top, self.px
        for w in top.winfo_children():
            w.destroy()
        self.msg = None  # where a failure is told; made by details()
        ui = self.ui = Look(self.app.theme, px)
        top.configure(bg=ui.bg)
        f = ui.frame(top)
        f.pack(fill="both", expand=True, padx=int(14 * px), pady=int(12 * px))
        f.columnconfigure(1, weight=1)
        f.rowconfigure(1, weight=1)
        ui.check(f, "Use plugins  (W, to compare with and without)", self.on, self.switch).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, int(8 * px)))

        left = ui.frame(f)
        left.grid(row=1, column=0, sticky="nsew", padx=(0, int(14 * px)))
        left.rowconfigure(1, weight=1)
        ui.label(left, "They run from top to bottom", ui.dim).grid(row=0, column=0, sticky="w", pady=(0, int(4 * px)))
        self.tree = ui.tree(left, columns=("state",), height=9)
        self.tree.column("#0", width=int(280 * px))
        self.tree.column("state", width=int(90 * px))
        self.tree.grid(row=1, column=0, sticky="nsew")
        self.tree.bind("<<TreeviewSelect>>", lambda e: self.select())
        self.tree.bind("<Double-1>", lambda e: self.toggle())
        self.tree.bind("<space>", lambda e: self.toggle())
        b = ui.frame(left)
        b.grid(row=2, column=0, sticky="w", pady=(int(8 * px), 0))
        for i, (text, cmd) in enumerate((("Move up", lambda: self.move(-1)), ("Move down", lambda: self.move(1)),
                                         ("Look again", self.rescan), ("Install…", self.install),
                                         ("Open folder", self.open_folder))):
            ui.button(b, text, cmd, width=10).grid(row=i // 3, column=i % 3, padx=(0, int(4 * px)),
                                                                 pady=(0, int(4 * px)))

        self.right = ui.frame(f)
        self.right.grid(row=1, column=1, sticky="nsew")
        self.right.columnconfigure(1, weight=1)
        self.fill()

    # ---- showing ----
    def visible(self):
        return bool(self.top.winfo_viewable())

    def follow_theme(self):
        if self.ui.theme != self.app.theme:
            self.flush()
            self.build()
            self.title_bar()

    def show(self):
        self.follow_theme()
        self.refresh()
        top = self.top
        top.deiconify()
        top.update_idletasks()
        if not getattr(self, "placed", False):  # at the right of the 3D window, to leave the picture in sight
            self.placed = True
            r = wt.RECT()
            user32.GetWindowRect(self.app.hwnd, ctypes.byref(r))
            w, h = max(self.size[0], top.winfo_reqwidth()), max(self.size[1], top.winfo_reqheight())
            top.geometry("+%d+%d" % (max(r.left, r.right - w - int(40 * self.px)),
                                     r.top + max((r.bottom - r.top - h) // 2, 0)))
        top.lift()
        top.focus_force()
        self.poll()

    def hide(self):
        self.flush()
        self.top.withdraw()

    def poll(self):
        """Times and failures come from the threads that do the work."""
        if self.poll_job is not None:
            self.top.after_cancel(self.poll_job)
            self.poll_job = None
        if self.visible():
            self.follow_theme()
            self.states()
            self.poll_job = self.top.after(500, self.poll)

    def fill(self):
        self.tree.delete(*self.tree.get_children())
        for p in self.mgr.plugins:
            self.tree.insert("", "end", iid=p.id, text=p.name)
        if self.cur not in self.mgr.plugins:
            self.cur = self.mgr.plugins[0] if self.mgr.plugins else None
        self.refresh()
        if self.cur:
            self.tree.selection_set(self.cur.id)
        self.details()

    def refresh(self):
        self.on.set(self.mgr.on)
        self.states()

    def states(self):
        for p in self.mgr.plugins:
            on = self.mgr.enabled(p)
            state = "can't run" if p.broken else "" if not on else "left out" if p.out else "failed" if p.error else \
                "%.0f ms" % p.ms if p.ms is not None else "on"
            self.tree.item(p.id, text=("☑  " if on else "☐  ") + p.name, values=(state,))
        if self.cur and self.msg is not None:
            self.msg.configure(text=self.cur.broken or self.cur.error)

    # ---- the plugin picked -------------------------------------------------------------------------
    def select(self):
        got = self.tree.selection()
        p = next((p for p in self.mgr.plugins if got and p.id == got[0]), None)
        if p is not None and p is not self.cur:
            self.flush()
            self.cur = p
            self.details()

    def details(self):
        px, box, ui = self.px, self.right, self.ui
        for w in box.winfo_children():
            w.destroy()
        p = self.cur
        wrap = dict(wraplength=int(430 * px), justify="left")
        if p is None:
            self.msg = ui.label(box)
            ui.label(box, "No plugins yet. Install… adds one from a .zip file. Or put its folder in the plugins folder "
                                "(Open folder), then press Look again.", **wrap).grid(sticky="w")
            return
        m = p.manifest
        self.filling = True
        ui.label(box, p.name, font=("Segoe UI", 13, "bold")).grid(row=0, column=0, columnspan=3, sticky="w")
        who = "  ·  ".join(t for t in (m["version"], m["author"], "runs in its own process" if p.process() else "") if t)
        ui.label(box, who, color=ui.dim).grid(row=1, column=0, columnspan=3, sticky="w")
        ui.label(box, m["description"], **wrap).grid(row=2, column=0, columnspan=3, sticky="w", pady=int(6 * px))
        self.msg = ui.label(box, color=ui.bad, **wrap)
        self.msg.grid(row=3, column=0, columnspan=3, sticky="w")
        self.enabled = tk.BooleanVar(value=self.mgr.enabled(p))
        self.video = tk.BooleanVar(value=self.mgr.for_video(p))
        ui.check(box, "On", self.enabled, self.toggle, not p.broken).grid(row=4, column=0, sticky="w", pady=int(4 * px))
        ui.check(box, "For videos, cameras and streams too", self.video, self.video_changed).grid(row=4, column=1, columnspan=2, sticky="w")
        row = 5
        if p.process():
            self.python = tk.StringVar(value=self.mgr.python(p))
            self.file_row(row, "Python", self.python, "python.exe", self.python_changed)
            row += 1
            if m["needs"]:
                ui.label(box, "It needs %s." % m["needs"], color=ui.dim, **wrap).grid(
                    row=row, column=1, columnspan=2, sticky="w")
                row += 1
        values = self.mgr.params(p)
        for q in m["params"]:
            self.param(row, q, values[q["key"]])
            row += 1
            if q["help"]:
                ui.label(box, q["help"], color=ui.dim, **wrap).grid(row=row, column=1, columnspan=2, sticky="w")
                row += 1
        if m["params"]:
            ui.button(box, "Defaults", self.defaults, width=10).grid(row=row, column=1, sticky="w", pady=int(10 * px))
        self.filling = False
        self.states()

    def param(self, row, q, value):
        box, px, ui, key, kind = self.right, self.px, self.ui, q["key"], q["type"]
        pad = dict(pady=int(4 * px))
        if kind == "bool":
            v = tk.BooleanVar(value=value)
            ui.check(box, q["label"], v, lambda: self.set(key, v.get())).grid(
                row=row, column=1, columnspan=2, sticky="w", **pad)
            return
        if kind == "file":
            v = tk.StringVar(value=value)
            self.file_row(row, q["label"], v, q["filter"], lambda: self.set(key, v.get().strip().strip('"')))
            return
        ui.label(box, q["label"]).grid(row=row, column=0, sticky="w", padx=(0, int(10 * px)), **pad)
        if kind == "choice":
            v = tk.StringVar(value=value)
            w = ui.choice(box, v, q["choices"], lambda: self.set(key, v.get()))
            w.grid(row=row, column=1, columnspan=2, sticky="w", **pad)
        elif kind == "text":
            v = tk.StringVar(value=value)
            w = ui.entry(box, v)
            for ev in ("<Return>", "<FocusOut>"):
                w.bind(ev, lambda e: self.set(key, v.get()))
            w.grid(row=row, column=1, columnspan=2, sticky="ew", **pad)
        else:
            digits = 0 if kind == "int" else max(0, min(4, len(("%.4f" % q["step"]).rstrip("0").split(".")[1])))
            shown = ui.label(box, "%.*f" % (digits, value), width=7)

            def moved(x):
                x = q["min"] + round((x - q["min"]) / q["step"]) * q["step"]
                x = plugin_host.clean(q, x, q["default"])
                shown.configure(text="%.*f" % (digits, x))
                self.set(key, x)
                return x
            w = ui.slider(box, q["min"], q["max"], q["step"], value, moved)
            w.grid(row=row, column=1, sticky="ew", **pad)
            shown.grid(row=row, column=2, sticky="e", padx=(int(8 * px), 0))

    def file_row(self, row, label, var, pattern, changed):
        box, px, ui = self.right, self.px, self.ui
        ui.label(box, label).grid(row=row, column=0, sticky="w", padx=(0, int(10 * px)), pady=int(4 * px))
        e = ui.entry(box, var)
        e.grid(row=row, column=1, sticky="ew")
        for ev in ("<Return>", "<FocusOut>"):
            e.bind(ev, lambda _: changed())

        def browse():
            path = self.panels.modal(filedialog.askopenfilename, parent=self.top, title=label,
                                     initialdir=os.path.dirname(var.get()) or None,
                                     filetypes=[(label, pattern), ("All files", "*.*")])
            if path:
                var.set(os.path.normpath(path))
                changed()
        ui.button(box, "Browse…", browse).grid(row=row, column=2, padx=(int(8 * px), 0))

    # ---- changes ---------------------------------------------------------------------------------------
    def set(self, key, value):
        p = self.cur
        if self.filling or value == self.mgr.params(p)[key]:
            return
        self.mgr.set_param(p, key, value)
        if self.mgr.enabled(p):
            self.soon()

    def soon(self):
        """A slider sends many values on its way: show the one it stops at."""
        if self.change_job is not None:
            self.top.after_cancel(self.change_job)
        self.change_job = self.top.after(350, self.flush)

    def flush(self):
        if self.change_job is not None:
            self.top.after_cancel(self.change_job)
            self.change_job = None
            self.app.plugins_changed()

    def now(self):
        self.soon()
        self.flush()

    def switch(self):
        self.app.set_plugins(self.on.get())

    def toggle(self):
        p = self.cur
        if p is None or p.broken:
            return "break"
        on = not self.mgr.enabled(p)
        if on and self.mgr.item(p).get("allowed") is not True:
            by = " by %s" % p.manifest["author"] if p.manifest["author"] else ""
            if not self.panels.modal(messagebox.askyesno, "Plugins", WARNING % (p.name, by, p.folder), parent=self.top,
                                     icon="warning", default="no"):
                self.enabled.set(False)
                return "break"
            self.mgr.item(p)["allowed"] = True
        self.mgr.enable(p, on)
        self.enabled.set(on)
        self.states()
        self.now()
        return "break"

    def video_changed(self):
        self.mgr.item(self.cur)["video"] = self.video.get()
        self.mgr.retry(self.cur)
        self.now()

    def python_changed(self):
        path = self.python.get().strip().strip('"')
        if path != self.mgr.python(self.cur):
            self.mgr.item(self.cur)["python"] = path
            self.mgr.retry(self.cur)
            self.now()

    def defaults(self):
        self.mgr.item(self.cur)["params"] = {}
        self.mgr.retry(self.cur)
        self.details()
        self.now()

    def move(self, d):
        if self.cur is not None:
            self.mgr.move(self.cur, d)
            self.tree.move(self.cur.id, "", self.mgr.plugins.index(self.cur))
            self.now()

    def rescan(self):
        self.flush()
        self.mgr.scan()
        for p in self.mgr.plugins:
            self.mgr.retry(p)
        self.fill()
        self.now()

    def open_folder(self):
        try:
            os.makedirs(self.mgr.user_dir, exist_ok=True)
            os.startfile(self.mgr.user_dir)
        except OSError as e:
            self.app.show_note("can't open the plugins folder: %s" % e)

    def install(self):
        path = self.panels.modal(filedialog.askopenfilename, parent=self.top, title="Install a plugin",
                                 filetypes=[("Plugins (.zip)", "*.zip")])
        if not path:
            return
        try:
            try:
                p = self.mgr.install(path)
            except plugin_host.Exists as e:
                if not self.panels.modal(messagebox.askyesno, "Plugins", "The plugin \"%s\" is installed already. Replace it?" % e,
                                         parent=self.top):
                    return
                p = self.mgr.install(path, replace=True)
        except plugin_host.BadPlugin as e:
            self.panels.modal(messagebox.showerror, "Plugins", "Can't install this plugin: %s" % e, parent=self.top)
            return
        self.cur = p
        self.fill()
        self.now()
