"""
The Plugins window (J): which plugins are on, in which order, and their settings. One of the
viewer's tkinter windows, see panels.py. Changes to a plugin wait for Proceed, which also runs the action picked:
nothing slow starts by itself while it is set up.
It has the toolbar's colours, dark or light as Windows is set; Look makes its controls.
"""

import ctypes
import ctypes.wintypes as wt
import os
import threading
import time
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

import dialogs
import panels as pn
import plugin_host
import theme
import toolbar

user32 = ctypes.WinDLL("user32", use_last_error=True)
WARNING = ("%s%s\n\nA plugin is a program. Once it is on, it can do anything on this PC that you can. Turn on only plugins "
           "from people you trust.\n\nIts files are in:\n%s\n\nTurn it on?")


class Look:
    """The window's controls in the colours of the toolbar and the bottom bar. ttk's own follow the light Windows theme
    whatever the viewer's is."""

    def __init__(self, name, px):
        self.__dict__.update(vars(theme.Colors(name)))
        self.px = px
        self.skip = lambda: False  # asked when a tick box is let go: True leaves it as it is

    def frame(self, box):
        return tk.Frame(box, bg=self.bg)

    def label(self, box, text="", color=None, **kw):
        return tk.Label(box, text=text, bg=self.bg, fg=color or self.fg, padx=0, **kw)

    def button(self, box, text, command, **kw):
        b = tk.Button(box, text=text, command=command, relief="flat", bd=0, disabledforeground=self.off, padx=int(10 * self.px), pady=int(4 * self.px),
                      bg=self.btn, fg=self.fg, activebackground=self.btn_hi, activeforeground=self.fg, cursor="hand2",
                      highlightthickness=1, highlightbackground=self.track, highlightcolor=self.accent, **kw)
        b.bind("<Enter>", lambda e: b.configure(bg=self.btn_hi if str(b["state"]) != "disabled" else self.btn))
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
            if self.skip():
                return "break"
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

    def choice(self, box, var, choices, command, own):
        """A button with the choice on it, that opens the list. Not a tk.Menu: the 3D would stand still while it is open."""
        b = self.button(box, "", lambda: pop(), textvariable=var, anchor="w", width=max(map(len, choices)) + 4)
        arrow = tk.Label(b, text="\uE70D", font=("Segoe Fluent Icons", 8), bg=self.btn, fg=self.dim)
        arrow.place(relx=1.0, rely=0.5, x=-int(8 * self.px), anchor="e")
        arrow.bind("<ButtonRelease-1>", lambda e: b.invoke())
        b.list = None

        def close(back=True):
            if b.list is not None:
                top, b.list = b.list, None
                top.destroy()
                if back:
                    b.focus_set()

        def take(c):
            close()
            if c != var.get():
                var.set(c)
                command()

        def pop():
            if b.list is not None:
                return close()
            top = b.list = tk.Toplevel(b, bg=self.track)
            top.withdraw()
            top.overrideredirect(True)
            rows = [tk.Label(top, text=c, anchor="w", padx=int(10 * self.px), pady=int(5 * self.px), cursor="hand2")
                    for c in choices]
            at = [choices.index(var.get()) if var.get() in choices else 0]

            def mark(i):
                at[0] = i % len(rows)
                for k, r in enumerate(rows):
                    r.configure(bg=self.on if k == at[0] else self.field, fg=self.on_fg if k == at[0] else self.fg)
            for i, r in enumerate(rows):
                r.pack(fill="x", padx=1, pady=(1 if i == 0 else 0, 1 if i == len(rows) - 1 else 0))
                r.bind("<Enter>", lambda e, i=i: mark(i))
                r.bind("<ButtonRelease-1>", lambda e, i=i: take(choices[i]))
            mark(at[0])
            for key, d in (("<Up>", -1), ("<Down>", 1)):
                top.bind(key, lambda e, d=d: mark(at[0] + d))
            for key in ("<Return>", "<space>"):
                top.bind(key, lambda e: take(choices[at[0]]))
            top.bind("<Escape>", lambda e: close())
            top.bind("<FocusOut>", lambda e: top.after(1, lambda: close(False)) if b.list is top else None)
            top.update_idletasks()
            top.geometry("%dx%d+%d+%d" % (max(b.winfo_width(), top.winfo_reqwidth()), top.winfo_reqheight(),
                                          b.winfo_rootx(), b.winfo_rooty() + b.winfo_height()))
            top.deiconify()
            own(top)
            top.lift()
            top.focus_force()
        return b

    def pick(self, box, var, options, command, own):
        """As choice, for long lists: it scrolls, and typing the first letters finds a row. options(): [(value, what the list
        says)], or None while they are still being looked for. b.relabel() shows the value's words once they are known."""
        shown = tk.StringVar()
        b = self.button(box, "", lambda: pop(), textvariable=shown, anchor="w", width=44)
        arrow = tk.Label(b, text="\uE70D", font=("Segoe Fluent Icons", 8), bg=self.btn, fg=self.dim)
        arrow.place(relx=1.0, rely=0.5, x=-int(8 * self.px), anchor="e")
        arrow.bind("<ButtonRelease-1>", lambda e: b.invoke())
        b.list = None

        def rows():
            """The options, with the value now set among them also when it is not one (a voice that is gone, say)."""
            o = list(options() or [])
            return o if any(v == var.get() for v, _ in o) else [(var.get(), var.get() or "…")] + o

        def relabel():
            if b.winfo_exists():
                shown.set(next(t for v, t in rows() if v == var.get()))
        b.relabel = relabel
        relabel()

        def close(back=True):
            if b.list is not None:
                top, b.list = b.list, None
                top.destroy()
                if back:
                    b.focus_set()

        def pop():
            if b.list is not None:
                return close()
            all_rows = rows()
            top = b.list = tk.Toplevel(b, bg=self.track)
            top.withdraw()
            top.overrideredirect(True)
            inner = tk.Frame(top, bg=self.field)
            inner.pack(side="left", fill="both", expand=True, padx=1, pady=1)
            lb = tk.Listbox(inner, height=min(14, len(all_rows)), width=max(len(t) for _, t in all_rows) + 2, bg=self.field,
                            fg=self.fg, selectbackground=self.on, selectforeground=self.on_fg, activestyle="none",
                            relief="flat", bd=0, highlightthickness=0, exportselection=False, cursor="hand2")
            lb.pack(side="left", fill="both", expand=True, padx=(int(8 * self.px), 0))
            if len(all_rows) > 14:
                bar = self.scrollbar(top, lb.yview)
                bar.pack(side="right", fill="y", padx=(0, 1), pady=1)
                lb.configure(yscrollcommand=bar.set)
            lb.insert("end", *[t for _, t in all_rows])
            typed = ["", 0.0]

            def mark(i):
                i = min(len(all_rows) - 1, max(0, i))
                lb.selection_clear(0, "end")
                lb.selection_set(i)
                lb.see(i)

            def take(e=None):
                at = lb.curselection()
                value = all_rows[at[0]][0] if at else var.get()
                close()
                if value != var.get():
                    var.set(value)
                    relabel()
                    command()
                return "break"

            def move(d):
                mark((lb.curselection() or (0,))[0] + d)
                return "break"

            def find(e):
                if not e.char or not e.char.isprintable():
                    return None
                now = time.perf_counter()
                typed[0] = (typed[0] if now - typed[1] < 1.0 else "") + e.char.lower()
                typed[1] = now
                i = next((i for i, (_, t) in enumerate(all_rows) if t.lower().startswith(typed[0])), None)
                if i is None:
                    i = next((i for i, (_, t) in enumerate(all_rows) if typed[0] in t.lower()), None)
                if i is not None:
                    mark(i)
                return "break"
            mark(next(i for i, (v, _) in enumerate(all_rows) if v == var.get()))
            lb.bind("<ButtonRelease-1>", take)
            lb.bind("<Motion>", lambda e: (lb.selection_clear(0, "end"), lb.selection_set(lb.nearest(e.y))))
            lb.bind("<MouseWheel>", lambda e: (lb.yview_scroll(int(-e.delta / 120) * 3, "units"), "break")[1])
            lb.bind("<Key>", find)
            for key, d in (("<Up>", -1), ("<Down>", 1), ("<Prior>", -13), ("<Next>", 13), ("<Home>", -9999), ("<End>", 9999)):
                lb.bind(key, lambda e, d=d: move(d))
            lb.bind("<Return>", take)
            lb.bind("<Escape>", lambda e: (close(), "break")[1])

            def left():  # to the scroll bar is not away
                if b.list is top and top.focus_get() is None:
                    close(False)
            lb.bind("<FocusOut>", lambda e: top.after(50, left))
            top.update_idletasks()
            w, h = max(b.winfo_width(), top.winfo_reqwidth()), top.winfo_reqheight()
            y = b.winfo_rooty() + b.winfo_height()
            if y + h > b.winfo_screenheight() - int(48 * self.px) and b.winfo_rooty() > h:
                y = b.winfo_rooty() - h  # no room under it
            top.geometry("%dx%d+%d+%d" % (w, h, b.winfo_rootx(), y))
            top.deiconify()
            own(top)
            top.lift()
            lb.focus_force()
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

        def put(v):  # moved from elsewhere, without command
            at[0] = min(high, max(low, v))
            draw()
        c.put = put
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

    def scrollbar(self, box, command):
        """An upright scroll bar with no arrows, in the window's colours, like tree() made from clam's parts."""
        style, name = ttk.Style(box), "Plugins.Vertical.TScrollbar"
        if "Plugins.trough" not in style.element_names():
            style.element_create("Plugins.trough", "from", "clam", "trough")
            style.element_create("Plugins.thumb", "from", "clam", "thumb")
        style.layout(name, [("Plugins.trough", {"sticky": "ns", "children": [("Plugins.thumb", {"expand": 1, "sticky": "nswe"})]})])
        style.configure(name, troughcolor=self.bg, background=self.track, bordercolor=self.bg, lightcolor=self.track,
                        darkcolor=self.track, arrowsize=int(10 * self.px), gripcount=0)
        style.map(name, background=[("pressed", self.accent), ("active", self.dim)],
                  lightcolor=[("pressed", self.accent), ("active", self.dim)], darkcolor=[("pressed", self.accent), ("active", self.dim)])
        return ttk.Scrollbar(box, orient="vertical", style=name, command=command)


TIPS = {  # title, text, key
    "up": ("Move up", "Run the plugin picked in the list earlier. The order matters: each gets the picture that the one above "
           "it made.", ""),
    "down": ("Move down", "Run the plugin picked in the list later. The order matters: each gets the picture that the one above "
             "it made.", ""),
    "rescan": ("Look again", "Read the plugins folder again, after you put a plugin there or changed one. Plugins that failed "
               "are tried again.", ""),
    "install": ("Install", "Add a plugin from a .zip file. It starts switched off.", ""),
    "folder": ("Open folder", "Show the folder your plugins are in. Put a plugin's folder there, then press Look again.", ""),
    "uninstall": ("Uninstall", "Remove the plugin picked in the list, with its settings. Its files go to the Recycle Bin.",
                  "Delete in the list"),
    "video": ("For videos too", "Run it for videos, cameras and streams as well as photos. Switch it off for a plugin that is too "
              "slow to keep up.", ""),
    "browse": ("Browse", "Pick the file.", ""),
    "defaults": ("Defaults", "Put all settings of this plugin back to how it came. Proceed uses them.", ""),
    "proceed": ("Proceed", "Use the changes made here, and run the action picked. Until you press it, the picture and the "
                "plugin stay as they were.", "Ctrl+Enter"),
    "close": ("Close", "Close this window. Changes that wait for Proceed are asked about first.", "Esc"),
}


class Tips:
    """The toolbar's help bubbles, for a window's controls: rest the mouse on one, or hold a finger on it.
    texts: {key: (title, text, keyboard key)}; name: the bubble's window class, one for each window."""

    def __init__(self, win, texts=TIPS, name="LeiaSRViewerPluginsBubble"):
        self.texts = texts
        self.win, self.app, self.top = win, win.app, win.top
        self.bubble = toolbar.Bubble(self)
        self.bubble.create(win.app.hwnd, name)
        self.at = self.job = None
        self.off_why = {}  # key: why that control can't be used now
        self.held = False  # a finger held on it: it asked for the bubble, not for the action

    def add(self, widget, key):
        for w in (widget, *widget.winfo_children()):
            toolbar.disable_press_and_hold(w.winfo_id())
            w.bind("<Enter>", lambda e: self.enter(widget, key), add="+")
            w.bind("<Leave>", lambda e: self.later(60, self.off), add="+")
            w.bind("<ButtonPress-1>", lambda e: self.press(widget, key), add="+")
        return widget

    def later(self, ms, fn):
        if self.job is not None:
            self.top.after_cancel(self.job)
        self.job = self.top.after(ms, fn)

    def enter(self, widget, key):
        if self.at is widget:  # from one part of it to another
            if self.job is not None:
                self.top.after_cancel(self.job)
                self.job = None
            return
        self.off()
        self.later(toolbar.TIP_DELAY_MS, lambda: self.show(widget, key, False))

    def press(self, widget, key):
        self.off()
        self.held = False
        if toolbar.from_touch():
            self.later(toolbar.TIP_DELAY_MS, lambda: self.show(widget, key, True))

    def show(self, widget, key, held):
        self.job = None
        if widget.winfo_exists() and widget.winfo_viewable():
            self.at, self.held = widget, held
            s = self.app.toolbar.scale()
            tip = toolbar.Tip(self.texts[key])
            tip.why_off = self.off_why.get(key)
            tip.enabled = lambda: not tip.why_off
            self.bubble.show(tip, (widget.winfo_rootx() + widget.winfo_width() // 2,
                             widget.winfo_rooty() - int((24 if held else 6) * s)), s, self.app.theme, above=True)

    def off(self):
        if self.job is not None:
            self.top.after_cancel(self.job)
            self.job = None
        self.at = None
        self.bubble.hide()

    def was_held(self):
        held, self.held = self.held, False
        self.off()
        return held

    def wrap(self, command):
        """A button's command, unless a finger was held on it."""
        return lambda: None if self.was_held() else command()


class PluginsWindow:
    def __init__(self, panels):
        self.panels, self.app = panels, panels.app
        self.mgr = panels.app.plugins
        self.cur = None       # the plugin whose settings are shown
        self.draft = None     # its settings as set here, used on Proceed: {"enabled", "video", "params", "python"}
        self.base = None      # the same as they are in use
        self.lists = {}       # what "choices_from" found: {name: [(value, words)]}
        self.armed = None     # the key of the action Proceed runs
        self.proceed_b = self.hint = None
        self.change_job = self.poll_job = None
        self.filling = False  # the widgets are being set, not used
        px = self.px = panels.px
        self.top = top = tk.Toplevel(panels._tk())
        top.title("Plugins - " + panels.name)
        top.protocol("WM_DELETE_WINDOW", self.hide)
        size = int(960 * px), int(500 * px)  # room for any plugin's settings, so that it doesn't grow off the screen
        top.minsize(*size)
        self.size = size
        top.bind("<Escape>", lambda e: self.hide())
        top.bind("<Control-Return>", lambda e: self.proceed())
        self.tips = Tips(self)
        self.build()
        panels.own(top)
        self.title_bar()

    def title_bar(self):
        theme.title_bar(int(self.top.wm_frame(), 16), self.ui.theme)

    def build(self):
        """All of the window, in the viewer's theme. Again when Windows changes it."""
        top, px = self.top, self.px
        self.tips.off()
        for w in top.winfo_children():
            w.destroy()
        self.msg = None  # where a failure is told; made by details()
        ui = self.ui = Look(self.app.theme, px)
        ui.skip = self.tips.was_held
        top.configure(bg=ui.bg)
        f = ui.frame(top)
        f.pack(fill="both", expand=True, padx=int(14 * px), pady=int(12 * px))
        f.columnconfigure(1, weight=1)
        f.rowconfigure(1, weight=1)

        left = ui.frame(f)
        left.grid(row=1, column=0, sticky="nsew", padx=(0, int(14 * px)))
        left.rowconfigure(1, weight=1)
        ui.label(left, "Tick one to turn it on. They run from top to bottom", ui.dim).grid(row=0, column=0, sticky="w", pady=(0, int(4 * px)))
        self.tree = ui.tree(left, columns=("state",), height=9)
        self.tree.column("#0", width=int(280 * px))
        self.tree.column("state", width=int(90 * px))
        self.tree.grid(row=1, column=0, sticky="nsew")
        self.tree.bind("<<TreeviewSelect>>", lambda e: self.select())
        self.tree.bind("<Button-1>", self.tick)
        self.tree.bind("<Double-1>", lambda e: self.tick(e) if self.on_mark(e) else self.pick(self.tree.identify_row(e.y)) and self.toggle())
        self.tree.bind("<space>", lambda e: self.toggle())
        self.tree.bind("<Delete>", lambda e: self.uninstall())
        b = ui.frame(left)
        b.grid(row=2, column=0, sticky="w", pady=(int(8 * px), 0))
        made = {}
        for i, (text, cmd, tip) in enumerate((("Move up", lambda: self.move(-1), "up"),
                                              ("Move down", lambda: self.move(1), "down"),
                                              ("Look again", self.rescan, "rescan"), ("Install…", self.install, "install"),
                                              ("Open folder", self.open_folder, "folder"),
                                              ("Uninstall…", self.uninstall, "uninstall"))):
            made[tip] = self.button(b, text, cmd, tip, width=10)
            made[tip].grid(row=i // 3, column=i % 3, padx=(0, int(4 * px)), pady=(0, int(4 * px)))
        self.uninstall_b = made["uninstall"]

        # the plugin's settings, which scroll when they are more than fit; Proceed stays below them, in sight
        holder = self.holder = ui.frame(f)
        holder.grid(row=1, column=1, sticky="nsew")
        holder.rowconfigure(0, weight=1)
        holder.columnconfigure(0, weight=1)
        self.canvas = c = tk.Canvas(holder, bg=ui.bg, highlightthickness=0, bd=0)
        c.grid(row=0, column=0, sticky="nsew")
        self.bar = ui.scrollbar(holder, c.yview)
        self.bar.grid(row=0, column=1, sticky="ns", padx=(int(8 * px), 0))
        c.configure(yscrollcommand=self.bar.set)
        self.right = ui.frame(c)
        self.right.columnconfigure(1, weight=1)
        inside = c.create_window(0, 0, window=self.right, anchor="nw")
        self.right.bind("<Configure>", lambda e: self.scrolled())
        c.bind("<Configure>", lambda e: (c.itemconfigure(inside, width=e.width), self.scrolled()))
        top.bind("<MouseWheel>", self.wheel)
        # a green banner that says a plugin is on and has worked; it closes by itself
        ok_bg, ok_fg = ("#173826", "#7ee2a8") if ui.theme == "dark" else ("#e3f5ea", "#11653a")
        self.banner = tk.Frame(holder, bg=ok_bg, padx=int(12 * px), pady=int(8 * px))
        self.banner_title = tk.Label(self.banner, bg=ok_bg, fg=ok_fg, font=("Segoe UI", 10, "bold"), anchor="w", justify="left")
        self.banner_title.pack(fill="x")
        self.banner_text = tk.Label(self.banner, bg=ok_bg, fg=ui.fg, anchor="w", justify="left", wraplength=int(560 * px))
        self.banner_text.pack(fill="x")
        self.banner.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(int(10 * px), 0))
        self.banner.grid_remove()
        self.banner_job = self.watching = None
        self.foot = ui.frame(holder)
        self.foot.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(int(10 * px), 0))
        self.foot.columnconfigure(2, weight=1)
        self.fill()

    # ---- the banner ----------------------------------------------------------------------------------------
    def cheer(self, title, text="", secs=7):
        """Show the banner; secs None keeps it up, until it is shown again or let go."""
        if self.banner_job is not None:
            self.top.after_cancel(self.banner_job)
            self.banner_job = None
        self.banner_title.configure(text="✓  " + title)
        self.banner_text.configure(text=text)
        self.banner_text.pack(fill="x") if text else self.banner_text.pack_forget()
        self.banner.grid()
        if secs:
            self.banner_job = self.top.after(int(secs * 1000), self.unbanner)

    def unbanner(self):
        if self.banner_job is not None:
            self.top.after_cancel(self.banner_job)
        self.banner_job = self.watching = None
        if self.banner.winfo_exists():
            self.banner.grid_remove()

    def finished(self, p, label, result):
        """A command is done: what it says, and that what it made is open."""
        note = (result or {}).get("note", "")
        opened = bool((result or {}).get("open"))
        text = " ".join(t for t in (note + "." if note and not note.endswith(".") else note,
                                    "It is open in the viewer." if opened else "") if t)
        self.cheer("%s is done" % label, text or "%s has finished." % p.name, 10)

    def failed(self, p, text):
        """A command failed: no banner says it is at work; the viewer's note says why, and so does the line by Proceed."""
        self.unbanner()
        if self.cur is p and self.hint is not None and self.hint.winfo_exists():
            self.hint.configure(text=text[0].upper() + text[1:] + ".")

    def showing(self):
        """Whether the viewer has a picture or video that plugins work on, and if it is a video."""
        a = self.app
        if not (getattr(a, "path", None) or getattr(a, "live", None)) or getattr(a, "card_args", None) or \
                getattr(a, "mode", "") == "model" or not getattr(a, "frames", True):
            return None
        return "video" if getattr(a, "video", None) is not None else "picture"

    def on_now(self, plugins, title, changed=False, before=None):
        """Plugins were just turned on, or their settings changed: say so, and why they don't work yet if they don't.
        Those that will work on the picture are watched until they have, by follow()."""
        names = ", ".join(p.name for p in plugins)
        shown = self.showing()
        if not any(p.manifest["pictures"] for p in plugins):
            self.cheer(title, "Pick one of its commands, then press Proceed.")
        elif shown is None:
            self.cheer(title, "It works on the next picture or video you open.")
        elif shown == "video" and not any(self.mgr.for_video(p) for p in plugins):
            self.cheer(title, "It works on photos. Tick For videos, cameras and streams too to use it on this video.", 12)
        else:
            run = [p for p in plugins if p.manifest["pictures"] and (shown != "video" or self.mgr.for_video(p))]
            before = before or {}
            self.watching = {"runs": {p: before.get(p, p.runs) for p in run}, "since": time.monotonic(), "title": title,
                             "names": names, "changed": changed, "what": shown}
            self.cheer(title, "Working on the %s…" % shown, None)

    def follow(self):
        """From poll(): once every plugin watched has done a picture, the banner says so, with how long it took."""
        w = self.watching
        if not w:
            return
        if any(p.error or p.out for p in w["runs"]):  # the red line under its name says what went wrong
            self.unbanner()
            return
        done = [p for p, n in w["runs"].items() if p.runs > n]
        if len(done) == len(w["runs"]):
            self.watching = None
            ms = sum(p.ms or 0 for p in done)
            took = "%.0f ms" % ms if ms < 10000 else "%.1f s" % (ms / 1000)
            what = "The new settings are in use" if w["changed"] else "The picture is done"
            self.cheer(w["title"].replace(" is on", " is on and working").replace(" are on", " are on and working"),
                       "%s: %s, in %s." % (what, w["names"], took) if len(done) > 1 else "%s, in %s." % (what, took))
        else:
            secs = time.monotonic() - w["since"]
            if secs >= 2:
                self.banner_text.configure(text="Working on the %s…  %d s%s" % (
                    w["what"], secs, "  (the first time, a plugin can take a while to start)" if secs >= 10 else ""))

    def scrolled(self):
        """After the settings or the window changed size: what can be scrolled, and the bar only when it is needed."""
        c, r = self.canvas, self.right
        want = r.winfo_reqheight()
        room = int(self.top.winfo_screenheight() * 0.6)  # beyond that, it scrolls instead of growing off the screen
        c.configure(width=r.winfo_reqwidth(), height=min(want, room), scrollregion=(0, 0, 0, want))
        if want > c.winfo_height() > 1:
            self.bar.grid()
        else:
            self.bar.grid_remove()
            c.yview_moveto(0)

    def wheel(self, e):
        """The mouse wheel over the settings scrolls them; elsewhere, such as over the list, it does what it did."""
        if str(e.widget).startswith(str(self.holder) + ".") and self.right.winfo_reqheight() > self.canvas.winfo_height():
            self.canvas.yview_scroll(-1 if e.delta > 0 else 1, "units")

    def button(self, box, text, command, tip, **kw):
        return self.tips.add(self.ui.button(box, text, self.tips.wrap(command), **kw), tip)

    # ---- showing ----
    def visible(self):
        return bool(self.top.winfo_viewable())

    def follow_theme(self):
        if self.ui.theme != self.app.theme:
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
        self.tips.off()
        self.settle()
        self.top.withdraw()

    def poll(self):
        """Times and failures come from the threads that do the work."""
        if self.poll_job is not None:
            self.top.after_cancel(self.poll_job)
            self.poll_job = None
        if self.visible():
            self.follow_theme()
            self.states()
            self.follow()
            self.poll_job = self.top.after(500, self.poll)

    def fill(self):
        self.tree.delete(*self.tree.get_children())
        for p in self.mgr.plugins:
            self.tree.insert("", "end", iid=p.id, text=p.name)
        if self.cur not in self.mgr.plugins:
            self.cur = self.mgr.plugins[0] if self.mgr.plugins else None
            self.forget()
        self.refresh()
        if self.cur:
            self.tree.selection_set(self.cur.id)
        self.details()

    def refresh(self):
        self.states()

    def on_mark(self, e):
        """The plugin whose ☑ in the list was clicked, or None for a click elsewhere."""
        iid = self.tree.identify_row(e.y)
        box = self.tree.bbox(iid, "#0") if iid else None
        if not box or self.tree.identify_column(e.x) != "#0":
            return None
        x = box[0]  # where its text starts, after the room for the tree's branches
        while x < box[0] + box[2] and "text" not in self.tree.identify_element(x, e.y):
            x += 1
        mark = tkfont.nametofont("TkDefaultFont").measure("☑ ") + int(4 * self.px)
        return iid if box[0] <= e.x <= x + mark else None

    def tick(self, e):
        """A click on a plugin's ☑ in the list switches it; anywhere else on the line, it only picks it."""
        iid = self.on_mark(e)
        if iid is None:
            return None
        self.tree.focus_set()
        if self.pick(iid):
            self.toggle()
        return "break"

    def pick(self, iid):
        """Show the plugin of this line now, not once the list has told of it: a click can come before. Whether it is shown."""
        if not iid:
            return False
        if self.cur is None or self.cur.id != iid:
            self.tree.selection_set(iid)
            self.tree.focus(iid)
            self.select()
        return self.cur is not None and self.cur.id == iid

    def states(self):
        for p in self.mgr.plugins:
            on = self.mgr.enabled(p)
            if p is self.cur and self.draft is not None:
                on = self.draft["enabled"]  # as it will be after Proceed, which "Proceed?" beside it asks for
            state = "can't run" if p.broken else "" if not on else "left out" if p.out else "failed" if p.error else \
                "%.0f ms" % p.ms if p.ms is not None else "on"
            if p is self.cur and self.pending():
                state = "Proceed?"
            self.tree.item(p.id, text=("☑  " if on else "☐  ") + p.name, values=(state,))
        if self.cur and self.msg is not None:
            self.msg.configure(text=self.cur.broken or self.cur.error)

    # ---- the plugin picked -------------------------------------------------------------------------
    def select(self):
        got = self.tree.selection()
        p = next((p for p in self.mgr.plugins if got and p.id == got[0]), None)
        if p is not None and p is not self.cur:
            self.settle()
            self.cur = p
            self.details()

    def details(self):
        px, box, ui = self.px, self.right, self.ui
        self.tips.off()
        for w in (*box.winfo_children(), *self.foot.winfo_children()):
            w.destroy()
        self.button(self.foot, "Close", self.hide, "close", width=10).grid(row=0, column=3, sticky="e")
        self.canvas.yview_moveto(0)
        p = self.cur
        self.tips.off_why["uninstall"] = why = "" if p is None or self.mgr.yours(p) else \
            "%s came with the viewer, so it can't be removed. Switch it off instead." % p.name
        self.uninstall_b.configure(state="disabled" if why or p is None else "normal", cursor="" if why else "hand2")
        wrap = dict(wraplength=int(430 * px), justify="left")
        if p is None:
            self.msg = ui.label(box)
            ui.label(box, "No plugins yet. Install… adds one from a .zip file. Or put its folder in the plugins folder "
                                "(Open folder), then press Look again.", **wrap).grid(sticky="w")
            return
        m, d = p.manifest, self.drafted()
        self.filling = True
        ui.label(box, p.name, font=("Segoe UI", 13, "bold")).grid(row=0, column=0, columnspan=3, sticky="w")
        who = "  ·  ".join(t for t in (m["version"], m["author"], "runs in its own process" if p.process() else "") if t)
        ui.label(box, who, color=ui.dim).grid(row=1, column=0, columnspan=3, sticky="w")
        ui.label(box, m["description"], **wrap).grid(row=2, column=0, columnspan=3, sticky="w", pady=int(6 * px))
        self.msg = ui.label(box, color=ui.bad, **wrap)
        self.msg.grid(row=3, column=0, columnspan=3, sticky="w")
        self.video = tk.BooleanVar(value=d["video"])
        if not d["enabled"] and not p.broken:
            ui.label(box, "Off: tick ☐ beside its name in the list to turn it on.", color=ui.dim, **wrap).grid(
                row=4, column=0, columnspan=3, sticky="w", pady=int(4 * px))
        elif m["pictures"]:
            self.tips.add(ui.check(box, "For videos, cameras and streams too", self.video, self.video_changed), "video").grid(
                row=4, column=0, columnspan=3, sticky="w", pady=int(4 * px))
        row = 5
        if m["actions"]:  # its commands, for the picture on screen
            acts = ui.frame(box)
            acts.grid(row=row, column=1, columnspan=2, sticky="w", pady=int(4 * px))
            on = d["enabled"]
            for i, a in enumerate(m["actions"]):
                b = ui.button(acts, a["label"], lambda k=a["key"]: self.act(k), state="normal" if on else "disabled")
                if a["key"] == self.armed:  # picked: Proceed runs it
                    b.configure(bg=ui.on, fg=ui.on_fg, activebackground=ui.on, activeforeground=ui.on_fg)
                    b.bind("<Leave>", lambda e, b=b: b.configure(bg=ui.on))
                    b.bind("<Enter>", lambda e, b=b: b.configure(bg=ui.on))
                b.grid(row=0, column=i, padx=(0, int(6 * px)))
            row += 1
            helps = [a["help"] for a in m["actions"] if a["help"]]
            text = " ".join(helps + ["Pick one, then press Proceed."]) if on else ""
            if text:
                ui.label(box, text, color=ui.dim, **wrap).grid(row=row, column=1, columnspan=2, sticky="w")
                row += 1
        if p.process():
            self.python = tk.StringVar(value=d["python"])
            self.file_row(row, "Python", self.python, "python.exe", self.python_changed)
            row += 1
            if m["needs"]:
                ui.label(box, "It needs %s." % m["needs"], color=ui.dim, **wrap).grid(
                    row=row, column=1, columnspan=2, sticky="w")
                row += 1
        values = d["params"]
        for q in m["params"]:
            self.param(row, q, values[q["key"]])
            row += 1
            if q["help"]:
                ui.label(box, q["help"], color=ui.dim, **wrap).grid(row=row, column=1, columnspan=2, sticky="w")
                row += 1
        foot = self.foot
        self.proceed_b = self.button(foot, "Proceed", self.proceed, "proceed", width=10)
        self.proceed_b.grid(row=0, column=0, padx=(0, int(6 * px)))
        if m["params"]:
            self.button(foot, "Defaults", self.defaults, "defaults", width=10).grid(row=0, column=1, padx=(0, int(10 * px)))
        self.hint = ui.label(foot, color=ui.dim)
        self.hint.grid(row=0, column=2, sticky="w")
        self.filling = False
        self.marks()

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
            w = ui.choice(box, v, q["choices"], lambda: self.set(key, v.get()), self.panels.own)
            w.grid(row=row, column=1, columnspan=2, sticky="w", **pad)
        elif kind == "text" and (q["choices"] or q["choices_from"]):
            v = tk.StringVar(value=value)
            found = self.lists.setdefault(q["choices_from"], []) if q["choices_from"] else q["choices"]
            w = ui.pick(box, v, lambda: [("", q["empty"] or "(none)")] + found, lambda: self.set(key, v.get()), self.panels.own)
            w.grid(row=row, column=1, columnspan=2, sticky="w", **pad)
            if q["choices_from"] and not found:
                self.look_up(q["choices_from"], w.relabel)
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

    def look_up(self, name, then):
        """A list this PC has, such as its voices, asked for on a thread; then() once it is there."""
        got = []

        def work():
            try:
                got.append(plugin_host.LISTS[name]())
            except Exception as e:
                print("[LeiaSR] list of %s: %s" % (name, e), flush=True)
                got.append([])

        def wait():
            if not got:
                self.top.after(100, wait)
            elif got[0]:
                self.lists[name][:] = got[0]  # the same list the open settings hold
                then()
        threading.Thread(target=work, daemon=True).start()
        self.top.after(100, wait)

    def file_row(self, row, label, var, pattern, changed):
        box, px, ui = self.right, self.px, self.ui
        ui.label(box, label).grid(row=row, column=0, sticky="w", padx=(0, int(10 * px)), pady=int(4 * px))
        e = ui.entry(box, var)
        e.grid(row=row, column=1, sticky="ew")
        for ev in ("<Return>", "<FocusOut>"):
            e.bind(ev, lambda _: changed())

        def browse():
            path = self.panels.modal(dialogs.open_file, self.top, label,
                                     [(label, ";".join(pattern.split())), ("All files", "*.*")],
                                     var.get() if os.path.isdir(var.get()) else os.path.dirname(var.get()))
            if path:
                var.set(os.path.normpath(path))
                changed()
        self.button(box, "Browse…", browse, "browse").grid(row=row, column=2, padx=(int(8 * px), 0))

    # ---- changes ---------------------------------------------------------------------------------------
    def set(self, key, value):
        if self.filling or self.cur is None or value == self.drafted()["params"][key]:
            return
        self.drafted()["params"][key] = value
        self.marks()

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

    def toggle(self):
        p = self.cur
        if p is None or p.broken:
            return "break"
        on = not self.drafted()["enabled"]
        if on and self.mgr.item(p).get("allowed") is not True:
            by = " by %s" % p.manifest["author"] if p.manifest["author"] else ""
            if not self.panels.modal(dialogs.yes_no, self.top, "Plugins", WARNING % (p.name, by, p.folder), warning=True):
                return "break"
            self.mgr.item(p)["allowed"] = True  # trusted now; it runs on Proceed
            self.app.save_state()
        self.drafted()["enabled"] = on
        if not on:  # off at once: Proceed is there so that nothing slow starts before it is set up, and off starts nothing
            self.armed = None
            self.base["enabled"] = False
            self.unbanner()  # it no longer says that something works
            if self.mgr.enabled(p):
                self.mgr.enable(p, False)
                self.now()
        self.details()  # its buttons and the line that says it is off follow
        return "break"

    def act(self, key):
        """Pick one of its actions, or let it go again: Proceed runs it."""
        self.armed = None if self.armed == key else key
        self.details()

    def video_changed(self):
        self.drafted()["video"] = self.video.get()
        self.marks()

    def python_changed(self):
        self.drafted()["python"] = self.python.get().strip().strip('"')
        self.marks()

    def defaults(self):
        self.drafted()["params"] = {q["key"]: q["default"] for q in self.cur.manifest["params"]}
        self.details()

    # ---- Proceed: the changes made here are used, and the action picked runs ----
    def saved(self, p):
        """p's settings as they are in use."""
        return {"enabled": self.mgr.enabled(p), "video": self.mgr.for_video(p), "params": dict(self.mgr.params(p)),
                "python": self.mgr.python(p) if p.process() else ""}

    def drafted(self):
        """The settings of the plugin picked as set here: a copy of those in use, until Proceed."""
        if self.draft is None:
            self.base = self.saved(self.cur)
            self.draft = dict(self.base, params=dict(self.base["params"]))
        return self.draft

    def forget(self):
        """The plugin picked, or its settings, changed elsewhere: show them as they are."""
        self.draft = self.base = self.armed = None

    def pending(self):
        return self.cur is not None and self.draft is not None and (self.draft != self.base or self.armed is not None)

    def marks(self):
        """Proceed, and the words beside it, follow what waits for it."""
        if self.proceed_b is not None and self.proceed_b.winfo_exists():
            changed = self.draft is not None and self.draft != self.base
            self.proceed_b.configure(state="normal" if changed or self.armed else "disabled",
                                     cursor="hand2" if changed or self.armed else "")
            label = next((a["label"].rstrip(".…") for a in self.cur.manifest["actions"] if a["key"] == self.armed), "")
            text = "Proceed: use the changes and %s." % label if changed and label else \
                "Proceed: %s." % label if label else "Changes wait for Proceed." if changed else ""
            self.hint.configure(text=text)
        self.states()

    def proceed(self):
        """Use the changes, then run the action picked."""
        typing = self.top.focus_get()
        if isinstance(typing, tk.Entry):
            typing.event_generate("<Return>")  # what is typed in a box counts too: a click on Proceed leaves it focused
        p, d, b = self.cur, self.draft, self.base
        if p is None or not self.pending():
            return "break"
        act = self.armed
        before = {p: p.runs}
        self.forget()
        if d != b:
            it = self.mgr.item(p)
            if d["video"] != b["video"]:
                it["video"] = d["video"]
            if d["params"] != b["params"]:
                it["params"] = dict(d["params"])
            if d["python"] != b["python"]:
                it["python"] = d["python"]
            self.mgr.retry(p)
            if d["enabled"] != b["enabled"]:
                self.mgr.enable(p, d["enabled"])
                if d["enabled"] and not self.mgr.on:  # W had put all of them off: turning one on means it should run
                    self.app.set_plugins(True)
            self.now()
        self.details()
        if act and self.mgr.enabled(p):
            why = self.app.plugin_action(p, act)
            label = next((a["label"] for a in p.manifest["actions"] if a["key"] == act), act).rstrip(".…")
            if why is None:  # it started; the viewer opens what it makes
                self.cheer("%s started" % label, "%s is at work. What it makes opens in the viewer when it is done." % p.name, None)
            else:
                self.unbanner()
                self.hint.configure(text=why[0].upper() + why[1:] + ".")
        elif d != b and self.mgr.enabled(p):
            if not b["enabled"]:
                self.on_now([p], "%s is on" % p.name, before=before)
            else:
                self.on_now([p], "New settings for %s" % p.name, changed=True, before=before)
        return "break"

    def settle(self):
        """Leaving a plugin with changes that wait for Proceed: ask whether to use them. A picked action is let go."""
        p = self.cur
        self.armed = None
        if p is not None and self.pending() and self.panels.modal(
                dialogs.yes_no, self.top, "Plugins", "Proceed with the changes to %s?\n\nNo leaves it as it was." % p.name):
            self.proceed()
        self.forget()

    def move(self, d):
        if self.cur is not None:
            self.mgr.move(self.cur, d)
            self.tree.move(self.cur.id, "", self.mgr.plugins.index(self.cur))
            self.now()

    def rescan(self):
        self.settle()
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

    def uninstall(self):
        p = self.cur
        self.settle()
        if p is None or not self.mgr.yours(p) or not self.panels.modal(
                dialogs.yes_no, self.top, "Plugins", "Uninstall %s?\n\nIts settings are forgotten, and its files go to the "
                "Recycle Bin:\n%s" % (p.name, p.folder), warning=True):
            return
        i = self.mgr.plugins.index(p)
        try:
            self.panels.modal(lambda owner: self.mgr.uninstall(p, lambda path: dialogs.recycle(owner, path)), self.top)
        except plugin_host.BadPlugin as e:
            self.panels.modal(dialogs.error, self.top, "Plugins", "Can't uninstall %s: %s." % (p.name, e))
        left = self.mgr.plugins
        self.cur = p if p in left else left[min(i, len(left) - 1)] if left else None
        self.fill()
        self.now()

    def install(self):
        self.settle()
        path = self.panels.modal(dialogs.open_file, self.top, "Install a plugin", [("Plugins (.zip)", "*.zip")])
        if not path:
            return
        try:
            try:
                p = self.mgr.install(path)
            except plugin_host.Exists as e:
                if not self.panels.modal(dialogs.yes_no, self.top, "Plugins",
                                         "The plugin \"%s\" is installed already. Replace it?" % e):
                    return
                p = self.mgr.install(path, replace=True)
        except plugin_host.BadPlugin as e:
            self.panels.modal(dialogs.error, self.top, "Plugins", "Can't install this plugin: %s" % e)
            return
        self.cur = p
        self.forget()
        self.fill()
        self.now()
