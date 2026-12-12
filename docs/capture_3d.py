"""
Captures the README pictures of the navigation tools and the panorama views from the running app on the 3D
monitor: navigation_ball.png (the sample model with the tools beside it) and little_planet.png (the sample
panorama as a little planet, in 2D so that the capture isn't doubled). The samples come from make_sample_3d.py and are kept in %TEMP%, because the
panorama takes a few minutes to draw. Your view settings are put back afterwards.

    .venv\\Scripts\\python docs\\capture_3d.py ["dist\\LeiaSR Viewer\\LeiaSR Viewer.exe"]
"""

import ctypes
import os
import subprocess
import sys
import tempfile
import time

import capture as cap
import make_sample_3d

VK_V, VK_3 = 0x56, 0x33
user32 = cap.user32


def shoot(path, keys, name):
    """Opens the file, presses the keys and saves the window with the navigation tools shown."""
    exe = sys.argv[1] if len(sys.argv) > 1 else None
    cmd = [exe] if exe else [sys.executable, os.path.join(cap.ROOT, "app.py")]
    old = cap.wt.POINT()
    user32.GetCursorPos(ctypes.byref(old))
    proc = subprocess.Popen(cmd + ["--windowed", path], cwd=cap.ROOT)
    try:
        buf = ctypes.create_unicode_buffer(512)
        for _ in range(240):
            time.sleep(0.25)
            hwnd = user32.FindWindowW("LeiaSRStandaloneViewer", None)
            if hwnd:
                user32.GetWindowTextW(hwnd, buf, 512)
                if os.path.basename(path) in buf.value and "depth=" in buf.value:
                    break
        else:
            raise SystemExit("the viewer did not open %s: %s" % (path, buf.value))
        user32.SetWindowPos(hwnd, cap.wt.HWND(-1), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)  # above other windows
        time.sleep(8)  # the lens switches on and the toolbar hides itself
        for vk in keys:
            user32.PostMessageW(hwnd, cap.WM_KEYDOWN, vk, 0)
            time.sleep(1.5)
        x0, y0, x1, y1 = cap.window_rect(hwnd)
        x, y = x0 + (x1 - x0) // 5, (y0 + y1) // 2
        user32.SetCursorPos(x, y)  # away from the edges, where it keeps the toolbar open
        time.sleep(0.5)
        if user32.IsWindowVisible(user32.FindWindowW("LeiaSRViewerToolbar", None)):
            user32.PostMessageW(hwnd, cap.WM_KEYDOWN, cap.VK_T, 0)
            time.sleep(1)
        user32.SetCursorPos(x + 5, y)  # a moving mouse brings the tools up
        cap.grab(hwnd).save(os.path.join(cap.IMAGES, name), optimize=True)
        user32.PostMessageW(hwnd, cap.WM_CLOSE, 0, 0)
        proc.wait(15)
    finally:
        user32.SetCursorPos(old.x, old.y)
        if proc.poll() is None:
            proc.terminate()


def capture():
    folder = os.path.join(tempfile.gettempdir(), "LeiaSR Viewer samples")
    os.makedirs(folder, exist_ok=True)
    model = make_sample_3d.make_model(folder)
    panorama = os.path.join(folder, "sample_360.jpg")
    if not os.path.exists(panorama):
        print("drawing the panorama, a few minutes...", flush=True)
        make_sample_3d.make_panorama(folder)
    shoot(model, [], "navigation_ball.png")
    shoot(panorama, [VK_V, VK_V, VK_3], "little_planet.png")  # normal -> wide -> little planet, flat
    print("captured to", cap.IMAGES)


if __name__ == "__main__":
    cap.capture = capture  # main() sets neutral view settings around it
    cap.main()
