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
APP_VERSION = "1.2.0"
FROZEN = getattr(sys, "frozen", False)
APP_DIR = os.path.dirname(sys.executable if FROZEN else os.path.abspath(__file__))
DATA_DIR = os.path.join(os.environ.get("APPDATA", APP_DIR), APP_NAME)
os.makedirs(DATA_DIR, exist_ok=True)
SETTINGS = os.path.join(DATA_DIR, "settings.json")
# the batch converter is a second process: it keeps its own log
LOG = os.path.join(DATA_DIR, "batch.log" if {"--batch", "--convert"} & set(sys.argv) else "viewer.log")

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
import convert  # noqa: E402
import toolbar  # noqa: E402
import clipboard  # noqa: E402

user32, kernel32 = core.user32, core.kernel32
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
comdlg32 = ctypes.WinDLL("comdlg32", use_last_error=True)

WM_DROPFILES, WM_LBUTTONDBLCLK, WM_LBUTTONUP, WM_MOUSEMOVE, WM_MOVE = 0x0233, 0x0203, 0x0202, 0x0200, 0x0003
TAP_TIMER = 7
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
comdlg32.GetSaveFileNameW.argtypes = [ctypes.POINTER(OPENFILENAMEW)]
VK_F5, VK_OEM_PLUS, VK_OEM_MINUS, VK_ADD, VK_SUBTRACT = 0x74, 0xBB, 0xBD, 0x6B, 0x6D
SLIDE_SECONDS = [1, 2, 3, 4, 5, 7, 10, 15, 20, 30, 45, 60]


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
    ("Slideshow", "F5 start / stop,  + / \u2212 seconds per picture,  Space pause"),
    ("Save / convert", "E save this file in another 3D format,  B batch convert"),
    ("Copy / paste", "Ctrl+C copy,  Ctrl+Shift+C copy 3D views,  Ctrl+V paste"),
    ("Toolbar", "Tap or click the picture, or T"),
    ("Help / quit", "F1 / Esc"),
]


# Help bubbles for the touch toolbar: (title, what it does, keyboard keys)
TOOLBAR_TIPS = {
    "open": ("Open", "Open a picture or video. You can also drop files or a folder on the window.", "O"),
    "prev": ("Previous file", "Show the previous picture or video in this folder.", "P or mouse wheel up"),
    "next": ("Next file", "Show the next picture or video in this folder.", "N or mouse wheel down"),
    "slides": ("Slideshow", "Play this folder as a slideshow. Pictures stay for the time on the next button; "
               "videos play through once. Tap again to stop.", "F5"),
    "interval": ("Slideshow time", "How long each picture stays on screen in a slideshow. "
                 "Tap to step through 3, 5, 10, 20, 30 and 60 seconds.", "+ / − during a slideshow"),
    "play": ("Play / pause", "Pause or resume the video, or the slideshow.", "Space"),
    "back": ("Back 10 seconds", "Jump 10 seconds back in the video. Hold to keep jumping.", "["),
    "fwd": ("Forward 10 seconds", "Jump 10 seconds ahead in the video. Hold to keep jumping.", "]"),
    "mute": ("Sound", "Turn the video's sound off or on.", "M"),
    "copy": ("Copy", "Copy this file, and its picture (for a video, the frame on screen). Paste the file "
             "in File Explorer or a chat, or the picture in a photo editor or document. Ctrl+Shift+C "
             "copies the two 3D views side by side instead.", "Ctrl+C"),
    "paste": ("Paste", "Open what you copied: a picture from another program, a picture or video file, a "
              "folder, or a file path.", "Ctrl+V"),
    "layout": ("Layout", "How the file holds its two views: Auto, 2D → 3D with AI depth, side-by-side, "
               "crossed, top-bottom, bottom-top or image | depth. Tap to step through them when Auto "
               "guesses wrong.", "L"),
    "format": ("View size", "Auto, Half (each view squeezed to half width or height, as in HSBS files) "
               "or Full size. Kept for the next files.", "H"),
    "swap": ("Swap eyes", "Exchange the left and right views, for files that have them the wrong way round.",
             "S"),
    "fit": ("Fit", "Contain shows the whole picture, Cover fills the screen and crops the edges, "
            "Stretch fills it without keeping the shape.", "F"),
    "d-": ("Less 3D", "Lower the 3D strength of views made from depth: 2D photos and videos, and "
           "image | depth files. Hold to keep stepping.", "↓   (Shift: ×10)"),
    "d+": ("More 3D", "Raise the 3D strength of views made from depth: 2D photos and videos, and "
           "image | depth files. Hold to keep stepping.", "↑   (Shift: ×10)"),
    "f-": ("Focus back", "Move the screen plane deeper into the scene, so more of it comes out of the "
           "screen. Hold to keep stepping.", "PgDn"),
    "f+": ("Focus forward", "Move the screen plane towards you, so more of the scene sits behind the "
           "screen. Hold to keep stepping.", "PgUp"),
    "c-": ("Convergence: push back", "Shift the two views so the whole picture moves back into the screen. "
           "Hold to keep stepping.", "←   (Shift: ×5)"),
    "c+": ("Convergence: bring forward", "Shift the two views so the whole picture comes out towards you. "
           "Hold to keep stepping.", "→   (Shift: ×5)"),
    "c0": ("Reset convergence", "Put convergence back to 0.", "0"),
    "save": ("Save as", "Save this file in another 3D format: side-by-side, top-bottom, anaglyph, "
             "image | depth, MPO, JPS, left/right files or 2D. Uses the settings you see now.", "E"),
    "batch": ("Batch convert", "Convert many files or whole folders to another 3D format, in a separate "
              "window.", "B"),
    "full": ("Full screen", "Switch between full screen and a window. Double-tapping the picture does "
             "the same.", "F11 or double-click"),
    "help": ("Help", "Show or hide the list of keys.", "F1"),
    "pin": ("Pin the toolbar", "Keep the toolbar on screen. When it is not pinned, it hides after "
            "5 seconds without use; tap the picture to bring it back.", ""),
    "hide": ("Hide the toolbar", "Hide the toolbar now. Tap the picture to bring it back.", "T"),
    "quit": ("Quit", "Close LeiaSR Viewer. Your settings are kept.", "Esc"),
}
# Added to the bubble while the button is dimmed
TOOLBAR_WHY_OFF = {
    "prev": "Open a file first.", "next": "Open a file first.",
    "play": "For videos and slideshows.", "back": "For videos.", "fwd": "For videos.",
    "mute": "For videos with sound.",
    "layout": "Open a file first.", "format": "Open a file first.", "swap": "Open a file first.",
    "fit": "Open a file first.",
    "d-": "Only for views made from depth; stereo files keep their own views.",
    "d+": "Only for views made from depth; stereo files keep their own views.",
    "f-": "Only for views made from depth; stereo files keep their own views.",
    "f+": "Only for views made from depth; stereo files keep their own views.",
    "c-": "Open a file first.", "c+": "Open a file first.", "c0": "Convergence is already 0.",
    "save": "Open a file first.", "copy": "Open a file first.",
    "paste": "The clipboard is empty. Copy a picture, a file or a file path first.",
}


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
    f = font(34)
    # the whole block centred: the key column ends where the value column starts, 60 px apart
    kw = max((dr.textlength(k, font=f) for k, _ in lines), default=0)
    vw = max((dr.textlength(v, font=f) for _, v in lines), default=0)
    x = int((w - kw - 60 - vw) // 2 + kw + 30)
    total = 90 + (80 if subtitle else 0) + 48 * len(lines)
    y = (h - total) // 2 + 24 if lines else h // 2 - 120
    dr.text((w // 2, y), title, font=font(84, True), fill=c_title, anchor="mm")
    y += 90
    if subtitle:
        dr.text((w // 2, y), subtitle, font=font(40), fill=c_sub, anchor="mm")
        y += 80
    for k, v in lines:
        dr.text((x - 30, y), k, font=f, fill=c_key, anchor="rm")
        dr.text((x + 30, y), v, font=f, fill=c_val, anchor="lm")
        y += 48
    a = np.asarray(im)
    return a


def first_in_folders(paths):
    """First picture or video in the first dropped/given folder that has one."""
    for p in paths:
        if os.path.isdir(p):
            files = convert.collect([p])
            if files:
                return files[0]
    return None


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
        self.slideshow = False
        self.slide_secs = settings.get("slide_seconds", 5)
        self.slide_ready = False  # the current file is on screen (not loading)
        self.slide_elapsed = 0.0
        self.slide_tick = time.perf_counter()
        self.export = None  # the running export: its Converter
        self.toolbar = None  # touch toolbar, created with the window
        self.skip_up = False
        self.export_status = ""
        self.export_clear = 0.0  # when to take a finished export's message off the title
        self.note = ""  # a short message in the title: copied, nothing to paste...
        self.note_clear = 0.0
        self.copying = False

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
        toolbar.disable_press_and_hold(self.hwnd)
        groups = self._toolbar_groups()
        for b in (b for g in groups for b in g):
            b.tip, b.why_off = TOOLBAR_TIPS[b.key], TOOLBAR_WHY_OFF.get(b.key)
        self.toolbar = toolbar.Toolbar(self, groups)
        self.toolbar.create()
        self.toolbar.pinned = self.settings.get("toolbar_pinned", False)
        self.apply_theme()

    # ---- touch toolbar ----------------------------------------------------------------
    def _toolbar_groups(self):
        B, key = toolbar.Button, self._key
        has_file = lambda: bool(self.path)  # noqa: E731
        has_video = lambda: self.video is not None  # noqa: E731
        is_depth = lambda: bool(self.path) and self.mode == "depth"  # noqa: E731

        def interval():
            steps = [s for s in SLIDE_SECONDS if s >= 3]
            nxt = [s for s in steps if s > self.slide_secs]
            self.slide_secs = nxt[0] if nxt else steps[0]
            self.settings["slide_seconds"] = self.slide_secs
            self._title()

        def pin():
            self.toolbar.pinned = not self.toolbar.pinned
            self.settings["toolbar_pinned"] = self.toolbar.pinned

        def quit_app():
            self.running = False

        return [
            [B("open", "\uE8E5", "Open", self.open_dialog),
             B("prev", "\uE892", "Previous", lambda: self.step_file(-1), has_file),
             B("next", "\uE893", "Next", lambda: self.step_file(1), has_file),
             B("slides", "\uE786", "Slideshow", lambda: self.set_slideshow(not self.slideshow),
               toggled=lambda: self.slideshow),
             B("interval", "\uE916", lambda: "%d s" % self.slide_secs, interval)],
            [B("copy", "\uE8C8", "Copy", self.copy, lambda: bool(self.path) and not self.card_args),
             B("paste", "\uE77F", "Paste", self.paste, clipboard.has_content)],
            [B("play", lambda: "\uE768" if not self.playing else "\uE769",
               lambda: "Play" if not self.playing else "Pause", lambda: key(core.VK_SPACE),
               lambda: self.video is not None or self.slideshow),
             B("back", "\uEB9E", "−10 s", lambda: key(core.VK_OEM_4), has_video, repeat=True),
             B("fwd", "\uEB9D", "+10 s", lambda: key(core.VK_OEM_6), has_video, repeat=True),
             B("mute", lambda: "\uE74F" if self.muted else "\uE767", lambda: "Muted" if self.muted else "Sound",
               lambda: key(core.VK_M), lambda: self.video is not None and self.video.audio is not None,
               lambda: self.muted)],
            [B("layout", "\uE80A", "Layout", lambda: key(ord("L")), has_file),
             B("format", "\uE799", lambda: {"auto": "Auto size", "half": "Half size", "full": "Full size"}[self.format_choice],
               lambda: key(ord("H")), has_file),
             B("swap", "\uE8AB", "Swap eyes", lambda: key(ord("S")), has_file, lambda: self.opts["swap"]),
             B("fit", "\uE9A6", lambda: self.opts["fit"].capitalize(), lambda: key(ord("F")), has_file)],
            [B("d-", "\uE738", "3D −", lambda: key(core.VK_DOWN), is_depth, repeat=True),
             B("d+", "\uE710", "3D +", lambda: key(core.VK_UP), is_depth, repeat=True),
             B("f-", "\uE70D", "Focus −", lambda: key(core.VK_NEXT), is_depth, repeat=True),
             B("f+", "\uE70E", "Focus +", lambda: key(core.VK_PRIOR), is_depth, repeat=True),
             B("c-", "\uE76B", "Conv ←", lambda: key(core.VK_LEFT), has_file, repeat=True),
             B("c+", "\uE76C", "Conv →", lambda: key(core.VK_RIGHT), has_file, repeat=True),
             B("c0", "\uE777", "Reset", lambda: key(ord("0")), lambda: bool(self.path) and self.opts["convergence"] != 0)],
            [B("save", "\uE792", "Save as", self.export_dialog, has_file, lambda: self.export is not None),
             B("batch", "\uE8F1", "Batch", self.open_batch),
             B("full", lambda: "\uE73F" if self.fullscreen else "\uE740",
               lambda: "Window" if self.fullscreen else "Full screen", lambda: self.set_fullscreen(not self.fullscreen)),
             B("help", "\uE897", "Help", lambda: key(VK_F1)),
             B("pin", lambda: "\uE77A" if self.toolbar.pinned else "\uE718",
               lambda: "Pinned" if self.toolbar.pinned else "Pin", pin, toggled=lambda: self.toolbar.pinned),
             B("hide", "\uE921", "Hide", lambda: self.toolbar.hide()),
             B("quit", "\uE7E8", "Quit", quit_app)],
        ]

    def _title(self):
        super()._title()
        if getattr(self, "toolbar", None):
            self.toolbar.refresh()

    def set_fullscreen(self, fullscreen):
        super().set_fullscreen(fullscreen)
        if getattr(self, "toolbar", None):
            self.toolbar.refresh()

    def apply_theme(self):
        """Title bar and on-screen cards follow Windows' app mode (Settings > Personalization > Colors)."""
        self.theme = "dark" if system_dark() else "light"
        on = ctypes.c_int(1 if self.theme == "dark" else 0)
        dwmapi.DwmSetWindowAttribute(self.hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, ctypes.byref(on), 4)
        # repaint the frame now, not on the next activation
        user32.SetWindowPos(self.hwnd, None, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0020)
        if self.card_args:
            self.show_card(*self.card_args)
        if self.toolbar:
            self.toolbar.refresh()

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
            path = next((p for p in paths if media.kind(p)), None) or first_in_folders(paths)
            if path:
                self.open(path)
            elif paths:
                self.show_card("Can't open that file", os.path.basename(paths[0]) +
                               " is not a picture or video this viewer knows.")
            return 0
        if msg == WM_LBUTTONDBLCLK:
            user32.KillTimer(hwnd, TAP_TIMER)
            self.skip_up = True  # the second tap's button-up is part of the double-tap
            self.set_fullscreen(not self.fullscreen)
            return 0
        if msg == WM_LBUTTONUP:
            # A single tap shows or hides the toolbar, once it is clear it is not a double-tap.
            if self.skip_up:
                self.skip_up = False
            else:
                user32.SetTimer(hwnd, TAP_TIMER, user32.GetDoubleClickTime(), None)
            return 0
        if msg == core.WM_TIMER and wp == TAP_TIMER and self.toolbar:
            user32.KillTimer(hwnd, TAP_TIMER)
            self.toolbar.toggle()
            return 0
        if msg == WM_MOUSEMOVE and self.toolbar:  # the mouse at the top edge brings the toolbar
            y = ctypes.c_short(lp >> 16 & 0xFFFF).value
            if y < max(48 * self.toolbar.scale(), self.client_size()[1] * 0.06):
                self.toolbar.show()
        if msg in (core.WM_SIZE, WM_MOVE, core.WM_EXITSIZEMOVE) and self.toolbar:
            if msg == core.WM_SIZE and wp == 1:  # minimized
                self.toolbar.hide()
            else:
                self.toolbar.refresh()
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
        elif vk == ord("T"):
            self.toolbar.toggle()
        elif vk == ord("E"):
            self.export_dialog()
        elif vk == ord("B"):
            self.open_batch()
        elif vk == ord("C") and ctrl:
            self.copy(stereo=user32.GetKeyState(core.VK_SHIFT) < 0)
        elif vk == ord("V") and ctrl:
            self.paste()
        elif vk == VK_F5:
            self.set_slideshow(not self.slideshow)
        elif vk in (VK_OEM_PLUS, VK_ADD, VK_OEM_MINUS, VK_SUBTRACT) and self.slideshow:
            i = min(range(len(SLIDE_SECONDS)), key=lambda j: abs(SLIDE_SECONDS[j] - self.slide_secs))
            i += 1 if vk in (VK_OEM_PLUS, VK_ADD) else -1
            self.slide_secs = SLIDE_SECONDS[max(0, min(len(SLIDE_SECONDS) - 1, i))]
            self.settings["slide_seconds"] = self.slide_secs
            self._title()
        elif vk == core.VK_ESCAPE and self.slideshow:
            self.set_slideshow(False)  # Esc ends the slideshow first, then quits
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
        if self.slideshow:
            status += " | slideshow %d s%s" % (self.slide_secs, "" if self.playing else " paused")
        if self.export_status:
            status += " | " + self.export_status
        if self.note:
            status += " | " + self.note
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
        self.slide_ready = False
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
            lay, half = convert.video_layout(path, choice, half_choice)
            msg = dict(base, video=path, layout="sbs" if lay == "2d" else lay,
                       mode="depth" if lay in ("2d", "depth") else "stereo",
                       par=media.par_for(lay, half), resolved=(lay, half))
            if lay == "2d":
                self._status(token, "starting AI depth\u2026")
                import depth
                est = self.depth_estimator()
                msg["frame_fn"] = depth.VideoDepth(est)
                msg["device"] = est.device
            return msg
        t = time.perf_counter()
        msg = dict(base, **convert.load_still(path, choice, half_choice, self.depth_estimator,
                                              lambda text: self._status(token, text)))
        if msg["resolved"][0] == "2d":
            print("[LeiaSR] AI depth for %s in %.0f ms on %s" % (os.path.basename(path),
                  (time.perf_counter() - t) * 1000, self.estimator.device), flush=True)
        return msg

    # ---- export (E) and batch convert (B) ----------------------------------------------
    def export_dialog(self):
        if not self.path:
            self.show_card("Nothing to save yet", "Open a picture or video first (O), then press E.")
            return
        if self.export:
            if user32.MessageBoxW(self.hwnd, "An export is still running. Stop it?", APP_NAME, 0x24) == 6:
                self.export.cancel.set()
            return
        video = media.kind(self.path) == "video"
        fmts = convert.VIDEO_FORMATS if video else convert.FORMAT_KEYS
        exts = convert.VIDEO_OUT_EXT if video else convert.IMAGE_OUT_EXT
        ext_key = "export_video_ext" if video else "export_image_ext"
        ext = self.settings.get(ext_key, exts[0])
        ext = ext if ext in exts else exts[0]
        fmt = self.settings.get("export_format", "sbs")
        fmt = fmt if fmt in fmts else "sbs"
        flt = ""
        for f in fmts:
            pats = [convert.FIXED_EXT[f]] if f in convert.FIXED_EXT else [ext] + [e for e in exts if e != ext]
            flt += "%s\0%s\0" % (convert.FORMAT_NAMES[f], ";".join("*" + e for e in pats))
        out_dir = self.settings.get("export_dir")
        if not out_dir or not os.path.isdir(out_dir):
            out_dir = os.path.dirname(self.path)
        suggested = convert.default_output(self.path, fmt, out_dir, ext, ext)
        buf = ctypes.create_unicode_buffer(os.path.basename(suggested), 32768)
        ofn = OPENFILENAMEW()
        ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
        ofn.hwndOwner = self.hwnd
        ofn.lpstrFilter = flt + "\0"
        ofn.nFilterIndex = fmts.index(fmt) + 1
        ofn.lpstrFile = ctypes.cast(buf, wt.LPWSTR)
        ofn.nMaxFile = 32768
        ofn.lpstrInitialDir = out_dir
        ofn.lpstrDefExt = ext.lstrip(".")
        ofn.lpstrTitle = "Save %s in another 3D format" % os.path.basename(self.path)
        ofn.Flags = 0x00080000 | 0x00000800 | 0x00000008 | 0x00000002  # EXPLORER|PATHMUSTEXIST|NOCHANGEDIR|OVERWRITEPROMPT
        user32.SetTimer(self.hwnd, 1, 15, None)  # keep weaving while the dialog runs
        try:
            ok = comdlg32.GetSaveFileNameW(ctypes.byref(ofn))
        finally:
            user32.KillTimer(self.hwnd, 1)
        if not ok or not buf.value:
            return
        fmt = fmts[max(1, ofn.nFilterIndex) - 1]
        out = buf.value
        stem, e = os.path.splitext(out)
        if fmt in convert.FIXED_EXT:
            e = convert.FIXED_EXT[fmt]
        elif e.lower() not in exts:
            stem, e = out, ext
        if os.path.normcase(stem) == os.path.normcase(os.path.splitext(suggested)[0]):
            # the suggested name was kept but another format picked: give it that format's tag
            stem = os.path.splitext(convert.default_output(self.path, fmt, os.path.dirname(out), e, e))[0]
        out = stem + e
        if os.path.normcase(os.path.abspath(out)) == os.path.normcase(self.path):
            message_box("Choose another name: that is the file being shown.")
            return
        self.settings.update(export_format=fmt, export_dir=os.path.dirname(out))
        if fmt not in convert.FIXED_EXT:
            self.settings[ext_key] = e.lower()
        opts = convert.default_opts(**{k: self.opts[k] for k in ("depth_strength", "depth_focus", "swap",
                                                                 "convergence")})
        opts.update(ref_w=self.eye_w, layout=self.layout_choice,
                    half={"half": True, "full": False}.get(self.format_choice))
        self.export = convert.Converter(self.depth_estimator)
        self.export_thread = threading.Thread(target=self._export, args=(self.export, self.path, out, fmt, opts),
                                              daemon=True)
        self.export_thread.start()

    def _export(self, conv, path, out, fmt, opts):
        def note(text):
            self.inbox.put({"cmd": "export", "text": text})
        name = os.path.basename(out)
        note("saving %s\u2026" % name)
        try:
            written = conv.convert(path, out, fmt, opts,
                                   progress=lambda f: note("saving %s %d%%" % (name, f * 100)),
                                   status=lambda text: note("saving %s: %s" % (name, text)))
            print("[LeiaSR] saved %s" % ", ".join(written), flush=True)
            note("saved " + ", ".join(os.path.basename(w) for w in written))
        except convert.Cancelled:
            note("export stopped")
        except Exception as e:
            traceback.print_exc()
            note("export failed")
            message_box("Could not save %s:\n\n%s" % (name, e))
        finally:
            self.inbox.put({"cmd": "export_done"})

    def open_batch(self):
        """The batch converter runs as its own window and process; it reads the settings."""
        self.save_state()
        import subprocess
        cmd = [sys.executable] + ([] if FROZEN else [os.path.abspath(__file__)]) + ["--batch"]
        if self.path:
            cmd.append(os.path.dirname(self.path))
        try:
            subprocess.Popen(cmd, close_fds=True, creationflags=0x08000000)  # CREATE_NO_WINDOW
        except OSError as e:
            message_box("Could not start the batch converter:\n\n%s" % e)

    # ---- clipboard (Ctrl+C / Ctrl+V) --------------------------------------------------
    def show_note(self, text, secs=6.0):
        """A short message on the title and the toolbar's status line (the title bar is
        hidden in fullscreen, so the toolbar comes up to show it). secs=0 keeps it."""
        self.note = text
        self.note_clear = time.perf_counter() + secs if secs else 0.0
        self._title()
        if self.toolbar:
            self.toolbar.show()

    def copy(self, stereo=False):
        """The file and its picture (for a video, the frame on screen), or with stereo the
        two 3D views side by side as they are shown now."""
        if not self.path or self.card_args or not self.frames:
            self.show_note("nothing to copy: open a picture or video first")
            return
        if self.copying:
            return
        src = {"frames": [self.frames[self.frame_i % len(self.frames)]], "mode": self.mode,
               "par": tuple(self.opts["par"])}
        opts = convert.default_opts(**{k: self.opts[k] for k in ("depth_strength", "depth_focus", "swap",
                                                                 "convergence")})
        opts["ref_w"] = self.eye_w
        path, video = self.path, media.kind(self.path) == "video"
        self.copying = True
        self.show_note("copying…", 0)

        def work():
            try:
                if stereo:
                    items = clipboard.encode_picture(convert.render("sbs", src, opts, None)[0][1])
                    done = "copied the 3D views side by side"
                else:
                    items = clipboard.encode_files([path])
                    items.update(clipboard.encode_picture(convert.render("2d", src, opts, None)[0][1]))
                    done = "copied %s%s" % (os.path.basename(path), " and this frame" if video else "")
                self.inbox.put({"cmd": "clip", "items": items, "done": done})
            except Exception as e:
                traceback.print_exc()
                self.inbox.put({"cmd": "note", "text": "copy failed: %s" % e})
        threading.Thread(target=work, daemon=True).start()

    def paste(self):
        """Open what is on the clipboard: a picture, files or a folder, or a file path."""
        try:
            got = clipboard.read(self.hwnd)
        except Exception as e:
            traceback.print_exc()
            self.show_note("paste failed: %s" % e)
            return
        if got is None:
            self.show_note("nothing to paste: copy a picture, a file or a file path first")
            return
        what, data = got
        if what == "image":
            self.open(self.save_pasted(data))
            return
        if what == "text":
            data = [ln.strip().strip('"').strip() for ln in data.splitlines()]
            data = [os.path.expandvars(p) for p in data if p]
        paths = [p for p in data if os.path.exists(p)]
        path = next((p for p in paths if os.path.isfile(p) and media.kind(p)), None) or first_in_folders(paths)
        if path:
            self.open(path)
        elif paths:
            self.show_note("can't open %s: not a picture or video" % os.path.basename(paths[0].rstrip("\\/")))
        else:
            self.show_note("nothing to paste: the clipboard has text, not a picture or a file path")

    @staticmethod
    def save_pasted(image):
        """A pasted picture becomes a file, so it can be browsed, saved in 3D and copied.
        Kept in the temp folder; pastes older than a day are cleared."""
        import tempfile
        folder = os.path.join(tempfile.gettempdir(), APP_NAME, "Pasted")
        os.makedirs(folder, exist_ok=True)
        for f in os.listdir(folder):
            p = os.path.join(folder, f)
            try:
                if time.time() - os.path.getmtime(p) > 86400:
                    os.remove(p)
            except OSError:
                pass
        path = os.path.join(folder, time.strftime("pasted %Y-%m-%d %H-%M-%S.png"))
        n = 2
        while os.path.exists(path):
            path = os.path.join(folder, time.strftime("pasted %Y-%m-%d %H-%M-%S") + " (%d).png" % n)
            n += 1
        if image.mode not in ("RGB", "RGBA", "L"):
            image = image.convert("RGBA")
        image.save(path)
        return path

    # ---- slideshow (F5) ---------------------------------------------------------------
    def set_slideshow(self, on):
        if on and not self.path:
            self.open_dialog()
            if not self.path:
                return
        self.slideshow = on
        self.slide_elapsed = 0.0
        if on:
            self.playing = True
        self._title()

    def step(self):
        now = time.perf_counter()
        dt, self.slide_tick = now - self.slide_tick, now
        if self.slideshow and self.slide_ready and self.playing and self.path:
            if self.video:
                if self.video.lap > 0.0:  # played through once
                    self.step_file(1)
            else:
                self.slide_elapsed += dt
                if self.slide_elapsed >= self.slide_secs:
                    self.step_file(1)
        if self.toolbar:
            self.toolbar.tick(now)
        if self.export_clear and now > self.export_clear:
            self.export_clear = 0.0
            self.export_status = ""
            self._title()
        if self.note_clear and now > self.note_clear:
            self.note_clear = 0.0
            self.note = ""
            self._title()
        super().step()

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
        if cmd == "export":
            self.export_status = msg["text"]
            self._title()
        elif cmd == "export_done":
            self.export = None
            self.export_clear = time.perf_counter() + 8.0
        elif cmd == "clip":  # a copy made ready on a worker thread; the clipboard wants the window's thread
            self.copying = False
            try:
                clipboard.write(self.hwnd, msg["items"])
                self.show_note(msg["done"])
            except Exception as e:
                traceback.print_exc()
                self.show_note("copy failed: %s" % e)
        elif cmd == "note":
            self.copying = False
            self.show_note(msg["text"])
        elif cmd == "status":
            self.status = msg["text"]
            self._title()
        elif cmd == "card":
            self.slide_ready, self.slide_elapsed = True, 0.0
            self.status = ""
            self.resolved = ("", False)
            self.show_card(msg["title"], msg.get("subtitle", ""))
            self._title()
        elif cmd == "show":
            self.slide_ready, self.slide_elapsed = True, 0.0
            self.resolved = msg.pop("resolved", ("", False))
            self.card_args = None
            self.status = ("AI depth on " + msg["device"]) if msg.get("device") else ""
            super().handle(msg)
        else:
            super().handle(msg)

    def save_state(self):
        disk = load_settings()
        if "batch" in disk:  # written by the batch converter meanwhile
            self.settings["batch"] = disk["batch"]
        self.settings["opts"] = {k: self.opts[k] for k in self.KEEP}
        self.settings["fullscreen"] = self.fullscreen
        save_settings(self.settings)

    def run(self, initial_path=None, slideshow=False):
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
            if slideshow:
                self.set_slideshow(True)
        else:
            self.show_help()
        self.toolbar.show()  # shown at start so touch users find it; it hides itself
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
            self.save_state()
            if self.export:  # stop it and let it delete its half-written file
                self.export.cancel.set()
                self.export_thread.join(5.0)
            if self.video:
                self.video.close()
            self.sr.stop()
            core.opengl32.wglMakeCurrent(None, None)
            core.opengl32.wglDeleteContext(self.hglrc)
            user32.DestroyWindow(self.hwnd)


def convert_cli(a):
    """--convert: headless batch conversion; progress goes to stdout (the log in the exe)."""
    files = convert.collect(a.file, a.recursive, [a.out] if a.out else [])
    if not files:
        print("No pictures or videos found in: %s" % " ".join(a.file), flush=True)
        return 2
    opts = convert.default_opts(depth_strength=a.strength, depth_focus=a.focus, swap=a.swap,
                                layout=a.layout, half={"half": True, "full": False}.get(a.half),
                                quality=a.quality)
    conv = convert.Converter(_shared_estimator())
    failed = 0
    for i, f in enumerate(files, 1):
        if media.kind(f) == "video" and a.convert not in convert.VIDEO_FORMATS:
            print("[%d/%d] skip %s: %s is for pictures only" % (i, len(files), f, a.convert), flush=True)
            continue
        out = convert.default_output(f, a.convert, convert.out_dir_for(f, a.out), a.ext, a.video_ext)
        if not a.overwrite and any(os.path.exists(p) for p in convert.output_paths(out, a.convert)):
            print("[%d/%d] exists, skipped: %s" % (i, len(files), out), flush=True)
            continue
        try:
            t = time.perf_counter()
            written = conv.convert(f, out, a.convert, opts)
            print("[%d/%d] %s -> %s (%.1f s)" % (i, len(files), f, ", ".join(written), time.perf_counter() - t),
                  flush=True)
        except Exception as e:
            failed += 1
            print("[%d/%d] FAILED %s: %s" % (i, len(files), f, e), flush=True)
    return 1 if failed else 0


def _shared_estimator():
    lock, box = threading.Lock(), []

    def get():
        with lock:
            if not box:
                import depth
                box.append(depth.DepthEstimator(resource("models", "depth_anything_v2_small.onnx")))
            return box[0]
    return get


def main():
    ap = argparse.ArgumentParser(prog=APP_NAME)
    ap.add_argument("file", nargs="*", help="picture, video or folder to open (or to convert)")
    ap.add_argument("--monitor", type=int, default=-1, help="display index (-1 = primary)")
    ap.add_argument("--fullscreen", action="store_true")
    ap.add_argument("--windowed", action="store_true")
    ap.add_argument("--slideshow", action="store_true", help="start a slideshow of the file's folder")
    ap.add_argument("--batch", action="store_true", help="open the batch converter window")
    cv = ap.add_argument_group("converting without a window (--convert FORMAT files/folders...)")
    cv.add_argument("--convert", choices=convert.FORMAT_KEYS, metavar="FORMAT",
                    help="output format: " + ", ".join(convert.FORMAT_KEYS))
    cv.add_argument("--out", help="output folder (default: a 'converted' folder next to each file)")
    cv.add_argument("--ext", default=".jpg", choices=convert.IMAGE_OUT_EXT, help="picture type")
    cv.add_argument("--video-ext", default=".mp4", choices=convert.VIDEO_OUT_EXT)
    cv.add_argument("--layout", default="auto", choices=media.LAYOUTS, help="input layout")
    cv.add_argument("--half", default="auto", choices=FORMATS, help="input views squeezed (half) or not")
    cv.add_argument("--strength", type=float, default=3.0, help="3D strength for depth-based views")
    cv.add_argument("--focus", type=float, default=0.5, help="depth that sits on the screen plane")
    cv.add_argument("--swap", action="store_true", help="swap the eyes")
    cv.add_argument("--quality", type=int, default=95, help="JPEG/WebP quality")
    cv.add_argument("--recursive", action="store_true", help="include subfolders")
    cv.add_argument("--overwrite", action="store_true", help="replace existing output files")
    a = ap.parse_args()
    settings = load_settings()
    if a.convert:
        sys.exit(convert_cli(a))
    if a.batch:
        import batch_ui
        batch_ui.run(a.file, settings, SETTINGS, _shared_estimator(), APP_NAME, resource("app.ico"))
        return
    path = None
    if a.file:
        path = a.file[0] if media.kind(a.file[0]) else first_in_folders(a.file[:1])
    fullscreen = a.fullscreen or (not a.windowed and settings.get("fullscreen", False))
    try:
        App(a.monitor, fullscreen, settings).run(path, a.slideshow)
    except Exception as e:
        traceback.print_exc()
        message_box(str(e) + "\n\nLog: " + LOG)
        sys.exit(1)


if __name__ == "__main__":
    main()
