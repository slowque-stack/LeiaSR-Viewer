"""The SAM 3D window: pick things in the picture, then make them 3D.

A tkinter window in the plugin's own process, in the viewer's colours, owned by the viewer's window so that it stays
in front of it. The models work on a thread of their own; the window asks it what happened a few times a second.
"""

import ctypes
import ctypes.wintypes as wt
import os
import queue
import re
import threading
import time
import tkinter as tk
import traceback

import cv2
import numpy as np
from PIL import Image, ImageTk

from . import making
from .making import OBJECT, PERSON

MAX_SIDE = 2048  # as SAM 3D Studio
PEOPLE_WORDS = {"person", "people", "man", "men", "woman", "women", "human", "humans", "boy", "girl", "child",
                "children", "kid", "kids", "baby"}
COLORS = [(255, 99, 71), (64, 156, 255), (80, 200, 120), (255, 193, 37), (186, 104, 255), (0, 206, 209),
          (255, 105, 180), (160, 220, 60)]
DARK = {"bg": "#202020", "btn": "#2d2d2d", "btn_hi": "#3a3a3a", "on": "#0067c0", "fg": "#f0f0f0", "off": "#777777",
        "accent": "#4cc2ff", "field": "#2b2b2b", "on_fg": "#ffffff", "track": "#454545", "dim": "#a0a0a0",
        "bad": "#ff8a80", "theme": "dark"}
MODES = ["Pick a new thing", "Add to the last one", "Cut from the last one"]
OPENS = ["The scene, as a new layer", "The scene, in place of the picture", "Each part, in a layer of its own"]
OPEN_SHORT = ["Scene, new layer", "Scene, in place", "Each part"]  # the same, on the buttons
MODEL_NEEDED = ("The %s model isn't downloaded yet. Start SAM 3D Studio and press “Check access and download what's "
                "missing” under Models.")

user32 = ctypes.WinDLL("user32", use_last_error=True)


def digest(image):
    import hashlib
    return hashlib.sha1(image.tobytes() + str(image.shape).encode()).hexdigest()


class Picker:
    def __init__(self, plugin, root, rgb, params, info):
        self.plugin, self.root, self.params, self.info = plugin, root, dict(params), info
        h, w = rgb.shape[:2]
        s = min(1.0, MAX_SIDE / max(h, w))
        self.image = rgb if s == 1 else cv2.resize(rgb, (round(w * s), round(h * s)), interpolation=cv2.INTER_AREA)
        self.key = digest(self.image)
        kept = plugin.kept
        self.items = [dict(it) for it in kept[1]] if kept and kept[0] == self.key else []
        self.se = self.engine = None
        self.jobs = queue.Queue()     # for the models' thread: (what, function)
        self.done = queue.Queue()     # from it: (what, result or exception)
        self.busy = ""                # what the models are doing, "" when nothing
        self.busy_text, self.part_next = "", 0.0
        self.stop = False
        self.result = None
        self.shown = None             # (scale, x, y) of the picture on the canvas
        self.small = {}               # id of a mask -> it at the size shown
        self.c = dict(DARK, **{k: v for k, v in (info.get("colors") or {}).items() if isinstance(v, str)})

    # ---- the window ------------------------------------------------------------------------------------
    def run(self):
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except (AttributeError, OSError):
            pass
        self.tk = top = tk.Tk()
        top.withdraw()
        top.title("SAM 3D – Make 3D")
        self.px = px = top.winfo_fpixels("1i") / 96.0
        top.configure(bg=self.c["bg"])
        top.option_add("*Font", ("Segoe UI", 10))
        top.protocol("WM_DELETE_WINDOW", self.close)
        top.bind("<Escape>", lambda e: self.close())
        self.build()
        self.place()
        threading.Thread(target=self.worker, daemon=True).start()
        self.plugin.listener = lambda text: self.done.put(("log", text))
        self.job("load", lambda: self.plugin.load(self.root))
        top.after(50, self.poll)
        try:
            top.mainloop()
        finally:
            self.plugin.listener = None
            self.jobs.put(None)
            self.plugin.kept = (self.key, [dict(it) for it in self.items])
            try:
                top.destroy()
            except tk.TclError:
                pass
        return self.result

    def place(self):
        """Over the viewer's window, as big as the picture needs, and in front."""
        top, px = self.tk, self.px
        owner = int(self.info.get("window") or 0)
        r = wt.RECT()
        if owner and user32.GetWindowRect(owner, ctypes.byref(r)):
            area = (r.left, r.top, r.right, r.bottom)
        else:
            area = (0, 0, top.winfo_screenwidth(), top.winfo_screenheight())
        aw, ah = area[2] - area[0], area[3] - area[1]
        need = self.side.winfo_reqheight() + self.foot.winfo_reqheight() + int(40 * px)  # all the controls in sight
        w, h = max(int(1000 * px), int(aw * 0.85)), max(need, int(640 * px), int(ah * 0.85))
        w, h = min(w, top.winfo_screenwidth() - 40), min(h, top.winfo_screenheight() - 80)
        x, y = area[0] + (aw - w) // 2, area[1] + (ah - h) // 2
        top.geometry("%dx%d+%d+%d" % (w, h, max(0, x), max(0, y)))
        top.minsize(int(900 * px), min(need, top.winfo_screenheight() - 80))
        top.update_idletasks()
        hwnd = int(top.wm_frame(), 16)
        dark = ctypes.c_int(1 if self.c.get("theme", "dark") == "dark" else 0)
        try:
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), 4)
        except (AttributeError, OSError):
            pass
        if owner:
            user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]
            user32.SetWindowLongPtrW(hwnd, -8, owner)  # GWLP_HWNDPARENT: in front of the viewer, and gone with it
        top.deiconify()
        top.lift()
        top.focus_force()
        user32.SetForegroundWindow(hwnd)

    def build(self):
        top, px, c = self.tk, self.px, self.c
        top.columnconfigure(0, weight=1)
        top.rowconfigure(0, weight=1)
        pad = int(12 * px)
        left = tk.Frame(top, bg=c["bg"])
        left.grid(row=0, column=0, sticky="nsew", padx=(pad, int(8 * px)), pady=(pad, 0))
        left.rowconfigure(0, weight=1)
        left.columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(left, bg=c["field"], highlightthickness=0, cursor="crosshair")
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.canvas.bind("<Configure>", lambda e: self.draw())
        self.canvas.bind("<ButtonRelease-1>", lambda e: self.clicked(e, None))
        self.canvas.bind("<Shift-ButtonRelease-1>", lambda e: self.clicked(e, MODES[1]))
        self.canvas.bind("<ButtonRelease-3>", lambda e: self.clicked(e, MODES[2]))
        self.hint = self.label(left, "Click a thing to pick it.  Shift+click: add to the last one.  Right-click: cut from it.",
                               c["dim"])
        self.hint.grid(row=1, column=0, sticky="w", pady=(int(6 * px), 0))

        side = self.side = tk.Frame(top, bg=c["bg"], width=int(360 * px))
        side.grid(row=0, column=1, sticky="n", padx=(int(8 * px), pad), pady=pad)
        side.columnconfigure(0, weight=1)
        row = iter(range(100))
        gap = (int(8 * px), int(2 * px))

        self.label(side, "A click will", c["dim"]).grid(row=next(row), sticky="w")
        self.mode = tk.StringVar(value=MODES[0])
        self.choices(side, self.mode, MODES, vertical=True).grid(row=next(row), sticky="ew")
        self.label(side, "What I click is", c["dim"]).grid(row=next(row), sticky="w", pady=gap)
        self.kind = tk.StringVar(value="an object")
        self.choices(side, self.kind, ["an object", "a person"]).grid(row=next(row), sticky="ew")

        self.label(side, "…or name it", c["dim"]).grid(row=next(row), sticky="w", pady=gap)
        f = tk.Frame(side, bg=c["bg"])
        f.grid(row=next(row), sticky="ew")
        f.columnconfigure(0, weight=1)
        self.words = tk.StringVar()
        e = self.entry(f, self.words)
        e.grid(row=0, column=0, sticky="ew")
        e.bind("<Return>", lambda ev: self.find())
        self.button(f, "Find", self.find).grid(row=0, column=1, padx=(int(6 * px), 0))
        f = tk.Frame(side, bg=c["bg"])
        f.grid(row=next(row), sticky="ew", pady=(int(6 * px), 0))
        f.columnconfigure(1, weight=1)
        self.label(f, "How sure").grid(row=0, column=0, sticky="w")
        self.sure = tk.DoubleVar(value=0.5)
        self.scale(f, self.sure, 0.1, 0.9, 0.05).grid(row=0, column=1, sticky="ew", padx=int(6 * px))
        self.button(f, "Find people", lambda: self.find("person")).grid(row=0, column=2)

        self.label(side, "Picked (the ticked ones are made)", c["dim"]).grid(row=next(row), sticky="w", pady=gap)
        self.list = tk.Listbox(side, height=4, activestyle="none", relief="flat", bd=int(4 * px), exportselection=False,
                               bg=c["field"], fg=c["fg"], selectbackground=c["field"], selectforeground=c["fg"],
                               highlightthickness=1, highlightbackground=c["track"], highlightcolor=c["accent"])
        self.list.grid(row=next(row), sticky="ew")
        self.list.bind("<ButtonRelease-1>", self.ticked)
        self.list.bind("<space>", lambda e: self.tick_at(self.list.index("active")))
        f = tk.Frame(side, bg=c["bg"])
        f.grid(row=next(row), sticky="w", pady=(int(6 * px), 0))
        self.button(f, "Object ↔ person", self.swap).grid(row=0, column=0)
        self.button(f, "Remove ticked", self.remove).grid(row=0, column=1, padx=int(6 * px))
        self.button(f, "Clear", self.clear).grid(row=0, column=2)

        self.label(side, "Object mesh", c["dim"]).grid(row=next(row), sticky="w", pady=gap)
        self.quality = tk.StringVar(value=self.params.get("quality", "Fast"))
        self.choices(side, self.quality, ["Fast", "Textured"]).grid(row=next(row), sticky="ew")
        f = tk.Frame(side, bg=c["bg"])
        f.grid(row=next(row), sticky="ew", pady=(int(6 * px), 0))
        f.columnconfigure(1, weight=1)
        self.label(f, "Steps").grid(row=0, column=0, sticky="w")
        self.steps = tk.IntVar(value=int(self.params.get("steps", 25)))
        self.scale(f, self.steps, 5, 50, 1).grid(row=0, column=1, sticky="ew", padx=int(6 * px))
        self.label(f, "Seed").grid(row=0, column=2, sticky="w")
        self.seed = tk.StringVar(value=str(self.params.get("seed", 42)))
        self.entry(f, self.seed, width=6).grid(row=0, column=3, padx=(int(6 * px), 0))
        self.hands = tk.BooleanVar(value=bool(self.params.get("hands", True)))
        self.check(side, "People: refine the hands (slower)", self.hands).grid(row=next(row), sticky="w", pady=(int(6 * px), 0))

        self.label(side, "Then open", c["dim"]).grid(row=next(row), sticky="w", pady=gap)
        opens = self.params.get("open")
        self.open_short = tk.StringVar(value=OPEN_SHORT[OPENS.index(opens) if opens in OPENS else 0])
        self.choices(side, self.open_short, OPEN_SHORT).grid(row=next(row), sticky="ew")

        # along the bottom: what it is doing, and the buttons
        foot = self.foot = tk.Frame(top, bg=c["bg"])
        foot.grid(row=1, column=0, columnspan=2, sticky="ew", padx=pad, pady=(int(10 * px), pad))
        foot.columnconfigure(0, weight=1)
        self.status = self.label(foot, "", c["dim"], wraplength=int(900 * px), justify="left")
        self.status.grid(row=0, column=0, sticky="ew")
        self.bar = tk.Canvas(foot, height=int(6 * px), bg=c["track"], highlightthickness=0)
        self.bar.grid(row=1, column=0, sticky="ew", pady=(int(4 * px), 0))
        self.part = 0.0
        self.bar.bind("<Configure>", lambda e: self.progress(self.part))
        self.go = self.button(foot, "Make 3D", self.make, main=True)
        self.go.grid(row=0, column=1, rowspan=2, padx=(int(16 * px), 0))
        self.close_b = self.button(foot, "Close", self.close)
        self.close_b.grid(row=0, column=2, rowspan=2, padx=(int(6 * px), 0))
        top.bind("<Control-Return>", lambda e: self.make())
        self.fill()

    # ---- controls, in the viewer's colours ----
    def label(self, box, text="", color=None, **kw):
        return tk.Label(box, text=text, bg=self.c["bg"], fg=color or self.c["fg"], anchor="w", **kw)

    def button(self, box, text, command, main=False):
        c, px = self.c, self.px
        bg, fg = (c["on"], c["on_fg"]) if main else (c["btn"], c["fg"])
        b = tk.Button(box, text=text, command=command, relief="flat", bd=0, padx=int(12 * px), pady=int(4 * px),
                      bg=bg, fg=fg, activebackground=c["btn_hi"], activeforeground=c["fg"], disabledforeground=c["off"],
                      cursor="hand2", highlightthickness=1, highlightbackground=c["track"], highlightcolor=c["accent"])
        b.bind("<Enter>", lambda e: b.configure(bg=c["btn_hi"]) if str(b["state"]) != "disabled" else None)
        b.bind("<Leave>", lambda e: b.configure(bg=bg))
        return b

    def entry(self, box, var, **kw):
        c = self.c
        return tk.Entry(box, textvariable=var, relief="flat", bd=int(4 * self.px), bg=c["field"], fg=c["fg"],
                        insertbackground=c["fg"], selectbackground=c["on"], selectforeground=c["on_fg"],
                        highlightthickness=1, highlightbackground=c["track"], highlightcolor=c["accent"], **kw)

    def scale(self, box, var, low, high, step):
        c = self.c
        return tk.Scale(box, variable=var, from_=low, to=high, resolution=step, orient="horizontal", showvalue=True,
                        bg=c["bg"], fg=c["fg"], troughcolor=c["track"], activebackground=c["accent"], highlightthickness=0,
                        bd=0, sliderrelief="flat", sliderlength=int(14 * self.px), width=int(8 * self.px))

    def check(self, box, text, var):
        c = self.c
        return tk.Checkbutton(box, text=text, variable=var, bg=c["bg"], fg=c["fg"], selectcolor=c["field"],
                              activebackground=c["bg"], activeforeground=c["fg"], highlightthickness=0, bd=0, anchor="w")

    def choices(self, box, var, names, vertical=False):
        """One of a few, as a row (or column) of buttons; the chosen one lit."""
        c, px = self.c, self.px
        f = tk.Frame(box, bg=c["bg"])
        buttons = []

        def draw(*_):
            for n, b in zip(names, buttons):
                on = var.get() == n
                b.configure(bg=c["on"] if on else c["btn"], fg=c["on_fg"] if on else c["fg"])
        for i, n in enumerate(names):
            b = tk.Button(f, text=n, command=lambda n=n: var.set(n), relief="flat", bd=0, padx=int(10 * px),
                          pady=int(3 * px), anchor="w", cursor="hand2", activebackground=c["btn_hi"],
                          activeforeground=c["fg"], highlightthickness=0)
            if vertical:
                b.grid(row=i, column=0, sticky="ew", pady=(0, 1))
            else:
                b.grid(row=0, column=i, sticky="ew", padx=(0, 1))
                f.columnconfigure(i, weight=1)
            buttons.append(b)
        if vertical:
            f.columnconfigure(0, weight=1)
        var.trace_add("write", draw)
        draw()
        return f

    def progress(self, part):
        self.part = part
        w, h = self.bar.winfo_width(), self.bar.winfo_height()
        self.bar.delete("all")
        if part > 0:
            self.bar.create_rectangle(0, 0, int(w * min(1.0, part)), h, fill=self.c["accent"], width=0)

    def say(self, text, bad=False):
        self.status.configure(text=text, fg=self.c["bad"] if bad else self.c["dim"])

    # ---- the picture and the picks ---------------------------------------------------------------------
    def draw(self):
        cv = self.canvas
        cw, ch = cv.winfo_width(), cv.winfo_height()
        if cw < 10 or ch < 10:
            return
        h, w = self.image.shape[:2]
        s = min(cw / w, ch / h)
        dw, dh = max(1, int(w * s)), max(1, int(h * s))
        x0, y0 = (cw - dw) // 2, (ch - dh) // 2
        if self.shown is None or self.shown[0] != s:
            self.small = {}
            self.base = cv2.resize(self.image, (dw, dh), interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR)
        self.shown = (s, x0, y0)
        out = self.base.copy()
        thick = max(1, round(2 * self.px))
        marks = []
        for i, it in enumerate(self.items):
            m = self.small_mask(it, (dw, dh))
            col = np.array(COLORS[i % len(COLORS)], dtype=np.float32)
            a = 0.45 if it.get("on", True) else 0.15
            out[m] = (out[m] * (1 - a) + col * a).astype(np.uint8)
            edges, _ = cv2.findContours(m.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            cv2.drawContours(out, edges, -1, col.tolist() if it.get("on", True) else (128, 128, 128), thick)
            dist = cv2.distanceTransform(np.pad(m, 1).astype(np.uint8), cv2.DIST_L2, 3)[1:-1, 1:-1]
            y, x = np.unravel_index(dist.argmax(), dist.shape)
            marks.append((x, y, str(i + 1), it.get("on", True)))
        self.photo = ImageTk.PhotoImage(Image.fromarray(out))
        cv.delete("all")
        cv.create_image(x0, y0, image=self.photo, anchor="nw")
        font = ("Segoe UI", 12, "bold")
        for x, y, text, on in marks:
            for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                cv.create_text(x0 + x + dx, y0 + y + dy, text=text, fill="black", font=font)
            cv.create_text(x0 + x, y0 + y, text=text, fill="white" if on else "#aaaaaa", font=font)
        if self.items:  # the points of the last one: + green, - red
            last = self.items[-1]
            r = int(5 * self.px)
            for (px_, py_), lab in zip(last["points"], last["labels"]):
                x, y = x0 + px_ * s, y0 + py_ * s
                cv.create_oval(x - r, y - r, x + r, y + r, fill="#3ddc84" if lab else "#ff5252", outline="white", width=2)

    def small_mask(self, it, size):
        key = (id(it["mask"]), size)
        m = self.small.get(key)
        if m is None:
            m = cv2.resize(it["mask"].astype(np.uint8), size, interpolation=cv2.INTER_NEAREST).astype(bool)
            self.small[key] = m
        return m

    def fill(self):
        """The list of picks, as the items have them."""
        lb = self.list
        lb.delete(0, "end")
        for i, it in enumerate(self.items):
            lb.insert("end", "%s  %s" % ("☑" if it.get("on", True) else "☐", making.label(i, it)))
            lb.itemconfigure(i, fg="#%02x%02x%02x" % COLORS[i % len(COLORS)] if it.get("on", True) else self.c["off"])
        self.draw()
        self.buttons()

    def ticked(self, e):
        if self.items:
            self.tick_at(self.list.nearest(e.y))

    def tick_at(self, i):
        if 0 <= i < len(self.items):
            self.items[i]["on"] = not self.items[i].get("on", True)
            self.fill()

    def chosen(self):
        return [(i, it) for i, it in enumerate(self.items) if it.get("on", True)]

    def swap(self):
        for _, it in self.chosen():
            it["kind"] = OBJECT if it["kind"] == PERSON else PERSON
        self.fill()

    def remove(self):
        self.items = [it for it in self.items if not it.get("on", True)]
        self.fill()

    def clear(self):
        self.items = []
        self.fill()

    def at(self, e):
        """The canvas point in the picture's pixels, or None off it."""
        if self.shown is None:
            return None
        s, x0, y0 = self.shown
        x, y = int((e.x - x0) / s), int((e.y - y0) / s)
        h, w = self.image.shape[:2]
        return (x, y) if 0 <= x < w and 0 <= y < h else None

    # ---- work for the models ---------------------------------------------------------------------------
    def job(self, what, fn):
        if self.busy:
            return False
        self.busy = what
        self.stop = False
        self.buttons()
        self.jobs.put((what, fn))
        return True

    def worker(self):
        while True:
            got = self.jobs.get()
            if got is None:
                return
            what, fn = got
            try:
                self.done.put((what, fn()))
            except BaseException as e:
                if not isinstance(e, (making.Stopped, getattr(self.se, "NotReady", ()))):
                    traceback.print_exc()
                self.done.put((what, e))

    def poll(self):
        try:
            while True:
                what, got = self.done.get_nowait()
                if what == "log":
                    if self.busy and self.busy != "load":
                        self.say(self.busy_text + (" – " + got if got else ""))
                    continue
                self.busy = ""
                self.buttons()
                self.finished(what, got)
        except queue.Empty:
            pass
        if self.tk is not None:
            self.tk.after(100, self.poll)

    def buttons(self):
        busy = bool(self.busy)
        ready = self.engine is not None
        self.go.configure(state="disabled" if busy or not ready or not self.chosen() else "normal")
        self.close_b.configure(text="Stop" if self.busy == "make" else "Close")
        self.canvas.configure(cursor="watch" if busy else "crosshair")

    def finished(self, what, got):
        if isinstance(got, BaseException):
            self.progress(0)
            if isinstance(got, making.Stopped):
                self.say("Stopped. What was made so far is in SAM 3D Studio's outputs folder.")
            elif self.se is not None and isinstance(got, self.se.NotReady):
                name = re.search(r"The (.+?) model", str(got))
                self.say(MODEL_NEEDED % (name.group(1) if name else "needed"), bad=True)
            else:
                self.say("%s: %s" % (type(got).__name__, got) if what != "load" else
                         "SAM 3D Studio can't be loaded from %s: %s" % (self.root, got), bad=True)
            return
        if what == "load":
            self.se, self.engine = got
            missing = [n for n in self.se.WEIGHTS if not self.se.have(n)]
            if "SAM 3" in missing:
                self.say(MODEL_NEEDED % "SAM 3", bad=True)
            elif missing:
                self.say("Not downloaded yet: %s. Start SAM 3D Studio and get them under Models." % ", ".join(missing), bad=True)
            else:
                self.say("Click the things you want, or name them. The first pick loads SAM 3 (some seconds).")
            self.buttons()
        elif what == "pick":
            fresh, note = got
            self.items = fresh
            self.fill()
            self.say(note or "%d picked. Tick those to make, then Make 3D." % len(self.items))
        elif what == "make":
            self.finish(got)

    # ---- picking ----
    def clicked(self, e, mode):
        if self.engine is None:
            return
        pt = self.at(e)
        if pt is None:
            return
        mode = mode or self.mode.get()
        person = self.kind.get() == "a person"
        image, items = self.image, [dict(it) for it in self.items]
        engine = self.engine
        if mode != MODES[0] and not items:
            mode = MODES[0]

        def work():
            x, y = pt
            if mode == MODES[0]:
                if person:  # a click alone often gets just the trousers; take the whole person there
                    whole = [m for m in engine.find(image, "person", 0.4) if m[y, x]]
                    if whole:
                        items.append({"name": "person", "kind": PERSON, "mask": min(whole, key=np.sum), "points": [],
                                      "labels": [], "on": True})
                        return items, ""
                it = {"name": "clicked", "kind": PERSON if person else OBJECT, "points": [[x, y]], "labels": [1], "on": True}
                items.append(it)
            else:
                it = items[-1]
                if not it["points"]:  # it came from words: start from a point in its middle
                    dist = cv2.distanceTransform(np.pad(it["mask"], 1).astype(np.uint8), cv2.DIST_L2, 3)[1:-1, 1:-1]
                    cy, cx = np.unravel_index(dist.argmax(), dist.shape)
                    it["points"], it["labels"] = [[int(cx), int(cy)]], [1]
                it["points"] = it["points"] + [[x, y]]
                it["labels"] = it["labels"] + [1 if mode == MODES[1] else 0]
            mask = engine.click(image, it["points"], it["labels"])
            if mask.sum() < 64:
                return self.items, "Nothing found there. Try another spot."
            it["mask"] = mask
            return items, ""
        self.busy_text = "Looking"
        if self.job("pick", work):
            self.say("Looking…")

    def find(self, text=None):
        if self.engine is None:
            return
        text = (text or self.words.get()).strip()
        if not text:
            self.say("Type what to look for, for example: chair", bad=True)
            return
        image, items, sure, engine = self.image, list(self.items), float(self.sure.get()), self.engine
        kind = PERSON if set(re.findall(r"[a-z]+", text.lower())) & PEOPLE_WORDS else OBJECT

        def work():
            fresh = []
            for m in engine.find(image, text, sure):  # leave out what is picked already
                if all((m & it["mask"]).sum() / max(1, (m | it["mask"]).sum()) < 0.8 for it in items + fresh):
                    fresh.append({"name": text, "kind": kind, "mask": m, "points": [], "labels": [], "on": True})
            note = "" if fresh else "Nothing new found for “%s”. A lower “How sure” finds more." % text
            return items + fresh, note
        self.busy_text = "Looking for %s" % text
        if self.job("pick", work):
            self.say("Looking for %s…" % text)

    # ---- making ----
    def settings(self):
        try:
            seed = int(self.seed.get().strip())
        except ValueError:
            seed = 42
        return {"quality": self.quality.get(), "steps": int(self.steps.get()), "seed": max(-1, min(9999, seed)),
                "hands": bool(self.hands.get()), "open": OPENS[OPEN_SHORT.index(self.open_short.get())]}

    def make(self):
        chosen = self.chosen()
        if not chosen or self.engine is None:
            return
        se, engine, root, image, s = self.se, self.engine, self.root, self.image, self.settings()
        start = time.time()

        def say(part, what):
            self.done.put(("log", ""))
            self.busy_text = what
            self.part_next = part

        def work():
            r = making.make(se, engine, root, image, [(i, dict(it)) for i, it in chosen], s, say, lambda: self.stop)
            r["secs"] = time.time() - start
            return r
        self.busy_text, self.part_next = "Starting", 0.0
        if self.job("make", work):
            self.say("Starting… the first time loads the models (a minute or two).")
            self.follow()

    def follow(self):
        """The bar, while it makes."""
        if self.busy == "make":
            self.progress(max(0.02, self.part_next))
            self.tk.after(250, self.follow)

    def finish(self, r):
        self.progress(1.0)
        if not r["parts"]:
            self.say("Nothing was made: %s" % "; ".join(r["problems"]), bad=True)
            return
        s = self.settings()
        if s["open"] == OPENS[2]:
            files, layers = list(r["parts"].values()), True
        else:
            files, layers = [r["scene"]], s["open"] == OPENS[0]
        n = len(r["parts"])
        note = "SAM 3D made %d %s in %.0f s: %s" % (n, "part" if n == 1 else "parts", r["secs"], r["folder"])
        if r["problems"]:
            note += "  (not everything worked: %s)" % "; ".join(r["problems"])
        self.result = {"open": [f for f in files if f], "layers": layers, "note": note, "params": s}
        self.tk.quit()

    def close(self):
        if self.busy == "make":
            self.stop = True
            self.say("Stopping after the part it is working on…")
            return
        if self.busy == "pick":
            return  # a pick takes a moment; then it can close
        self.result = self.result or {"params": self.settings()}
        self.tk.quit()
