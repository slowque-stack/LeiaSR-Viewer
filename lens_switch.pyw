"""LeiaSR lens switch: turns the 3D lens of the monitor on or off without opening an app,
for example to show a lenticular-interleaved picture as the desktop wallpaper.

It sits in the notification area:
  - left-click the icon, or press Ctrl+Alt+3, to switch the lens on or off;
  - right-click for Lens on / Lens off / Start with Windows / Exit.

Run it again with an argument to drive the running copy (or start one in that state):
    pythonw lens_switch.pyw on | off | toggle | quit

Only the Python standard library is needed. It talks to the SR Service through the LeiaSR
runtime's SwitchableLensHint, the same request 3D apps make while they show 3D.
"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import sys
import winreg

APP = "LeiaSR Lens Switch"
WND_CLASS = "LeiaSRLensSwitch"
STATE_FILE = os.path.join(os.environ.get("APPDATA", "."), "LeiaSR Viewer", "lens_switch.json")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
SR_BIN_CANDIDATES = [
    os.environ.get("LEIASR_BIN", ""),
    r"C:\Program Files\LeiaSR\Platform\bin",
    r"C:\Program Files\Simulated Reality\Platform\bin",
]
CMDS = {"on": 1, "off": 2, "toggle": 3, "quit": 4}

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
WM_DESTROY, WM_COMMAND, WM_TIMER, WM_HOTKEY = 0x0002, 0x0111, 0x0113, 0x0312
WM_LBUTTONUP, WM_RBUTTONUP, WM_APP = 0x0202, 0x0205, 0x8000
WM_TRAY, WM_REMOTE = WM_APP + 1, WM_APP + 2
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 1, 2, 4, 0x10
MF_STRING, MF_CHECKED, MF_SEPARATOR, MF_GRAYED = 0, 8, 0x800, 1
TPM_RETURNCMD, TPM_RIGHTBUTTON = 0x100, 0x2
MOD_ALT, MOD_CONTROL, MOD_NOREPEAT = 1, 2, 0x4000
ID_ON, ID_OFF, ID_AUTOSTART, ID_EXIT = 1, 2, 3, 4


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("style", wt.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON), ("hCursor", wt.HANDLE),
                ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HICON)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT), ("uFlags", wt.UINT),
                ("uCallbackMessage", wt.UINT), ("hIcon", wt.HICON), ("szTip", wt.WCHAR * 128),
                ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD), ("szInfo", wt.WCHAR * 256),
                ("uVersion", wt.UINT), ("szInfoTitle", wt.WCHAR * 64), ("dwInfoFlags", wt.DWORD),
                ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", wt.HICON)]


class ICONINFO(ctypes.Structure):
    _fields_ = [("fIcon", wt.BOOL), ("xHotspot", wt.DWORD), ("yHotspot", wt.DWORD),
                ("hbmMask", wt.HBITMAP), ("hbmColor", wt.HBITMAP)]


user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
user32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU,
                                   wt.HINSTANCE, wt.LPVOID]
user32.CreateWindowExW.restype = wt.HWND
user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
user32.FindWindowW.restype = wt.HWND
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.TrackPopupMenu.argtypes = [wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                  wt.HWND, wt.LPVOID]
user32.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
user32.CreatePopupMenu.restype = wt.HMENU
user32.DestroyMenu.argtypes = [wt.HMENU]
user32.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, wt.LPVOID]
user32.SetTimer.restype = ctypes.c_size_t
user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
user32.CreateIconIndirect.argtypes = [ctypes.POINTER(ICONINFO)]
user32.CreateIconIndirect.restype = wt.HICON
user32.GetDC.argtypes = [wt.HWND]
user32.GetDC.restype = wt.HDC
user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
user32.FillRect.argtypes = [wt.HDC, ctypes.POINTER(wt.RECT), wt.HBRUSH]
user32.DrawTextW.argtypes = [wt.HDC, wt.LPCWSTR, ctypes.c_int, ctypes.POINTER(wt.RECT), wt.UINT]
user32.RegisterWindowMessageW.argtypes = [wt.LPCWSTR]
user32.MessageBoxW.argtypes = [wt.HWND, wt.LPCWSTR, wt.LPCWSTR, wt.UINT]
shell32.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
gdi32.CreateCompatibleDC.restype = wt.HDC
gdi32.CreateCompatibleBitmap.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = wt.HBITMAP
gdi32.CreateBitmap.argtypes = [ctypes.c_int, ctypes.c_int, wt.UINT, wt.UINT, wt.LPVOID]
gdi32.CreateBitmap.restype = wt.HBITMAP
gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
gdi32.SelectObject.restype = wt.HGDIOBJ
gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
gdi32.DeleteDC.argtypes = [wt.HDC]
gdi32.CreateSolidBrush.argtypes = [wt.COLORREF]
gdi32.CreateSolidBrush.restype = wt.HBRUSH
gdi32.SetBkMode.argtypes = [wt.HDC, ctypes.c_int]
gdi32.SetTextColor.argtypes = [wt.HDC, wt.COLORREF]
gdi32.CreateFontW.argtypes = [ctypes.c_int] * 5 + [wt.DWORD] * 8 + [wt.LPCWSTR]
gdi32.CreateFontW.restype = wt.HFONT
kernel32.CreateMutexW.argtypes = [wt.LPVOID, wt.BOOL, wt.LPCWSTR]
kernel32.CreateMutexW.restype = wt.HANDLE
kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
kernel32.GetModuleHandleW.restype = wt.HMODULE


# --------------------------------------------------------------------------------------
# LeiaSR runtime: SRContext + SwitchableLensHint (exported C++ symbols, x64: `this` first)
# --------------------------------------------------------------------------------------
class Lens:
    def __init__(self):
        self.bin = next((p for p in SR_BIN_CANDIDATES
                         if p and os.path.isfile(os.path.join(p, "SimulatedRealityDisplays.dll"))),
                        None)
        if not self.bin:
            raise RuntimeError("LeiaSR runtime not found. Install the LeiaSR platform or set LEIASR_BIN.")
        os.add_dll_directory(self.bin)
        core = ctypes.CDLL(os.path.join(self.bin, "SimulatedRealityCore.dll"))
        disp = ctypes.CDLL(os.path.join(self.bin, "SimulatedRealityDisplays.dll"))
        vp = ctypes.c_void_p

        def bind(dll, sym, restype, *argtypes):
            fn = dll[sym]
            fn.restype, fn.argtypes = restype, list(argtypes)
            return fn

        self._ctx_create = bind(core, "?create@SRContext@SR@@SAPEAV12@W4NetworkMode@12@@Z", vp, ctypes.c_int)
        self._ctx_init = bind(core, "?initialize@SRContext@SR@@QEAAXXZ", None, vp)
        self._ctx_delete = bind(core, "?deleteSRContext@SRContext@SR@@SAXPEAV12@@Z", None, vp)
        self._hint_create = bind(disp, "?create@SwitchableLensHint@SR@@SAPEAV12@AEAVSRContext@2@@Z", vp, vp)
        self._enable = bind(disp, "?enable@SwitchableLensHintClient@SR@@UEAAXXZ", None, vp)
        self._disable = bind(disp, "?disable@SwitchableLensHintClient@SR@@UEAAXXZ", None, vp)
        self._is_enabled = bind(disp, "?isEnabled@SwitchableLensHintClient@SR@@UEAA_NXZ", ctypes.c_bool, vp)
        self._by_pref = bind(disp, "?isEnabledByPreference@SwitchableLensHintClient@SR@@UEAA_NXZ",
                             ctypes.c_bool, vp)
        self.ctx = self.hint = None

    def connect(self):
        """True once connected to the SR Service; False if it is not running (yet)."""
        if self.hint:
            return True
        try:
            ctx = self._ctx_create(2)  # 2 = client of the SR Service
            if not ctx:
                return False
            hint = self._hint_create(ctx)
            self._ctx_init(ctx)
        except OSError:
            return False
        if not hint:
            self._ctx_delete(ctx)
            return False
        self.ctx, self.hint = ctx, hint
        return True

    def set(self, on):
        if self.connect():
            (self._enable if on else self._disable)(self.hint)

    def is_on(self):
        return bool(self.hint) and self._is_enabled(self.hint)

    def allowed(self):
        """False when 3D is switched off in the SR settings (the lens then stays 2D)."""
        return not self.hint or self._by_pref(self.hint)

    def close(self):
        if self.ctx:
            self._ctx_delete(self.ctx)
        self.ctx = self.hint = None


# --------------------------------------------------------------------------------------
def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return bool(json.load(f).get("on", True))
    except (OSError, ValueError):
        return True


def save_state(on):
    try:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump({"on": on}, f)
    except OSError:
        pass


def launch_command():
    if getattr(sys, "frozen", False):
        return '"%s"' % sys.executable
    exe = sys.executable
    w = os.path.join(os.path.dirname(exe), "pythonw.exe")
    return '"%s" "%s"' % (w if os.path.isfile(w) else exe, os.path.abspath(__file__))


def autostart_enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP)
            return True
    except OSError:
        return False


def set_autostart(on):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, APP, 0, winreg.REG_SZ, launch_command())
        else:
            try:
                winreg.DeleteValue(k, APP)
            except FileNotFoundError:
                pass


def make_icon(text, bg):
    """A 32x32 tray icon: `text` in white on a `bg` (0x00BBGGRR) square."""
    size = 32
    screen = user32.GetDC(None)
    dc = gdi32.CreateCompatibleDC(screen)
    color = gdi32.CreateCompatibleBitmap(screen, size, size)
    mask = gdi32.CreateBitmap(size, size, 1, 1, None)  # all 0: fully opaque
    old = gdi32.SelectObject(dc, color)
    brush = gdi32.CreateSolidBrush(bg)
    rc = wt.RECT(0, 0, size, size)
    user32.FillRect(dc, ctypes.byref(rc), brush)
    font = gdi32.CreateFontW(-20, 0, 0, 0, 800, 0, 0, 0, 0, 0, 0, 4, 0, "Segoe UI")
    old_font = gdi32.SelectObject(dc, font)
    gdi32.SetBkMode(dc, 1)
    gdi32.SetTextColor(dc, 0xFFFFFF)
    user32.DrawTextW(dc, text, -1, ctypes.byref(rc), 0x25)  # center | vcenter | singleline
    gdi32.SelectObject(dc, old_font)
    gdi32.SelectObject(dc, old)
    ii = ICONINFO(True, 0, 0, mask, color)
    icon = user32.CreateIconIndirect(ctypes.byref(ii))
    for o in (font, brush, color, mask):
        gdi32.DeleteObject(o)
    gdi32.DeleteDC(dc)
    user32.ReleaseDC(None, screen)
    return icon


class TrayApp:
    def __init__(self, want_on):
        self.lens = Lens()
        self.want_on = want_on
        self.icon_on = make_icon("3D", 0x00B07A1E)   # blue
        self.icon_off = make_icon("2D", 0x00707070)  # grey
        self.taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
        self._proc = WNDPROC(self.wndproc)
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._proc
        wc.hInstance = hinst
        wc.lpszClassName = WND_CLASS
        user32.RegisterClassExW(ctypes.byref(wc))
        self.hwnd = user32.CreateWindowExW(0, WND_CLASS, APP, 0, 0, 0, 0, 0, None, None, hinst, None)
        self.nid = NOTIFYICONDATAW()
        self.nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        self.nid.hWnd = self.hwnd
        self.nid.uID = 1
        self.nid.uCallbackMessage = WM_TRAY
        self.hotkey = bool(user32.RegisterHotKey(self.hwnd, 1, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT,
                                                 ord("3")))
        self.apply(announce=False)
        self.add_icon()
        user32.SetTimer(self.hwnd, 1, 5000, None)  # reconnect / keep the wanted state

    # --- tray icon -------------------------------------------------------------------
    def tip(self):
        if not self.lens.hint:
            return "3D lens: waiting for the SR Service"
        if not self.lens.allowed():
            return "3D lens: blocked (3D is off in the SR settings)"
        return "3D lens: %s%s" % ("ON" if self.want_on else "OFF",
                                  "  (Ctrl+Alt+3)" if self.hotkey else "")

    def add_icon(self):
        self.nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        self.nid.hIcon = self.icon_on if self.want_on else self.icon_off
        self.nid.szTip = self.tip()
        shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(self.nid))

    def update_icon(self, balloon=None):
        self.nid.uFlags = NIF_ICON | NIF_TIP | (NIF_INFO if balloon else 0)
        self.nid.hIcon = self.icon_on if self.want_on else self.icon_off
        self.nid.szTip = self.tip()
        self.nid.szInfo = balloon or ""
        self.nid.szInfoTitle = APP if balloon else ""
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self.nid))

    # --- lens ------------------------------------------------------------------------
    def apply(self, announce=True):
        self.lens.set(self.want_on)
        save_state(self.want_on)
        if announce:
            self.update_icon()

    def command(self, cmd):
        if cmd == CMDS["quit"]:
            user32.DestroyWindow(self.hwnd)
            return
        self.want_on = {1: True, 2: False}.get(cmd, not self.want_on)
        self.apply()

    def keep(self):
        was = bool(self.lens.hint)
        if self.lens.connect():
            # Re-assert: another 3D app closing, or the service restarting, can drop it.
            if self.want_on != self.lens.is_on():
                self.lens.set(self.want_on)
            if not was:
                self.update_icon()

    def menu(self):
        m = user32.CreatePopupMenu()
        user32.AppendMenuW(m, MF_STRING | (MF_CHECKED if self.want_on else 0), ID_ON, "Lens on (3D)")
        user32.AppendMenuW(m, MF_STRING | (0 if self.want_on else MF_CHECKED), ID_OFF, "Lens off (2D)")
        user32.AppendMenuW(m, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(m, MF_STRING | (MF_CHECKED if autostart_enabled() else 0), ID_AUTOSTART,
                           "Start with Windows")
        user32.AppendMenuW(m, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(m, MF_STRING, ID_EXIT, "Exit")
        pt = wt.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(self.hwnd)
        choice = user32.TrackPopupMenu(m, TPM_RETURNCMD | TPM_RIGHTBUTTON, pt.x, pt.y, 0, self.hwnd, None)
        user32.DestroyMenu(m)
        if choice == ID_ON:
            self.command(CMDS["on"])
        elif choice == ID_OFF:
            self.command(CMDS["off"])
        elif choice == ID_AUTOSTART:
            set_autostart(not autostart_enabled())
        elif choice == ID_EXIT:
            self.command(CMDS["quit"])

    def wndproc(self, hwnd, msg, wp, lp):
        try:
            if msg == WM_TRAY:
                if lp & 0xFFFF == WM_LBUTTONUP:
                    self.command(CMDS["toggle"])
                elif lp & 0xFFFF == WM_RBUTTONUP:
                    self.menu()
                return 0
            if msg == WM_HOTKEY:
                self.command(CMDS["toggle"])
                return 0
            if msg == WM_REMOTE:
                self.command(wp)
                return 0
            if msg == WM_TIMER:
                self.keep()
                return 0
            if msg == self.taskbar_created:  # Explorer restarted: put the icon back
                self.add_icon()
                return 0
            if msg == WM_DESTROY:
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self.nid))
                if self.hotkey:
                    user32.UnregisterHotKey(self.hwnd, 1)
                self.lens.set(False)  # leaving: back to 2D, like any 3D app on exit
                self.lens.close()
                user32.PostQuitMessage(0)
                return 0
        except Exception as e:  # never let an error escape into Windows' message loop
            print("[lens_switch]", e, file=sys.stderr)
        return user32.DefWindowProcW(hwnd, msg, wp, lp)

    def run(self):
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))


def main():
    arg = (sys.argv[1].lower() if len(sys.argv) > 1 else "").lstrip("-/")
    if arg and arg not in CMDS:
        user32.MessageBoxW(None, "Usage: lens_switch [on | off | toggle | quit]", APP, 0x40)
        return 2
    kernel32.CreateMutexW(None, False, "Local\\" + WND_CLASS)
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS: hand the command to the running copy
        hwnd = user32.FindWindowW(WND_CLASS, None)
        if hwnd and arg:
            user32.PostMessageW(hwnd, WM_REMOTE, CMDS[arg], 0)
        return 0
    if arg == "quit":
        return 0
    want = {"on": True, "off": False}.get(arg, load_state())
    if arg == "toggle":
        want = not load_state()
    try:
        app = TrayApp(want)
    except RuntimeError as e:
        user32.MessageBoxW(None, str(e), APP, 0x10)
        return 1
    app.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
