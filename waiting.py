"""
The hourglass: while the viewer fetches, buffers or works something out, it takes the place of the mouse
pointer on the picture, with a line beside it saying what is going on. Without a pointer there (a touch
screen, or the mouse elsewhere) it is in the middle of the picture.

Like the toolbar it is a popup window of its own, so Windows draws it in plain 2D on top of the 3D
picture; clicks go through it.
"""

import ctypes
import ctypes.wintypes as wt
import math
import time

import leiasr_core as core
import nav
import toolbar as tb

user32, kernel32 = core.user32, core.kernel32

WS_EX_TRANSPARENT = 0x00000020
DELAY = 0.35  # seconds something must take before the hourglass shows: no flicker for quick things
FALL, TURN, STEPS = 1.8, 0.5, 30  # seconds the sand runs, seconds to turn over, drawings for one round
IDLE = 2.5  # work in the background: shown this long after the mouse last moved

_u = ctypes.WinDLL("user32")  # a private copy, as in nav
_u.WindowFromPoint.argtypes, _u.WindowFromPoint.restype = [wt.POINT], wt.HWND


def hourglass(size, step, fg, sand):
    """One drawing of it, size pixels high and wide, as an RGBA picture."""
    from PIL import Image, ImageDraw
    n = 4 * size  # drawn bigger, then scaled down: smooth edges
    im = Image.new("RGBA", (n, n), fg + (0,))
    dr = ImageDraw.Draw(im)
    t = step / STEPS * (FALL + TURN)
    run = min(t / FALL, 1.0)  # how much of the sand has fallen
    c, w, h, neck = n / 2, 0.25 * n, 0.36 * n, 0.03 * n

    def half(y):
        """Half the width of the glass, this far above or below its neck."""
        return neck + (w - neck) * math.sin(min(abs(y) / h, 1.0) * math.pi / 2) ** 1.3

    def fill(a, b):
        ys = [a + (b - a) * i / 24 for i in range(25)]
        inner = [max(0.0, half(y) - 0.012 * n) for y in ys]
        dr.polygon([(c - x, c + y) for x, y in zip(inner, ys)] +
                   [(c + x, c + y) for x, y in reversed(list(zip(inner, ys)))], fill=sand + (255,))
    ys = [-h + 2 * h * i / 48 for i in range(49)]
    glass = [(c - half(y), c + y) for y in ys] + [(c + half(y), c + y) for y in reversed(ys)]
    dr.polygon(glass, fill=fg + (45,))
    if run < 1.0:
        fill(-0.72 * h * (1.0 - run) ** 0.6, 0.0)
        dr.line((c, c, c, c + 0.95 * h), fill=sand + (255,), width=max(1, int(0.03 * n)))
    if run > 0.0:
        fill(h - 0.72 * h * run ** 1.3, h)
    dr.line(glass + glass[:1], fill=fg + (255,), width=int(0.035 * n), joint="curve")
    for y in (-h, h):
        dr.rounded_rectangle((c - w - 0.06 * n, c + y - 0.045 * n, c + w + 0.06 * n, c + y + 0.045 * n), 0.04 * n,
                             fill=fg + (255,))
    if t > FALL:
        k = (t - FALL) / TURN
        im = im.rotate(-180.0 * k * k * (3 - 2 * k), Image.BICUBIC)
    return im.resize((size, size), Image.LANCZOS)


class Hourglass:
    def __init__(self, app):
        self.app = app
        self.hwnd = None
        self.visible = False
        self.instead = False  # it is where the pointer would be, which is hidden
        self.since = None  # when what is being waited for began
        self.hint = ("", 0.0)  # a short message without the hourglass, and until when
        self.mouse, self.moved = None, 0.0
        self.sig = None
        self.drawn = {}

    def create(self):
        self._wndproc = core.WNDPROC(lambda h, m, w, l: user32.DefWindowProcW(h, m, w, l))
        hinst = kernel32.GetModuleHandleW(None)
        wc = core.WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(core.WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.lpszClassName = "LeiaSRViewerHourglass"
        user32.RegisterClassExW(ctypes.byref(wc))
        self.hwnd = user32.CreateWindowExW(tb.WS_EX_TOOLWINDOW | tb.WS_EX_NOACTIVATE | tb.WS_EX_LAYERED | WS_EX_TRANSPARENT,
                                           wc.lpszClassName, "Please wait", core.WS_POPUP, 0, 0, 10, 10,
                                           self.app.hwnd, None, hinst, None)

    def say(self, text, secs=4.0):
        """A short message over the picture, when the toolbar that usually has it is hidden."""
        self.hint = (text, time.perf_counter() + secs)

    def tick(self, now, text, patient=False, delay=DELAY):
        """Called every frame. text: what is being waited for, or "". patient: it goes on in the background, so
        the pointer stays, and the hourglass is beside it while the mouse moves."""
        p = wt.POINT()
        user32.GetCursorPos(ctypes.byref(p))
        if (p.x, p.y) != self.mouse:
            self.mouse, self.moved = (p.x, p.y), now
        if not text:
            self.since = None
        elif self.since is None:
            self.since = now
        due = bool(text) and now - self.since >= delay and not user32.IsIconic(self.app.hwnd)
        here = due and _u.WindowFromPoint(p) == self.app.hwnd
        if due and patient and not (here and now - self.moved < IDLE):
            due = False
        instead = here and due and not patient
        if instead:
            user32.SetCursor(None)
        elif self.instead and _u.WindowFromPoint(p) == self.app.hwnd:
            user32.SetCursor(user32.LoadCursorW(None, ctypes.c_void_p(32512)))  # the arrow again
        self.instead = instead
        hint = self.hint[0] if now < self.hint[1] and not user32.IsIconic(self.app.hwnd) else ""
        if not due and not hint:
            if self.visible:
                self.visible = False
                self.sig = None
                user32.ShowWindow(self.hwnd, tb.SW_HIDE)
            return
        s = self.app.toolbar.scale()
        cw, ch = self.app.client_size()
        o = wt.POINT(0, 0)
        user32.ClientToScreen(self.app.hwnd, ctypes.byref(o))
        step = int((now % (FALL + TURN)) / (FALL + TURN) * STEPS) if due else None
        w, h, mid = self._size(text if due else hint, s, due, cw)
        left = False  # the text is on the left of the hourglass, near the right edge
        if here and due:
            away = int(26 * s) if patient else 0
            left = p.x + away + w - mid > o.x + cw
            x, y = p.x + (away if not left else -away) - (w - mid if left else mid), p.y + away - h // 2
        elif due:
            x, y = o.x + (cw - w) // 2, o.y + (ch - h) // 2
        else:
            x, y = o.x + (cw - w) // 2, o.y + ch - h - int(40 * s)
        sig = (text if due else hint, s, self.app.theme, step, left, x, y)
        if sig != self.sig:
            self.sig = sig
            nav.put_layered(self.hwnd, self._draw(text if due else hint, s, step, left, w, h), w, h, x, y, 255)
        if not self.visible:
            self.visible = True
            user32.ShowWindow(self.hwnd, tb.SW_SHOWNOACTIVATE)

    # ---- drawing ---------------------------------------------------------------------------
    def _fit(self, text, s, cw):
        """The text as it is shown: what the font can't draw left out, and cut to fit."""
        f = tb._font(("segoeui.ttf", "arial.ttf"), int(15 * s))
        text = " ".join("".join(c for c in text if ord(c) < 0x2E80 and not 0xFE00 <= ord(c) <= 0xFE0F).split())
        most = min(int(440 * s), int(0.6 * cw))
        if f.getlength(text) > most:
            while len(text) > 4 and f.getlength(text + "…") > most:
                text = text[:-1]
            text += "…"
        return text, f

    def _size(self, text, s, glass, cw):
        """Its width and height, and where the middle of the hourglass is across."""
        key = (text, s, glass, cw)
        if self.drawn.get("key") != key:
            self.drawn["key"], self.drawn["text"] = key, self._fit(text, s, cw)
        shown, f = self.drawn["text"]
        g = int(46 * s)
        pad = int(14 * s)
        return (g if glass else 0) + int(f.getlength(shown)) + (2 * pad if shown else 0), g, g // 2

    def _draw(self, text, s, step, left, w, h):
        """Premultiplied BGRA."""
        from PIL import Image, ImageChops, ImageDraw
        bg, _, _, _, fg, _, accent = tb.COLORS.get(self.app.theme, tb.COLORS["dark"])
        shown, f = self.drawn["text"]
        im = Image.new("RGBA", (w, h), bg + (0,))
        dr = ImageDraw.Draw(im)
        g = h if step is not None else 0
        dr.rounded_rectangle((0, 0, w - 1, h - 1), h // 2, fill=bg + (225,))
        if shown:
            dr.text((int(14 * s) if left or not g else g + int(8 * s), h // 2), shown, font=f, fill=fg + (255,), anchor="lm")
        if g:
            key = (g, step, fg)
            if key not in self.drawn:
                self.drawn[key] = hourglass(g, step, fg, (235, 170, 60))
            im.alpha_composite(self.drawn[key], (w - g if left else 0, 0))
        r, gr, b, a = im.split()
        return Image.merge("RGBA", [ImageChops.multiply(c, a) for c in (b, gr, r)] + [a]).tobytes()
