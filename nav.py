"""
On-screen navigation tools for 3D models and panoramas, at the right edge of the picture: an axis ball that shows
how the model is turned and turns it, a ring around it that leans the view, and buttons to move, zoom,
zoom to a zone and reset.

Like the toolbar it is a popup window of its own, so Windows draws it in plain 2D on top of the 3D
picture. It is see-through, clicks beside its parts reach the picture, and it fades away when nobody
has moved the mouse or touched the picture for a while.
"""

import ctypes
import ctypes.wintypes as wt
import math
import time

import numpy as np

import leiasr_core as core
import tkloop
import toolbar as tb

user32, gdi32, kernel32 = core.user32, core.gdi32, core.kernel32

WM_MOUSEWHEEL, WM_LBUTTONDBLCLK = 0x020A, 0x0203
FADE = 0.3  # seconds to fade away
BALL, RING, RING_IN = 56.0, 74.0, 60.0  # radii of the axis ball and of the ring around it, at 100 % scaling
PAD, BTN_W, BTN_H, GAP = 4.0, 72.0, 50.0, 4.0
WIDTH = 2 * (RING + PAD)
HEIGHT = WIDTH + 3 * (BTN_H + GAP)  # with all buttons
AXES = [("X", (235, 72, 88)), ("Y", (118, 190, 40)), ("Z", (64, 140, 250))]

BUTTONS = [("move", "\uE7C2", "Move"), ("zoom", "\uE8A3", "Zoom"), ("zone", "\uE7A8", "Zoom zone"),
           ("reset", "\uE80F", "Reset")]
GOTO = ("goto", "\uE816", "Go to")  # for 3D models only: as wide as two, below the others
TIPS = {
    "ball": ("Turn", "Drag the ball to turn the model. Tap X, Y or Z to see it from that side, and tap again to see it "
             "from the opposite side. Inside a scene, tap to look that way.", ""),
    "ring": ("Lean", "Drag the ring round to lean the view to the left or right, for a model or a scene that isn't "
             "level. It catches at level.", ""),
    "move": ("Move", "Hold and drag to move the model; inside a scene, to step sideways, up and down.",
             "right-drag on the picture"),
    "zoom": ("Zoom", "Hold and drag up to come closer, down to go back.", "mouse wheel, + / −"),
    "zone": ("Zoom to a zone", "Tap, then drag a rectangle on the picture: that part fills the window, and the model "
             "then turns around it. Tap again to leave it.", "Z"),
    "goto": ("Go to", "Tap, then point at a place in the model: a line in 3D shows the way. Click to go there, at the same "
             "zoom. Dragging still turns the view. Tap again to stop.", "C"),
    "reset": ("Reset view", "Show the whole model again, as when it was opened.", "Home"),
}


# the same for a panorama, where they differ
PANO_TIPS = {
    "ball": ("Look around", "Drag the ball to look around. Tap F, B, L, R, U or D to look to the front, back, left, "
             "right, up or down.", ""),
    "ring": ("Lean", "Drag the ring round to lean the view to the left or right, for a panorama that isn't level. It "
             "catches at level.", ""),
    "move": ("View", "How the panorama is drawn: normal, wide, little planet, tunnel or the whole map. Tap for the "
             "next one.", "V"),
    "zoom": ("Zoom", "Hold and drag up to zoom in, down to see more at once.", "mouse wheel, + / −"),
    "zone": ("Zoom to a zone", "Tap, then drag a rectangle on the picture: you turn to it, and it fills the window. "
             "Tap again to leave it.", "Z"),
    "reset": ("Reset view", "Look ahead again, as when it was opened.", "Home"),
}
# and for an ordinary picture or video that is zoomed in: it has no ball and no ring
FLAT_TIPS = {
    "move": ("Move", "Hold and drag to see another part of the picture.", "drag on the picture"),
    "zoom": ("Zoom", "Hold and drag up to zoom in, down to zoom out.", "mouse wheel, + / −"),
    "zone": ("Zoom to a zone", "Tap, then drag a rectangle on the picture: that part fills the window. Tap again to "
             "leave it.", "Z"),
    "reset": ("Reset view", "Show the whole picture again.", "Home, for pictures"),
}
PANO_LABELS = {"normal": "Normal", "wide": "Wide", "planet": "Planet", "tunnel": "Tunnel", "map": "Map"}


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("op", ctypes.c_ubyte), ("flags", ctypes.c_ubyte), ("alpha", ctypes.c_ubyte), ("fmt", ctypes.c_ubyte)]


# A private copy of the DLLs, so these prototypes don't disturb the ones other modules set
_u, _g = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
_u.GetDC.argtypes, _u.GetDC.restype = [wt.HWND], wt.HDC
_u.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
_u.UpdateLayeredWindow.argtypes = [wt.HWND, wt.HDC, ctypes.POINTER(wt.POINT), ctypes.POINTER(wt.SIZE), wt.HDC,
                                   ctypes.POINTER(wt.POINT), wt.COLORREF, ctypes.POINTER(BLENDFUNCTION), wt.DWORD]
_g.CreateCompatibleDC.argtypes, _g.CreateCompatibleDC.restype = [wt.HDC], wt.HDC
_g.CreateDIBSection.argtypes = [wt.HDC, ctypes.POINTER(tb.BITMAPINFOHEADER), wt.UINT,
                                ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD]
_g.CreateDIBSection.restype = wt.HANDLE
_g.SelectObject.argtypes, _g.SelectObject.restype = [wt.HDC, wt.HANDLE], wt.HANDLE
_g.DeleteObject.argtypes = [wt.HANDLE]
_g.DeleteDC.argtypes = [wt.HDC]


def put_layered(hwnd, image, w, h, x, y, alpha):
    """Show a picture (premultiplied BGRA) as a see-through window at x, y."""
    bi = tb.BITMAPINFOHEADER()
    bi.biSize = ctypes.sizeof(tb.BITMAPINFOHEADER)
    bi.biWidth, bi.biHeight, bi.biPlanes, bi.biBitCount = w, -h, 1, 32
    bits = ctypes.c_void_p()
    screen = _u.GetDC(None)
    dc = _g.CreateCompatibleDC(screen)
    bmp = _g.CreateDIBSection(dc, ctypes.byref(bi), 0, ctypes.byref(bits), None, 0)
    if bmp:
        old = _g.SelectObject(dc, bmp)
        ctypes.memmove(bits, image, w * h * 4)
        _u.UpdateLayeredWindow(hwnd, screen, ctypes.byref(wt.POINT(x, y)), ctypes.byref(wt.SIZE(w, h)), dc,
                               ctypes.byref(wt.POINT(0, 0)), 0, ctypes.byref(BLENDFUNCTION(0, 0, alpha, 1)), 2)
        _g.SelectObject(dc, old)
        _g.DeleteObject(bmp)
    _g.DeleteDC(dc)
    _u.ReleaseDC(None, screen)


class Navigator:
    def __init__(self, app, on=True):
        self.app = app
        self.on = on  # the user wants it
        self.hwnd = None
        self.visible = False
        self.alpha = 0.0
        self.last_use = 0.0
        self.last_tick = 0.0
        self.hover = self.held = None  # "ball", "ring", a button, or (axis, sign)
        self.at = (0, 0)  # the mouse while something is held
        self.moved = False
        self.lean = 0.0  # the ring while it is dragged, before it catches
        self.tracking = False
        self.touch = False
        self.hover_since = 0.0
        self.s = 1.0
        self.sig = self.place = None
        self.image = None  # premultiplied BGRA
        self.fonts = {}
        self.base = self.btn_key = self.btn_img = None  # parts already drawn
        self.bubble = tb.Bubble(self)
        self.tips = {k: tb.Tip(t) for k, t in TIPS.items()}
        self.pano_tips = {k: tb.Tip(t) for k, t in PANO_TIPS.items()}
        self.flat_tips = {k: tb.Tip(t) for k, t in FLAT_TIPS.items()}

    def create(self):
        self._wndproc = core.WNDPROC(tkloop.wrap(self._proc))
        hinst = kernel32.GetModuleHandleW(None)
        wc = core.WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(core.WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(32649))  # IDC_HAND
        wc.lpszClassName = "LeiaSRViewerNavigator"
        user32.RegisterClassExW(ctypes.byref(wc))
        self.hwnd = user32.CreateWindowExW(tb.WS_EX_TOOLWINDOW | tb.WS_EX_NOACTIVATE | tb.WS_EX_LAYERED,
                                           wc.lpszClassName, "Navigation", core.WS_POPUP, 0, 0, 10, 10,
                                           self.app.hwnd, None, hinst, None)
        tb.disable_press_and_hold(self.hwnd)
        self.bubble.create(self.hwnd, "LeiaSRViewerNavBubble")

    # ---- showing ---------------------------------------------------------------------------
    def view(self):
        """What the tools work on: a 3D model, a panorama, or an ordinary picture or video, zoomed in or not (the
        Navigation button is on for those, so the tools have to show when it is pressed)."""
        return self.app.zoomable()

    def flat(self):
        """An ordinary picture, with the buttons only."""
        return not hasattr(self.view(), "rotation")

    def buttons(self):
        return BUTTONS + [GOTO] if hasattr(self.view(), "go_to") else BUTTONS

    def height(self):
        """At 100 % scaling, of what is shown now."""
        return (0 if self.flat() else WIDTH) + (len(self.buttons()) + 1) // 2 * (BTN_H + GAP)

    def poke(self):
        """The picture is being used: show the tools, and start the time until they fade again."""
        self.last_use = time.perf_counter()

    def set_on(self, on):
        self.on = on
        self.poke()
        self.tick(self.last_use)

    def tick(self, now):
        """Called every frame."""
        secs, self.last_tick = min(now - self.last_tick, 0.1), now
        if not self.on or self.app.bare or self.view() is None or user32.IsIconic(self.app.hwnd):
            self._hide()
            return
        if self.hover is not None and self.held is None and not self._cursor_inside():
            self._hovering(None)  # it left without a word
        if self.held is not None or self.hover is not None or self.app.zone is not None or self.app.toolbar.pinned:
            self.last_use = now
        if now - self.last_use <= tb.HIDE_AFTER:
            self.alpha = 1.0
        elif self.visible:
            self.alpha = max(0.0, self.alpha - secs / FADE)
            if self.alpha == 0.0:
                self._hide()
        if not self.visible and self.alpha > 0.0:
            self.visible, self.sig, self.place = True, None, None
            self.refresh()
            user32.ShowWindow(self.hwnd, tb.SW_SHOWNOACTIVATE)
        self.refresh()
        if self.hover is not None and self.held is None and not self.touch and self.bubble.shown_for is None \
                and now - self.hover_since > tb.TIP_DELAY_MS / 1000.0:
            self._tip()

    def _cursor_inside(self):
        p, r = wt.POINT(), wt.RECT()
        user32.GetCursorPos(ctypes.byref(p))
        user32.GetWindowRect(self.hwnd, ctypes.byref(r))
        return r.left <= p.x < r.right and r.top <= p.y < r.bottom

    def _hide(self):
        self.alpha = 0.0
        if self.visible:
            self.visible = False
            self._drop()
            self.hover = None
            self.bubble.hide()
            user32.ShowWindow(self.hwnd, tb.SW_HIDE)

    def refresh(self):
        """Redraw if anything shown changed, and keep it at the right edge of the picture."""
        v = self.view()
        if not self.visible or v is None:
            return
        cw, ch = self.app.client_size()
        self.s = s = max(0.4, min(self.app.toolbar.scale(), ch / (1.6 * HEIGHT), cw / (4.0 * WIDTH)))
        rot = None if self.flat() else v.axes()
        zone = (self.app.zone is not None, self.app.going)  # which of the buttons are lit
        sig = (s, self.app.theme, rot is not None and rot.round(3).tobytes(), round(v.roll, 1), self.hover, self.held, zone, getattr(v, "proj", None))
        o = wt.POINT(0, 0)
        user32.ClientToScreen(self.app.hwnd, ctypes.byref(o))
        w, h = int(round(WIDTH * s)), int(round(self.height() * s))
        x, y = cw - w - int(10 * s), max(0, (ch - h) // 2)
        bar = self.app.toolbar
        if bar.visible and x < (cw + bar.size[0]) // 2:  # below a toolbar that reaches this far
            y = max(y, min(bar.size[1] + int(16 * s), ch - h))
        place = (o.x + x, o.y + y, int(255 * self.alpha))
        if sig != self.sig:
            self.image = self._render(rot, v.roll, w, h, zone)
        elif place == self.place:
            return
        self.sig, self.place = sig, place
        put_layered(self.hwnd, self.image, w, h, *place)

    # ---- drawing ---------------------------------------------------------------------------
    def _font(self, names, size):
        key = (names, size)
        if key not in self.fonts:
            if len(self.fonts) > 20:
                self.fonts.clear()
            self.fonts[key] = tb._font(names, size)
        return self.fonts[key]

    def _dots(self, rot):
        """The six ends of the axes, back to front: (depth, axis, sign, x, y), in ball radii, y down. In a
        panorama what you look at is in front, not what is behind you."""
        front = -1 if hasattr(self.view(), "names") else 1
        out = []
        for i in range(3):
            for sign in (1, -1):
                x, y, z = rot[:, i] * sign * 0.80
                out.append((z * front, i, sign, x, -y))
        return sorted(out)

    def _render(self, rot, roll, w, h, zone):
        from PIL import Image, ImageDraw
        bg, btn, btn_hi, on, fg, _, _ = tb.COLORS.get(self.app.theme, tb.COLORS["dark"])
        busy = self.held if self.held is not None else self.hover
        if rot is None:
            return self._buttons(w, h, 0, busy, zone, btn, btn_hi, on, fg).tobytes()
        ss = 2 if self.s >= 1.5 else 3  # drawn this many times bigger and scaled down, for smooth edges
        k = self.s * ss
        ball, c = BALL * k, WIDTH / 2 * k
        mid = (RING + RING_IN) / 2 * k

        def disc(x, y, r, **kw):
            d.ellipse((x - r, y - r, x + r, y + r), **kw)

        part = "ball" if isinstance(busy, tuple) else busy if busy in ("ball", "ring") else None
        key = (k, part, bg)
        if self.base is None or self.base[0] != key:  # the ring and the ball, without the axes
            size = int(math.ceil(WIDTH * self.s)) * ss
            im = Image.new("RGBA", (size, size), (*bg, 0))
            d = ImageDraw.Draw(im)
            disc(c, c, RING * k, fill=(*(btn_hi if part == "ring" else bg), 150))
            disc(c, c, RING_IN * k, fill=(*bg, 0))
            for a in range(0, 360, 90):
                x, y = math.sin(math.radians(a)), math.cos(math.radians(a))
                disc(c + x * mid, c - y * mid, 1.3 * k, fill=(*fg, 110))
            disc(c, c, ball, fill=(*(btn_hi if part == "ball" else bg), 165), outline=(*fg, 70), width=max(1, int(k)))
            self.base = (key, im)
        im = self.base[1].copy()
        d = ImageDraw.Draw(im)
        a = math.radians(roll)  # the mark on the ring: the model's up
        disc(c - math.sin(a) * mid, c - math.cos(a) * mid, 0.36 * (RING - RING_IN) * k, fill=(*fg, 255))
        f = self._font(("segoeuib.ttf", "arialbd.ttf"), int(13 * k))
        names = getattr(self.view(), "names", None)
        dim = 0.38 if self.app.theme == "dark" else 0.2
        for z, i, sign, x, y in self._dots(rot):
            name, col = AXES[i]
            near = 1.0 - dim * (1.0 - z / 0.80) / 2.0  # what points away from you is dimmer
            col = tuple(int(b + (v - b) * near) for v, b in zip(col, bg))
            lit = busy == (i, sign)
            x, y = c + x * ball, c + y * ball
            if names:  # a panorama's: the directions, with the way ahead marked
                if names[i, sign] == "F":
                    d.line((c, c, x, y), fill=(*col, 255), width=int(3 * k))
                disc(x, y, 11 * k, fill=(*col, 255), outline=(255, 255, 255, 255) if lit else None, width=int(1.5 * k))
                d.text((x, y), names[i, sign], font=f, fill=(255, 255, 255, 255), anchor="mm")
            elif sign > 0:
                d.line((c, c, x, y), fill=(*col, 255), width=int(3 * k))
                disc(x, y, 11 * k, fill=(*col, 255), outline=(255, 255, 255, 255) if lit else None, width=int(1.5 * k))
                d.text((x, y), name, font=f, fill=(255, 255, 255, 255), anchor="mm")
            else:
                disc(x, y, (11 if lit else 7) * k, fill=(*(int(b + (v - b) * 0.45) for v, b in zip(col, bg)), 255),
                     outline=(*((255, 255, 255) if lit else col), 255), width=int(1.5 * k))
                if lit:
                    d.text((x, y), "−" + name, font=self._font(("segoeuib.ttf", "arialbd.ttf"), int(11 * k)),
                           fill=(255, 255, 255, 255), anchor="mm")
        im = im.convert("RGBa").reduce(ss)  # with the colours multiplied by the alpha, as Windows wants them
        out = np.zeros((h, w, 4), np.uint8)
        top = min(h, im.height)
        a = np.asarray(im)[:top, :w]
        out[:top, :a.shape[1]] = a[..., (2, 1, 0, 3)]
        out[top:] = self._buttons(w, h - top, top, busy, zone, btn, btn_hi, on, fg)
        return out.tobytes()

    def _buttons(self, w, h, top, busy, zone, btn, btn_hi, on, fg):
        """The buttons' part of the picture; they change less often than the ball."""
        from PIL import Image, ImageDraw
        proj = getattr(self.view(), "proj", None)
        key = (w, h, top, busy if isinstance(busy, str) else None, zone, btn, proj, len(self.buttons()))
        if self.btn_key == key:
            return self.btn_img
        s = self.s
        im = Image.new("RGBA", (w, h), (*btn, 0))
        d = ImageDraw.Draw(im)
        icon_f = self._font(("SegoeIcons.ttf", "segmdl2.ttf"), max(8, int(18 * s)))
        label_f = self._font(("segoeui.ttf", "arial.ttf"), max(7, int(11.5 * s)))
        for name, glyph, label in self.buttons():
            if proj and name == "move":
                glyph, label = "\uE7B3", PANO_LABELS[proj]
            x0, y0, x1, y1 = self._rect(name)
            lit = name == "zone" and zone[0] or name == "goto" and zone[1]
            y0, y1 = y0 - top, y1 - top
            d.rounded_rectangle((x0, y0, x1 - 1, y1 - 1), 6 * s, fill=(*(on if lit else btn_hi if busy == name else btn),
                                                                      225))
            col = (255, 255, 255, 255) if lit else (*fg, 255)
            d.text(((x0 + x1) / 2, y0 + 18 * s), glyph, font=icon_f, fill=col, anchor="mm")
            d.text(((x0 + x1) / 2, y1 - 11 * s), label, font=label_f, fill=col, anchor="mm")
        self.btn_key, self.btn_img = key, np.asarray(im.convert("RGBa"))[..., (2, 1, 0, 3)]
        return self.btn_img

    # ---- input -----------------------------------------------------------------------------
    def _rect(self, name):
        i = [b[0] for b in (*BUTTONS, GOTO)].index(name)
        x = (WIDTH - 2 * BTN_W - GAP) / 2 + (i % 2) * (BTN_W + GAP)
        y = (0 if self.flat() else WIDTH) + GAP / 2 + (i // 2) * (BTN_H + GAP)
        return tuple(int(round(v * self.s)) for v in (x, y, x + (2 * BTN_W + GAP if name == "goto" else BTN_W), y + BTN_H))

    def _hit(self, x, y):
        for name, _, _ in self.buttons():
            x0, y0, x1, y1 = self._rect(name)
            if x0 <= x < x1 and y0 <= y < y1:
                return name
        if self.flat():
            return None
        c = WIDTH / 2 * self.s
        x, y = (x - c) / self.s, (y - c) / self.s
        r = math.hypot(x, y)
        if r > RING:
            return None
        if r > (RING_IN + BALL) / 2:
            return "ring"
        for _, i, sign, dx, dy in reversed(self._dots(self.view().axes()) if self.view() else []):  # nearest first
            if math.hypot(x - dx * BALL, y - dy * BALL) <= 12:
                return i, sign
        return "ball"

    def _tip(self):
        part = "ball" if isinstance(self.hover, tuple) else self.hover
        tips = self.flat_tips if self.flat() else self.pano_tips if hasattr(self.view(), "proj") else self.tips
        if part not in tips:
            return
        r = wt.RECT()
        user32.GetWindowRect(self.hwnd, ctypes.byref(r))
        s = self.app.toolbar.scale()
        y = r.top + (self._rect(part)[1] if part in [b[0] for b in self.buttons()] else int(20 * self.s))
        self.bubble.show(tips[part], (r.left - int(195 * s), y), s, self.app.theme)

    def _hovering(self, part):
        self.last_use = time.perf_counter()
        if part != self.hover:
            self.hover, self.hover_since = part, self.last_use
            self.bubble.hide()

    def _angle(self, x, y):
        c = WIDTH / 2 * self.s
        return math.degrees(math.atan2(c - y, x - c))

    def _down(self, x, y):
        self._hovering(self._hit(x, y))
        self.bubble.hide()
        self.hover_since = math.inf  # whoever uses it needs no help: not until the mouse goes elsewhere
        self.held, self.at, self.moved = self.hover, (x, y), False
        v = self.view()
        self.lean = v.roll if v is not None else 0.0
        self.refresh()

    def _drag(self, x, y):
        """The mouse moved while something is held."""
        v, what, (x0, y0) = self.view(), self.held, self.at
        if v is None or what is None:
            return
        if not self.moved and max(abs(x - x0), abs(y - y0)) < 4 * self.s:
            return  # it may still be a tap
        self.moved = True
        self.at = (x, y)
        dx, dy = x - x0, y - y0
        app = self.app
        if what == "ball" or isinstance(what, tuple):
            self.held = self.hover = "ball"
            app.change_views(lambda v: v.turn_ball(dx / (BALL * self.s), dy / (BALL * self.s)), turn=True)
        elif what == "ring":
            self.lean += (self._angle(x, y) - self._angle(x0, y0) + 180.0) % 360.0 - 180.0
            level = round(self.lean / 90.0) * 90.0
            app.change_views(lambda v: v.set_roll(level if abs(self.lean - level) < 3.0 else self.lean), turn=True)
        elif what == "move":
            if not hasattr(v, "proj"):
                app.pan_model(dx, dy)
        elif what == "zoom":
            app.zoom_model(math.exp(-dy / (110.0 * self.s)))
        app.dirty = True

    def _up(self, x, y):
        what, moved = self.held, self.moved
        self._drop()
        v = self.view()
        if v is None or what is None or moved or self._hit(x, y) != what:
            return
        app = self.app
        if isinstance(what, tuple) and not self.flat():
            app.change_views(lambda v: v.glide(lambda: v.look_along(*what)), turn=True)
        elif what == "reset":
            app.reset_model()
        elif what == "zone":
            app.arm_zone()
        elif what == "goto":
            app.arm_goto()
        elif what == "move" and hasattr(v, "proj"):
            app.next_proj()
        elif what == "move":
            app.show_note("hold Move and drag to move the %s" % ("picture" if self.flat() else "model"))
        elif what == "zoom":
            app.show_note("hold Zoom and drag up or down")

    def _drop(self):
        self.held = None

    def _proc(self, hwnd, msg, wp, lp):
        x, y = ctypes.c_short(lp & 0xFFFF).value, ctypes.c_short(lp >> 16 & 0xFFFF).value
        if msg == tb.WM_MOUSEACTIVATE:
            return tb.MA_NOACTIVATE  # keep the keyboard on the viewer
        if msg == core.WM_ERASEBKGND:
            return 1
        if msg == tb.WM_MOUSEMOVE:
            if not self.tracking:
                tme = tb.TRACKMOUSEEVENT(ctypes.sizeof(tb.TRACKMOUSEEVENT), 0x2, hwnd, 0)  # TME_LEAVE
                user32.TrackMouseEvent(ctypes.byref(tme))
                self.tracking = True
            self.touch = tb.from_touch()
            if self.held is not None:
                self._drag(x, y)
            elif not self.touch:
                self._hovering(self._hit(x, y))
            return 0
        if msg == tb.WM_MOUSELEAVE:
            self.tracking = False
            if self.held is None:
                self.hover = None
                self.bubble.hide()
            return 0
        if msg in (tb.WM_LBUTTONDOWN, WM_LBUTTONDBLCLK):
            user32.SetCapture(hwnd)
            self._down(x, y)
            return 0
        if msg == tb.WM_LBUTTONUP:
            self._up(x, y)
            user32.ReleaseCapture()
            return 0
        if msg in (tb.WM_CAPTURECHANGED, tb.WM_POINTERCAPTURECHANGED):
            self._drop()
            return 0
        # a finger or pen: handled here as it moves, so no mouse clicks follow (see toolbar.py)
        if msg in (tb.WM_POINTERDOWN, tb.WM_POINTERUPDATE, tb.WM_POINTERUP):
            p = wt.POINT(x, y)
            user32.ScreenToClient(hwnd, ctypes.byref(p))
            self.touch = True
            if msg == tb.WM_POINTERDOWN:
                self._down(p.x, p.y)
            elif msg == tb.WM_POINTERUPDATE:
                self._drag(p.x, p.y)
            else:
                self._up(p.x, p.y)
                self.hover = None
                self.poke()
            return 0
        if msg == WM_MOUSEWHEEL:
            self.poke()
            self.app.zoom_model(1.15 ** (ctypes.c_short(wp >> 16 & 0xFFFF).value / 120.0))
            return 0
        if msg == core.WM_CLOSE:
            return 0
        return user32.DefWindowProcW(hwnd, msg, wp, lp)
