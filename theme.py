"""
Dark or light, as Windows' app mode says, for everything that isn't the 3D window itself: the ordinary windows (tkinter),
their title bars, and Windows' own menus, message boxes and file dialogs.
"""

import ctypes
import ctypes.wintypes as wt
import io
import os
import tkinter as tk
from tkinter import ttk

import tkloop

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32")
kernel32 = ctypes.WinDLL("kernel32")
LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)
user32.MessageBoxW.argtypes = [wt.HWND, wt.LPCWSTR, wt.LPCWSTR, wt.UINT]
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wt.HINSTANCE, wt.DWORD]
user32.SetWindowsHookExW.restype = ctypes.c_void_p
user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wt.WPARAM, wt.LPARAM]
user32.CallNextHookEx.restype = LRESULT
user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_void_p]
user32.SetWindowLongPtrW.restype = ctypes.c_void_p
user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.CallWindowProcW.restype = LRESULT
user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.FillRect.argtypes = [wt.HDC, ctypes.POINTER(wt.RECT), wt.HBRUSH]
user32.BeginPaint.argtypes = [wt.HWND, ctypes.c_void_p]
user32.BeginPaint.restype = wt.HDC
user32.EndPaint.argtypes = [wt.HWND, ctypes.c_void_p]
user32.GetWindow.argtypes = [wt.HWND, wt.UINT]
user32.GetWindow.restype = wt.HWND
gdi32.CreateSolidBrush.restype = wt.HBRUSH
gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
gdi32.SetTextColor.argtypes = gdi32.SetBkColor.argtypes = [wt.HDC, wt.COLORREF]


def system_dark():
    """Windows 'Choose your app mode': True for Dark. LEIASR_THEME=light/dark overrides it."""
    forced = os.environ.get("LEIASR_THEME", "").lower()
    if forced in ("light", "dark"):
        return forced == "dark"
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False  # Windows default is Light


def now():
    return "dark" if system_dark() else "light"


class Colors:
    """The colours of the toolbar and the bottom bar, as tkinter wants them."""

    def __init__(self, theme):
        import panels
        import toolbar
        self.theme = theme
        self.bg, self.btn, self.btn_hi, self.on, self.fg, self.off, self.accent = (
            "#%02x%02x%02x" % tuple(c) for c in toolbar.COLORS.get(theme, toolbar.COLORS["dark"]))
        _, self.field, _, _, self.on_fg, self.track, self.played, self.dim = panels.BAR_COLORS.get(theme, panels.BAR_COLORS["dark"])
        self.bad = "#ff8a80" if theme == "dark" else "#b00020"
        self.mark = "#16395c" if theme == "dark" else "#dbeafe"  # behind the line that is playing


# ---- Windows' own ------------------------------------------------------------------------------------
def title_bar(hwnd, theme):
    dark = ctypes.c_int(theme == "dark")
    ctypes.windll.dwmapi.DwmSetWindowAttribute(wt.HWND(hwnd), 20, ctypes.byref(dark), 4)


def native(theme):
    """Menus and file dialogs of this program. Windows has no documented way; this one is since Windows 10 1903, and on
    an older one they stay light."""
    try:
        if _build() < 18362:
            return
        ux = ctypes.WinDLL("uxtheme")
        ux[135](2 if theme == "dark" else 3)  # SetPreferredAppMode: ForceDark, ForceLight
        ux[136]()  # FlushMenuThemes
    except (OSError, AttributeError):
        pass


def _build():
    a, b, c = wt.DWORD(), wt.DWORD(), wt.DWORD()
    ctypes.WinDLL("ntdll").RtlGetNtVersionNumbers(ctypes.byref(a), ctypes.byref(b), ctypes.byref(c))
    return c.value & 0xFFFF


def _rgb(color):
    return int(color[5:7] + color[3:5] + color[1:3], 16)


def message(owner, text, title, flags):
    """MessageBoxW in the theme. Windows' own is always light, so while one is made, its window is caught and painted."""
    if now() != "dark":
        with tkloop.locked(owner):
            return user32.MessageBoxW(owner, text, title, flags)
    c = Colors("dark")
    body, foot = gdi32.CreateSolidBrush(_rgb(c.bg)), gdi32.CreateSolidBrush(_rgb(c.btn))
    old, hook = {}, [None]

    @WNDPROC
    def paint(hwnd, msg, wp, lp):
        if msg == 0x0F:  # WM_PAINT: the dialog draws a light strip behind its buttons itself
            ps = ctypes.create_string_buffer(80)
            dc = user32.BeginPaint(hwnd, ps)
            r, b = wt.RECT(), wt.RECT()
            user32.GetClientRect(hwnd, ctypes.byref(r))
            user32.FillRect(dc, ctypes.byref(r), body)
            button = user32.FindWindowExW(wt.HWND(hwnd), None, "Button", None)
            if button:
                user32.GetWindowRect(wt.HWND(button), ctypes.byref(b))
                at = wt.POINT(0, b.top)
                user32.ScreenToClient(wt.HWND(hwnd), ctypes.byref(at))
                r.top = at.y - (r.bottom - at.y - (b.bottom - b.top))  # as much above the buttons as below
                user32.FillRect(dc, ctypes.byref(r), foot)
            user32.EndPaint(hwnd, ps)
            return 0
        if msg == 0x14:  # WM_ERASEBKGND
            return 1
        if msg in (0x136, 0x138, 0x135):  # WM_CTLCOLORDLG, STATIC, BTN
            gdi32.SetTextColor(wp, _rgb(c.fg))
            gdi32.SetBkColor(wp, _rgb(c.bg))
            return foot if msg == 0x135 else body
        return user32.CallWindowProcW(old[hwnd], hwnd, msg, wp, lp)

    @HOOKPROC
    def made(code, wp, lp):
        hwnd = wp
        if code == 5 and not old:  # HCBT_ACTIVATE: its controls are there, and it isn't on the screen yet
            name = ctypes.create_unicode_buffer(32)
            user32.GetClassNameW(hwnd, name, 32)
            if name.value == "#32770":
                title_bar(hwnd, "dark")
                child = user32.GetWindow(hwnd, 5)
                while child:
                    ctypes.windll.uxtheme.SetWindowTheme(wt.HWND(child), "DarkMode_Explorer", None)
                    child = user32.GetWindow(child, 2)
                old[hwnd] = user32.SetWindowLongPtrW(hwnd, -4, ctypes.cast(paint, ctypes.c_void_p))
        return user32.CallNextHookEx(hook[0], code, wp, lp)
    hook[0] = user32.SetWindowsHookExW(5, made, None, kernel32.GetCurrentThreadId())  # WH_CBT, this thread only
    try:
        with tkloop.locked(owner):
            return user32.MessageBoxW(owner, text, title, flags)
    finally:
        if hook[0]:
            user32.UnhookWindowsHookEx(hook[0])
        gdi32.DeleteObject(body)
        gdi32.DeleteObject(foot)


# ---- tkinter's windows ---------------------------------------------------------------------------------
_images = {}  # tkinter forgets pictures that nothing holds on to


def _mark(root, round_, on, color, fill, size):
    """The picture of a tick box or a round button."""
    from PIL import Image, ImageDraw
    k = 4
    n, gap = size * k, int(size * 0.45)  # with the space to its text
    im = Image.new("RGBA", (n + gap * k, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    w, e = max(k, n // 14), n // 12
    box = (e, e, n - e, n - e)
    if round_:
        d.ellipse(box, outline=color, width=w, fill=fill)
        if on:
            d.ellipse((n * 0.3, n * 0.3, n * 0.7, n * 0.7), fill=color)
    else:
        d.rounded_rectangle(box, n // 8, outline=color, width=w, fill=fill)
        if on:
            d.line([(n * 0.27, n * 0.52), (n * 0.43, n * 0.68), (n * 0.74, n * 0.34)], fill=color, width=int(w * 1.4), joint="curve")
    b = io.BytesIO()
    im.resize((size + gap, size), Image.LANCZOS).save(b, "PNG")
    return tk.PhotoImage(master=root, data=b.getvalue())


def style(root, theme, px):
    """Make ttk's controls look like the toolbar, at once in all windows of root. px: pixels per 96-dpi pixel."""
    s, name, c = ttk.Style(root), "leiasr-" + theme, Colors(theme)
    if name not in s.theme_names():
        s.theme_create(name, parent="clam")  # the one that lets every colour be changed
        s.theme_use(name)
        size = int(round(17 * px))
        for kind, round_ in (("check", False), ("radio", True)):
            p = {k: _mark(root, round_, *v, size) for k, v in {
                "off": (False, c.dim, c.field), "on": (True, c.accent, c.field), "dis": (False, c.track, c.bg),
                "dis_on": (True, c.off, c.bg)}.items()}
            _images[str(root), name, kind] = p
            s.element_create("Leia.%s" % kind, "image", p["off"], ("disabled", "selected", p["dis_on"]), ("disabled", p["dis"]),
                             ("selected", p["on"]), sticky="w")
        for w, kind in (("TCheckbutton", "check"), ("TRadiobutton", "radio")):
            s.layout(w, [("Checkbutton.padding", {"sticky": "nswe", "children": [
                ("Leia.%s" % kind, {"side": "left", "sticky": ""}),
                ("Checkbutton.focus", {"side": "left", "sticky": "w", "children": [("Checkbutton.label", {"sticky": "nswe"})]})]})])
        for way, sticky in (("Vertical", "ns"), ("Horizontal", "ew")):  # a scroll bar is just its thumb
            s.layout(way + ".TScrollbar", [("%s.Scrollbar.trough" % way, {"sticky": "nswe", "children": [
                ("%s.Scrollbar.thumb" % way, {"expand": "1", "sticky": "nswe"})]})])
        s.layout("TButton", [("Button.border", {"sticky": "nswe", "border": "1", "children": [
            ("Button.padding", {"sticky": "nswe", "children": [("Button.label", {"sticky": "nswe"})]})]})])
    s.theme_use(name)
    s.configure(".", background=c.bg, foreground=c.fg, fieldbackground=c.field, troughcolor=c.bg, bordercolor=c.track,
                lightcolor=c.bg, darkcolor=c.bg, selectbackground=c.on, selectforeground=c.on_fg, insertcolor=c.fg,
                focuscolor=c.accent, arrowcolor=c.fg, font="TkDefaultFont")
    s.map(".", foreground=[("disabled", c.off)])
    s.configure("Dim.TLabel", foreground=c.dim)
    s.configure("Bad.TLabel", foreground=c.bad)
    s.configure("TButton", background=c.btn, lightcolor=c.btn, darkcolor=c.btn, anchor="center",
                padding=(int(8 * px), int(4 * px)))
    hot = [("disabled", c.bg), ("pressed", c.track), ("active", c.btn_hi)]
    s.map("TButton", background=hot, lightcolor=hot, darkcolor=hot, foreground=[("disabled", c.off)],
          bordercolor=[("focus", c.accent), ("alternate", c.accent)])  # alternate: the one that Enter presses
    for w in ("TCheckbutton", "TRadiobutton"):
        s.configure(w, padding=int(2 * px))
        s.map(w, background=[("active", c.bg)], foreground=[("disabled", c.off)])
    edge = [("focus", c.accent)]
    for w in ("TEntry", "TCombobox", "TSpinbox"):
        s.configure(w, background=c.btn, lightcolor=c.field, darkcolor=c.field, padding=int(3 * px), arrowsize=int(13 * px))
        s.map(w, bordercolor=edge, lightcolor=edge, fieldbackground=[("disabled", c.bg), ("readonly", c.field)],
              foreground=[("disabled", c.off)], background=[("active", c.btn_hi)], arrowcolor=[("disabled", c.off)],
              selectbackground=[("!focus", c.field)], selectforeground=[("!focus", c.fg)])
    s.map("TCombobox", selectbackground=[("readonly", c.field), ("!focus", c.field)],
          selectforeground=[("readonly", c.fg), ("!focus", c.fg)])
    s.configure("TScrollbar", background=c.track, troughcolor=c.bg, bordercolor=c.bg, lightcolor=c.track, darkcolor=c.track,
                gripcount=0, arrowsize=int(11 * px))
    s.map("TScrollbar", background=[("disabled", c.bg), ("active", c.off)], lightcolor=[("disabled", c.bg), ("active", c.off)],
          darkcolor=[("disabled", c.bg), ("active", c.off)])
    s.configure("TProgressbar", background=c.played, troughcolor=c.track, bordercolor=c.track, lightcolor=c.played,
                darkcolor=c.played, thickness=int(8 * px))
    s.configure("TSeparator", background=c.track)
    s.configure("Treeview", background=c.field, fieldbackground=c.field, foreground=c.fg, bordercolor=c.track, lightcolor=c.field,
                darkcolor=c.field)
    s.map("Treeview", background=[("selected", c.on)], foreground=[("selected", c.on_fg)])
    s.configure("Treeview.Heading", background=c.btn, foreground=c.dim, bordercolor=c.track, lightcolor=c.btn, darkcolor=c.btn,
                relief="flat", padding=int(4 * px))
    s.map("Treeview.Heading", background=[("active", c.btn_hi)])
    for k, v in (("background", c.field), ("foreground", c.fg), ("selectBackground", c.on), ("selectForeground", c.on_fg),
                 ("borderWidth", 0), ("highlightThickness", 0)):  # the lists of drop-down boxes still to be opened
        root.option_add("*TCombobox*Listbox." + k, v)
    return c


def paint(top, c):
    """What ttk doesn't colour in a window: its background, plain lists and texts, open drop-down lists, the title bar."""
    top.configure(bg=c.bg)
    boxes = [top]
    while boxes:
        w = boxes.pop()
        boxes += [x for x in w.winfo_children() if not isinstance(x, tk.Toplevel)]
        if isinstance(w, (tk.Listbox, tk.Text)):
            w.configure(bg=c.field, fg=c.fg, selectbackground=c.on, selectforeground=c.on_fg, relief="flat", bd=0,
                        highlightthickness=1, highlightbackground=c.track, highlightcolor=c.accent)
        elif isinstance(w, ttk.Combobox):
            pop = w.tk.call("ttk::combobox::PopdownWindow", w)
            w.tk.call("%s.f.l" % pop, "configure", "-background", c.field, "-foreground", c.fg, "-selectbackground", c.on,
                      "-selectforeground", c.on_fg, "-borderwidth", 0, "-highlightthickness", 0)
            w.tk.call(pop, "configure", "-background", c.track)
    top.update_idletasks()
    title_bar(int(top.wm_frame(), 16), c.theme)
