"""
The layers' tabs on the picture: each layer has one at the corner of its picture. Drag it, and the layer goes along.

Popup windows like the navigation tools, so Windows draws them in plain 2D over the 3D picture, and they go away with
those when nobody touches anything.
"""

import ctypes
import ctypes.wintypes as wt
import math
import time

import leiasr_core as core
import nav
import tkloop
import toolbar as tb

user32, kernel32 = core.user32, core.kernel32

HEIGHT, MOST, GRIP = 30.0, 450.0, 30.0  # at 100 % scaling: a tab, its longest, and each of the parts at its ends
DOUBLE = 0.4  # seconds between two taps
LINK, LOCK, SIZE, LIFT, TURN = "\uE71B", "\uE72E", "\uE740", "\uE8CB", "\uE7AD"
SWITCHES = ("show", "\uE7B3", "\uED1A"), ("link", LINK, LINK), ("lock", LOCK, "\uE785")  # at the left: on, off. Tap them
ORDER = ("down", "\uE70D"), ("up", "\uE70E")  # after those, with the layer's number between them, when there are more
GRIPS = ("turn", TURN), ("lift", LIFT), ("size", SIZE)  # from left to right
ORDER_W = 2.6  # how wide that is, in signs
TAPS = tuple(k[0] for k in SWITCHES + ORDER)
TIPS = {
    "move": ("Layer", "Drag the tab to move its layer anywhere on the picture, or a 3D model over the ground; linked layers come along. Tap to pick the layer, "
             "double-tap to put it back.", ""),
    "show": ("Show", "Tap to hide the layer, and again to show it. A hidden layer keeps its tab, its place and its settings.",
             "Space in the Layers list"),
    "link": ("Link", "Tap to link the layer or unlink it. What you do to one linked layer is done to all of them.", "K in the Layers list"),
    "lock": ("Lock", "Tap to lock the layer or unlock it. A locked layer isn't moved, changed or replaced.", "L in the Layers list"),
    "up": ("Up", "Tap to put the layer over the next one. The number says where it is: 1 is at the bottom.", "Move up in the Layers window"),
    "down": ("Down", "Tap to put the layer under the one below it. The number says where it is: 1 is at the bottom.",
             "Move down in the Layers window"),
    "lift": ("Depth, height", "Hold and drag up to bring the layer out of the screen, towards you, or down to push it back. A 3D "
             "model on the ground goes up and down.", "Alt and the mouse wheel"),
    "turn": ("Turn", "Hold and drag to the left or right to turn the picture or the model around, up or down to tilt it. Turn the "
             "mouse wheel here to let it lean left or right.", "Alt and the middle mouse button on the picture"),
    "size": ("Size", "Hold and drag to the right to make the layer bigger, to the left to make it smaller.",
             "mouse wheel on the tab, or Ctrl+Alt and the wheel on the picture"),
}


class Tab:
    def __init__(self, hwnd):
        self.hwnd = hwnd
        self.layer = None
        self.sig = self.place = self.image = None
        self.rect = (0, 0, 0, 0)  # in the 3D window: x, y, width, height


class Tabs:
    def __init__(self, app):
        self.app = app
        self.pool = []  # one window for each layer there has been at once
        self.alpha = 0.0
        self.last_use = self.last_tick = 0.0
        self.hover = None  # (tab, "move" or one of the parts)
        self.held = None   # the same
        self.at = self.start = (0, 0)  # the mouse on the screen: last, and when the tab was pressed
        self.moved = False
        self.free = None   # where the layer would be without catching at its own place
        self.tapped = (None, 0.0)
        self.hover_since = 0.0
        self.touch = False
        self.fonts = {}
        self.bubble = tb.Bubble(self)
        self.tips = {k: tb.Tip(t) for k, t in TIPS.items()}

    def create(self):
        self._wndproc = core.WNDPROC(tkloop.wrap(self._proc))
        wc = core.WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(core.WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = kernel32.GetModuleHandleW(None)
        wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(32649))  # IDC_HAND
        wc.lpszClassName = "LeiaSRViewerLayerTab"
        user32.RegisterClassExW(ctypes.byref(wc))
        self.bubble.create(self.app.hwnd, "LeiaSRViewerTabBubble")

    def _window(self):
        hwnd = user32.CreateWindowExW(tb.WS_EX_TOOLWINDOW | tb.WS_EX_NOACTIVATE | tb.WS_EX_LAYERED, "LeiaSRViewerLayerTab",
                                      "Layer", core.WS_POPUP, 0, 0, 10, 10, self.app.hwnd, None,
                                      kernel32.GetModuleHandleW(None), None)
        tb.disable_press_and_hold(hwnd)
        return Tab(hwnd)

    # ---- showing ---------------------------------------------------------------------------
    def wanted(self):
        a = self.app
        return not a.bare and not a.active.card_args and not user32.IsIconic(a.hwnd) and a.zone is None and \
            (len(a.layers) > 1 or a.active.moved() or a.active.grounded)

    def tick(self, now):
        """Called every frame."""
        secs, self.last_tick = min(now - self.last_tick, 0.1), now
        if not self.wanted():
            self._hide()
            return
        if self.hover is not None and self.held is None and not self._cursor_on(self.hover[0]):
            self._hovering(None)
        if self.held is not None or self.hover is not None or self.app.toolbar.pinned:
            self.last_use = now
        if now - max(self.last_use, self.app.nav.last_use) <= tb.HIDE_AFTER:
            self.alpha = 1.0
        else:
            self.alpha = max(0.0, self.alpha - secs / nav.FADE)
            if self.alpha == 0.0:
                self._hide()
                return
        self.refresh()
        if self.hover is not None and self.held is None and not self.touch and self.bubble.shown_for is None and \
                now - self.hover_since > tb.TIP_DELAY_MS / 1000.0:
            r, s = wt.RECT(), self.app.toolbar.scale()
            user32.GetWindowRect(self.hover[0].hwnd, ctypes.byref(r))
            above = r.top > int(170 * s)
            self.bubble.show(self.tips[self.hover[1]], ((r.left + r.right) // 2, r.top - int(6 * s) if above else
                                                        r.bottom + int(6 * s)), s, self.app.theme, above=above)

    def _hide(self):
        self.alpha = 0.0
        self.held = self.hover = None
        self.bubble.hide()
        for t in self.pool:
            self._put_away(t)

    @staticmethod
    def _put_away(t):
        if t.layer is not None:
            t.layer = t.sig = t.place = None
            user32.ShowWindow(t.hwnd, tb.SW_HIDE)

    def refresh(self):
        """A tab for each layer, at the corner of its picture, beside each other where they would overlap."""
        app = self.app
        layers = list(reversed(app.layers))  # the top one first
        for t in self.pool:
            if t.layer is not None and t.layer not in layers:
                self._put_away(t)
        tabs = []
        for y in layers:
            t = next((t for t in self.pool if t.layer is y), None) or next((t for t in self.pool if t.layer is None), None)
            if t is None:
                t = self._window()
                self.pool.append(t)
            t.layer = y
            tabs.append(t)
        cw, ch = app.client_size()
        s = app.toolbar.scale()
        o = wt.POINT(0, 0)
        user32.ClientToScreen(app.hwnd, ctypes.byref(o))
        bar, taken = app.toolbar, []
        if bar.visible:
            left = (cw - bar.size[0]) // 2
            taken.append((left, 0, bar.size[0], bar.size[1] + int(12 * s)))
        gap = int(4 * s)
        used = (self.held or self.hover or (None,))[0]
        for t in sorted(tabs, key=lambda t: t is not used):  # the one in hand, or under the mouse, stays there
            self._draw(t, s)
            w, h = t.rect[2:]
            if t is used and t.place is not None:
                x, y = min(max(t.rect[0], 0), max(0, cw - w)), min(max(t.rect[1], 0), max(0, ch - h))
            else:
                bx, by, _, _ = app.picture_box(t.layer)
                x, y = int(bx * cw), int(by * ch) - h  # over the picture, or in its corner if there is no room
                if y < 0:
                    y = int(by * ch)
                x, y = min(max(x, 0), max(0, cw - w)), min(max(y, 0), max(0, ch - h))
                for _ in range(30):
                    hit = next((r for r in taken if x < r[0] + r[2] and r[0] < x + w and y < r[1] + r[3] and r[1] < y + h), None)
                    if hit is None:
                        break
                    if hit[0] + hit[2] + gap + w <= cw and hit[2] <= cw // 3:
                        x = hit[0] + hit[2] + gap
                    else:
                        x, y = min(max(int(bx * cw), 0), max(0, cw - w)), hit[1] + hit[3] + gap
                y = min(y, max(0, ch - h))
            t.rect = (x, y, w, h)
            taken.append(t.rect)
            place = (o.x + x, o.y + y, int(255 * self.alpha), t.sig)
            if place != t.place:
                new, t.place = t.place is None, place
                nav.put_layered(t.hwnd, t.image, w, h, *place[:3])
                if new:
                    user32.ShowWindow(t.hwnd, tb.SW_SHOWNOACTIVATE)

    def _font(self, names, size):
        if (names, size) not in self.fonts:
            if len(self.fonts) > 20:
                self.fonts.clear()
            self.fonts[names, size] = tb._font(names, size)
        return self.fonts[names, size]

    def _draw(self, t, s):
        from PIL import Image, ImageDraw
        app, y = self.app, t.layer
        part = next((p[1] for p in (self.held, self.hover) if p is not None and p[0] is t), None)
        name = app.layer_title(y)
        states = y.visible, y.linked, y.locked
        number = app.layers.index(y) + 1 if len(app.layers) > 1 else 0
        can = number and (app.can_move(y, -1), app.can_move(y, 1))
        sig = (s, app.theme, name, states, number, can, y is app.active, part)
        if sig == t.sig:
            return
        t.sig = sig
        _, btn, btn_hi, on, fg, off, _ = tb.COLORS.get(app.theme, tb.COLORS["dark"])
        text_f, icon_f = self._font(("segoeui.ttf", "arial.ttf"), int(13 * s)), self._font(("SegoeIcons.ttf", "segmdl2.ttf"), int(12 * s))
        d = ImageDraw.Draw(Image.new("RGB", (1, 1)))
        pad, h, grip = int(9 * s), int(HEIGHT * s), int(GRIP * s)
        marks = len(SWITCHES) * grip
        side = marks + (int(ORDER_W * grip) if number else 0)
        room = int(MOST * s) - 2 * pad - side - len(GRIPS) * grip
        if d.textlength(name, font=text_f) > room:
            while name and d.textlength(name + "…", font=text_f) > room:
                name = name[:-1]
            name += "…"
        w = int(d.textlength(name, font=text_f)) + 2 * pad + side + len(GRIPS) * grip
        im = Image.new("RGBA", (w, h), (*btn, 0))
        d = ImageDraw.Draw(im)
        active = y is app.active
        d.rounded_rectangle((0, 0, w - 1, h - 1), 6 * s, fill=(*(on if active else btn_hi if part else btn), 235))
        col = (255, 255, 255, 255) if active else (*(fg if y.visible else off), 255)
        d.text((side + pad, h / 2), name, font=text_f, fill=col, anchor="lm")
        back = on if active else btn_hi if part else btn

        def mix(k):
            return (*(int(b + (c - b) * k) for b, c in zip(back, (255, 255, 255) if active else fg)), 255)
        for i, ((what, sign, other), set_) in enumerate(zip(SWITCHES, states)):  # what is off is faint
            d.text(((i + 0.5) * grip, h / 2), sign if set_ else other, font=icon_f, fill=mix(1.0 if part == what or set_ else 0.45), anchor="mm")
        for x in {marks, side}:
            d.line((x, h * 0.25, x, h * 0.75), fill=mix(0.35), width=max(1, int(s)))
        if number:
            for i, ((what, sign), ok) in enumerate(zip(ORDER, can)):
                d.text((marks + (0.5 if i == 0 else ORDER_W - 0.5) * grip, h / 2), sign, font=icon_f,
                       fill=mix(0.3 if not ok or y.locked else 1.0 if part == what else 0.75), anchor="mm")
            d.text((marks + ORDER_W * grip / 2, h / 2), str(number), font=text_f, fill=mix(1.0), anchor="mm")
        for i, (what, sign) in enumerate(GRIPS):
            left = w - (len(GRIPS) - i) * grip
            faint, near = (tuple(int(b + (c - b) * k) for b, c in zip(back, col)) for k in (0.35, 1.0 if part == what else 0.75))
            d.line((left, h * 0.25, left, h * 0.75), fill=(*faint, 255), width=max(1, int(s)))
            d.text((left + grip / 2, h / 2), sign, font=icon_f, fill=(*near, 255), anchor="mm")
        t.rect = (*t.rect[:2], w, h)
        t.image = im.convert("RGBa").tobytes("raw", "BGRa")

    # ---- input -----------------------------------------------------------------------------
    def _cursor_on(self, t):
        p, r = wt.POINT(), wt.RECT()
        user32.GetCursorPos(ctypes.byref(p))
        user32.GetWindowRect(t.hwnd, ctypes.byref(r))
        return t.layer is not None and r.left <= p.x < r.right and r.top <= p.y < r.bottom

    def _hovering(self, what):
        self.last_use = time.perf_counter()
        if what != self.hover:
            self.hover, self.hover_since = what, self.last_use
            self.bubble.hide()

    def _part(self, t, x):
        k = int(x / (GRIP * self.app.toolbar.scale()))
        if 0 <= x and k < len(SWITCHES):
            return t, SWITCHES[k][0]
        k = x / (GRIP * self.app.toolbar.scale()) - len(SWITCHES)
        if len(self.app.layers) > 1 and 0 <= k < ORDER_W:
            return t, ORDER[int(k >= ORDER_W / 2)][0]
        i = math.ceil((t.rect[2] - x) / (GRIP * self.app.toolbar.scale()))  # 1: the last one
        return t, GRIPS[-i][0] if 1 <= i <= len(GRIPS) else "move"

    def _down(self, t, x, at):
        self._hovering(self._part(t, x))
        self.bubble.hide()
        self.hover_since = math.inf  # no help while it is used
        self.held, self.at, self.start, self.moved = self.hover, at, at, False
        self.app.select_layer(t.layer)
        self.free = self.app.grab_layer()

    def _drag(self, at):
        if self.held is None or self.held[0].layer is None:
            return
        s = self.app.toolbar.scale()
        if not self.moved:
            if max(abs(at[0] - self.start[0]), abs(at[1] - self.start[1])) < 4 * s:
                return  # it may still be a tap
            self.moved = True
            if self.app.refuse():
                self.held = None
                return
            if self.held[1] in TAPS:  # not a tap: the tab is dragged by it
                self.held = self.held[0], "move"
        dx, dy = at[0] - self.at[0], at[1] - self.at[1]
        self.at = at
        t, part = self.held
        if part == "size":
            self.app.size_layer(2.0 ** (dx / (160.0 * s)))
            return
        cw, ch = self.app.client_size()
        if part == "turn":
            self.app.turn_layer((at[0] - self.start[0]) / ch, (at[1] - self.start[1]) / ch)
            return
        if part == "lift":
            self.app.lift_layer((self.start[1] - at[1]) / ch)
            return
        self.free = self.free[0] + dx / cw, self.free[1] + dy / ch
        self.app.place_layer(*self.free)
        x, y, w, h = t.rect
        t.rect = (min(max(x + dx, 0), max(0, cw - w)), min(max(y + dy, 0), max(0, ch - h)), w, h)

    def _up(self):
        held, self.held = self.held, None
        if held is None or self.moved or held[0].layer is None:
            return
        if held[1] in TAPS:
            self.tapped = (None, 0.0)
            if held[1] in ("up", "down"):
                self.app.step_layer(held[0].layer, 1 if held[1] == "up" else -1)
            else:
                self.app.switch_layer(held[1])
            return
        now = time.perf_counter()
        if self.tapped[0] is held[0].layer and now - self.tapped[1] < DOUBLE:
            self.tapped = (None, 0.0)
            self.app.put_back()
        else:
            self.tapped = (held[0].layer, now)

    def _proc(self, hwnd, msg, wp, lp):
        t = next((t for t in self.pool if t.hwnd == hwnd), None)
        if msg == tb.WM_MOUSEACTIVATE:
            return tb.MA_NOACTIVATE  # keep the keyboard on the viewer
        if msg == core.WM_ERASEBKGND:
            return 1
        if t is None or t.layer is None:
            return user32.DefWindowProcW(hwnd, msg, wp, lp)
        x, y = ctypes.c_short(lp & 0xFFFF).value, ctypes.c_short(lp >> 16 & 0xFFFF).value
        if msg in (tb.WM_MOUSEMOVE, tb.WM_LBUTTONDOWN, nav.WM_LBUTTONDBLCLK, tb.WM_LBUTTONUP):
            p = wt.POINT(x, y)
            user32.ClientToScreen(hwnd, ctypes.byref(p))  # the window itself moves: only the screen stands still
            if msg == tb.WM_MOUSEMOVE:
                self.touch = tb.from_touch()
                if self.held is not None:
                    self._drag((p.x, p.y))
                elif not self.touch:
                    self._hovering(self._part(t, x))
            elif msg == tb.WM_LBUTTONUP:
                self._up()
                user32.ReleaseCapture()
            else:
                user32.SetCapture(hwnd)
                self._down(t, x, (p.x, p.y))
            return 0
        if msg in (tb.WM_CAPTURECHANGED, tb.WM_POINTERCAPTURECHANGED):
            self.held = None
            return 0
        if msg in (tb.WM_POINTERDOWN, tb.WM_POINTERUPDATE, tb.WM_POINTERUP):  # a finger or pen, see toolbar.py
            p = wt.POINT(x, y)
            user32.ScreenToClient(hwnd, ctypes.byref(p))
            self.touch = True
            if msg == tb.WM_POINTERDOWN:
                self._down(t, p.x, (x, y))
            elif msg == tb.WM_POINTERUPDATE:
                self._drag((x, y))
            else:
                self._up()
                self.hover = None
                self.last_use = time.perf_counter()
            return 0
        if msg == nav.WM_MOUSEWHEEL:
            self.last_use = time.perf_counter()
            self.app.select_layer(t.layer)
            turn = ctypes.c_short(wp >> 16 & 0xFFFF).value / 120.0
            p = wt.POINT(x, y)
            user32.ScreenToClient(hwnd, ctypes.byref(p))
            if self._part(t, p.x)[1] == "turn":
                self.app.set_angle(2, 5.0 * round(self.app.layer_angles()[2] / 5.0 - turn) if abs(turn) >= 1 else
                                   self.app.layer_angles()[2] - 5.0 * turn)
            elif user32.GetKeyState(0x12) < 0:  # Alt
                self.app.grab_layer()
                self.app.lift_layer(0.04 * turn)
            else:
                self.app.size_layer(1.1 ** turn)
            return 0
        if msg == core.WM_CLOSE:
            return 0
        return user32.DefWindowProcW(hwnd, msg, wp, lp)
