"""
LeiaSR Viewer: a standalone Windows app that shows photos and videos in glasses-free 3D
on a LeiaSR lenticular monitor such as the Samsung Odyssey 3D (G90XF).

Stereo files (side-by-side, top-bottom, MPO, L/R pairs) are shown as they are; 2D+depth
files use their depth map; ordinary 2D photos and videos get an AI depth map
(Depth Anything V2 Small on the GPU).
"""

import argparse
import ctypes
import ctypes.wintypes as wt
import json
import os
import sys
import threading
import time
import traceback

APP_NAME = "LeiaSR Viewer"
APP_VERSION = "1.0.2"
FROZEN = getattr(sys, "frozen", False)
APP_DIR = os.path.dirname(sys.executable if FROZEN else os.path.abspath(__file__))
DATA_DIR = os.path.join(os.environ.get("APPDATA", APP_DIR), APP_NAME)
os.makedirs(DATA_DIR, exist_ok=True)
SETTINGS = os.path.join(DATA_DIR, "settings.json")
LOG = os.path.join(DATA_DIR, "viewer.log")

if FROZEN or sys.stdout is None:  # windowed exe: no console, keep a log instead
    sys.stdout = sys.stderr = open(LOG, "w", encoding="utf-8", buffering=1)

import numpy as np  # noqa: E402

# Load ONNX Runtime before the LeiaSR runtime. LeiaSR's folder ships an old (14.16) MSVC
# runtime; once that msvcp140.dll is in the process, onnxruntime fails to initialise.
# Loading it first puts the current runtime in place, which LeiaSR is happy to share.
try:
    import onnxruntime  # noqa: E402,F401
except Exception as _e:  # depth is optional; stereo files still work without it
    print("[LeiaSR] AI depth unavailable: %s" % _e, flush=True)

import leiasr_core as core  # noqa: E402
import media  # noqa: E402

user32, kernel32 = core.user32, core.kernel32
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
comdlg32 = ctypes.WinDLL("comdlg32", use_last_error=True)

WM_DROPFILES, WM_LBUTTONDBLCLK = 0x0233, 0x0203
shell32.DragAcceptFiles.argtypes = [wt.HWND, wt.BOOL]
shell32.DragQueryFileW.argtypes = [wt.HANDLE, wt.UINT, wt.LPWSTR, wt.UINT]
shell32.DragQueryFileW.restype = wt.UINT
shell32.DragFinish.argtypes = [wt.HANDLE]
user32.MessageBoxW.argtypes = [wt.HWND, wt.LPCWSTR, wt.LPCWSTR, wt.UINT]
user32.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, ctypes.c_void_p]
VK_CONTROL, VK_F1 = 0x11, 0x70


class OPENFILENAMEW(ctypes.Structure):
    _fields_ = [("lStructSize", wt.DWORD), ("hwndOwner", wt.HWND), ("hInstance", wt.HINSTANCE),
                ("lpstrFilter", wt.LPCWSTR), ("lpstrCustomFilter", wt.LPWSTR), ("nMaxCustFilter", wt.DWORD),
                ("nFilterIndex", wt.DWORD), ("lpstrFile", wt.LPWSTR), ("nMaxFile", wt.DWORD),
                ("lpstrFileTitle", wt.LPWSTR), ("nMaxFileTitle", wt.DWORD), ("lpstrInitialDir", wt.LPCWSTR),
                ("lpstrTitle", wt.LPCWSTR), ("Flags", wt.DWORD), ("nFileOffset", wt.WORD),
                ("nFileExtension", wt.WORD), ("lpstrDefExt", wt.LPCWSTR), ("lCustData", wt.LPARAM),
                ("lpfnHook", ctypes.c_void_p), ("lpTemplateName", wt.LPCWSTR), ("pvReserved", ctypes.c_void_p),
                ("dwReserved", wt.DWORD), ("FlagsEx", wt.DWORD)]


comdlg32.GetOpenFileNameW.argtypes = [ctypes.POINTER(OPENFILENAMEW)]


def message_box(text, error=True):
    user32.MessageBoxW(None, text, APP_NAME, 0x10 if error else 0x40)


def resource(*parts):
    """Bundled data: next to the exe (portable folder) or next to this script."""
    for base in (APP_DIR, getattr(sys, "_MEIPASS", APP_DIR)):
        p = os.path.join(base, *parts)
        if os.path.exists(p):
            return p
    return os.path.join(APP_DIR, *parts)


# ---- on-screen cards (welcome / help / errors), drawn at screen depth -------------------
FORMATS = ["auto", "half", "full"]  # stereo views squeezed to half width/height, or full size

HELP_LINES = [
    ("Open", "Drop a file on this window, or press O"),
    ("Next / previous file", "N / P   (or mouse wheel)"),
    ("Fullscreen", "F11 or double-click"),
    ("Layout", "L cycles Auto, 2D\u21923D, SBS, crossed, top-bottom, image|depth"),
    ("Format", "H cycles Auto, Half (squeezed views), Full"),
    ("Swap eyes", "S"),
    ("Convergence", "\u2190 / \u2192  (Shift \u00d75),  0 resets"),
    ("3D strength (depth)", "\u2191 / \u2193  (Shift \u00d710)"),
    ("Depth focus", "PgUp / PgDn"),
    ("Fit", "F  (contain / cover / stretch)"),
    ("Video", "Space pause,  , . frame,  [ ] \u00b110 s,  Home restart,  M mute"),
    ("Help", "F1"),
    ("Quit", "Esc"),
]


# ---- Windows theme ---------------------------------------------------------------------
dwmapi = ctypes.WinDLL("dwmapi")
dwmapi.DwmSetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
WM_SETTINGCHANGE = 0x001A

THEMES = {  # background, title, subtitle, key, value
    "dark": ((18, 20, 26), (235, 238, 245), (150, 200, 255), (170, 175, 190), (235, 238, 245)),
    "light": ((243, 244, 247), (24, 26, 32), (0, 95, 184), (95, 100, 115), (24, 26, 32)),
}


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


def render_card(title, subtitle="", lines=(), w=1920, h=1080, theme="dark"):
    from PIL import Image, ImageDraw, ImageFont
    bg, c_title, c_sub, c_key, c_val = THEMES[theme]

    def font(size, bold=False):
        for name in (("segoeuib.ttf" if bold else "segoeui.ttf"), "arial.ttf"):
            try:
                return ImageFont.truetype(os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", name), size)
            except OSError:
                pass
        return ImageFont.load_default()

    im = Image.new("RGB", (w, h), bg)
    dr = ImageDraw.Draw(im)
    y = h // 2 - 390 if lines else h // 2 - 120
    dr.text((w // 2, y), title, font=font(84, True), fill=c_title, anchor="mm")
    y += 90
    if subtitle:
        dr.text((w // 2, y), subtitle, font=font(40), fill=c_sub, anchor="mm")
        y += 80
    f = font(34)
    for k, v in lines:
        dr.text((w // 2 - 30, y), k, font=f, fill=c_key, anchor="rm")
        dr.text((w // 2 + 30, y), v, font=f, fill=c_val, anchor="lm")
        y += 52
    a = np.asarray(im)
    return a


# ---- settings ---------------------------------------------------------------------------
def load_settings():
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_settings(s):
    try:
        with open(SETTINGS, "w", encoding="utf-8") as f:
            json.dump(s, f, indent=2)
    except OSError:
        pass


# ---- the app ----------------------------------------------------------------------------
class App(core.Viewer):
    KEEP = ("fit", "convergence", "swap", "depth_strength", "depth_focus")

    def __init__(self, monitor, fullscreen, settings):
        super().__init__(monitor, fullscreen)
        self.settings = settings
        for k in self.KEEP:
            if k in settings.get("opts", {}):
                self.opts[k] = settings["opts"][k]
        self.path = None
        self.files = []
        self.layout_choice = "auto"  # what the user picked (L)
        self.format_choice = settings.get("format", "auto")  # H: auto / half / full, kept across files
        if self.format_choice not in FORMATS:
            self.format_choice = "auto"
        self.resolved = ("", False)  # layout actually in use for this file
        self.status = ""
        self.load_token = 0
        self.estimator = None
        self.est_lock = threading.Lock()
        self.help_shown = False
        self.theme = "dark"
        self.card_args = None  # the card on screen, redrawn on theme or size changes

    # ---- depth model (created on first use, shared by all loads) ----------------------
    def depth_estimator(self):
        with self.est_lock:
            if self.estimator is None:
                import depth
                self.estimator = depth.DepthEstimator(resource("models", "depth_anything_v2_small.onnx"))
            return self.estimator

    # ---- window extras ----------------------------------------------------------------
    def create_window(self):
        super().create_window()
        shell32.DragAcceptFiles(self.hwnd, True)
        self.apply_theme()

    def apply_theme(self):
        """Title bar and on-screen cards follow Windows' app mode (Settings > Personalization > Colors)."""
        self.theme = "dark" if system_dark() else "light"
        on = ctypes.c_int(1 if self.theme == "dark" else 0)
        dwmapi.DwmSetWindowAttribute(self.hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, ctypes.byref(on), 4)
        # repaint the frame now, not on the next activation
        user32.SetWindowPos(self.hwnd, None, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0020)
        if self.card_args:
            self.show_card(*self.card_args)

    def _proc(self, hwnd, msg, wp, lp):
        if msg == WM_SETTINGCHANGE and lp and ctypes.wstring_at(lp) == "ImmersiveColorSet":
            if self.theme != ("dark" if system_dark() else "light"):
                self.apply_theme()
            return 0
        if msg == core.WM_EXITSIZEMOVE or (msg == core.WM_SIZE and not self.in_sizemove):
            if self.card_args:  # redraw the card at the new window shape
                self.show_card(*self.card_args)
        if msg == WM_DROPFILES:
            n = shell32.DragQueryFileW(wp, 0xFFFFFFFF, None, 0)
            paths = []
            for i in range(n):
                buf = ctypes.create_unicode_buffer(32768)
                shell32.DragQueryFileW(wp, i, buf, 32768)
                paths.append(buf.value)
            shell32.DragFinish(wp)
            path = next((p for p in paths if media.kind(p)), None)
            if path:
                self.open(path)
            elif paths:
                self.show_card("Can't open that file", os.path.basename(paths[0]) +
                               " is not a picture or video this viewer knows.")
            return 0
        if msg == WM_LBUTTONDBLCLK:
            self.set_fullscreen(not self.fullscreen)
            return 0
        if msg == 0x020A:  # WM_MOUSEWHEEL
            delta = ctypes.c_short(wp >> 16 & 0xFFFF).value
            self.step_file(-1 if delta > 0 else 1)
            return 0
        return super()._proc(hwnd, msg, wp, lp)

    def _key(self, vk):
        ctrl = user32.GetKeyState(VK_CONTROL) < 0
        if vk == ord("O"):
            self.open_dialog()
        elif vk == ord("N") or (vk == core.VK_RIGHT and ctrl):
            self.step_file(1)
        elif vk == ord("P") or (vk == core.VK_LEFT and ctrl):
            self.step_file(-1)
        elif vk == ord("L"):
            i = media.LAYOUTS.index(self.layout_choice)
            self.layout_choice = media.LAYOUTS[(i + 1) % len(media.LAYOUTS)]
            self.reload()
        elif vk == ord("H"):
            self.format_choice = FORMATS[(FORMATS.index(self.format_choice) + 1) % len(FORMATS)]
            self.settings["format"] = self.format_choice
            self.reload()
        elif vk in (VK_F1, 0xBF):  # F1, /?
            if self.help_shown and self.path:
                self.reload()
            else:
                self.show_help()
        elif vk == ord("Q"):
            return  # Q would close; a viewer key so easily hit by accident is not worth it
        else:
            super()._key(vk)

    def _title_prefix(self):
        if not self.path:
            return APP_NAME + " | "
        lay, half = self.resolved
        name = media.LAYOUT_NAMES.get(lay, lay)
        if self.layout_choice == "auto" and lay:
            name = "auto: " + name
        if lay and lay not in ("2d", "depth"):  # half/full only matters for two-view layouts
            name += " | " + ("Half" if half else "Full")
            if self.format_choice == "auto":
                name += " (auto)"
        pos = ""
        if len(self.files) > 1 and self.path in self.files:
            pos = " [%d/%d]" % (self.files.index(self.path) + 1, len(self.files))
        status = (" | " + self.status) if self.status else ""
        return "%s%s | %s%s | " % (os.path.basename(self.path), pos, name, status)

    # ---- file handling ----------------------------------------------------------------
    def open_dialog(self):
        exts = ";".join("*" + e for e in sorted(media.IMAGE_EXT | media.VIDEO_EXT))
        flt = "Pictures and videos\0%s\0Pictures\0%s\0Videos\0%s\0All files\0*.*\0\0" % (
            exts, ";".join("*" + e for e in sorted(media.IMAGE_EXT)),
            ";".join("*" + e for e in sorted(media.VIDEO_EXT)))
        buf = ctypes.create_unicode_buffer(32768)
        ofn = OPENFILENAMEW()
        ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
        ofn.hwndOwner = self.hwnd
        ofn.lpstrFilter = flt
        ofn.lpstrFile = ctypes.cast(buf, wt.LPWSTR)
        ofn.nMaxFile = 32768
        start = os.path.dirname(self.path) if self.path else self.settings.get("last_dir")
        ofn.lpstrInitialDir = start
        ofn.lpstrTitle = "Open a picture or video"
        ofn.Flags = 0x00080000 | 0x00001000 | 0x00000800 | 0x00000008  # EXPLORER|FILEMUSTEXIST|PATHMUSTEXIST|NOCHANGEDIR
        # The dialog runs its own message loop; keep weaving from a timer meanwhile.
        user32.SetTimer(self.hwnd, 1, 15, None)
        try:
            ok = comdlg32.GetOpenFileNameW(ctypes.byref(ofn))
        finally:
            user32.KillTimer(self.hwnd, 1)
        if ok and buf.value:
            self.open(buf.value)

    def step_file(self, d):
        if not self.path:
            return
        files = self.files or media.folder_files(self.path)
        if not files:
            return
        try:
            i = files.index(self.path)
        except ValueError:
            i = 0
        self.open(files[(i + d) % len(files)], keep_list=True, front=False)

    def open(self, path, keep_list=False, front=True):
        path = os.path.abspath(path)
        if not keep_list or path not in self.files:
            self.files = media.folder_files(path)
        self.path = path
        self.settings["last_dir"] = os.path.dirname(path)
        self.reload(front)

    def reload(self, front=False):
        if not self.path:
            self.show_help()
            return
        self.help_shown = False
        self.load_token += 1
        token, path = self.load_token, self.path
        self.status = "loading\u2026"
        self._title()
        threading.Thread(target=self._load, args=(token, path, self.layout_choice,
                                                    {"half": True, "full": False}.get(self.format_choice), front),
                         daemon=True).start()

    def _post(self, token, msg):
        msg["token"] = token
        self.inbox.put(msg)

    def _load(self, token, path, choice, half_choice, front):
        try:
            msg = self._build(token, path, choice, half_choice)
            msg["front"] = front
            self._post(token, msg)
        except Exception as e:
            traceback.print_exc()
            self._post(token, {"cmd": "card", "title": "Can't open this file",
                               "subtitle": "%s: %s" % (os.path.basename(path), e)})

    def _status(self, token, text):
        self._post(token, {"cmd": "status", "text": text})

    def _build(self, token, path, choice, half_choice):
        k = media.kind(path)
        if k is None:
            raise RuntimeError("not a picture or video")
        base = {"cmd": "show", "path": path}
        if k == "video":
            lay, half = choice, False
            if choice == "auto":
                f = media.video_sample(path)
                if f is None:
                    raise RuntimeError("could not decode the video")
                import cv2
                lay, half = media.detect_layout(cv2.cvtColor(f, cv2.COLOR_BGR2RGB), path)
            elif choice != "2d":
                half = media.layout_from_name(path)[1] or False
            if half_choice is not None:
                half = half_choice
            msg = dict(base, video=path, layout="sbs" if lay == "2d" else lay,
                       mode="depth" if lay in ("2d", "depth") else "stereo",
                       par=media.par_for(lay, half), resolved=(lay, half and lay != "2d"))
            if lay == "2d":
                self._status(token, "starting AI depth\u2026")
                import depth
                est = self.depth_estimator()
                msg["frame_fn"] = depth.VideoDepth(est)
                msg["device"] = est.device
            return msg

        # still image: MPO, L/R pair, image + depth map, or a single file
        if choice == "auto":
            if path.lower().endswith(".mpo"):
                pair = media.read_mpo(path)
                if pair:
                    return dict(base, frames=[pair], mode="stereo", par=(1.0, 1.0), resolved=("sbs", False))
            partner = media.find_partner(path)
            if partner and partner[0] == "pair":
                return dict(base, frames=[(media.read_image(partner[1]), media.read_image(partner[2]))],
                            mode="stereo", par=(1.0, 1.0), resolved=("sbs", False))
            if partner and partner[0] == "depth":
                return dict(base, frames=[(media.read_image(partner[1]), media.read_depth(partner[2]))],
                            mode="depth", par=(1.0, 1.0), resolved=("depth", False))
        rgb = media.read_image(path)
        if path.lower().endswith((".jps", ".pns")):  # JPEG/PNG stereo: crossed side-by-side
            lay, half = ("sbs_rl", False) if choice == "auto" else (choice, False)
        elif choice == "auto":
            lay, half = media.detect_layout(rgb, path)
        else:
            lay, half = choice, (media.layout_from_name(path)[1] or False)
        if half_choice is not None:
            half = half_choice
        if lay == "2d":
            self._status(token, "estimating depth\u2026")
            import depth
            est = self.depth_estimator()
            t = time.perf_counter()
            d = depth.image_depth(est, rgb)
            print("[LeiaSR] depth %dx%d in %.0f ms on %s" % (d.shape[1], d.shape[0],
                  (time.perf_counter() - t) * 1000, est.device), flush=True)
            return dict(base, frames=[(rgb, d)], mode="depth", par=(1.0, 1.0), resolved=("2d", False))
        a, b = media.split(rgb, lay)
        return dict(base, frames=[(a, b)], mode="depth" if lay == "depth" else "stereo",
                    par=media.par_for(lay, half), resolved=(lay, half))

    # ---- messages ---------------------------------------------------------------------
    def show_card(self, title, subtitle="", lines=()):
        self.card_args = (title, subtitle, lines)
        cw, ch = self.client_size()
        h = 1080  # drawn at the window's shape so no bars show around it
        w = max(1900, int(round(h * cw / max(ch, 1))))  # the longest help line needs ~1800 px
        card = render_card(title, subtitle, lines, w, h, self.theme)
        if self.video:
            self.video.close()
            self.video = None
        self.mode = "stereo"
        self.frames = [(card, card)]
        self.frame_i = 0
        self.fps = 0.0
        self.opts["par"] = (1.0, 1.0)
        self.tex_dirty = True
        self.dirty = True

    def show_help(self):
        self.help_shown = True
        self.show_card(APP_NAME, "Glasses-free 3D for photos and videos", HELP_LINES)
        self._title()

    def handle(self, msg):
        if msg.get("token") not in (None, self.load_token):
            return  # superseded by a newer file
        cmd = msg.get("cmd")
        if cmd == "status":
            self.status = msg["text"]
            self._title()
        elif cmd == "card":
            self.status = ""
            self.resolved = ("", False)
            self.show_card(msg["title"], msg.get("subtitle", ""))
            self._title()
        elif cmd == "show":
            self.resolved = msg.pop("resolved", ("", False))
            self.card_args = None
            self.status = ("AI depth on " + msg["device"]) if msg.get("device") else ""
            super().handle(msg)
        else:
            super().handle(msg)

    def run(self, initial_path=None):
        self.create_window()
        self.create_gl()
        try:
            self.sr = core.LeiaSR()
            self.sr.start(self.hwnd, self.tex_w, self.tex_h)
        except Exception as e:
            user32.ShowWindow(self.hwnd, 0)
            raise RuntimeError("Could not start the LeiaSR 3D runtime.\n\n%s\n\nInstall the LeiaSR platform "
                               "software for your 3D monitor and make sure the Simulated Reality "
                               "Service is running." % e)
        self.sr.set_input(self.fbo, self.tex)
        if initial_path:
            self.open(initial_path)
        else:
            self.show_help()
        print("[LeiaSR] %s %s ready on %dx%d monitor" % (APP_NAME, APP_VERSION, self.mon["w"], self.mon["h"]),
              flush=True)
        msg = wt.MSG()
        try:
            while self.running:
                while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, core.PM_REMOVE):
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
                self.step()
        finally:
            self.settings["opts"] = {k: self.opts[k] for k in self.KEEP}
            self.settings["fullscreen"] = self.fullscreen
            save_settings(self.settings)
            if self.video:
                self.video.close()
            self.sr.stop()
            core.opengl32.wglMakeCurrent(None, None)
            core.opengl32.wglDeleteContext(self.hglrc)
            user32.DestroyWindow(self.hwnd)


def main():
    ap = argparse.ArgumentParser(prog=APP_NAME)
    ap.add_argument("file", nargs="?", help="picture or video to open")
    ap.add_argument("--monitor", type=int, default=-1, help="display index (-1 = primary)")
    ap.add_argument("--fullscreen", action="store_true")
    ap.add_argument("--windowed", action="store_true")
    a = ap.parse_args()
    settings = load_settings()
    fullscreen = a.fullscreen or (not a.windowed and settings.get("fullscreen", False))
    try:
        App(a.monitor, fullscreen, settings).run(a.file)
    except Exception as e:
        traceback.print_exc()
        message_box(str(e) + "\n\nLog: " + LOG)
        sys.exit(1)


if __name__ == "__main__":
    main()
