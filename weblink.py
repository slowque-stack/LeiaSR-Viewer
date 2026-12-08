"""leiasr:// links: how a browser hands a picture, video or stream to the viewer.

The browser extension (and the bookmark button for browsers without extensions) open
    leiasr://open/?url=<link>&ref=<page>&do=open|playlist
Windows starts "LeiaSR Viewer.exe" with that link. If a viewer is already running, the new
process passes the link to it (WM_COPYDATA) and quits, so the 3D display keeps one window.

Only web links and network streams are accepted: a web page must never be able to open a
camera, a scanner or a file on this PC through such a link.
"""
import ctypes
import ctypes.wintypes as wt
import json
import re
import urllib.parse

SCHEME = "leiasr"
WINDOW_CLASS = "LeiaSRStandaloneViewer"
WM_COPYDATA = 0x004A
COPYDATA_ID = 0x4C535231  # "LSR1"
ACTIONS = ("open", "playlist")
_KEY = "Software\\Classes\\" + SCHEME

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
user32.FindWindowW.restype = wt.HWND
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.AllowSetForegroundWindow.argtypes = [wt.DWORD]
user32.SendMessageTimeoutW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, wt.UINT, wt.UINT,
                                       ctypes.POINTER(ctypes.c_size_t)]
user32.SendMessageTimeoutW.restype = ctypes.c_size_t


class COPYDATASTRUCT(ctypes.Structure):
    _fields_ = [("dwData", ctypes.c_size_t), ("cbData", wt.DWORD), ("lpData", ctypes.c_void_p)]


def is_link(text):
    return isinstance(text, str) and text.lower().startswith(SCHEME + ":")


def _web(url):
    return bool(re.match(r"(?i)^https?://\S+$", url or ""))


def allowed(url):
    """http(s) links and network streams only; never camera:, local paths or file: links."""
    import live  # not at the top: a second start only passes the link on, and must be quick
    url = (url or "").strip()
    return _web(url) or live.is_stream_url(url)


def parse(link, check=True):
    """leiasr://open/?url=...&ref=...&do=... -> {"url", "ref", "do"}; ValueError if unusable.
    check=False skips the link check (the running viewer makes it when it receives the item)."""
    if not is_link(link):
        raise ValueError("not a %s: link" % SCHEME)
    query = urllib.parse.urlsplit(link.strip()).query
    q = urllib.parse.parse_qs(query, keep_blank_values=False)
    url = (q.get("url") or [""])[0].strip()
    ref = (q.get("ref") or [""])[0].strip()
    act = (q.get("do") or ["open"])[0].strip().lower()
    if not url:
        raise ValueError("the link names no picture or video")
    if check and not allowed(url):
        raise ValueError("only web links and network streams can be opened from a browser")
    return {"url": url, "ref": ref if _web(ref) else "", "do": act if act in ACTIONS else "open"}


# ---- passing a link to the running viewer ---------------------------------------------------
def running_viewer():
    return user32.FindWindowW(WINDOW_CLASS, None)


def forward(item):
    """Hand item to a running viewer. True if one took it."""
    hwnd = running_viewer()
    if not hwnd:
        return False
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    user32.AllowSetForegroundWindow(pid.value)  # so it may come to the front
    data = json.dumps(item).encode("utf-8")
    buf = ctypes.create_string_buffer(data, len(data))
    cds = COPYDATASTRUCT(COPYDATA_ID, len(data), ctypes.cast(buf, ctypes.c_void_p))
    result = ctypes.c_size_t()
    ok = user32.SendMessageTimeoutW(hwnd, WM_COPYDATA, 0, ctypes.addressof(cds),
                                    0x0002, 5000, ctypes.byref(result))  # SMTO_ABORTIFHUNG
    return bool(ok) and result.value == 1


def received(lparam):
    """The item inside a WM_COPYDATA lparam, or None if it is not ours."""
    cds = COPYDATASTRUCT.from_address(lparam)
    if cds.dwData != COPYDATA_ID or not cds.cbData or cds.cbData > 1 << 20:
        return None
    try:
        item = json.loads(ctypes.string_at(cds.lpData, cds.cbData).decode("utf-8"))
    except ValueError:
        return None
    if not isinstance(item, dict) or not allowed(item.get("url")):
        return None
    return {"url": item["url"].strip(), "ref": item.get("ref") if _web(item.get("ref")) else "",
            "do": item.get("do") if item.get("do") in ACTIONS else "open"}


# ---- registering leiasr: with Windows (this user only) --------------------------------------
def command_for(exe, script=None):
    return ('"%s" "%s" "%%1"' % (exe, script)) if script else ('"%s" "%%1"' % exe)


def registered_command():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _KEY + r"\shell\open\command") as k:
            return winreg.QueryValueEx(k, "")[0]
    except OSError:
        return None


def register(command, icon):
    """Point leiasr: links at command. Does nothing if they already are."""
    import winreg
    if registered_command() == command:
        return False
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _KEY) as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, "URL:LeiaSR Viewer link")
        winreg.SetValueEx(k, "URL Protocol", 0, winreg.REG_SZ, "")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _KEY + r"\DefaultIcon") as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, icon)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _KEY + r"\shell\open\command") as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, command)
    return True


def unregister():
    import winreg

    def drop(path):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as k:
                while True:
                    try:
                        sub = winreg.EnumKey(k, 0)
                    except OSError:
                        break
                    drop(path + "\\" + sub)
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
        except FileNotFoundError:
            pass
    drop(_KEY)
