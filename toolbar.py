"""
Touch toolbar: every viewer command as a big button, for Windows tablets without a keyboard.

A separate popup window owned by the 3D window, so Windows draws it on top in plain 2D and
the lenticular weave underneath is untouched. It drops down at the top of the picture when
you tap the picture (or move the mouse to the top edge, or press T) and hides again after a
few seconds unless it is pinned. Buttons are drawn with Pillow (Segoe Fluent Icons glyphs)
and hit-tested here; touch arrives as mouse clicks.
"""

import ctypes
import ctypes.wintypes as wt
import os
import time

import leiasr_core as core

user32, gdi32, kernel32 = core.user32, core.gdi32, core.kernel32
dwmapi = ctypes.WinDLL("dwmapi")

WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE, WS_EX_LAYERED = 0x80, 0x08000000, 0x00080000
WM_PAINT, WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP = 0x000F, 0x0200, 0x0201, 0x0202
WM_MOUSEACTIVATE, WM_MOUSELEAVE, WM_CAPTURECHANGED, WM_TIMER = 0x0021, 0x02A3, 0x0215, 0x0113
WM_SETCURSOR = 0x0020
MA_NOACTIVATE = 3
SW_HIDE, SW_SHOWNOACTIVATE = 0, 4
SWP_NOACTIVATE, SWP_NOZORDER, SWP_SHOWWINDOW = 0x0010, 0x0004, 0x0040
REPEAT_TIMER = 1
HIDE_AFTER = 5.0  # seconds without use before an unpinned toolbar goes away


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


def _font(names, size):
    from PIL import ImageFont
    fonts = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    for n in names:
        try:
            return ImageFont.truetype(os.path.join(fonts, n), size)
        except OSError:
            pass
    return ImageFont.load_default()


class Button:
    def __init__(self, key, glyph, label, action, enabled=None, toggled=None, repeat=False):
        self.key, self.glyph, self.label, self.action = key, glyph, label, action
        self.enabled = enabled or (lambda: True)
        self.toggled = toggled or (lambda: False)
        self.repeat = repeat
        self.rect = (0, 0, 0, 0)

    def text(self):
        return self.label() if callable(self.label) else self.label

    def icon(self):
        return self.glyph() if callable(self.glyph) else self.glyph


class Toolbar:
    def __init__(self, app, groups):
        self.app = app
        self.groups = groups  # [[Button, ...], ...]
        self.buttons = [b for g in groups for b in g]
        self.hwnd = None
        self.visible = False
        self.pinned = False
        self.last_use = 0.0
        self.hover = self.pressed = None
        self.tracking = False
        self.image = None  # BGRA bytes of the last rendering
        self.size = (0, 0)
        self.sig = None  # what the last rendering showed; skip identical redraws
        self.status = ""

    # ---- window --------------------------------------------------------------------
    def create(self):
        self._wndproc = core.WNDPROC(self._proc)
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

    def scale(self):
        try:
            return user32.GetDpiForWindow(self.app.hwnd) / 96.0
        except Exception:
            return 1.0

    # ---- showing -------------------------------------------------------------------
    def show(self):
        """Show (or keep showing) the toolbar; the hide timer starts again."""
        self.last_use = time.perf_counter()
        if user32.IsIconic(self.app.hwnd):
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
            user32.ShowWindow(self.hwnd, SW_HIDE)

    def toggle(self):
        if self.visible:
            self.hide()
        else:
            self.show()

    def tick(self, now):
        """Called every frame: hide an unpinned toolbar nobody is using."""
        if not self.visible or self.pinned or self.pressed is not None:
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
        for i, b in enumerate(self.buttons):
            x0, y0, x1, y1 = b.rect
            enabled, toggled = b.enabled(), b.toggled()
            fill = on if toggled else btn_hi if (i in (self.pressed, self.hover) and enabled) else btn
            if i == self.pressed and enabled and toggled:
                fill = tuple(max(0, c - 30) for c in on)
            dr.rounded_rectangle((x0, y0, x1 - 1, y1 - 1), r, fill=fill)
            col = (255, 255, 255) if toggled else fg if enabled else dim
            cx = (x0 + x1) // 2
            dr.text((cx, y0 + int(23 * s)), b.icon(), font=icon_f, fill=col, anchor="mm")
            dr.text((cx, y1 - int(13 * s)), b.text(), font=label_f, fill=col, anchor="mm")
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
        ps = PAINTSTRUCT()
        hdc = user32.BeginPaint(self.hwnd, ctypes.byref(ps))
        if self.image:
            w, h = self.size
            bi = BITMAPINFOHEADER()
            bi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bi.biWidth, bi.biHeight, bi.biPlanes, bi.biBitCount = w, -h, 1, 32  # top-down
            gdi32.StretchDIBits(hdc, 0, 0, w, h, 0, 0, w, h, self.image, ctypes.byref(bi), 0, 0x00CC0020)
        user32.EndPaint(self.hwnd, ctypes.byref(ps))

    # ---- input ---------------------------------------------------------------------
    def _hit(self, lp):
        x, y = ctypes.c_short(lp & 0xFFFF).value, ctypes.c_short(lp >> 16 & 0xFFFF).value
        for i, b in enumerate(self.buttons):
            x0, y0, x1, y1 = b.rect
            if x0 <= x < x1 and y0 <= y < y1:
                return i
        return None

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
            return 0
        if msg == WM_MOUSELEAVE:
            self.tracking = False
            if self.hover is not None:
                self.hover = None
                self.refresh()
            return 0
        if msg == WM_LBUTTONDOWN:
            self.pressed = self._hit(lp)
            if self.pressed is not None:
                user32.SetCapture(hwnd)
                if self.buttons[self.pressed].repeat:  # hold to keep stepping
                    self._run(self.pressed)
                    user32.SetTimer(hwnd, REPEAT_TIMER, 450, None)
                else:
                    self.refresh()
            return 0
        if msg == WM_LBUTTONUP:
            i, self.pressed = self.pressed, None
            user32.KillTimer(hwnd, REPEAT_TIMER)
            user32.ReleaseCapture()
            if i is not None and self._hit(lp) == i and not self.buttons[i].repeat:
                self._run(i)
            else:
                self.refresh()
            return 0
        if msg == WM_CAPTURECHANGED:
            if self.pressed is not None:
                self.pressed = None
                user32.KillTimer(hwnd, REPEAT_TIMER)
                self.refresh()
            return 0
        if msg == WM_TIMER and wp == REPEAT_TIMER:
            if self.pressed is not None:
                user32.SetTimer(hwnd, REPEAT_TIMER, 90, None)
                self._run(self.pressed)
            return 0
        if msg == core.WM_CLOSE:
            return 0
        return user32.DefWindowProcW(hwnd, msg, wp, lp)
