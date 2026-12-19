"""
Captures the README screenshots from the running app on the 3D monitor:
viewer_window.png (sample scene, AI depth, touch toolbar shown), toolbar.png (the toolbar
with the help bubble of Save as), weave_detail.png (3x crop of the interlace), playlist.png
(the play list window), help_screen.png (F1), and ai_depth.png (the sample beside the depth map the app makes). Your view settings are
set to neutral values for the captures and put back afterwards.

    .venv\\Scripts\\python docs\\capture.py ["dist\\LeiaSR Viewer\\LeiaSR Viewer.exe"]
"""

import ctypes
import ctypes.wintypes as wt
import json
import os
import subprocess
import sys
import tempfile
import time

import numpy as np
from PIL import Image, ImageGrab

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IMAGES = os.path.join(ROOT, "docs", "images")
SAMPLE = os.path.join(IMAGES, "sample_scene.png")
user32 = ctypes.WinDLL("user32")
user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
user32.FindWindowW.restype = wt.HWND
user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
user32.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.ClientToScreen.argtypes = [wt.HWND, ctypes.POINTER(wt.POINT)]
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.GetDpiForWindow.argtypes = [wt.HWND]
user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
WM_KEYDOWN, WM_CLOSE, VK_F1, VK_F5, VK_T = 0x0100, 0x0010, 0x70, 0x74, 0x54
PLAYLIST = ["sample_scene.png", "ai_depth.png", "weave_detail.png", "help_screen.png"]


def window_rect(hwnd):
    """Client area in screen pixels."""
    r = wt.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(r))
    pt = wt.POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(pt))
    return pt.x, pt.y, pt.x + r.right, pt.y + r.bottom


def button_center(hwnd, toolbar_rect, key):
    """Screen centre of a toolbar button, from the toolbar's own layout code."""
    import types
    sys.path.insert(0, ROOT)
    import app  # noqa: E402
    import toolbar  # noqa: E402
    groups = [[b for b in g if b.key not in app.BAR_HAS] for g in app.App._toolbar_groups(object.__new__(app.App))]
    groups = [g for g in groups if g]
    s = user32.GetDpiForWindow(hwnd) / 96.0
    for _ in range(10):  # the toolbar follows the window a frame later
        x0, _, x1, _ = window_rect(hwnd)
        w, _ = toolbar.Toolbar._layout(types.SimpleNamespace(groups=groups), x1 - x0, s)
        user32.GetWindowRect(user32.FindWindowW("LeiaSRViewerToolbar", None), ctypes.byref(toolbar_rect))
        if w == toolbar_rect.right - toolbar_rect.left:
            break
        time.sleep(0.5)
    else:
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        raise SystemExit(f"toolbar layout differs from the running app's: {w} wide, the app's "
                         f"is {toolbar_rect.right - toolbar_rect.left} (dpi scale {s})")
    x0, y0, x1, y1 = next(b.rect for g in groups for b in g if b.key == key)
    return toolbar_rect.left + (x0 + x1) // 2, toolbar_rect.top + (y0 + y1) // 2


def grab(hwnd):
    user32.SetForegroundWindow(hwnd)
    time.sleep(1.0)
    return ImageGrab.grab(bbox=window_rect(hwnd), all_screens=True)


def main():
    """Runs the captures with neutral view settings and puts the user's back afterwards."""
    path = os.path.join(os.environ["APPDATA"], "LeiaSR Viewer", "settings.json")
    saved = open(path, "rb").read() if os.path.exists(path) else None
    s = json.loads(saved) if saved else {}
    s.setdefault("opts", {}).update(convergence=0, swap=False, fit="contain")
    s["toolbar_mini"] = False  # all buttons
    s["splash"] = False  # its card would cover the picture
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(s, f, indent=2)
    try:
        capture()
    finally:
        for _ in range(40):  # the viewer writes its settings as it exits
            if not user32.FindWindowW("LeiaSRStandaloneViewer", None):
                break
            time.sleep(0.5)
        time.sleep(1)
        if saved:
            with open(path, "wb") as f:
                f.write(saved)
        elif os.path.exists(path):
            os.remove(path)


def capture():
    exe = sys.argv[1] if len(sys.argv) > 1 else None
    cmd = [exe] if exe else [sys.executable, os.path.join(ROOT, "app.py")]
    # opened from a play list of the sample pictures, so the play list window shows them, with the
    # sample marked as the one on screen
    m3u = os.path.join(tempfile.gettempdir(), "LeiaSR Viewer capture.m3u8")
    with open(m3u, "w", encoding="utf-8") as f:
        f.write("#EXTM3U\n" + "".join(os.path.join(IMAGES, n) + "\n" for n in PLAYLIST))
    proc = subprocess.Popen(cmd + ["--windowed", m3u], cwd=ROOT)
    hwnd = None
    for _ in range(60):
        time.sleep(0.5)
        hwnd = user32.FindWindowW("LeiaSRStandaloneViewer", None)
        if hwnd:
            break
    if not hwnd:
        raise SystemExit("viewer window not found")
    buf = ctypes.create_unicode_buffer(512)
    for _ in range(120):  # the play list starts a slideshow once it is open: stay on the sample
        user32.GetWindowTextW(hwnd, buf, 512)
        if "slideshow" in buf.value:
            user32.PostMessageW(hwnd, WM_KEYDOWN, VK_F5, 0)
            break
        time.sleep(0.25)
    else:
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        raise SystemExit("the viewer did not start the play list: " + buf.value)
    # Above every other window for the captures: Windows may not let it come to the front
    # while you work in another program. (The app's own On top setting stays off.)
    user32.SetWindowPos(hwnd, wt.HWND(-1), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
    time.sleep(10)  # depth model load + the lens switching on; the toolbar has hidden itself
    toolbar = user32.FindWindowW("LeiaSRViewerToolbar", None)
    shot = grab(hwnd)  # clean frame for the weave close-up
    w, h = shot.size
    # 3x close-up of the blue sphere's left edge, where both eye views are woven together
    cx, cy, s = int(w * 0.455), int(h * 0.45), 160
    crop = shot.crop((cx - s, cy - s // 2, cx + s, cy + s // 2))
    crop.resize((crop.width * 3, crop.height * 3), Image.NEAREST).save(
        os.path.join(IMAGES, "weave_detail.png"), optimize=True)
    # the touch toolbar over the picture
    if not user32.IsWindowVisible(toolbar):
        user32.PostMessageW(hwnd, WM_KEYDOWN, VK_T, 0)
    time.sleep(0.5)
    grab(hwnd).save(os.path.join(IMAGES, "viewer_window.png"), optimize=True)
    r = wt.RECT()
    user32.GetWindowRect(toolbar, ctypes.byref(r))
    inset = 6  # inside the rounded corners, which show the woven picture behind
    # the toolbar on its own, with the help bubble of Save as under the mouse
    x, y = button_center(hwnd, r, "save")
    old = wt.POINT()
    user32.GetCursorPos(ctypes.byref(old))
    user32.SetCursorPos(x, y)
    time.sleep(1.5)
    b = wt.RECT()
    user32.GetWindowRect(user32.FindWindowW("LeiaSRViewerBubble", None), ctypes.byref(b))
    ImageGrab.grab(bbox=(min(r.left + inset, b.left - 12), r.top + inset, r.right - inset, b.bottom + 12),
                   all_screens=True).save(os.path.join(IMAGES, "toolbar.png"), optimize=True)
    # the play list window, from its toolbar button
    x, y = button_center(hwnd, r, "playlist")
    user32.SetCursorPos(x, y)
    time.sleep(0.3)
    user32.mouse_event(2, 0, 0, 0, 0)
    time.sleep(0.05)
    user32.mouse_event(4, 0, 0, 0, 0)
    pl = None
    for _ in range(30):
        time.sleep(0.2)
        pl = user32.FindWindowW(None, "Play list - LeiaSR Viewer")
        if pl and user32.IsWindowVisible(pl):
            break
    if pl:
        user32.SetCursorPos(old.x, old.y)
        time.sleep(1.5)
        # the window as drawn, without the invisible resize borders around it
        ctypes.windll.dwmapi.DwmGetWindowAttribute(wt.HWND(pl), 9, ctypes.byref(b), ctypes.sizeof(b))
        ImageGrab.grab(bbox=(b.left, b.top, b.right, b.bottom),
                       all_screens=True).save(os.path.join(IMAGES, "playlist.png"), optimize=True)
        user32.PostMessageW(pl, WM_CLOSE, 0, 0)  # the window only hides
    else:
        print("the play list window did not show")
    user32.SetCursorPos(old.x, old.y)
    time.sleep(0.5)
    user32.PostMessageW(hwnd, WM_KEYDOWN, VK_T, 0)  # hidden again, so it doesn't cover the help
    user32.PostMessageW(hwnd, WM_KEYDOWN, VK_F1, 0)
    time.sleep(2)
    grab(hwnd).save(os.path.join(IMAGES, "help_screen.png"), optimize=True)
    user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    proc.wait(15)
    os.remove(m3u)

    # the depth map the app generates for the sample, beside it
    sys.path.insert(0, ROOT)
    import depth  # noqa: E402
    rgb = np.asarray(Image.open(SAMPLE).convert("RGB"))
    est = depth.DepthEstimator(os.path.join(ROOT, "models", "depth_anything_v2_small.onnx"))
    d = (depth.image_depth(est, rgb) >> 8).astype(np.uint8)
    pair = np.hstack([rgb, np.repeat(d[..., None], 3, -1)])
    Image.fromarray(pair).resize((pair.shape[1] // 2, pair.shape[0] // 2), Image.LANCZOS).save(
        os.path.join(IMAGES, "ai_depth.png"), optimize=True)
    print("captured to", IMAGES)


if __name__ == "__main__":
    main()
