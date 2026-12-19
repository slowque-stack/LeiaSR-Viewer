"""
The viewer's 2D windows: the play list and the Open URL dialog. They run in the viewer's own
process and thread with tkinter; the viewer's main loop pumps Tk (Panels.pump), so they can
change what the 3D window shows directly.
"""

import ctypes
import ctypes.wintypes as wt
import os
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

import convert
import dialogs
import download
import media
import theme
import tkloop
import toolbar

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, ctypes.c_void_p]
user32.SetTimer.restype = ctypes.c_size_t
user32.KillTimer.argtypes = [wt.HWND, ctypes.c_size_t]
GWLP_HWNDPARENT = -8
PLAYLIST_EXT = (".m3u", ".m3u8")


def is_playlist(path):
    return os.path.splitext(path)[1].lower() in PLAYLIST_EXT


def read_m3u(path):
    """Local pictures and videos listed in an .m3u / .m3u8 file; relative entries are relative
    to the list's folder."""
    base = os.path.dirname(os.path.abspath(path))
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "mbcs", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except (UnicodeDecodeError, LookupError):
            continue
    out = []
    for line in text.splitlines():
        line = line.strip().strip('"')
        if not line or line.startswith("#") or download.is_url(line):
            continue
        if line.lower().startswith("file:///"):
            import urllib.parse
            line = urllib.parse.unquote(line[8:]).replace("/", "\\")
        p = os.path.normpath(os.path.join(base, os.path.expandvars(line)))
        if media.kind(p):
            out.append(p)
    return out


def write_m3u(path, files):
    with open(path, "w", encoding="utf-8", newline="\r\n") as f:
        f.write("#EXTM3U\n")
        for p in files:
            f.write("#EXTINF:-1,%s\n%s\n" % (os.path.splitext(os.path.basename(p))[0], p))


def show_touch_keyboard():
    """Bring up the Windows touch keyboard (for tablets without a keyboard)."""
    try:
        import subprocess
        tabtip = os.path.join(os.environ.get("CommonProgramW6432", os.environ.get("CommonProgramFiles", "")),
                              "microsoft shared", "ink", "TabTip.exe")
        if not _toggle_tip():
            subprocess.Popen([tabtip], close_fds=True)
    except Exception as e:
        print("[LeiaSR] touch keyboard: %s" % e, flush=True)


def _toggle_tip():
    """ITipInvocation::Toggle on the running touch keyboard host; False if it is not running."""
    ole32 = ctypes.WinDLL("ole32")

    class GUID(ctypes.Structure):
        _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16), ("d", ctypes.c_ubyte * 8)]

    def guid(s):
        g = GUID()
        ole32.CLSIDFromString(ctypes.c_wchar_p(s), ctypes.byref(g))
        return g

    ole32.CoInitialize(None)
    clsid = guid("{4ce576fa-83dc-4F88-951c-9d0782b4e376}")  # UIHostNoLaunch
    iid = guid("{37c994e7-432b-4834-a2f7-dce1f13b834b}")  # ITipInvocation
    p = ctypes.c_void_p()
    if ole32.CoCreateInstance(ctypes.byref(clsid), None, 4, ctypes.byref(iid), ctypes.byref(p)) != 0 or not p:
        return False  # CLSCTX_LOCAL_SERVER: fails when TabTip is not running
    vtbl = ctypes.cast(ctypes.cast(p, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    toggle = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wt.HWND)(vtbl[3])
    release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])
    toggle(p, user32.GetDesktopWindow())
    release(p)
    return True


WEAVE_TIMER = 3  # on the 3D window, which draws at any timer


class Panels:
    def __init__(self, app, name, icon=None):
        self.app, self.name, self.icon = app, name, icon
        self.root = None
        self.pumping = False
        self.busy = 0  # a modal file dialog is open: Tk is already running its own loop
        self.playlist = None
        self.url = None
        self.record = None
        self.plugins = None
        self.layers = self.light = None
        self.bar = None
        self.addr = None  # the link: the bottom bar's address box and the Link / live dialog's

    def address(self):
        if self.addr is None:
            self.addr = tk.StringVar(self._tk())
        return self.addr

    def set_address(self, text):
        """What is on screen changed: show its address, unless someone is typing one (then
        False: try again later)."""
        if self.bar is not None and self.bar.typing():
            return False
        if self.url is not None and self.url.top.winfo_viewable():
            return False
        self.address().set(text)
        return True

    def update_bar(self, *a):
        if self.bar is None:
            if not a[0]:
                return
            self.bar = BottomBar(self)
        self.bar.update(*a)

    def _tk(self):
        if self.root is None:
            self.root = tk.Tk()
            # Tcl looks whether there is a message and then waits for it. If it is gone by then (a repaint that another
            # program's screenshot has answered), update() stands still until the next one: let there always be a next one.
            self.alive = user32.SetTimer(None, 0, 50, None)
            tkloop.start(self.root)
            self.root.withdraw()
            if self.icon and os.path.isfile(self.icon):
                try:
                    self.root.iconbitmap(default=self.icon)  # every window, not Tk's feather
                except tk.TclError:
                    pass
            for name in ("TkDefaultFont", "TkTextFont", "TkHeadingFont", "TkMenuFont"):
                tkfont.nametofont(name).configure(size=11)
            self.px = self.root.winfo_fpixels("1i") / 96.0  # Tk pixels per 96-dpi pixel
            self.colors = theme.style(self.root, self.app.theme, self.px)
        return self.root

    def own(self, top):
        """Owned by the 3D window: kept above it (also when it is always on top), never behind."""
        top.update_idletasks()
        hwnd = int(top.wm_frame(), 16)
        user32.SetWindowLongPtrW(hwnd, GWLP_HWNDPARENT, self.app.hwnd)

    def follow_theme(self):
        """Windows went from dark to light or back."""
        if self.root is not None:
            self.colors = theme.style(self.root, self.app.theme, self.px)
            for w in (self.playlist, self.url, self.record):
                if w is not None:
                    w.paint()
            for w in (self.plugins, self.layers, self.light):
                if w is not None:
                    w.follow_theme()

    def pump(self):
        """What the mouse, the keyboard and Windows have for all windows, the viewer's own too. False: there are no
        tkinter windows yet, so that the caller has to look itself."""
        if self.root is None:
            return False
        if self.colors.theme != self.app.theme:
            self.follow_theme()
        # Dragging a window, or its menu, keeps Windows here until it is over: draw from a timer then.
        user32.SetTimer(self.app.hwnd, WEAVE_TIMER, 15, None)
        self.pumping = True
        try:
            self.root.update()
        except tk.TclError:
            pass
        finally:
            self.pumping = False
            user32.KillTimer(self.app.hwnd, WEAVE_TIMER)
        return True

    def breathe(self):
        """Drawing meanwhile: let tkinter's windows show what changed."""
        if self.pumping and not self.busy and self.root is not None:
            try:
                self.root.update_idletasks()
            except tk.TclError:
                pass

    def modal(self, fn, top, *a, **kw):
        """Run one of dialogs' functions for the window top (None: the 3D window); the 3D window keeps weaving from a timer meanwhile."""
        self.busy += 1
        user32.SetTimer(self.app.hwnd, 1, 15, None)
        try:
            owner = int(top.wm_frame(), 16) if top is not None else self.app.hwnd
            with tkloop.locked(owner):
                return fn(owner, *a, **kw)
        finally:
            user32.KillTimer(self.app.hwnd, 1)
            self.busy -= 1

    def close(self):
        if self.root is not None:
            user32.KillTimer(None, self.alive)
            tkloop.stop()
            try:
                self.root.destroy()
            except tk.TclError:
                pass
            self.root = None

    # ---- play list -------------------------------------------------------------------
    def toggle_playlist(self):
        if self.playlist and self.playlist.top.winfo_viewable():
            self.playlist.top.withdraw()
        else:
            self.show_playlist()

    def show_playlist(self):
        if self.playlist is None:
            self.playlist = PlaylistWindow(self)
        self.playlist.refresh()
        self.playlist.top.deiconify()
        self.playlist.top.lift()
        self.playlist.top.focus_force()

    def refresh(self):
        if self.playlist is not None:
            self.playlist.refresh()
        if self.layers is not None:
            self.layers.refresh()

    # ---- plugins ---------------------------------------------------------------------
    def toggle_plugins(self):
        if self.plugins is None:
            import plugin_ui
            self._tk()
            self.plugins = plugin_ui.PluginsWindow(self)
            self.plugins.show()
        elif self.plugins.visible():
            self.plugins.hide()
        else:
            self.plugins.show()

    def plugins_refresh(self):
        if self.plugins is not None:
            self.plugins.refresh()

    # ---- layers ------------------------------------------------------------------------
    def toggle_layers(self):
        if self.layers is None:
            import layers_ui
            self._tk()
            self.layers = layers_ui.LayersWindow(self)
            self.layers.show()
        elif self.layers.visible():
            self.layers.hide()
        else:
            self.layers.show()

    def add_layer_files(self, top=None):
        """Pick files and open each in a layer of its own."""
        def stars(exts):
            return ";".join("*" + e for e in sorted(exts))
        app = self.app
        if app.choosing:  # its window is already open
            return
        app.choosing = True
        try:
            paths = self.modal(dialogs.open_files, top, "Add files, each in a layer of its own", [
                ("Pictures, videos and 3D models", stars(media.IMAGE_EXT | media.VIDEO_EXT | media.MODEL_EXT)),
                ("Pictures", stars(media.IMAGE_EXT)), ("Videos", stars(media.VIDEO_EXT)), ("3D models", stars(media.MODEL_EXT)),
                ("All files", "*.*")], os.path.dirname(app.path) if app.path else app.settings.get("last_dir"))
        finally:
            app.choosing = False
        if paths:
            app.open_layers(paths)

    def light_open(self):
        return self.light is not None and self.light.visible()

    def toggle_light(self):
        if self.light is None:
            import light_ui
            self._tk()
            self.light = light_ui.LightWindow(self)
            self.light.show()
        elif self.light.visible():
            self.light.hide()
        else:
            self.light.show()

    # ---- open URL --------------------------------------------------------------------
    def open_url_dialog(self, prefill=""):
        if self.url is None:
            self.url = UrlDialog(self)
        self.url.show(prefill)

    def record_dialog(self):
        if self.record is None:
            self.record = RecordDialog(self)
        self.record.show()


def clock(t):
    t = int(max(0, t))
    return "%d:%02d:%02d" % (t // 3600, t // 60 % 60, t % 60) if t >= 3600 else "%d:%02d" % (t // 60, t % 60)


# background, field, field text, button, button text, track, played part / knob, dim text
BAR_COLORS = {
    "dark": ("#202126", "#2d2f36", "#f0f2f7", "#005fb8", "#ffffff", "#42454f", "#4ca0ff", "#9a9eab"),
    "light": ("#f3f3f6", "#ffffff", "#181a20", "#005fb8", "#ffffff", "#d0d4dc", "#005fb8", "#5a5e6a"),
}


# Help bubbles for the bottom bar's buttons: (title, what it does, keyboard keys)
BAR_TIPS = {
    "prev": ("Previous file", "Show the previous picture or video in this folder or play list.", "P"),
    "back": ("Back 10 seconds", "Jump 10 seconds back in the video.", "["),
    "play": ("Play / pause", "Play or pause the video. For a picture: start a slideshow of its folder, or pause it. For a "
             "3D model or a panorama: turn it round slowly, or stop.", "Space (F5 starts and stops a slideshow)"),
    "fwd": ("Forward 10 seconds", "Jump 10 seconds ahead in the video.", "]"),
    "next": ("Next file", "Show the next picture or video in this folder or play list.", "N"),
    "flat": ("2D or 3D", "Says how the picture is shown. Press it to show it flat in 2D, or in 3D again. Your 3D settings are kept "
             "for when you switch back.", "3"),
    "aisearch": ("AI search", "Chat with an AI model, and let it make pictures or find videos and pictures to see here. Shown "
                 "while the Ollama chat plugin is on (J).", ""),
    "quit": ("Quit", "Close the viewer, after asking. Your settings are kept.", "Esc"),
    "zone": ("Zoom zone", "Press it, then drag a rectangle on the picture: that part fills the window. Then drag to move, "
             "and turn the mouse wheel to zoom.", "Z"),
    "snap": ("Snapshot", "Copy the frame on screen to the clipboard as a picture, to paste into another program.", "F12"),
    "full": ("Full screen", "Fill the whole monitor with the picture.", "F11, or double-click the picture"),
    "window": ("Back to a window", "Leave full screen.", "F11, or double-click the picture"),
    "hide": ("Hide the controls", "Leave only the picture: the toolbar and the navigation tools go away, and stay away "
             "until you press this again. This bar comes back when the mouse is at the bottom edge, or you tap the "
             "picture.", "T"),
    "unhide": ("Show the controls", "Bring back the toolbar and the navigation tools.", "T"),
    "mute": ("Mute", "Turn the viewer's sound off.", "M"),
    "unmute": ("Sound on", "Turn the viewer's sound on again.", "M"),
    "vol": ("Volume", "Drag it, or turn the mouse wheel over it. It sets only the viewer's sound, not Windows' volume.", ""),
    "open": ("Open link", "Open the link or file path in the box. With the box empty, pick a file instead.", "Enter"),
    "layer": ("Add layer", "Open the link or file path in the box in a new layer, over what is on screen. With the box empty or as it was, "
              "pick files instead: each gets a layer of its own.", "Shift+Enter"),
}


BAR_WHY_OFF = {"prev": "Open a file first.", "next": "Open a file first.", "play": "Open a file first.", "flat": "Open a file first.",
               "back": "For videos.", "fwd": "For videos."}


class BottomBar:
    """Under the picture, shown with the toolbar: the player's buttons, a timeline for videos, the volume, and the address of
    what is on screen, which can be copied, edited or pasted over and opened. Its text is the
    Link / live dialog's link box: the two are one."""

    def __init__(self, panels):
        self.panels, self.app = panels, panels.app
        root = panels._tk()
        self.var = panels.address()
        self.top = top = tk.Toplevel(root)
        top.withdraw()
        top.overrideredirect(True)
        top.attributes("-alpha", 0.95)
        self.frame = tk.Frame(top, padx=10, pady=8)
        self.frame.pack(fill="both", expand=True)
        self.frame.columnconfigure(0, weight=1)
        # the player's row: its buttons, the timeline, the viewer's own volume (not Windows' volume), and the other buttons
        self.row = tk.Frame(self.frame)
        self.row.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 6))
        self.bubble = toolbar.Bubble(self)
        self.bubble.create(self.app.hwnd, "LeiaSRViewerBarBubble")
        self.tip_timer = None
        self.tip_held = False  # a finger was held on a button to read its bubble: letting go does nothing
        self.col = 0

        def put(w, **kw):
            w.grid(row=0, column=self.col, **kw)
            self.col += 1
            return w

        def icon(glyph, action, gap=2):
            b = put(tk.Label(self.row, text=glyph, font=("Segoe Fluent Icons", 13), cursor="hand2", padx=8), padx=(gap, 0))
            b.bind("<ButtonRelease-1>", lambda e: self.click(action))
            return b

        def player(key, glyph, gap=2):  # from the main loop, not from inside Tk's: some of them open a window
            return icon(glyph, lambda: self.app.bar_button(key), gap)
        self.players = {key: player(key, glyph) for key, glyph in (
            ("prev", "\uE892"), ("back", "\uEB9E"), ("play", "\uE768"), ("fwd", "\uEB9D"), ("next", "\uE893"))}
        self.now_l = put(tk.Label(self.row, width=8, anchor="e"), sticky="e")
        self.row.columnconfigure(self.col, weight=1)  # without a timeline its room keeps the two ends apart
        self.track = put(tk.Canvas(self.row, width=80, height=26, highlightthickness=0, cursor="hand2"), sticky="ew", padx=8)
        self.end_l = put(tk.Label(self.row, width=8, anchor="w"), sticky="w")
        self.timeline = (self.now_l, self.track, self.end_l)
        self.sound_b = put(tk.Label(self.row, font=("Segoe Fluent Icons", 13), cursor="hand2", padx=6), padx=(10, 0))
        self.vol = put(tk.Canvas(self.row, width=130, height=26, highlightthickness=0, cursor="hand2"))
        self.vol_l = put(tk.Label(self.row, width=5, anchor="w"), sticky="w")
        self.volume_parts = (self.sound_b, self.vol, self.vol_l)
        self.players["flat"] = player("flat", "3D", 10)  # in words: it says which of the two is on
        self.players["flat"].configure(font=("Segoe UI Semibold", 12), width=3, padx=2)
        self.flat = False
        self.zone_b = icon("\uE7A8", lambda: self.app.pick_zone())
        self.snap_b = icon("\uE722", lambda: self.app.snapshot())  # camera
        self.full_b = icon("\uE740", lambda: self.app.set_fullscreen(not self.app.fullscreen))
        self.ai_b = player("aisearch", "\uE721")
        self.hide_b = icon("\uED1A", lambda: self.app.hide_controls())  # a crossed-out eye
        self.quit_b = player("quit", "\uE7E8", 10)
        self.icons = (*self.players.values(), self.sound_b, self.zone_b, self.snap_b, self.full_b, self.ai_b, self.hide_b,
                      self.quit_b)
        self.bare = False  # what the hide button shows: an eye while the controls are hidden
        self.full = None
        self.entry = tk.Entry(self.frame, textvariable=self.var, relief="flat", font=("Segoe UI", 11))
        self.entry.grid(row=1, column=0, sticky="ew", ipady=5)
        self.open_b = tk.Button(self.frame, text="Open link", relief="flat", padx=14, command=self.open,
                                font=("Segoe UI", 10), cursor="hand2")
        self.open_b.grid(row=1, column=1, sticky="ns", padx=(8, 0))
        self.layer_b = tk.Button(self.frame, text="Add layer", relief="flat", padx=14, command=self.add_layer,
                                 font=("Segoe UI", 10), cursor="hand2")
        self.layer_b.grid(row=1, column=2, sticky="ns", padx=(6, 0))
        self.entry.bind("<Return>", lambda e: self.open())
        self.entry.bind("<Shift-Return>", lambda e: (self.add_layer(), "break")[1])
        self.entry.bind("<Escape>", lambda e: self.give_back())
        self.entry.bind("<Control-a>", lambda e: (self.entry.select_range(0, "end"), "break")[1])
        self.entry.bind("<FocusIn>", lambda e: self.entry.select_range(0, "end"))
        self.menu = tk.Menu(top, tearoff=False)
        for label, ev in (("Cut", "<<Cut>>"), ("Copy", "<<Copy>>"), ("Paste", "<<Paste>>")):
            self.menu.add_command(label=label, command=lambda ev=ev: self.entry.event_generate(ev))
        self.menu.add_command(label="Select all", command=lambda: self.entry.select_range(0, "end"))
        self.entry.bind("<Button-3>", self.context)
        self.track.bind("<ButtonPress-1>", self.drag)
        self.track.bind("<B1-Motion>", self.drag)
        self.track.bind("<ButtonRelease-1>", self.drop)
        self.track.bind("<Configure>", lambda e: self.draw())
        self.sound_b.bind("<ButtonRelease-1>", lambda e: self.click(self.app.toggle_mute))
        self.vol.bind("<ButtonPress-1>", self.vol_drag)
        self.vol.bind("<B1-Motion>", self.vol_drag)
        self.vol.bind("<ButtonRelease-1>", lambda e: self.give_back())
        for w in self.volume_parts:
            w.bind("<MouseWheel>", self.vol_wheel)
        for widgets, key in (*(((b,), lambda k=k: k) for k, b in self.players.items()),
                             ((self.zone_b,), lambda: "zone"), ((self.snap_b,), lambda: "snap"),
                             ((self.full_b,), lambda: "window" if self.app.fullscreen else "full"),
                             ((self.ai_b,), lambda: "aisearch"),
                             ((self.hide_b,), lambda: "unhide" if self.app.bare else "hide"),
                             ((self.quit_b,), lambda: "quit"),
                             ((self.open_b,), lambda: "open"), ((self.layer_b,), lambda: "layer"),
                             ((self.sound_b,), lambda: "unmute" if self.app.muted else "mute"),
                             ((self.vol, self.vol_l), lambda: "vol")):
            for w in widgets:
                toolbar.disable_press_and_hold(w.winfo_id())
                w.bind("<Enter>", lambda e, w=w, key=key: self.tip_soon(w, key), add="+")
                w.bind("<Leave>", lambda e: self.tip_off(), add="+")
                w.bind("<ButtonPress-1>", lambda e, w=w, key=key: self.tip_press(w, key), add="+")
        self.shown = False
        self.geom = None
        self.theme = None
        self.left_out = set()  # the buttons there is no room for, by the toolbar's keys: the toolbar has them then
        self.laid = None  # what the row was last laid out for: (its width, timeline, AI search button)
        self.state = None  # the player's buttons: ({key: usable}, whether it plays)
        self.sound = (1.0, False)  # volume 0-1, muted
        self.dragging = None  # the time the knob is being dragged to
        self.pos = self.length = 0.0
        panels.own(top)

    # ---- help bubbles ------------------------------------------------------------------
    def tip_soon(self, widget, key, held=False):
        """Show its bubble if the mouse rests on it, or a finger is held on it."""
        self.tip_off()
        self.tip_timer = self.top.after(toolbar.TIP_DELAY_MS, lambda: self.tip_show(widget, key, held))

    def tip_show(self, widget, key, held):
        self.tip_timer = None
        if not self.shown or not widget.winfo_ismapped():
            return
        self.tip_held = held
        s = self.app.toolbar.scale()
        k = key()
        tip = toolbar.Tip(BAR_TIPS[k])
        tip.why_off = BAR_WHY_OFF.get(k)
        tip.enabled = lambda: self.state is None or self.state[0].get(k, True)
        self.bubble.show(tip, (widget.winfo_rootx() + widget.winfo_width() // 2,
                         self.top.winfo_rooty() - int((24 if held else 6) * s)), s, self.app.theme, above=True)

    def tip_press(self, widget, key):
        self.tip_held = False
        self.tip_off()
        if toolbar.from_touch():
            self.tip_soon(widget, key, held=True)

    def tip_off(self):
        if self.tip_timer is not None:
            self.top.after_cancel(self.tip_timer)
            self.tip_timer = None
        self.bubble.hide()

    def click(self, action):
        held, self.tip_held = self.tip_held, False
        self.tip_off()
        if not held:
            action()
        self.give_back()

    # ---- what it shows -----------------------------------------------------------------
    def typing(self):
        try:
            return self.top.focus_get() is self.entry
        except (KeyError, tk.TclError):
            return False

    def busy(self):
        """Someone is using the bar: typing in it, dragging, or the mouse is on it."""
        if self.dragging is not None or self.typing():
            return True
        p, r = wt.POINT(), wt.RECT()
        user32.GetCursorPos(ctypes.byref(p))
        user32.GetWindowRect(int(self.top.wm_frame(), 16), ctypes.byref(r))
        return self.shown and r.left <= p.x < r.right and r.top <= p.y < r.bottom

    def update(self, visible, rect, theme, video, sound, state):
        """rect: (x, y, w) of the bar's bottom edge in screen pixels. video: (position, length)
        of a video that can seek, or None. sound: (volume 0-1, muted). state: ({button: usable}, whether it
        plays); without "aisearch" in it, that button is left out."""
        if not visible:
            if self.shown:
                self.shown = False
                self.tip_off()
                self.top.withdraw()
            return
        if theme != self.theme:
            self._colors(theme)
        if state != self.state:
            self.state = state
            self._player_colors()
            self.players["play"].configure(text="\uE769" if state[1] else "\uE768")
        if self.app.flat != self.flat:
            self.flat = self.app.flat
            self.players["flat"].configure(text="2D" if self.flat else "3D")
            self._player_colors()
        if self.app.bare != self.bare:
            self.bare = self.app.bare
            # Segoe Fluent: an eye brings the controls back, a crossed-out eye hides them
            self.hide_b.configure(text="" if self.bare else "")
        if self.app.fullscreen != self.full:
            self.full = self.app.fullscreen
            # Segoe Fluent: back to window / full screen
            self.full_b.configure(text="" if self.full else "")
        if sound != self.sound:
            self.sound = sound
            self.draw_volume()
        if video is not None:
            pos, length = video
            if (int(pos), int(length)) != (int(self.pos), int(self.length)) or self.dragging is not None:
                self.pos, self.length = pos, length
                self.draw()
        x, y, w = rect
        laid = (w, video is not None, "aisearch" in state[0])
        if laid != self.laid:
            self.laid = laid
            self._lay(*laid)
        h = self.top.winfo_reqheight()
        geom = (w, h, x, y - h)
        if geom != self.geom:
            self.geom = geom
            self.top.geometry("%dx%d+%d+%d" % geom)
        if not self.shown:
            self.shown = True
            was = user32.GetForegroundWindow()
            self.top.deiconify()
            self.top.update_idletasks()
            if was == self.app.hwnd:  # appearing doesn't take the keyboard from the 3D window
                self.give_back()

    def _lay(self, width, timeline, ai):
        """What the row has, and in a narrow window leaves out: the least needed first."""
        gone = set() if timeline else set(self.timeline)
        if not ai:
            gone.add(self.ai_b)
        room = width - 2 * int(self.frame.cget("padx"))
        for less in ((), (self.vol_l,), (self.now_l, self.end_l), (self.vol,), (self.zone_b, self.snap_b),
                     (self.players["back"], self.players["fwd"]), (self.full_b, self.ai_b), (self.track,)):
            gone.update(less)
            for w in self.row.grid_slaves() + [w for w in self.row.winfo_children() if not w.winfo_manager()]:
                if w in gone:
                    w.grid_remove()
                else:
                    w.grid()
            self.top.update_idletasks()
            if self.row.winfo_reqwidth() <= room:
                break
        keys = dict(self.players, mute=self.sound_b, zone=self.zone_b, full=self.full_b, aisearch=self.ai_b, quit=self.quit_b)
        self.left_out = {k for k, w in keys.items() if w in gone}
        self.geom = None  # the height may change

    def _player_colors(self):
        """Buttons that don't apply to what is on screen are dimmed."""
        if self.theme and self.state:
            for key, b in self.players.items():
                b.configure(fg=self.c_track if not self.state[0].get(key) else
                            self.c_on if key == "flat" and self.flat else self.c_text)

    def _colors(self, theme):
        self.theme = theme
        bg, field, text, btn, btn_text, self.c_track, self.c_on, dim = BAR_COLORS.get(theme, BAR_COLORS["dark"])
        self.c_text = text
        for w in (self.top, self.frame, self.row, self.track, self.vol):
            w.configure(bg=bg)
        for w in (self.now_l, self.end_l, self.vol_l):
            w.configure(bg=bg, fg=dim)
        for w in self.icons:
            w.configure(bg=bg, fg=text)
        self._player_colors()
        self.draw_volume()
        self.entry.configure(bg=field, fg=text, insertbackground=text, disabledbackground=field,
                             highlightthickness=1, highlightbackground=field, highlightcolor=btn)
        self.open_b.configure(bg=btn, fg=btn_text, activebackground=self.c_on, activeforeground=btn_text)
        self.layer_b.configure(bg=field, fg=text, activebackground=self.c_track, activeforeground=text)
        self.draw()

    def draw(self):
        c = self.track
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if w < 20 or not self.theme:
            return
        t = self.dragging if self.dragging is not None else self.pos
        frac = min(1.0, max(0.0, t / self.length)) if self.length > 0 else 0.0
        r, y = 7, h // 2
        x = r + frac * (w - 2 * r)
        c.create_line(r, y, w - r, y, width=4, fill=self.c_track, capstyle="round")
        c.create_line(r, y, x, y, width=4, fill=self.c_on, capstyle="round")
        c.create_oval(x - r, y - r, x + r, y + r, fill=self.c_on, outline="")
        self.now_l.configure(text=clock(t))
        self.end_l.configure(text=clock(self.length))

    def draw_volume(self):
        c = self.vol
        c.delete("all")
        if not self.theme:
            return
        v, muted = self.sound
        w, h = int(c.cget("width")), int(c.cget("height"))
        r, y = 6, h // 2
        x = r + v * (w - 2 * r)
        on = self.c_track if muted else self.c_on
        c.create_line(r, y, w - r, y, width=4, fill=self.c_track, capstyle="round")
        c.create_line(r, y, x, y, width=4, fill=on, capstyle="round")
        c.create_oval(x - r, y - r, x + r, y + r, fill=on, outline="")
        # Segoe Fluent: mute, then volume 0 / 1 / 2 / 3
        icon = "" if muted or v == 0 else "" if v < 0.34 else "" if v < 0.67 else ""
        self.sound_b.configure(text=icon)
        self.vol_l.configure(text="muted" if muted else "%d%%" % round(v * 100))

    # ---- input ---------------------------------------------------------------------------
    def vol_drag(self, e):
        w, r = int(self.vol.cget("width")), 6
        self.app.set_volume(min(1.0, max(0.0, (e.x - r) / (w - 2 * r))))
        self.sound = (self.app.volume, self.app.muted)
        self.draw_volume()

    def vol_wheel(self, e):
        self.app.set_volume(min(1.0, max(0.0, round(self.app.volume * 20 + (1 if e.delta > 0 else -1)) / 20)))
        self.sound = (self.app.volume, self.app.muted)
        self.draw_volume()

    def drag(self, e):
        w, r = self.track.winfo_width(), 7
        if self.length > 0 and w > 2 * r:
            self.dragging = min(1.0, max(0.0, (e.x - r) / (w - 2 * r))) * self.length
            self.draw()

    def drop(self, e):
        if self.dragging is not None:
            t, self.dragging = self.dragging, None
            self.pos = t
            self.app.seek_to(t)
            self.draw()
            self.give_back()

    def context(self, e):
        self.entry.focus_set()
        self.menu.tk_popup(e.x_root, e.y_root)

    def give_back(self):
        """The keyboard goes back to the 3D window, so its keys work again."""
        user32.SetForegroundWindow(self.app.hwnd)

    def open(self):
        held, self.tip_held = self.tip_held, False
        self.tip_off()
        if held:
            return
        text = self.var.get().strip().strip('"')
        if not text:
            self.give_back()
            self.app.choose_file()
            return
        if self.app.open_address(text):
            self.give_back()
        else:
            self.entry.focus_set()
            self.top.bell()

    def add_layer(self):
        held, self.tip_held = self.tip_held, False
        self.tip_off()
        if held:
            return
        text = self.var.get().strip().strip('"')
        if not text or text == self.app.address():
            self.give_back()
            self.app.choose_file("choose_layers")
        elif not self.app.open_layers([text]):
            self.give_back()
        else:
            self.entry.focus_set()
            self.top.bell()


class UrlDialog:
    """Ctrl+U: a link (a file to download, or a live stream), a camera, or a scanner."""

    def __init__(self, panels):
        self.panels, app = panels, panels.app
        root = panels._tk()
        px = panels.px
        self.top = top = tk.Toplevel(root)
        top.title("Open a link or live source - " + panels.name)
        top.resizable(True, False)
        top.protocol("WM_DELETE_WINDOW", top.withdraw)
        f = ttk.Frame(top, padding=int(14 * px))
        f.pack(fill="both", expand=True)
        f.columnconfigure(0, weight=1)
        pad = dict(padx=int(4 * px), ipady=int(4 * px))
        ttk.Label(f, text="Link to a picture, a video or a live stream:").grid(row=0, column=0, columnspan=3,
                                                                              sticky="w")
        self.var = panels.address()  # the same text as the bottom bar's address box
        self.box = ttk.Combobox(f, textvariable=self.var, width=70)
        self.box.grid(row=1, column=0, sticky="ew", pady=(int(6 * px), int(4 * px)), ipady=int(4 * px))
        ttk.Button(f, text="Keyboard", command=self.keyboard).grid(row=1, column=1, **pad)
        ttk.Button(f, text="Paste", command=self.paste).grid(row=1, column=2, **pad)
        ttk.Label(f, text="A direct link to a file (.jpg, .png, .mp4 and so on), or a live stream: rtsp://, "
                          "rtmp://, srt://, udp://, or an http link to an .m3u8 (HLS) stream or an MJPEG "
                          "camera, or a YouTube video's page. Other web pages do not work.",
                  style="Dim.TLabel", wraplength=int(640 * px), justify="left").grid(row=2, column=0, columnspan=3,
                                                                                    sticky="w")
        ttk.Separator(f).grid(row=3, column=0, columnspan=3, sticky="ew", pady=int(12 * px))
        ttk.Label(f, text="Camera:").grid(row=4, column=0, columnspan=3, sticky="w")
        self.cam = tk.StringVar()
        self.cams = ttk.Combobox(f, textvariable=self.cam, state="readonly", width=50)
        self.cams.grid(row=5, column=0, sticky="ew", pady=(int(6 * px), 0), ipady=int(4 * px))
        self.cam_btn = ttk.Button(f, text="Show camera", command=self.open_camera)
        self.cam_btn.grid(row=5, column=1, columnspan=2, sticky="ew", pady=(int(6 * px), 0), **pad)
        ttk.Label(f, text="A 3D camera that shows both views side by side is detected; a normal camera gets "
                          "3D from AI depth. Press L to choose the layout yourself.",
                  style="Dim.TLabel", wraplength=int(640 * px), justify="left").grid(row=6, column=0, columnspan=3,
                                                                                    sticky="w")
        ttk.Separator(f).grid(row=7, column=0, columnspan=3, sticky="ew", pady=int(12 * px))
        ttk.Label(f, text="Scanner: scan a photo or page with Windows' scan dialog, then see it in 3D.").grid(
            row=8, column=0, sticky="w")
        ttk.Button(f, text="Scan\u2026", command=self.scan).grid(row=8, column=1, columnspan=2, sticky="ew", **pad)
        b = ttk.Frame(f)
        b.grid(row=9, column=0, columnspan=3, sticky="e", pady=(int(16 * px), 0))
        ttk.Button(b, text="Open link", command=self.ok, default="active").pack(side="left", **pad)
        ttk.Button(b, text="Cancel", command=top.withdraw).pack(side="left", **pad)
        top.bind("<Return>", lambda e: self.ok())
        top.bind("<Escape>", lambda e: top.withdraw())
        panels.own(top)
        self.paint()

    def paint(self):
        theme.paint(self.top, self.panels.colors)

    def show(self, prefill):
        app = self.panels.app
        self.box.configure(values=app.recent_urls)
        if prefill:
            self.var.set(prefill)
        elif not self.var.get().strip():
            self.var.set(app.recent_urls[0] if app.recent_urls else "")
        try:
            import live
            names = live.list_cameras()
        except Exception as e:
            print("[LeiaSR] cameras: %s" % e, flush=True)
            names = []
        self.cams.configure(values=names or ["No camera found"])
        last = app.settings.get("last_camera")
        self.cam.set(last if last in names else (names[0] if names else "No camera found"))
        self.cam_btn.state(["!disabled"] if names else ["disabled"])
        top = self.top
        top.deiconify()
        top.update_idletasks()
        r = wt.RECT()
        user32.GetWindowRect(app.hwnd, ctypes.byref(r))
        w, h = top.winfo_reqwidth(), top.winfo_reqheight()
        # centred, below where the toolbar sits at the top
        top.geometry("+%d+%d" % (r.left + (r.right - r.left - w) // 2,
                                 r.top + max((r.bottom - r.top - h) // 2, int(420 * self.panels.px))))
        top.lift()
        top.focus_force()
        self.box.focus_set()
        self.box.select_range(0, "end")
        self.box.icursor("end")

    def keyboard(self):
        self.box.focus_set()
        show_touch_keyboard()

    def paste(self):
        try:
            text = self.top.clipboard_get().strip()
        except tk.TclError:
            return
        self.var.set(text.splitlines()[0] if text else "")
        self.box.icursor("end")

    def ok(self):
        url = self.var.get().strip()
        if not url:
            self.top.withdraw()
            self.panels.app.choose_file()
            return
        import live
        if not (download.is_url(url) or live.is_stream_url(url)):
            self.box.focus_set()
            self.box.select_range(0, "end")
            self.top.bell()
            return
        self.top.withdraw()
        self.panels.app.open_url(url)

    def open_camera(self):
        import live
        name = self.cam.get()
        if name and name in (self.cams.cget("values") or ()):
            self.top.withdraw()
            self.panels.app.open_live(live.camera(name))

    def scan(self):
        self.top.withdraw()
        self.panels.app.scan()


class RecordDialog:
    """R: where to record what the viewer shows, and in which 3D format."""

    def __init__(self, panels):
        import convert
        import record
        self.panels, app = panels, panels.app
        self.formats = record.FORMATS
        root = panels._tk()
        px = panels.px
        self.top = top = tk.Toplevel(root)
        top.title("Record in 3D - " + panels.name)
        top.resizable(True, False)
        top.protocol("WM_DELETE_WINDOW", top.withdraw)
        f = ttk.Frame(top, padding=int(14 * px))
        f.pack(fill="both", expand=True)
        f.columnconfigure(1, weight=1)
        pad = dict(padx=int(4 * px), ipady=int(4 * px))
        ttk.Label(f, text="Records what the viewer shows, with the 3D settings you see, until you press R or "
                          "Stop rec. Pictures and pauses keep their real length. Sound is not recorded.",
                  style="Dim.TLabel", wraplength=int(640 * px), justify="left").grid(row=0, column=0, columnspan=3,
                                                                                    sticky="w")
        ttk.Label(f, text="3D format:").grid(row=1, column=0, sticky="w", padx=(0, int(10 * px)),
                                             pady=(int(12 * px), 0))
        self.fmt = tk.StringVar()
        self.fmt_box = ttk.Combobox(f, textvariable=self.fmt, state="readonly", width=40,
                                    values=[convert.FORMAT_NAMES[k] for k in self.formats])
        self.fmt_box.grid(row=1, column=1, columnspan=2, sticky="ew", pady=(int(12 * px), 0), ipady=int(4 * px))
        self.kind = tk.StringVar(value="file")
        ttk.Radiobutton(f, text="Save to a file:", variable=self.kind, value="file").grid(
            row=2, column=0, sticky="w", padx=(0, int(10 * px)), pady=(int(12 * px), 0))
        self.file = tk.StringVar()
        self.file_box = ttk.Entry(f, textvariable=self.file, width=60)
        self.file_box.grid(row=2, column=1, sticky="ew", pady=(int(12 * px), 0), ipady=int(4 * px))
        ttk.Button(f, text="Browse\u2026", command=self.browse).grid(row=2, column=2, pady=(int(12 * px), 0), **pad)
        ttk.Radiobutton(f, text="Stream to:", variable=self.kind, value="stream").grid(
            row=3, column=0, sticky="w", padx=(0, int(10 * px)), pady=(int(8 * px), 0))
        self.target = tk.StringVar()
        self.target_box = ttk.Combobox(f, textvariable=self.target, width=60)
        self.target_box.grid(row=3, column=1, columnspan=2, sticky="ew", pady=(int(8 * px), 0), ipady=int(4 * px))
        self.target_box.bind("<FocusIn>", lambda e: self.kind.set("stream"))
        self.file_box.bind("<FocusIn>", lambda e: self.kind.set("file"))
        ttk.Label(f, text="For example rtmp://server/live/stream-key (YouTube, Twitch, OBS, a media server), "
                          "srt://host:port, or udp://host:port to watch it in VLC or ffplay on another PC.",
                  style="Dim.TLabel", wraplength=int(640 * px), justify="left").grid(row=4, column=1, columnspan=2,
                                                                                    sticky="w")
        self.msg = ttk.Label(f, text="", style="Bad.TLabel")
        self.msg.grid(row=5, column=0, columnspan=3, sticky="w", pady=(int(8 * px), 0))
        b = ttk.Frame(f)
        b.grid(row=6, column=0, columnspan=3, sticky="e", pady=(int(12 * px), 0))
        ttk.Button(b, text="Start recording", command=self.ok, default="active", width=16).pack(side="left", **pad)
        ttk.Button(b, text="Cancel", command=top.withdraw).pack(side="left", **pad)
        top.bind("<Return>", lambda e: self.ok())
        top.bind("<Escape>", lambda e: top.withdraw())
        panels.own(top)
        self.paint()

    def paint(self):
        theme.paint(self.top, self.panels.colors)

    def _default_file(self):
        import convert
        app = self.panels.app
        folder = app.settings.get("record_dir")
        if not folder or not os.path.isdir(folder):
            folder = os.path.join(os.path.expanduser("~"), "Videos")
            if not os.path.isdir(folder):
                folder = os.path.expanduser("~")
        if app.path:
            stem = os.path.splitext(os.path.basename(app.path))[0]
        else:
            import live
            stem = live.describe(app.live or "").split("/")[-1] or "Live"
            stem = "".join(c if c.isalnum() or c in " -_." else "_" for c in stem).strip() or "Live"
        key = self.key()
        stem += "%s %s" % (convert.FORMAT_TAGS.get(key, ""), time.strftime("%Y-%m-%d %H.%M.%S"))
        return os.path.join(folder, stem + ".mp4")

    def key(self):
        import convert
        names = [convert.FORMAT_NAMES[k] for k in self.formats]
        v = self.fmt.get()
        return self.formats[names.index(v)] if v in names else "sbs"

    def show(self):
        import convert
        app = self.panels.app
        fmt = app.settings.get("record_format", "sbs")
        self.fmt.set(convert.FORMAT_NAMES[fmt if fmt in self.formats else "sbs"])
        self.file.set(self._default_file())
        self.target_box.configure(values=app.rec_targets)
        self.target.set(app.rec_targets[0] if app.rec_targets else "")
        self.kind.set("file")
        self.msg.configure(text="")
        top = self.top
        top.deiconify()
        top.update_idletasks()
        r = wt.RECT()
        user32.GetWindowRect(app.hwnd, ctypes.byref(r))
        w, h = top.winfo_reqwidth(), top.winfo_reqheight()
        top.geometry("+%d+%d" % (r.left + (r.right - r.left - w) // 2,
                                 r.top + max((r.bottom - r.top - h) // 2, int(420 * self.panels.px))))
        top.lift()
        top.focus_force()

    def browse(self):
        cur = self.file.get()
        path = self.panels.modal(dialogs.save_file, self.top, "Record to",
                                 [("MP4 video", "*.mp4"), ("Matroska video", "*.mkv")],
                                 os.path.dirname(cur), os.path.basename(cur), "mp4")
        if path:
            self.file.set(os.path.normpath(path))
            self.kind.set("file")

    def ok(self):
        import record
        app = self.panels.app
        if self.kind.get() == "stream":
            target = self.target.get().strip()
            if not record.is_stream_target(target):
                self.msg.configure(text="Enter a stream address: rtmp://, srt://, udp://, tcp:// or rtsp://")
                self.top.bell()
                return
        else:
            target = self.file.get().strip().strip('"')
            if not target:
                self.msg.configure(text="Choose a file to record to.")
                self.top.bell()
                return
            if os.path.splitext(target)[1].lower() not in record.FILE_EXT:
                target += ".mp4"
            folder = os.path.dirname(os.path.abspath(target))
            if not os.path.isdir(folder):
                self.msg.configure(text="That folder does not exist.")
                self.top.bell()
                return
            if os.path.exists(target) and not self.panels.modal(
                    dialogs.yes_no, self.top, "Record in 3D", "%s exists. Replace it?" % os.path.basename(target)):
                return
            app.settings["record_dir"] = folder
        self.top.withdraw()
        app.start_record(target, self.key())


class PlaylistWindow:
    def __init__(self, panels):
        self.panels, app = panels, panels.app
        self.app = app
        root = panels._tk()
        px = panels.px
        self.top = top = tk.Toplevel(root)
        top.title("Play list - " + panels.name)
        top.protocol("WM_DELETE_WINDOW", top.withdraw)
        top.minsize(int(560 * px), int(360 * px))
        top.geometry("%dx%d" % (int(760 * px), int(520 * px)))
        line = tkfont.nametofont("TkDefaultFont").metrics("linespace")
        self.row_height = int(line * 2.1)  # big enough to tap
        self.bold = tkfont.nametofont("TkDefaultFont").copy()
        self.bold.configure(weight="bold")

        main = ttk.Frame(top, padding=int(10 * px))
        main.pack(fill="both", expand=True)
        main.columnconfigure(0, weight=1)
        main.rowconfigure(0, weight=1)
        lf = ttk.Frame(main)
        lf.grid(row=0, column=0, sticky="nsew")
        lf.columnconfigure(0, weight=1)
        lf.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(lf, columns=("n", "name", "folder"), show="headings", style="Play.Treeview",
                                 selectmode="extended")
        for col, text, w, stretch in (("n", "#", 50, False), ("name", "Name", 330, True),
                                      ("folder", "Folder", 200, True)):
            self.tree.heading(col, text=text, anchor="w")
            self.tree.column(col, width=int(w * px), stretch=stretch, anchor="w")
        sb = ttk.Scrollbar(lf, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")

        bf = ttk.Frame(main)
        bf.grid(row=0, column=1, sticky="ns", padx=(int(10 * px), 0))
        buttons = [("Play", self.play), None,
                   ("Add this file", self.add_current), ("Add files…", self.add_files),
                   ("Add folder…", self.add_folder), None,
                   ("Move up", lambda: self.move(-1)), ("Move down", lambda: self.move(1)),
                   ("Remove", self.remove), ("Clear", self.clear), None,
                   ("Open list…", self.open_list), ("Save list…", self.save_list)]
        self.buttons = {}
        for b in buttons:
            if b is None:
                ttk.Separator(bf).pack(fill="x", pady=int(5 * px))
                continue
            self.buttons[b[0]] = ttk.Button(bf, text=b[0], command=b[1], style="Play.TButton", width=13)
            self.buttons[b[0]].pack(fill="x", pady=int(2 * px))
        self.status = tk.StringVar()
        ttk.Label(main, textvariable=self.status).grid(row=1, column=0, columnspan=2, sticky="w",
                                                        pady=(int(8 * px), 0))

        self.tree.bind("<Double-1>", self.on_double)
        self.tree.bind("<Return>", lambda e: self.show_selected())
        self.tree.bind("<Delete>", lambda e: self.remove())
        self.tree.bind("<ButtonPress-1>", self.on_press, add="+")
        self.tree.bind("<B1-Motion>", self.on_drag, add="+")
        self.tree.bind("<<TreeviewSelect>>", lambda e: self.update_buttons())
        top.bind("<Escape>", lambda e: top.withdraw())
        self.drag = None
        panels.own(top)
        self.paint()
        r = wt.RECT()  # beside the 3D window's right edge, inside the screen
        user32.GetWindowRect(app.hwnd, ctypes.byref(r))
        top.update_idletasks()
        w, h = top.winfo_width(), top.winfo_height()
        x = min(r.right - w - int(30 * px), top.winfo_screenwidth() - w - int(20 * px))
        y = r.top + int(120 * px)
        tb = getattr(app, "toolbar", None)
        if tb is not None and getattr(tb, "hwnd", None):  # below the toolbar, so no button is covered
            t = wt.RECT()
            user32.GetWindowRect(tb.hwnd, ctypes.byref(t))
            if t.bottom > t.top:
                y = max(y, t.bottom + int(16 * px))
        top.geometry("+%d+%d" % (max(0, x), max(0, y)))

    # ---- view ------------------------------------------------------------------------
    def paint(self):
        c, px, style = self.panels.colors, self.panels.px, ttk.Style(self.top)
        style.configure("Play.Treeview", rowheight=self.row_height)
        style.configure("Play.TButton", padding=(int(10 * px), int(7 * px)))
        self.tree.tag_configure("current", font=self.bold, background=c.mark)
        self.tree.tag_configure("missing", foreground=c.off)
        theme.paint(self.top, c)

    def refresh(self):
        sel = [self.tree.index(i) for i in self.tree.selection()]
        self.tree.delete(*self.tree.get_children())
        cur = os.path.normcase(self.app.path or "") if self.app.in_playlist else ""
        for n, p in enumerate(self.app.playlist):
            tags = []
            if os.path.normcase(p) == cur:
                tags.append("current")
            if not os.path.isfile(p):
                tags.append("missing")
            folder = os.path.basename(os.path.dirname(p)) or os.path.dirname(p)
            self.tree.insert("", "end", values=(n + 1, os.path.basename(p), folder), tags=tags)
        kids = self.tree.get_children()
        keep = [kids[i] for i in sel if i < len(kids)]
        if keep:
            self.tree.selection_set(keep)
        n = len(self.app.playlist)
        videos = sum(1 for p in self.app.playlist if media.kind(p) == "video")
        models = sum(1 for p in self.app.playlist if media.kind(p) == "model")
        pics = n - videos - models
        self.status.set("Empty: add this file, files or a folder." if not n else
                        "%d file%s: %d picture%s, %d video%s%s. Play shows them as a slideshow; double-click "
                        "one to show it." % (n, "" if n == 1 else "s", pics, "" if pics == 1 else "s",
                                             videos, "" if videos == 1 else "s",
                                             ", %d 3D model%s" % (models, "" if models == 1 else "s") if models else ""))
        self.update_buttons()

    def update_buttons(self):
        has, sel = bool(self.app.playlist), bool(self.tree.selection())
        for name, on in (("Play", has), ("Move up", sel), ("Move down", sel), ("Remove", sel), ("Clear", has),
                         ("Save list…", has), ("Add this file", bool(self.app.path))):
            self.buttons[name].state(["!disabled"] if on else ["disabled"])

    def selected(self):
        return sorted(self.tree.index(i) for i in self.tree.selection())

    # ---- actions ---------------------------------------------------------------------
    def play(self):
        sel = self.selected()
        self.app.play_playlist(sel[0] if sel else 0, slideshow=True)

    def show_selected(self):
        sel = self.selected()
        if sel:
            self.app.play_playlist(sel[0], slideshow=False)

    def on_double(self, e):
        row = self.tree.identify_row(e.y)
        if row:
            self.app.play_playlist(self.tree.index(row), slideshow=False)

    def add_current(self):
        if self.app.path:
            self.app.add_to_playlist([self.app.path])

    def add_files(self):
        exts = ";".join("*" + e for e in sorted(media.IMAGE_EXT | media.VIDEO_EXT | media.MODEL_EXT))
        start = os.path.dirname(self.app.path) if self.app.path else self.app.settings.get("last_dir")
        files = self.panels.modal(dialogs.open_files, self.top, "Add to the play list",
                                  [("Pictures, videos and 3D models", exts), ("All files", "*.*")], start)
        if files:
            self.app.add_to_playlist([os.path.normpath(f) for f in files if media.kind(f)])

    def add_folder(self):
        start = os.path.dirname(self.app.path) if self.app.path else self.app.settings.get("last_dir")
        folder = self.panels.modal(dialogs.open_folder, self.top, "Add a folder to the play list", start)
        if folder:
            self.app.add_to_playlist(convert.collect([os.path.normpath(folder)], kinds=("image", "video", "model")))

    def move(self, d):
        sel = self.selected()
        if not sel:
            return
        pl = self.app.playlist
        order = sel if d < 0 else list(reversed(sel))
        moved = []
        for i in order:
            j = i + d
            if 0 <= j < len(pl) and j not in moved:
                pl[i], pl[j] = pl[j], pl[i]
                moved.append(j)
            else:
                moved.append(i)
        self.app.playlist_changed()
        kids = self.tree.get_children()
        self.tree.selection_set([kids[i] for i in moved])
        self.tree.see(kids[moved[0]])

    def remove(self):
        sel = set(self.selected())
        if sel:
            pl, app = self.app.playlist, self.app
            gap = None
            cur = os.path.normcase(app.path or "")
            for i, p in enumerate(pl):
                if app.in_playlist and i in sel and os.path.normcase(p) == cur:
                    gap = sum(1 for k in range(i) if k not in sel)  # next shows what followed it
            pl[:] = [p for i, p in enumerate(pl) if i not in sel]
            self.tree.selection_set(())
            app.playlist_changed(gap)

    def clear(self):
        n = len(self.app.playlist)
        if n and (n == 1 or self.panels.modal(dialogs.yes_no, self.top, "Clear the play list",
                                               "Remove all %d files from the play list?" % n)):
            self.app.playlist[:] = []
            self.app.playlist_changed()

    def open_list(self):
        path = self.panels.modal(dialogs.open_file, self.top, "Open a play list",
                                 [("Play lists", "*.m3u8;*.m3u"), ("All files", "*.*")],
                                 self.app.settings.get("playlist_dir"))
        if path:
            self.app.load_playlist(os.path.normpath(path), play=False)

    def save_list(self):
        path = self.panels.modal(dialogs.save_file, self.top, "Save the play list",
                                 [("Play list", "*.m3u8"), ("Play list (older programs)", "*.m3u")],
                                 self.app.settings.get("playlist_dir"), "Play list.m3u8", "m3u8")
        if path:
            try:
                write_m3u(path, self.app.playlist)
                self.app.settings["playlist_dir"] = os.path.dirname(path)
                self.status.set("Saved %s" % os.path.basename(path))
            except OSError as e:
                self.status.set("Could not save: %s" % e)

    # ---- drag to reorder ------------------------------------------------------------
    def on_press(self, e):
        row = self.tree.identify_row(e.y)
        self.drag = self.tree.index(row) if row else None

    def on_drag(self, e):
        if self.drag is None or len(self.tree.selection()) > 1:
            return
        row = self.tree.identify_row(e.y)
        if not row:
            return
        j = self.tree.index(row)
        if j != self.drag:
            pl = self.app.playlist
            pl.insert(j, pl.pop(self.drag))
            self.drag = j
            self.app.playlist_changed()
            kids = self.tree.get_children()
            self.tree.selection_set(kids[j])
