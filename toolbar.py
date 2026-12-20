"""
Touch toolbar: every viewer command as a big button, for Windows tablets without a keyboard.

A separate popup window owned by the 3D window, so Windows draws it on top in plain 2D and
the lenticular weave underneath is untouched. It drops down at the top of the picture when
you tap the picture (or press T; the mouse at an edge brings only the bottom bar) and hides again after a
few seconds unless it is pinned. Buttons are drawn with Pillow (Segoe Fluent Icons glyphs)
and hit-tested here; touch arrives as mouse clicks.
"""

import ctypes
import ctypes.wintypes as wt
import functools
import os
import time

import leiasr_core as core
import tkloop

user32, gdi32, kernel32 = core.user32, core.gdi32, core.kernel32
dwmapi = ctypes.WinDLL("dwmapi")

WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE, WS_EX_LAYERED, WS_EX_TRANSPARENT = 0x80, 0x08000000, 0x00080000, 0x20
WM_PAINT, WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP = 0x000F, 0x0200, 0x0201, 0x0202
WM_MOUSEACTIVATE, WM_MOUSELEAVE, WM_CAPTURECHANGED, WM_TIMER = 0x0021, 0x02A3, 0x0215, 0x0113
WM_SETCURSOR = 0x0020
WM_POINTERUPDATE, WM_POINTERDOWN, WM_POINTERUP, WM_POINTERCAPTURECHANGED = 0x0245, 0x0246, 0x0247, 0x024C
MA_NOACTIVATE = 3
SW_HIDE, SW_SHOWNOACTIVATE = 0, 4
SWP_NOACTIVATE, SWP_NOZORDER, SWP_SHOWWINDOW = 0x0010, 0x0004, 0x0040
REPEAT_TIMER, TIP_TIMER, HOLD_TIMER, TIP_OFF_TIMER = 1, 2, 3, 4
HIDE_AFTER = 5.0  # seconds without use before an unpinned toolbar goes away
TIP_DELAY_MS = 600  # mouse resting on a button before its bubble shows
HOLD_MS = 550  # touch held on a button before its bubble shows
TIP_LINGER_MS = 3000  # a bubble shown by touch stays this long after the finger lifts


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [("hdc", wt.HDC), ("fErase", wt.BOOL), ("rcPaint", wt.RECT), ("fRestore", wt.BOOL),
                ("fIncUpdate", wt.BOOL), ("rgbReserved", ctypes.c_byte * 32)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


class TRACKMOUSEEVENT(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("dwFlags", wt.DWORD), ("hwndTrack", wt.HWND), ("dwHoverTime", wt.DWORD)]


user32.BeginPaint.argtypes = [wt.HWND, ctypes.POINTER(PAINTSTRUCT)]
user32.BeginPaint.restype = wt.HDC
user32.EndPaint.argtypes = [wt.HWND, ctypes.POINTER(PAINTSTRUCT)]
user32.InvalidateRect.argtypes = [wt.HWND, ctypes.c_void_p, wt.BOOL]
user32.SetCapture.argtypes = [wt.HWND]
user32.ClientToScreen.argtypes = [wt.HWND, ctypes.POINTER(wt.POINT)]
user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
user32.SetLayeredWindowAttributes.argtypes = [wt.HWND, wt.COLORREF, ctypes.c_ubyte, wt.DWORD]
user32.SetPropW.argtypes = [wt.HWND, wt.LPCWSTR, wt.HANDLE]
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.IsIconic.argtypes = [wt.HWND]
user32.TrackMouseEvent.argtypes = [ctypes.POINTER(TRACKMOUSEEVENT)]
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.SetCursor.argtypes = [wt.HANDLE]
user32.GetMessageExtraInfo.restype = ctypes.c_size_t
user32.ScreenToClient.argtypes = [wt.HWND, ctypes.POINTER(wt.POINT)]
user32.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
user32.MonitorFromWindow.restype = wt.HMONITOR
gdi32.StretchDIBits.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
                                ctypes.POINTER(BITMAPINFOHEADER), wt.UINT, wt.DWORD]
dwmapi.DwmSetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]


def disable_press_and_hold(hwnd):
    """Touch press-and-hold would otherwise draw a ring and turn into a right-click."""
    user32.SetPropW(hwnd, "MicrosoftTabletPenServiceProperty", wt.HANDLE(0x00000001))


# background, button, button hover/pressed, toggled-on, text, dim text, accent
COLORS = {
    "dark": ((32, 33, 38), (45, 47, 54), (66, 69, 80), (0, 95, 184), (240, 242, 247), (120, 124, 136),
             (150, 200, 255)),
    "light": ((243, 243, 246), (255, 255, 255), (222, 226, 234), (0, 95, 184), (24, 26, 32), (160, 164, 172),
              (0, 95, 184)),
}
# help bubble: background, border, title, text, accent
BUBBLE_COLORS = {
    "dark": ((52, 54, 62), (92, 96, 108), (245, 246, 250), (205, 208, 216), (150, 200, 255)),
    "light": ((255, 255, 255), (190, 194, 204), (24, 26, 32), (70, 74, 86), (0, 95, 184)),
}


@functools.lru_cache(maxsize=64)
def _font(names, size):
    from PIL import ImageFont
    fonts = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    for n in names:
        try:
            return ImageFont.truetype(os.path.join(fonts, n), size)
        except OSError:
            pass
    return ImageFont.load_default()


def from_touch():
    """True when the mouse message being handled was made from a touch or pen contact."""
    return (user32.GetMessageExtraInfo() & 0xFFFFFF00) == 0xFF515700  # MI_WP_SIGNATURE (low 32 bits)


class Tip:
    """What a Bubble wants to know of something that isn't a Button."""
    why_off = None

    def __init__(self, tip):
        self.tip = tip

    def enabled(self):
        return True


class Bubble:
    """The help bubble for a toolbar button: a click-through popup above the toolbar."""

    def __init__(self, owner):
        self.owner = owner
        self.hwnd = None
        self.image = None
        self.size = (0, 0)
        self.shown_for = None

    def create(self, parent_hwnd, name="LeiaSRViewerBubble"):
        self._wndproc = core.WNDPROC(tkloop.wrap(self._proc))
        hinst = kernel32.GetModuleHandleW(None)
        wc = core.WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(core.WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.lpszClassName = name  # each bubble its own: the class holds the window procedure
        user32.RegisterClassExW(ctypes.byref(wc))
        # transparent + layered: clicks go through it to whatever is underneath
        self.hwnd = user32.CreateWindowExW(WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_LAYERED | WS_EX_TRANSPARENT,
                                           wc.lpszClassName, "Help", core.WS_POPUP, 0, 0, 10, 10,
                                           parent_hwnd, None, hinst, None)
        user32.SetLayeredWindowAttributes(self.hwnd, 0, 255, 2)  # opaque: no toolbar text through it
        corner = ctypes.c_int(3)  # DWMWCP_ROUNDSMALL
        dwmapi.DwmSetWindowAttribute(self.hwnd, 33, ctypes.byref(corner), 4)

    def show(self, button, anchor, s, theme, above=False):
        """anchor: (x centre, y top, or with above y bottom) in screen pixels."""
        from PIL import Image, ImageDraw
        title, text, keys = button.tip
        bg, border, fg, sub, accent = BUBBLE_COLORS.get(theme, BUBBLE_COLORS["dark"])
        title_f = _font(("segoeuib.ttf", "arial.ttf"), int(15 * s))
        text_f = _font(("segoeui.ttf", "arial.ttf"), int(13 * s))
        pad, gap, max_w = int(12 * s), int(6 * s), int(340 * s)
        probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))
        lines = []  # (text, font, colour)
        lines.append((title, title_f, fg))
        for ln in _wrap(probe, text, text_f, max_w):
            lines.append((ln, text_f, sub))
        if not button.enabled() and button.why_off:
            for ln in _wrap(probe, button.why_off, text_f, max_w):
                lines.append((ln, text_f, accent))
        if keys:
            lines.append(("Key: " + keys, text_f, accent))
        heights = [probe.textbbox((0, 0), "Ag", font=f)[3] for _, f, _ in lines]
        w = min(max_w, max(int(probe.textlength(t, font=f)) for t, f, _ in lines)) + 2 * pad
        h = sum(heights) + gap * (len(lines) - 1) + 2 * pad + (gap if keys else 0)
        im = Image.new("RGB", (w, h), bg)
        dr = ImageDraw.Draw(im)
        dr.rectangle((0, 0, w - 1, h - 1), outline=border)
        y = pad
        for i, ((t, f, c), lh) in enumerate(zip(lines, heights)):
            if keys and i == len(lines) - 1:
                y += gap  # a little air before the key line
            dr.text((pad, y), t, font=f, fill=c)
            y += lh + gap
        self.size = (w, h)
        self.image = im.convert("RGBA").tobytes("raw", "BGRA")
        # keep it on the viewer's monitor
        mon = core.MONITORINFO()
        mon.cbSize = ctypes.sizeof(core.MONITORINFO)
        user32.GetMonitorInfoW(user32.MonitorFromWindow(self.owner.app.hwnd, 2), ctypes.byref(mon))
        r = mon.rcWork
        x = max(r.left + 4, min(anchor[0] - w // 2, r.right - w - 4))
        y = max(r.top + 4, min(anchor[1] - (h if above else 0), r.bottom - h - 4))
        user32.SetWindowPos(self.hwnd, wt.HWND(-1), x, y, w, h, SWP_NOACTIVATE | SWP_SHOWWINDOW)  # topmost
        user32.InvalidateRect(self.hwnd, None, False)
        self.shown_for = button

    def hide(self):
        if self.shown_for is not None:
            self.shown_for = None
            user32.ShowWindow(self.hwnd, SW_HIDE)

    def _proc(self, hwnd, msg, wp, lp):
        if msg == WM_PAINT:
            _blit(hwnd, self.image, self.size)
            return 0
        if msg == WM_MOUSEACTIVATE:
            return MA_NOACTIVATE
        if msg == core.WM_ERASEBKGND:
            return 1
        return user32.DefWindowProcW(hwnd, msg, wp, lp)


def _wrap(draw, text, font, max_w):
    out, line = [], ""
    for word in text.split():
        t = (line + " " + word).strip()
        if line and draw.textlength(t, font=font) > max_w:
            out.append(line)
            line = word
        else:
            line = t
    if line:
        out.append(line)
    return out


def _blit(hwnd, image, size):
    ps = PAINTSTRUCT()
    hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
    if image:
        w, h = size
        bi = BITMAPINFOHEADER()
        bi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bi.biWidth, bi.biHeight, bi.biPlanes, bi.biBitCount = w, -h, 1, 32  # top-down
        gdi32.StretchDIBits(hdc, 0, 0, w, h, 0, 0, w, h, image, ctypes.byref(bi), 0, 0x00CC0020)
    user32.EndPaint(hwnd, ctypes.byref(ps))


class Button:
    def __init__(self, key, glyph, label, action, enabled=None, toggled=None, repeat=False, tip=None,
                 why_off=None, shown=None):
        self.key, self.glyph, self.label, self.action = key, glyph, label, action
        self.shown = shown or (lambda: True)  # False: left out of the toolbar for now
        self.enabled = enabled or (lambda: True)
        self.toggled = toggled or (lambda: False)
        self.repeat = repeat
        self.tip = tip  # (title, what it does, keys) for the help bubble
        self.why_off = why_off  # added to the bubble while the button is dimmed
        self.rect = (0, 0, 0, 0)

    def text(self):
        return self.label() if callable(self.label) else self.label

    def icon(self):
        return self.glyph() if callable(self.glyph) else self.glyph


class Toolbar:
    def __init__(self, app, groups, mini_groups=None):
        self.app = app
        self.full_groups = groups  # [[Button, ...], ...]
        self.mini_groups = mini_groups or groups  # the short toolbar: the same Button objects
        self.mini = False
        self.groups = self._shown(groups)
        self.buttons = [b for g in self.groups for b in g]
        self.hwnd = None
        self.visible = False
        self.pinned = False
        self.last_use = 0.0
        self.hover = self.pressed = None
        self.tracking = False
        self.image = None  # BGRA bytes of the last rendering
        self.size = (0, 0)
        self.sig = None  # what the last rendering showed; skip identical redraws
        self.drawn = {}  # the buttons as they were drawn, for the next rendering: the title changes every second
        self.drawn_for = None  # the scale and theme they are for
        self.status = ""
        self.bubble = Bubble(self)
        self.held_tip = False  # a touch hold showed the bubble: the lift does not press the button
        self.lingering = False  # that bubble stays up for a moment after the lift

    # ---- window --------------------------------------------------------------------
    def create(self):
        self._wndproc = core.WNDPROC(tkloop.wrap(self._proc))
        hinst = kernel32.GetModuleHandleW(None)
        wc = core.WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(core.WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(32649))  # IDC_HAND
        wc.lpszClassName = "LeiaSRViewerToolbar"
        user32.RegisterClassExW(ctypes.byref(wc))
        self.hwnd = user32.CreateWindowExW(WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_LAYERED,
                                           wc.lpszClassName, "Toolbar", core.WS_POPUP, 0, 0, 10, 10,
                                           self.app.hwnd, None, hinst, None)  # owned: stays above the viewer
        user32.SetLayeredWindowAttributes(self.hwnd, 0, 242, 2)  # LWA_ALPHA: a touch see-through
        corner = ctypes.c_int(2)  # DWMWCP_ROUND
        dwmapi.DwmSetWindowAttribute(self.hwnd, 33, ctypes.byref(corner), 4)
        disable_press_and_hold(self.hwnd)
        self.bubble.create(self.hwnd)  # owned by the toolbar: drawn above it

    def scale(self):
        try:
            return user32.GetDpiForWindow(self.app.hwnd) / 96.0
        except Exception:
            return 1.0

    # ---- showing -------------------------------------------------------------------
    def show(self):
        """Show (or keep showing) the toolbar; the hide timer starts again."""
        self.last_use = time.perf_counter()
        if user32.IsIconic(self.app.hwnd) or self.app.bare:
            return
        if not self.visible:
            self.visible = True
            self.sig = None
            self.refresh()
            user32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)

    def hide(self):
        if self.visible:
            self.visible = False
            self.hover = self.pressed = None
            self._tip_off()
            user32.ShowWindow(self.hwnd, SW_HIDE)

    @staticmethod
    def _shown(groups):
        """The groups without the buttons that are left out for now, and without groups left empty."""
        out = [[b for b in g if b.shown()] for g in groups]
        return [g for g in out if g]

    def set_mini(self, mini):
        """Show the short toolbar (the everyday buttons) or the full one."""
        self.mini = mini
        self.groups = self._shown(self.mini_groups if mini else self.full_groups)
        self.buttons = [b for g in self.groups for b in g]
        for b in (b for g in self.full_groups + self.mini_groups for b in g):
            b.rect = (0, 0, 0, 0)  # a button the other toolbar has is no longer on screen
        self.hover = self.pressed = None
        if self.hwnd:
            self._tip_off()
        self.sig = None
        self.refresh()

    def toggle(self):
        if self.visible:
            self.hide()
        else:
            self.app.bare = False  # asked for: the controls are back
            self.show()

    def tick(self, now):
        """Called every frame: hide an unpinned toolbar nobody is using."""
        if not self.visible or self.pinned or self.pressed is not None:
            return
        if self.bubble.shown_for is not None:  # someone is reading a bubble
            self.last_use = now
            return
        if self._cursor_inside():
            self.last_use = now
        elif now - self.last_use > HIDE_AFTER:
            self.hide()

    def _cursor_inside(self):
        p, r = wt.POINT(), wt.RECT()
        user32.GetCursorPos(ctypes.byref(p))
        user32.GetWindowRect(self.hwnd, ctypes.byref(r))
        return r.left <= p.x < r.right and r.top <= p.y < r.bottom

    # ---- layout and drawing --------------------------------------------------------
    def _layout(self, max_w, s):
        bw, bh, gap, group_gap, pad = int(68 * s), int(62 * s), int(4 * s), int(14 * s), int(8 * s)
        rows, row, row_w = [], [], 0
        for g in self.groups:
            gw = len(g) * bw + (len(g) - 1) * gap
            need = gw if not row else row_w + group_gap + gw
            if row and pad * 2 + need > max_w:
                rows.append((row, row_w))
                row, row_w = [], 0
                need = gw
            row.append(g)
            row_w = need
        if row:
            rows.append((row, row_w))
        status_h = int(26 * s)
        w = max(rw for _, rw in rows) + pad * 2
        y = pad
        for groups, rw in rows:
            x = pad + (w - pad * 2 - rw) // 2
            for g in groups:
                for b in g:
                    b.rect = (x, y, x + bw, y + bh)
                    x += bw + gap
                x += group_gap - gap
            y += bh + gap
        return w, y - gap + status_h + pad // 2

    def _status_text(self):
        buf = ctypes.create_unicode_buffer(1024)
        user32.GetWindowTextW(self.app.hwnd, buf, 1024)
        return buf.value

    def refresh(self):
        """Redraw if anything shown changed, and keep the toolbar at the top of the picture."""
        if not self.visible or not self.hwnd:
            return
        if self._shown(self.mini_groups if self.mini else self.full_groups) != self.groups:
            self.set_mini(self.mini)  # a button came or went; set_mini calls refresh again
            return
        s = self.scale()
        cw, ch = self.app.client_size()
        o = wt.POINT(0, 0)
        user32.ClientToScreen(self.app.hwnd, ctypes.byref(o))
        state = tuple((b.icon(), b.text(), b.enabled(), b.toggled()) for b in self.buttons)
        sig = (s, cw, self.app.theme, state, self.hover, self.pressed, self.pinned, self._status_text())
        if sig != self.sig:
            self.sig = sig
            self._render(s, cw)
            user32.InvalidateRect(self.hwnd, None, False)
        w, h = self.size
        user32.SetWindowPos(self.hwnd, None, o.x + max(0, (cw - w) // 2), o.y + int(10 * s), w, h,
                            SWP_NOACTIVATE | SWP_NOZORDER)

    def _render(self, s, max_w):
        from PIL import Image, ImageDraw
        bg, btn, btn_hi, on, fg, dim, accent = COLORS.get(self.app.theme, COLORS["dark"])
        w, h = self._layout(max_w, s)
        im = Image.new("RGB", (w, h), bg)
        dr = ImageDraw.Draw(im)
        icon_f = _font(("SegoeIcons.ttf", "segmdl2.ttf"), int(22 * s))
        label_f = _font(("segoeui.ttf", "arial.ttf"), int(12 * s))
        r = int(6 * s)
        if self.drawn_for != (s, self.app.theme) or len(self.drawn) > 300:
            self.drawn, self.drawn_for = {}, (s, self.app.theme)
        for i, b in enumerate(self.buttons):
            x0, y0, x1, y1 = b.rect
            enabled, toggled = b.enabled(), b.toggled()
            fill = on if toggled else btn_hi if (i in (self.pressed, self.hover) and enabled) else btn
            if i == self.pressed and enabled and toggled:
                fill = tuple(max(0, c - 30) for c in on)
            col = (255, 255, 255) if toggled else fg if enabled else dim
            icon, text, bw, bh = b.icon(), b.text(), x1 - x0, y1 - y0
            key = icon, text, fill, col, bw, bh
            if key not in self.drawn:
                side = max(0, int(label_f.getlength(text)) - bw) // 2 + 2  # a long label sticks out
                part = Image.new("RGB", (bw + 2 * side, bh), bg)
                d = ImageDraw.Draw(part)
                d.rounded_rectangle((side, 0, side + bw - 1, bh - 1), r, fill=fill)
                d.text((side + bw // 2, int(23 * s)), icon, font=icon_f, fill=col, anchor="mm")
                d.text((side + bw // 2, bh - int(13 * s)), text, font=label_f, fill=col, anchor="mm")
                self.drawn[key] = part, side
            part, side = self.drawn[key]
            im.paste(part, (x0 - side, y0))
        # status line: what the title bar says (hidden in fullscreen)
        text = self._status_text()
        f = _font(("segoeui.ttf", "arial.ttf"), int(13 * s))
        pad = int(10 * s)
        while text and dr.textlength(text, font=f) > w - 2 * pad:
            text = text[:-4] + "\u2026"
        dr.text((w // 2, h - int(16 * s)), text, font=f, fill=accent, anchor="mm")
        self.size = (w, h)
        self.image = im.convert("RGBA").tobytes("raw", "BGRA")

    def _paint(self):
        _blit(self.hwnd, self.image, self.size)

    # ---- help bubbles ----------------------------------------------------------------
    def _tip(self, i, touch=False):
        """Show button i's bubble: under the button for the mouse; for a finger, under the
        whole toolbar, so the hand does not cover it."""
        b = self.buttons[i]
        if not b.tip:
            return
        r = wt.RECT()
        user32.GetWindowRect(self.hwnd, ctypes.byref(r))
        s = self.scale()
        x0, y0, x1, y1 = b.rect
        top = r.bottom + int(24 * s) if touch else r.top + y1 + int(6 * s)
        self.bubble.show(b, (r.left + (x0 + x1) // 2, top), s, self.app.theme)

    def _tip_off(self):
        for t in (TIP_TIMER, HOLD_TIMER, TIP_OFF_TIMER):
            user32.KillTimer(self.hwnd, t)
        self.bubble.hide()

    # ---- input ---------------------------------------------------------------------
    def _hit(self, lp):
        x, y = ctypes.c_short(lp & 0xFFFF).value, ctypes.c_short(lp >> 16 & 0xFFFF).value
        for i, b in enumerate(self.buttons):
            x0, y0, x1, y1 = b.rect
            if x0 <= x < x1 and y0 <= y < y1:
                return i
        return None

    def button_rect(self, key):
        """A button's rectangle in screen pixels, or None while the toolbar is hidden."""
        if not self.visible or not self.hwnd:
            return None
        r = wt.RECT()
        user32.GetWindowRect(self.hwnd, ctypes.byref(r))
        for b in self.buttons:
            if b.key == key and b.rect:
                x0, y0, x1, y1 = b.rect
                return r.left + x0, r.top + y0, r.left + x1, r.top + y1
        return None

    def _hit_xy(self, x, y):
        for i, b in enumerate(self.buttons):
            x0, y0, x1, y1 = b.rect
            if x0 <= x < x1 and y0 <= y < y1:
                return i
        return None

    def _down(self, i, touch):
        self._tip_off()
        self.lingering = self.held_tip = False
        self.pressed = i
        if i is None:
            return
        if touch:  # no hover on a touch screen: holding a button shows its bubble
            user32.SetTimer(self.hwnd, HOLD_TIMER, HOLD_MS, None)
        if self.buttons[i].repeat:  # hold to keep stepping
            self._run(i)
            user32.SetTimer(self.hwnd, REPEAT_TIMER, 450, None)
        else:
            self.refresh()

    def _up(self, hit):
        i, self.pressed = self.pressed, None
        user32.KillTimer(self.hwnd, REPEAT_TIMER)
        user32.KillTimer(self.hwnd, HOLD_TIMER)
        if self.held_tip:  # the finger was held to read the bubble: leave it up a moment
            self.held_tip = False
            self.lingering = True
            user32.SetTimer(self.hwnd, TIP_OFF_TIMER, TIP_LINGER_MS, None)
            self.refresh()
        elif i is not None and hit == i and not self.buttons[i].repeat:
            self._run(i)
        else:
            self.refresh()

    def _cancel(self):
        if self.pressed is not None:
            self.pressed = None
            self.held_tip = False
            user32.KillTimer(self.hwnd, REPEAT_TIMER)
            user32.KillTimer(self.hwnd, HOLD_TIMER)
            self.bubble.hide()
            self.refresh()

    def _run(self, i):
        b = self.buttons[i]
        if b.enabled():
            b.action()
        self.last_use = time.perf_counter()
        self.refresh()

    def _proc(self, hwnd, msg, wp, lp):
        if msg == WM_MOUSEACTIVATE:
            return MA_NOACTIVATE  # keep the keyboard on the viewer
        if msg == WM_PAINT:
            self._paint()
            return 0
        if msg == core.WM_ERASEBKGND:
            return 1
        if msg == WM_MOUSEMOVE:
            self.last_use = time.perf_counter()
            if not self.tracking:
                tme = TRACKMOUSEEVENT(ctypes.sizeof(TRACKMOUSEEVENT), 0x2, hwnd, 0)  # TME_LEAVE
                user32.TrackMouseEvent(ctypes.byref(tme))
                self.tracking = True
            hit = self._hit(lp)
            if hit != self.hover:
                self.hover = hit
                self.refresh()
                if not from_touch() and not self.lingering:  # mouse: bubble after resting on a button
                    user32.KillTimer(hwnd, TIP_TIMER)
                    if hit is None:
                        self.bubble.hide()
                    elif self.pressed is None and self.bubble.shown_for is not None:
                        self._tip(hit)  # already reading bubbles: follow the mouse at once
                    elif self.pressed is None:
                        user32.SetTimer(hwnd, TIP_TIMER, TIP_DELAY_MS, None)
            return 0
        if msg == WM_MOUSELEAVE:
            self.tracking = False
            if not self.lingering:
                user32.KillTimer(hwnd, TIP_TIMER)
                self.bubble.hide()
            if self.hover is not None:
                self.hover = None
                self.refresh()
            return 0
        # Touch and pen arrive as pointer messages while the finger is down; Windows only makes
        # mouse clicks of them after the lift, too late to time a hold. Handled here, and not
        # passed on, so no mouse click follows.
        if msg in (WM_POINTERDOWN, WM_POINTERUP, WM_POINTERUPDATE):
            p = wt.POINT(ctypes.c_short(lp & 0xFFFF).value, ctypes.c_short(lp >> 16 & 0xFFFF).value)
            user32.ScreenToClient(hwnd, ctypes.byref(p))
            if msg == WM_POINTERDOWN:
                self.last_use = time.perf_counter()
                self._down(self._hit_xy(p.x, p.y), touch=True)
            elif msg == WM_POINTERUP:
                self._up(self._hit_xy(p.x, p.y))
            elif self.pressed is not None and self._hit_xy(p.x, p.y) != self.pressed and \
                    not self.buttons[self.pressed].repeat:
                self._cancel()  # slid off the button: nothing happens on the lift
            return 0
        if msg == WM_POINTERCAPTURECHANGED:
            self._cancel()
            return 0
        if msg == WM_LBUTTONDOWN:
            if self._hit(lp) is not None:
                user32.SetCapture(hwnd)
            self._down(self._hit(lp), touch=from_touch())
            return 0
        if msg == WM_LBUTTONUP:
            # Run the button first: releasing the capture sends WM_CAPTURECHANGED at once,
            # which would cancel the press.
            self._up(self._hit(lp))
            user32.ReleaseCapture()
            return 0
        if msg == WM_CAPTURECHANGED:
            self._cancel()
            return 0
        if msg == WM_TIMER and wp == TIP_TIMER:
            user32.KillTimer(hwnd, TIP_TIMER)
            if self.hover is not None and self.pressed is None:
                self._tip(self.hover)
            return 0
        if msg == WM_TIMER and wp == HOLD_TIMER:
            user32.KillTimer(hwnd, HOLD_TIMER)
            if self.pressed is not None:
                self.held_tip = True
                self._tip(self.pressed, touch=True)
            return 0
        if msg == WM_TIMER and wp == TIP_OFF_TIMER:
            user32.KillTimer(hwnd, TIP_OFF_TIMER)
            self.lingering = False
            self.bubble.hide()
            return 0
        if msg == WM_TIMER and wp == REPEAT_TIMER:
            if self.pressed is not None:
                user32.SetTimer(hwnd, REPEAT_TIMER, 90, None)
                self._run(self.pressed)
            return 0
        if msg == core.WM_CLOSE:
            return 0
        return user32.DefWindowProcW(hwnd, msg, wp, lp)
