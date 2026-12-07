"""
Captures the README screenshots from the running app on the 3D monitor:
viewer_window.png (sample scene, AI depth, touch toolbar shown), toolbar.png (the toolbar
alone), weave_detail.png (3x crop of the interlace), help_screen.png (F1), and ai_depth.png
(the sample beside the depth map the app makes).

    .venv\\Scripts\\python docs\\capture.py ["dist\\LeiaSR Viewer\\LeiaSR Viewer.exe"]
"""

import ctypes
import ctypes.wintypes as wt
import os
import subprocess
import sys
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
WM_KEYDOWN, WM_CLOSE, VK_F1, VK_T = 0x0100, 0x0010, 0x70, 0x54


def window_rect(hwnd):
    """Client area in screen pixels."""
    r = wt.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(r))
    pt = wt.POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(pt))
    return pt.x, pt.y, pt.x + r.right, pt.y + r.bottom


def grab(hwnd):
    user32.SetForegroundWindow(hwnd)
    time.sleep(1.0)
    return ImageGrab.grab(bbox=window_rect(hwnd), all_screens=True)


def main():
    exe = sys.argv[1] if len(sys.argv) > 1 else None
    cmd = [exe] if exe else [sys.executable, os.path.join(ROOT, "app.py")]
    proc = subprocess.Popen(cmd + ["--windowed", SAMPLE], cwd=ROOT)
    hwnd = None
    for _ in range(60):
        time.sleep(0.5)
        hwnd = user32.FindWindowW("LeiaSRStandaloneViewer", None)
        if hwnd:
            break
    if not hwnd:
        raise SystemExit("viewer window not found")
    time.sleep(10)  # depth model load + the lens switching on; the toolbar has hidden itself
    toolbar = user32.FindWindowW("LeiaSRViewerToolbar", None)
    shot = grab(hwnd)  # clean frame for the weave close-up
    w, h = shot.size
    # 3x close-up of the blue sphere's left edge, where both eye views are woven together
    cx, cy, s = int(w * 0.455), int(h * 0.45), 160
    crop = shot.crop((cx - s, cy - s // 2, cx + s, cy + s // 2))
    crop.resize((crop.width * 3, crop.height * 3), Image.NEAREST).save(
        os.path.join(IMAGES, "weave_detail.png"), optimize=True)
    # the touch toolbar over the picture, and on its own
    if not user32.IsWindowVisible(toolbar):
        user32.PostMessageW(hwnd, WM_KEYDOWN, VK_T, 0)
    time.sleep(0.5)
    grab(hwnd).save(os.path.join(IMAGES, "viewer_window.png"), optimize=True)
    r = wt.RECT()
    user32.GetWindowRect(toolbar, ctypes.byref(r))
    inset = 6  # inside the rounded corners, which show the woven picture behind
    ImageGrab.grab(bbox=(r.left + inset, r.top + inset, r.right - inset, r.bottom - inset),
                   all_screens=True).save(os.path.join(IMAGES, "toolbar.png"), optimize=True)
    user32.PostMessageW(hwnd, WM_KEYDOWN, VK_T, 0)  # hidden again, so it doesn't cover the help
    user32.PostMessageW(hwnd, WM_KEYDOWN, VK_F1, 0)
    time.sleep(2)
    grab(hwnd).save(os.path.join(IMAGES, "help_screen.png"), optimize=True)
    user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    proc.wait(15)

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
