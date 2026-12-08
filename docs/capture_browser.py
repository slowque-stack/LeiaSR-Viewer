"""
Captures the README screenshot of the browser extension: a web page with the sample scene,
right-clicked, with the extension's menu open (browser_extension.png). Uses Microsoft Edge with a
fresh, throwaway profile, since Chrome no longer loads extensions from the command line.

    .venv\\Scripts\\python docs\\capture_browser.py open      start Edge and right-click the picture
    .venv\\Scripts\\python docs\\capture_browser.py click X Y left-click (screen pixels), e.g. to close a notice
    .venv\\Scripts\\python docs\\capture_browser.py rclick X Y right-click again
    .venv\\Scripts\\python docs\\capture_browser.py hover X Y move the mouse (screen pixels) to open the submenu
    .venv\\Scripts\\python docs\\capture_browser.py shot      save docs\\images\\browser_extension.png
    .venv\\Scripts\\python docs\\capture_browser.py close     close Edge and remove the profile
"""

import ctypes
import ctypes.wintypes as wt
import os
import shutil
import subprocess
import sys
import tempfile
import time

from PIL import ImageGrab

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IMAGES = os.path.join(ROOT, "docs", "images")
WORK = os.path.join(tempfile.gettempdir(), "lsr_capture_browser")
PROFILE = os.path.join(WORK, "profile")
PAGE = os.path.join(WORK, "page")
TITLE = "Sample scene - 3D photos"
PORT = 8767
user32 = ctypes.WinDLL("user32")
user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT]
user32.SetForegroundWindow.argtypes = [wt.HWND]


def edge():
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
        p = os.path.join(base or "", "Microsoft", "Edge", "Application", "msedge.exe")
        if os.path.exists(p):
            return p
    raise SystemExit("Microsoft Edge not found")


def window():
    found = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def each(h, _):
        b = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(h, b, 256)
        if b.value.startswith(TITLE) and user32.IsWindowVisible(h):
            found.append(h)
        return True
    user32.EnumWindows(each, 0)
    return found[0] if found else None


def rect(h):
    r = wt.RECT()
    ctypes.windll.dwmapi.DwmGetWindowAttribute(wt.HWND(h), 9, ctypes.byref(r), ctypes.sizeof(r))
    return r


def open_page():
    shutil.rmtree(WORK, ignore_errors=True)
    os.makedirs(PAGE)
    shutil.copy(os.path.join(IMAGES, "sample_scene.png"), PAGE)
    with open(os.path.join(PAGE, "index.html"), "w", encoding="utf-8") as f:
        f.write("<!DOCTYPE html><html><head><title>%s</title><style>body{margin:0;background:#111;"
                "font:15px system-ui;color:#ddd}img{display:block;width:100%%}p{padding:8px 16px;margin:0}"
                "</style></head><body><img src='sample_scene.png'><p>Sample scene</p></body></html>" % TITLE)
    subprocess.Popen([sys.executable, "-m", "http.server", str(PORT), "--bind", "127.0.0.1"], cwd=PAGE,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=subprocess.CREATE_NO_WINDOW)
    subprocess.Popen([edge(), "--user-data-dir=" + PROFILE, "--no-first-run", "--no-default-browser-check",
                      "--load-extension=" + os.path.join(ROOT, "browser", "chrome-extension"),
                      "--window-position=80,80", "--window-size=1280,860", "--lang=en-US",
                      "http://127.0.0.1:%d/" % PORT])
    for _ in range(60):
        h = window()
        if h:
            break
        time.sleep(0.5)
    else:
        raise SystemExit("Edge did not show the page")
    time.sleep(3)
    user32.SetWindowPos(h, wt.HWND(-1), 0, 0, 0, 0, 3)  # topmost, so nothing covers it
    user32.SetForegroundWindow(h)
    r = rect(h)
    x, y = r.left + (r.right - r.left) * 2 // 5, r.top + (r.bottom - r.top) // 2
    user32.SetCursorPos(x, y)
    time.sleep(0.3)
    user32.mouse_event(0x0008, 0, 0, 0, 0)  # right button down
    user32.mouse_event(0x0010, 0, 0, 0, 0)  # up
    time.sleep(1.5)
    print("window", r.left, r.top, r.right, r.bottom, "clicked", x, y)


def shot(path):
    h = window()
    r = rect(h)
    # only the browser window: the menu and its submenu open inside it
    ImageGrab.grab(bbox=(r.left, r.top, r.right, r.bottom), all_screens=True).save(path, optimize=True)
    print("saved", path)


def close():
    h = window()
    if h:
        user32.PostMessageW(h, 0x0010, 0, 0)
    time.sleep(2)
    subprocess.run(["powershell", "-NoProfile", "-Command",
                    "Get-CimInstance Win32_Process | ? { $_.CommandLine -like '*lsr_capture_browser*' -or "
                    "$_.CommandLine -like '*http.server %d*' } | %% { Stop-Process -Id $_.ProcessId -Force "
                    "-ErrorAction SilentlyContinue }" % PORT])
    time.sleep(1)
    shutil.rmtree(WORK, ignore_errors=True)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "open":
        open_page()
    elif cmd in ("click", "rclick"):  # e.g. to close Edge's "developer mode" notice
        user32.SetCursorPos(int(sys.argv[2]), int(sys.argv[3]))
        time.sleep(0.3)
        down, up = (0x0002, 0x0004) if cmd == "click" else (0x0008, 0x0010)
        user32.mouse_event(down, 0, 0, 0, 0)
        user32.mouse_event(up, 0, 0, 0, 0)
        time.sleep(1.5)
    elif cmd == "hover":
        user32.SetCursorPos(int(sys.argv[2]), int(sys.argv[3]))
        time.sleep(1.2)
    elif cmd == "shot":
        shot(sys.argv[2] if len(sys.argv) > 2 else os.path.join(IMAGES, "browser_extension.png"))
    elif cmd == "close":
        close()
    else:
        print(__doc__)
