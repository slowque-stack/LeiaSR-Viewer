"""Help bubbles for the AI search window, like those of the viewer's own windows: rest the mouse on a control, or hold
a finger on it. The viewer's are not at hand here, as this window runs in another program, so they are made with tkinter.
"""

import ctypes
import ctypes.wintypes as wt
import tkinter as tk

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.GetMessageExtraInfo.restype = ctypes.c_ssize_t
user32.SetPropW.argtypes = [wt.HWND, wt.LPCWSTR, wt.HANDLE]
DELAY_MS = 600
COLORS = {  # background, border, title, text, key: as the viewer's
    "dark": ("#34363e", "#5c606c", "#f5f6fa", "#cdd0d8", "#96c8ff"),
    "light": ("#ffffff", "#bec2cc", "#181a20", "#464a56", "#005fb8"),
}


def from_touch():
    """True when the mouse message being handled was made from a touch or pen contact."""
    return (user32.GetMessageExtraInfo() & 0xFFFFFF00) == 0xFF515700


class Bubbles:
    """texts: {key: (title, text, keyboard key)}"""

    def __init__(self, top, texts, px, theme):
        self.top, self.texts, self.px = top, texts, px
        self.colors = COLORS.get(theme, COLORS["dark"])
        self.at = self.job = self.win = None
        self.held = False  # a finger held on it: it asked for the bubble, not for the action

    def add(self, widget, key):
        # press and hold would otherwise draw a ring and turn into a right click
        user32.SetPropW(widget.winfo_id(), "MicrosoftTabletPenServiceProperty", 1)
        widget.bind("<Enter>", lambda e: self.enter(widget, key), add="+")
        widget.bind("<Leave>", lambda e: self.off(), add="+")
        widget.bind("<ButtonPress-1>", lambda e: self.press(widget, key), add="+")
        widget.bind("<KeyPress>", lambda e: self.off(), add="+")
        return widget

    def enter(self, widget, key):
        self.off()
        self.job = self.top.after(DELAY_MS, lambda: self.show(widget, key, False))

    def press(self, widget, key):
        self.off()
        self.held = False
        if from_touch():
            self.job = self.top.after(DELAY_MS, lambda: self.show(widget, key, True))

    def wrap(self, command):
        """A button's command, unless a finger was held on it."""
        def run():
            held, self.held = self.held, False
            self.off()
            if not held:
                command()
        return run

    def show(self, widget, key, held):
        self.job = None
        if not widget.winfo_exists() or not widget.winfo_viewable():
            return
        self.at, self.held = widget, held
        title, text, keys = self.texts[key]
        bg, border, fg, sub, accent = self.colors
        px = self.px
        self.win = w = tk.Toplevel(self.top, bg=border)
        w.withdraw()
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        w.attributes("-disabled", True)  # never takes the mouse or the keyboard
        box = tk.Frame(w, bg=bg, padx=int(12 * px), pady=int(9 * px))
        box.pack(padx=1, pady=1)
        rows = [(title, fg, ("Segoe UI Semibold", 11)), (text, sub, ("Segoe UI", 10))]
        if keys:
            rows.append(("Key: " + keys, accent, ("Segoe UI", 10)))
        for words, color, font in rows:
            tk.Label(box, text=words, bg=bg, fg=color, font=font, justify="left", anchor="w", bd=0,
                     wraplength=int(340 * px)).pack(fill="x", pady=int(2 * px))
        w.update_idletasks()
        bw, bh = w.winfo_reqwidth(), w.winfo_reqheight()
        left, top, right, bottom = self.area(widget)
        gap = int((24 if held else 6) * px)
        x = max(left + 4, min(widget.winfo_rootx() + (widget.winfo_width() - bw) // 2, right - bw - 4))
        y = widget.winfo_rooty() - bh - gap
        if y < top + 4:  # no room above it
            y = min(widget.winfo_rooty() + widget.winfo_height() + gap, bottom - bh - 4)
        w.geometry("%dx%d+%d+%d" % (bw, bh, x, y))
        w.deiconify()

    @staticmethod
    def area(widget):
        """The part of the widget's monitor that windows may use."""
        class Info(ctypes.Structure):
            _fields_ = [("size", wt.DWORD), ("all", wt.RECT), ("work", wt.RECT), ("flags", wt.DWORD)]
        i = Info()
        i.size = ctypes.sizeof(Info)
        user32.MonitorFromWindow.restype = wt.HANDLE
        user32.GetMonitorInfoW.argtypes = [wt.HANDLE, ctypes.c_void_p]
        user32.GetMonitorInfoW(user32.MonitorFromWindow(wt.HWND(widget.winfo_id()), 2), ctypes.byref(i))
        return i.work.left, i.work.top, i.work.right, i.work.bottom

    def off(self):
        if self.job is not None:
            self.top.after_cancel(self.job)
            self.job = None
        self.at = None
        if self.win is not None:
            self.win.destroy()
            self.win = None
