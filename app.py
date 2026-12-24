"""
LeiaSR Viewer: a standalone Windows app that shows photos, videos and 3D models in glasses-free 3D
on a LeiaSR lenticular monitor such as the Samsung Odyssey 3D (G90XF).

Stereo files (side-by-side, top-bottom, MPO, L/R pairs) are shown as they are; 2D+depth
files use their depth map; ordinary 2D photos and videos get an AI depth map
(Depth Anything V2 Small, or Large as a one-time download, on the GPU).
"""

import argparse
import contextlib
import ctypes
import ctypes.wintypes as wt
import itertools
import json
import math
import os
import re
import sys
import tempfile
import threading
import time
import traceback

APP_NAME = "LeiaSR Viewer"
APP_VERSION = "1.40.0"
APP_RELEASED = "2026-12-24"  # the day APP_VERSION came out: change both together
FROZEN = getattr(sys, "frozen", False)
APP_DIR = os.path.dirname(sys.executable if FROZEN else os.path.abspath(__file__))
DATA_DIR = os.path.join(os.environ.get("APPDATA", APP_DIR), APP_NAME)


def _pass_link_on():
    """Started by a leiasr:// link from the browser while a viewer is open: hand the link to
    that viewer and quit, before anything slow (or the running viewer's log) is touched."""
    link = next((a for a in sys.argv[1:] if a.lower().startswith("leiasr:")), None)
    if not link:
        return
    import weblink
    try:
        if weblink.forward(weblink.parse(link, check=False)):
            sys.exit(0)
    except ValueError:
        pass


_pass_link_on()
os.makedirs(DATA_DIR, exist_ok=True)
SETTINGS = os.path.join(DATA_DIR, "settings.json")
# the batch converter is a second process: it keeps its own log
LOG = os.path.join(DATA_DIR, "batch.log" if {"--batch", "--convert"} & set(sys.argv) else "viewer.log")

if FROZEN or sys.stdout is None:  # windowed exe: no console, keep a log instead
    sys.stdout = sys.stderr = open(LOG, "w", encoding="utf-8", buffering=1)

import numpy as np  # noqa: E402
import scene  # noqa: E402  (no OpenGL until a scene is drawn)


def _pick_gpu():
    """SHARP scenes need a fast GPU to draw about a million splats per eye. On a PC whose 3D monitor
    hangs off the integrated GPU (Intel) while an NVIDIA card does the heavy work, OpenGL would run on
    the integrated one; this asks NVIDIA's driver for its GPU instead, and Windows shows the frames on
    the monitor. Getting them there takes about 18 ms for a 4K window, whatever is in it: more than a frame at
    60 Hz, so it is only worth it for scenes. "opengl_gpu" in settings.json: "auto" (when the viewer starts with
    SHARP scenes turned on), "nvidia" or "default"."""
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            s = json.load(f)
    except (OSError, ValueError):
        s = {}
    choice = s.get("opengl_gpu", "auto")
    if choice == "nvidia" or (choice == "auto" and s.get("sharp_scene") and scene.find_config(s)):
        os.environ.setdefault("SHIM_MCCOMPAT", "0x800000001")  # NVIDIA Optimus: prefer the NVIDIA GPU


_pick_gpu()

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
from dialogs import OPENFILENAMEW, comdlg32  # noqa: E402
import toolbar  # noqa: E402
import nav  # noqa: E402
import waiting  # noqa: E402
import picture  # noqa: E402
import dialogs  # noqa: E402
import scenefile  # noqa: E402
import splash  # noqa: E402
import clipboard  # noqa: E402
import download  # noqa: E402
import panels  # noqa: E402
import layers  # noqa: E402
import theme  # noqa: E402
import tabs  # noqa: E402
import tkloop  # noqa: E402
import live  # noqa: E402
import record  # noqa: E402
import weblink  # noqa: E402
import webvideo  # noqa: E402
import depth_models  # noqa: E402
import depthpro  # noqa: E402
import model3d  # noqa: E402
import model_view  # noqa: E402
import pano  # noqa: E402
import world  # noqa: E402
import undo  # noqa: E402
import plugin_host  # noqa: E402


def _add_depth_pro():
    """Apple Depth Pro 2 checkpoints join the depth models (D) when a PyTorch install for them is found."""
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            s = json.load(f)
    except (OSError, ValueError):
        s = {}
    cfg = depthpro.find_config(s)
    if cfg:
        depth_models.add_depth_pro(cfg)


_add_depth_pro()

user32, kernel32 = core.user32, core.kernel32
shell32 = ctypes.WinDLL("shell32", use_last_error=True)

WM_DROPFILES, WM_LBUTTONDBLCLK, WM_LBUTTONUP, WM_MOUSEMOVE, WM_MOVE = 0x0233, 0x0203, 0x0202, 0x0200, 0x0003
WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_RBUTTONUP, WM_MBUTTONDOWN, WM_MBUTTONUP = 0x0201, 0x0204, 0x0205, 0x0207, 0x0208
WM_CAPTURECHANGED = 0x0215
DOWN_OF = {WM_LBUTTONUP: WM_LBUTTONDOWN, WM_RBUTTONUP: WM_RBUTTONDOWN, WM_MBUTTONUP: WM_MBUTTONDOWN}
# held with a mouse button down on a 3D model: left, right, down, up, back, ahead
FLY = [(ord("A"), core.VK_LEFT), (ord("D"), core.VK_RIGHT), (ord("Q"), ord("F"), core.VK_NEXT),
       (ord("E"), ord("R"), core.VK_PRIOR), (ord("S"), core.VK_DOWN), (ord("W"), core.VK_UP)]
FLY_KEYS = {vk for keys in FLY for vk in keys}
user32.SetCapture.argtypes = [wt.HWND]
TAP_TIMER = 7
shell32.DragAcceptFiles.argtypes = [wt.HWND, wt.BOOL]
shell32.DragQueryFileW.argtypes = [wt.HANDLE, wt.UINT, wt.LPWSTR, wt.UINT]
shell32.DragQueryFileW.restype = wt.UINT
shell32.DragFinish.argtypes = [wt.HANDLE]
user32.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, ctypes.c_void_p]
user32.IsIconic.argtypes = [wt.HWND]
user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
user32.FindWindowW.restype = wt.HWND
VK_CONTROL, VK_F1, VK_F7, VK_TAB = 0x11, 0x70, 0x76, 0x09
HISTORY_MAX, HISTORY_SHOWN = 30, 20
# formats that make one picture, with their menu letters (all different, so one key picks)
COPY_FORMATS = [("sbs", "S"), ("hsbs", "h"), ("sbs_rl", "c"), ("tb", "T"), ("htb", "b"), ("anaglyph", "A"),
                ("rgbd", "I"), ("2d", "2")]


def _mnemonic(text, letter):
    i = text.replace("&", "&&").find(letter)
    t = text.replace("&", "&&")
    return t[:i] + "&" + t[i:] if i >= 0 else t  # files kept in the history, and listed in its menu
user32.CreatePopupMenu.restype = wt.HMENU
user32.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
user32.TrackPopupMenu.argtypes = [wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, ctypes.c_void_p]
user32.DestroyMenu.argtypes = [wt.HMENU]
MF_STRING, MF_GRAYED, MF_CHECKED, MF_SEPARATOR = 0x0, 0x1, 0x8, 0x800
TPM_RETURNCMD, TPM_NONOTIFY = 0x0100, 0x0080
VK_F5, VK_OEM_PLUS, VK_OEM_MINUS, VK_ADD, VK_SUBTRACT = 0x74, 0xBB, 0xBD, 0x6B, 0x6D
VK_F12 = 0x7B
SLIDE_SECONDS = [1, 2, 3, 4, 5, 7, 10, 15, 20, 30, 45, 60]


def message_box(text, error=True):
    # MB_TOPMOST: not hidden behind the viewer when it is always on top
    theme.message(None, text, APP_NAME, (0x10 if error else 0x40) | 0x40000)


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
    ("Open", "Drop a file,  O open,  Ctrl+U link or camera,  Ctrl+H history"),
    ("Next / previous file", "N / P   (or mouse wheel)"),
    ("Window", "F11 or double-click full screen,  A always on top"),
    ("Layout", "L cycles Auto, 2D\u21923D, SBS, crossed, top-bottom, image|depth"),
    ("Format", "H cycles Auto, Half (squeezed views), Full"),
    ("Swap eyes", "S"),
    ("Convergence", "\u2190 / \u2192  (Shift \u00d75),  0 resets"),
    ("3D strength (depth)", "\u2191 / \u2193  (Shift \u00d710)"),
    ("Depth focus", "PgUp / PgDn"),
    ("AI depth model", "D  (Small / Large / Apple Depth Pro 2 if installed)"),
    ("3D scene (Apple SHARP)", "G  for 2D photos,  K head-tracked look-around on / off"),
    ("Panoramas", "V view: normal, wide, planet, tunnel, map,  Y source format,  drag look around,  wheel zoom,  [ ] width"),
    ("Navigation tools", "X show / hide the ball and buttons beside 3D models and panoramas"),
    ("Go to", "C, then click a place in a 3D model: a line shows the way, and you go there at the same zoom,  Esc ends it"),
    ("Zoom", "Z drag a rectangle around a zone,  + / \u2212,  Ctrl+wheel;  then drag, wheel,  Home whole picture"),
    ("Steering 3D models", "While dragging: W A S D go, E / Q up / down, Shift fast, Ctrl slow;  or Shift move, Ctrl zoom, "
                           "Alt 45\u00b0 steps;  Esc takes it back"),
    ("3D models", "Drag turn,  right-drag move,  wheel zoom to the mouse,  Space turntable,  Home reset,  U up axis,  "
                  "I inside / outside,  G ground,  L light,  Shift+L lamp here"),
    ("Animated models", "Space play / pause,  Shift+Space turntable,  , . frame,  [ ] previous / next animation"),
    ("Fit", "F  (contain / cover / stretch)"),
    ("2D / 3D", "3  show the picture flat, or in 3D again"),
    ("Video", "Space pause,  , . frame,  [ ] \u00b110 s,  Home restart,  M mute"),
    ("Slideshow", "F5 start / stop,  + / \u2212 seconds per picture,  Space pause"),
    ("Play list", "Ctrl+L show / hide,  Insert adds the file on screen"),
    ("Save / record", "E save in another 3D format,  Ctrl+S save the scene,  B batch convert,  R record"),
    ("Undo / redo", "Ctrl+Z undo,  Ctrl+Y redo a change to a layer, the ground or the light"),
    ("Clear", "Ctrl+N close everything and start with a blank canvas, after asking;  Ctrl+Z brings it back"),
    ("Copy / paste", "Ctrl+C copy (pick the file or a 3D format),  Ctrl+V paste"),
    ("Snapshot", "F12  the frame on screen to the clipboard"),
    ("Toolbar", "Tap or click the picture, or T;  the crossed-out eye in the bottom bar hides all controls"),
    ("Layers", "F7 several files or links at once,  Tab the next one,  Ctrl+drop adds,  drag a layer's tab to move it,  Alt+wheel in / out"),
    ("Plugins", "J their window: upscaling, segmentation and other processing,  W with / without them"),
    ("Help / quit", "F1 these keys,  Ctrl+F1 the full help with search,  Esc quit"),
]


# Help bubbles for the touch toolbar: (title, what it does, keyboard keys)
TOOLBAR_TIPS = {
    "open": ("Open", "Open a picture, video or 3D model (GLB, glTF, OBJ, FBX, STL, PLY, and Gaussian splats in PLY, SPLAT, "
             "KSPLAT and SPZ files). You can also drop files or a folder on the window.", "O"),
    "prev": ("Previous file", "Show the previous picture or video in this folder.", "P or mouse wheel up (for 3D models and zoomed-in pictures the wheel zooms)"),
    "next": ("Next file", "Show the next picture or video in this folder.", "N or mouse wheel down (for 3D models and zoomed-in pictures the wheel zooms)"),
    "slides": ("Slideshow", "Play this folder as a slideshow. Pictures stay for the time on the next button; "
               "videos play through once. Tap again to stop.", "F5"),
    "interval": ("Slideshow time", "How long each picture stays on screen in a slideshow. "
                 "Tap to step through 3, 5, 10, 20, 30 and 60 seconds.", "+ / − during a slideshow"),
    "play": ("Play / pause", "Pause or resume the video, or the slideshow. For a 3D model: play its animation, or turn it round slowly if it has none.",
             "Space"),
    "z-": ("Zoom out", "Make the picture or the 3D model smaller; inside a scene, walk back. Hold to keep going.",
           "−, or the mouse wheel (for pictures, with Ctrl or once zoomed in)"),
    "z+": ("Zoom in", "Make the picture or the 3D model bigger; inside a scene, walk forward. Hold to keep going. Drag a "
           "picture that is zoomed in to see another part.",
           "+, or the mouse wheel (for pictures, with Ctrl or once zoomed in)"),
    "zone": ("Zoom zone", "Press it, then drag a rectangle on the picture: that part fills the window. Works for "
             "pictures and videos, in 2D and 3D, for panoramas and for 3D models.", "Z"),
    "goto": ("Go to", "Press it, then point at a place in the 3D model: a line in 3D shows the way there. Click to go; the zoom stays as "
             "it is. From outside, the model then turns around that place; inside, you walk there. Dragging still turns the view. "
             "Press it again to stop.", "C, for 3D models"),
    "home": ("Reset view", "Show the whole picture or 3D model again, as when it was opened. Drag the model to turn it; drag with "
             "the right mouse button to move it.", "Home (for videos, this button)"),
    "pano": ("Panorama", "How this file holds a panorama: equirectangular (360° or VR180), cubemap, EAC, pyramid, barrel, "
             "cylindrical or a normal photo. Automatic finds most by themselves; pick the format here when a panorama "
             "opens as a flat picture, or the other way round. Remembered for the file.", "Y"),
    "proj": ("Panorama view", "How the panorama is drawn: normal, wide, little planet, tunnel or the whole map. Tap for "
             "the next one.", "V"),
    "nav": ("Navigation tools", "Show or hide the tools beside a 3D model or a panorama: the X Y Z ball that turns it, the ring that "
            "leans it, and Move, Zoom, Zoom zone and Reset, with Go to for 3D models. An ordinary picture or video has the buttons only. They fade "
            "away when you don't use them. Kept for next time.",
            "X"),
    "inside": ("Inside / outside", "Stand inside the 3D model and look around, or see it from outside and turn it. Scenes "
               "made from a photo or a panorama open inside.", "I"),
    "up": ("Up axis", "Which of the model's axes points up. 3D printing files (STL) mostly use Z, others Y. Tap to "
           "step through Y, Z, −Y and −Z when a model lies on its side or stands on its head.", "U"),
    "ground": ("Ground", "The ground all 3D models share, with the origin where its red line crosses the other. Tap to step through: "
               "every model stands on it, the first at the origin; models are where their files have them, at their true sizes "
               "beside each other; no ground, each model by itself.", "G"),
    "light": ("Light", "Open or close the Light window: from where the light comes, how bright and warm it is, and the shadows 3D models "
              "throw. There you can also make it a lamp to put anywhere, also inside a model. Hold Ctrl and drag on the picture to move it.", "L, for 3D models"),
    "back": ("Back 10 seconds", "Jump 10 seconds back in the video. Hold to keep jumping.", "["),
    "fwd": ("Forward 10 seconds", "Jump 10 seconds ahead in the video. Hold to keep jumping.", "]"),
    "mute": ("Sound", "Turn the video's sound off or on.", "M"),
    "url": ("Link or live", "Open a picture or video from a link, a live stream (RTSP, RTMP, SRT, UDP, HLS, "
            "MJPEG), a camera, or scan a picture. The link box is the address box under the picture; a "
            "link you just copied is filled in. Pasting a link with Ctrl+V opens it too.", "Ctrl+U"),
    "record": ("Record", "Record what you see, in 3D: side-by-side, top-bottom, anaglyph and more, to a "
               "video file or to a live stream (RTMP, SRT, UDP). Press again to stop.", "R"),
    "playlist": ("Play list", "Show or hide the play list: your own list of pictures and videos from any "
                 "folders, in the order you choose. Play shows it as a slideshow; Save list keeps it as an "
                 ".m3u8 file. Lit while next and previous go through the list.", "Ctrl+L,  Insert adds this file"),
    "layers": ("Layers", "Show several files or links at once, over each other, each as see-through as you like. Opens the "
               "window to add, order and fade them. Lit while there is more than one.", "F7,  Tab picks the next one"),
    "history": ("History", "The files you opened lately, newest first: tap one to open it again. "
                "Clear history at the end of the list empties it.", "Ctrl+H"),
    "ontop": ("Always on top", "Keep the viewer above other windows, even when you work in another "
              "program. Tap again to turn it off. Kept for next time.", "A"),
    "undo": ("Undo", "Take back the last change to a layer, the ground or the light: moving, turning, sizing, linking, locking, "
             "their order, and adding or removing a layer. Turning or zooming the view doesn't count.", "Ctrl+Z"),
    "redo": ("Redo", "Do again what you took back.", "Ctrl+Y or Ctrl+Shift+Z"),
    "clear": ("Clear", "Close everything that is open and start with a blank canvas, without leaving the viewer. It asks first. "
              "Your files stay where they are, and Undo opens them again.", "Ctrl+N"),
    "copy": ("Copy", "Pick what to copy: this file and its picture (for a video, the frame on screen), "
             "or the picture in a 3D format such as side by side, made as you see it now. Paste the file "
             "in File Explorer or a chat, or the picture in a photo editor or document.", "Ctrl+C"),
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
    "scene": ("3D scene (Apple SHARP)", "For 2D photos: Apple SHARP turns the photo into a real 3D scene, "
              "and each eye sees it from where it is. Move your head to look around the objects a little; "
              "the sides the photo doesn't show can't be seen. Needs SHARP set up (Stereo3D Studio's is found "
              "on its own) and an NVIDIA GPU. The first look at a photo takes a few seconds; it is kept for "
              "next time. With Apple Depth Pro 2 picked as the depth model (D), the scene takes its depth.",
              "G,  K look-around on / off"),
    "model": ("AI depth model", "The model that makes depth for 2D photos and videos. Small is fast and "
              "comes with the app. Large gives finer, more detailed depth but is several times slower, "
              "and is downloaded once (about 1.3 GB) the first time you pick it. Large is licensed for "
              "non-commercial use only (CC BY-NC 4.0). Apple Depth Pro 2 follows when it is installed (as with "
              "Stereo3D Studio): sharp, detailed depth on an NVIDIA GPU, for research use only. Kept for next time.", "D"),
    "plugins": ("Plugins", "Extra processing for pictures and videos, such as upscaling, sharpening or cutting out the "
                "subject: turn plugins on, set them up, and install more. Lit while they are used.", "J,  W with / without"),
    "aisearch": ("AI search", "Chat with an AI model from Ollama: ask it to make a picture, or to find YouTube videos or "
                 "pictures on the web, and pick what it finds to see it here. Shown while the Ollama chat plugin is on "
                 "(J).", ""),
    "save": ("Save as", "Save this file in another 3D format: side-by-side, top-bottom, anaglyph, "
             "image | depth, MPO, JPS, left/right files or 2D. Uses the settings you see now.", "E"),
    "savescene": ("Save scene", "Save all layers with their places, the light and your view in a scene file, and open that later as "
                  "any other file. Pick GLB, OBJ, STL or PLY in the list of types to save the scene as a 3D file for other programs.", "Ctrl+S"),
    "batch": ("Batch convert", "Convert many files or whole folders to another 3D format, in a separate "
              "window.", "B"),
    "full": ("Full screen", "Switch between full screen and a window. Double-tapping the picture does "
             "the same.", "F11 or double-click"),
    "about": ("About", "What LeiaSR Viewer is, its version and when it came out, and whether a newer version is on GitHub, "
              "with an offer to update. It also shows when the viewer starts, unless you untick Show this at start.", ""),
    "help": ("Help", "Open the full help in your web browser, with contents, an index and search. It works without "
             "the internet.", "Ctrl+F1"),
    "keys": ("Keys", "Show or hide the list of keys.", "F1"),
    "flat": ("2D / 3D", "Show the picture flat in 2D, or in 3D again. In 2D both eyes see the same view; "
             "your 3D settings are kept for when you switch back.", "3"),
    "mini": ("Fewer or all buttons", "Switch between the short toolbar, with the buttons used most while "
             "watching, and the toolbar with every button. Kept for next time.", ""),
    "pin": ("Pin the toolbar", "Keep the toolbar on screen. When it is not pinned, it hides after "
            "5 seconds without use; tap the picture to bring it back.", ""),
    "hide": ("Hide the toolbar", "Hide the toolbar now. Tap the picture to bring it back.", "T"),
    "quit": ("Quit", "Close LeiaSR Viewer, after asking. Your settings are kept.", "Esc"),
}
# The AI search button: shown while this plugin is on; its window has this title
AI_SEARCH_PLUGIN = "ollama_chat"
AI_SEARCH_TITLE = "AI search \u2013 Ollama"
# Buttons the bottom bar has, which shows with the toolbar: the toolbar has them only while the bar, in a narrow window,
# leaves them out
# Save scene: the scene for this viewer, packed or not, then 3D files for other programs (see glb_out.py and mesh_out.py)
SCENE_TYPES = [(scenefile.EXT, "Scene for this viewer (the files stay where they are)"),
               (scenefile.EXT, "Scene with its files packed in, for another PC"),
               (".glb", "3D file for other programs: GLB, with materials, light and camera"),
               (".obj", "3D file for other programs: OBJ, with its .mtl and textures"),
               (".stl", "3D file for 3D printing and CAD: STL, the shape only, in millimetres"),
               (".ply", "3D file for other programs: PLY, with vertex colours")]
BAR_HAS = ("prev", "next", "play", "back", "fwd", "mute", "flat", "zone", "full", "aisearch", "quit")
# The short toolbar: the buttons used most while watching, by key, in groups, without those above
TOOLBAR_MINI = [["url"], ["model", "light", "plugins"], ["undo", "redo", "clear"], ["copy", "paste", "save"],
                ["help", "mini"]]
# Added to the bubble while the button is dimmed
TOOLBAR_WHY_OFF = {
    "flat": "Open a file first.",
    "prev": "Open a file first.", "next": "Open a file first.",
    "play": "For videos, slideshows, 3D models and panoramas.",
    "z-": "Open a file first.", "z+": "Open a file first.", "zone": "Open a file first.", "home": "Open a file first.",
    "nav": "Open a file first.", "goto": "For 3D models.", "inside": "For 3D models.",
    "proj": "For panoramas.", "pano": "For pictures and videos.", "up": "For 3D models.", "ground": "For 3D models.", "light": "For 3D models.", "back": "For videos.", "fwd": "For videos.",
    "mute": "For videos with sound.", "undo": "There is nothing to take back.", "redo": "Nothing was taken back.",
    "clear": "Nothing is open.",
    "layout": "For pictures and videos.", "format": "For pictures and videos.", "swap": "Open a file first.",
    "fit": "Open a file first.",
    "d-": "Only for views made from depth; stereo files keep their own views.",
    "d+": "Only for views made from depth; stereo files keep their own views.",
    "f-": "Only for views made from depth; stereo files keep their own views.",
    "f+": "Only for views made from depth; stereo files keep their own views.",
    "scene": "Apple SHARP was not found.",
    "c-": "For pictures and videos. Focus moves a 3D model.", "c+": "For pictures and videos. Focus moves a 3D model.",
    "c0": "Convergence is already 0.",
    "savescene": "Open a file first.",
    "save": "Open a file first. For a camera or stream, use Record.", "copy": "Open a file first.",
    "record": "Open a picture, video, camera or stream first.",
    "paste": "The clipboard is empty. Copy a picture, a file or a file path first.",
}


# ---- the card: the welcome, the keys, errors --------------------------------------------
dwmapi = ctypes.WinDLL("dwmapi")
dwmapi.DwmSetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
WM_SETTINGCHANGE = 0x001A

THEMES = {  # background, title, subtitle, key, value
    "dark": ((18, 20, 26), (235, 238, 245), (150, 200, 255), (170, 175, 190), (235, 238, 245)),
    "light": ((243, 244, 247), (24, 26, 32), (0, 95, 184), (95, 100, 115), (24, 26, 32)),
}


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
    step = min(48, (h - 230) // max(len(lines), 1))  # a long list is set closer, so that it all fits
    if step < 48:
        f = font(34 * step // 48 + 2)
        kw = max(dr.textlength(k, font=f) for k, _ in lines)
        vw = max(dr.textlength(v, font=f) for _, v in lines)
        x = int((w - kw - 60 - vw) // 2 + kw + 30)
    total = 90 + (80 if subtitle else 0) + step * len(lines)
    y = (h - total) // 2 + 24 if lines else h // 2 - 120
    dr.text((w // 2, y), title, font=font(84, True), fill=c_title, anchor="mm")
    y += 90
    if subtitle:
        dr.text((w // 2, y), subtitle, font=font(40), fill=c_sub, anchor="mm")
        y += 80
    for k, v in lines:
        dr.text((x - 30, y), k, font=f, fill=c_key, anchor="rm")
        dr.text((x + 30, y), v, font=f, fill=c_val, anchor="lm")
        y += step
    a = np.asarray(im)
    return a


def first_in_folders(paths):
    """First picture, video or 3D model in the first dropped/given folder that has one."""
    for p in paths:
        if os.path.isdir(p):
            files = convert.collect([p], kinds=("image", "video", "model"))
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


def opens(path):
    """Whether it is a file for the viewer: to look at, a play list or a scene."""
    return bool(media.kind(path) or panels.is_playlist(path) or scenefile.is_scene(path))


# ---- the app ----------------------------------------------------------------------------
@layers.holds
class App(core.Viewer):
    KEEP = ("fit", "convergence", "swap", "depth_strength", "depth_focus", "lookaround")

    def __init__(self, monitor, fullscreen, settings):
        self.layers = [layers.Layer()]  # from the bottom up (F7)
        self.cur = self.active = self.layers[0]  # the one being worked on, and the one the keys and buttons are for
        self.stack = layers.Stack()
        self.world = world.World(settings.get("ground", "stand"), settings.get("light"))
        self.scene_token = 0     # the scene file being read
        self.scene_camera = None  # how all on the ground was seen in the scene that is being opened
        self.scene_name = ""      # the scene file opened or saved last
        self.scene_busy = None   # the thread that writes a scene
        self.lone = world.World("stand")  # gives models that aren't on the ground a place, for the lamp
        self.lamp_until = 0.0    # the lamp is shown until then
        self.no_lamp = False     # it isn't in a picture that is saved
        self.hung, self.drawn_hung = [], set()  # the pictures in the world, as they were drawn last
        self.ground_key = self.grabbed = None  # how the ground was drawn last; what is being moved over it
        self.undos = undo.History(self)
        self.mark = None  # how the active layer was at the last step, for linked and locked ones
        self.tokens = itertools.count(1)  # for load_token and dl_token: no two layers have the same
        self.seen = None  # what the picture was last put together for: the window, 2D or 3D, the layers
        self.news = False  # the splats of a 3D model got a new order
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
        self.model_key = settings.get("depth_model", depth_models.DEFAULT)
        if self.model_key not in depth_models.MODELS or not depth_models.available(self.model_key):
            self.model_key = depth_models.DEFAULT  # e.g. Large was picked but its file is gone
        self.model_dl = None  # the model being downloaded: [key, cancelled, percent done]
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
        self.splash = None  # the splash screen and About, once the viewer runs
        self.skip_up = False
        self.export_status = ""
        self.export_clear = 0.0  # when to take a finished export's message off the title
        self.note = ""  # a short message in the title: copied, nothing to paste...
        self.note_clear = 0.0
        self.copying = False
        self.on_top = bool(settings.get("on_top", False))  # A: always on top of other windows
        self.history = [p for p in settings.get("history", []) if isinstance(p, str)][:HISTORY_MAX]
        self.playlist = [p for p in settings.get("playlist", []) if isinstance(p, str)]  # Ctrl+L
        self.in_playlist = False  # next / previous and the slideshow go through the play list
        self.pl_gap = None  # where the file on screen was, when it is removed from the play list
        self.recent_urls = [u for u in settings.get("recent_urls", []) if isinstance(u, str)][:10]
        self.dl_token = 0  # the download in progress; a newer open cancels it
        self.dl_url = ""  # its link
        self.volume = min(1.0, max(0.0, float(self.settings.get("volume", 1.0))))  # the viewer's own, not Windows'
        self.link_of = {}  # downloaded file (normcase path) -> the link it came from, for the address box
        self.bar_addr = None  # the address the bottom bar was last given
        self.bar_next = 0.0  # when the bottom bar is next updated
        self.bar_seen = 0.0  # when the mouse was last at the bottom edge: the bottom bar shows for a while after
        self.live = None  # the camera or stream on screen ("camera:Name" or its link), instead of a file
        self.recorder = None  # Record (R): what is shown, in 3D, to a file or a stream
        self.rec_key = None  # the picture and settings last sent to the recorder
        self.rec_s = -1
        self.rec_targets = [u for u in settings.get("record_targets", []) if isinstance(u, str)][:10]
        self.panels = None
        self.sharp_cfg = scene.find_config(settings)  # Apple SHARP (G): 2D photos become 3D scenes
        self.sharp = None  # its worker, started on first use
        self.scene_on = bool(settings.get("sharp_scene", False)) and self.sharp_cfg is not None
        self.scene_scale = float(settings.get("scene_scale", 0.5))
        self.model_scale = min(1.0, max(0.1, float(settings.get("model_scale", 0.5))))
        self.choosing = False  # the Open dialog is on screen
        self.spin = False  # 3D models turn round slowly (Space)
        self.bare = False  # the controls were hidden with the bottom bar's button: they stay away until it (or T) again
        self.glass = None  # the hourglass, created with the window
        self.dl_busy = None  # (token, text) of a link being downloaded
        self.nav = None  # the navigation tools beside a 3D model, created with the window
        kinds = settings.get("panoramas")
        self.pano_kinds = dict(kinds) if isinstance(kinds, dict) else {}  # file or link -> what Y picked for it
        self.pano_proj = "normal"  # how panoramas are drawn (V), kept from file to file
        self.look = picture.View()  # zoom for ordinary pictures and videos
        self.look_id = None  # the file it is for
        self.wheel_free = 0.0  # zoomed all the way out with the wheel: until then it doesn't go to the next file
        self.zone = None  # zoom to a zone: () picked, (x0, y0, x1, y1) being drawn, in pixels
        self.going = False  # Go to: a click on a 3D model goes to that place
        self.guide = None   # the way there, as drawn: [layer, (from, to, normal), on the way]
        self.guide_key = self.floor_key = None  # what it was found for
        self.floor = None   # inside: how far below your eyes the floor is
        self.mouse_at = None
        self.grip = None  # what the mouse has hold of while a 3D model is steered, see _take_hold()
        self.button, self.extra = 0, set()  # the mouse button that began the drag, and others pressed since
        self.flown, self.fly_free, self.fly_speed = set(), 0.0, 1.0  # keys held to fly; until when they do nothing else
        self.wheel_spot = None  # what the wheel zooms in to: (x, y, time, camera, place, normal)
        self.drag = None  # a 3D model being turned or moved: [what, last x, last y, moved far enough]
        self.plugins = plugin_host.Manager(settings, APP_DIR, DATA_DIR,
                                           lambda text: self.inbox.put({"cmd": "plugin_note", "text": text}))

    # ---- depth model (created on first use, shared by all loads) ----------------------
    def depth_estimator(self):
        with self.est_lock:
            if self.estimator is None:
                self.estimator = make_estimator(self.model_key)
            return self.estimator

    def model_name(self):
        return depth_models.MODELS[self.model_key]["name"]

    def model_short(self):
        m = depth_models.MODELS[self.model_key]
        return m.get("short", m["name"])

    def toggle_depth_model(self):
        keys = depth_models.KEYS
        i = keys.index(self.model_key)
        for k in keys[i + 1:] + keys[:i]:
            if self.set_depth_model(k) is not False:  # False: you said no to its download; try the next
                return

    def set_depth_model(self, key):
        """Use another depth model; one that isn't on disk yet is downloaded first, if you agree."""
        if self.model_dl:
            if theme.message(self.hwnd, "The %s depth model is still downloading. Stop the download?\n\n"
                                  "It resumes where it stopped when you pick the model again."
                                  % depth_models.MODELS[self.model_dl[0]]["name"], APP_NAME, 0x24) == 6:
                self.model_dl[1] = True
            return
        if key == self.model_key:
            return
        m = depth_models.MODELS[key]
        if not depth_models.available(key):  # checked again now: it may have been put there meanwhile
            text = ("The %s AI depth model (%s) is not in the models folder yet. It is a one-time download "
                    "of about %s from Hugging Face.\n\nIt makes finer, more detailed depth for 2D photos and "
                    "videos, but is several times slower than Small, so videos may not play smoothly.\n\n"
                    "License: %s.\n\nIt is saved in:\n%s\n\nDownload it now?"
                    % (m["name"], m["file"], depth_models.size_text(key), m["license"], depth_models.FOLDER))
            if theme.message(self.hwnd, text, APP_NAME, 0x24) != 6:  # MB_YESNO | MB_ICONQUESTION
                return False
            self._download_model(key)
            return
        with self.est_lock:
            self.model_key = key
            old, self.estimator = self.estimator, None  # a new one is made on next use
        if hasattr(old, "close"):  # Depth Pro 2: free its process and GPU memory (after a frame in flight)
            threading.Thread(target=old.close, daemon=True).start()
        self.settings["depth_model"] = key
        self.show_note("AI depth: %s model" % m["name"])
        for y in self.each():
            if self.mode == "depth" and (self.path or self.live) and not self.card_args:
                self.reload()

    def _download_model(self, key):
        name = depth_models.MODELS[key]["name"]
        state = self.model_dl = [key, False, 0]
        self.show_note("downloading the %s depth model\u2026" % name, 0)
        if self.toolbar:
            self.toolbar.refresh()

        last = [-1]

        def progress(done, total):
            if done * 100 // total == last[0]:
                return  # one update per percent is plenty
            last[0] = done * 100 // total
            self.inbox.put({"cmd": "model_note", "pct": done * 100 // total, "text": "downloading the %s depth model %d%% (%d of %d MB)"
                            % (name, done * 100 // total, done // 1000000, total // 1000000)})

        def work():
            msg = {"cmd": "model_done", "key": key}
            try:
                depth_models.download(key, progress, lambda: state[1])
            except depth_models.Cancelled:
                msg["error"] = "download of the %s depth model stopped" % name
            except Exception as e:
                traceback.print_exc()
                msg["error"] = "download of the %s depth model failed: %s" % (name, e)
            self.inbox.put(msg)
        threading.Thread(target=work, daemon=True).start()

    # ---- Apple SHARP 3D scenes (G) -----------------------------------------------------
    def toggle_scene(self):
        if self.sharp_cfg is None:
            message_box(scene.MISSING_TEXT, error=False)
            return
        self.scene_on = not self.scene_on
        self.settings["sharp_scene"] = self.scene_on
        self.show_note("3D scene (Apple SHARP) %s" % ("on, for 2D photos" if self.scene_on else "off: AI depth"))
        if self.toolbar:
            self.toolbar.refresh()
        for y in self.each():
            if (self.path or self.live) and not self.card_args and self.mode != "model":
                self.reload()

    def sharp_service(self):
        with self.est_lock:
            if self.sharp is None:
                self.sharp = scene.SharpService(self.sharp_cfg, os.path.join(DATA_DIR, "scenes"))
            return self.sharp

    # ---- window extras ----------------------------------------------------------------
    def create_window(self):
        super().create_window()
        shell32.DragAcceptFiles(self.hwnd, True)
        toolbar.disable_press_and_hold(self.hwnd)
        groups = self._toolbar_groups()
        for b in (b for g in groups for b in g):
            b.tip, b.why_off = TOOLBAR_TIPS[b.key], TOOLBAR_WHY_OFF.get(b.key)
        by_key = {b.key: b for g in groups for b in g}
        for k in BAR_HAS:
            by_key[k].shown = lambda k=k, shown=by_key[k].shown: self._bar_lacks(k) and shown()
        mini = [[by_key[k] for k in g] for g in TOOLBAR_MINI]
        self.toolbar = toolbar.Toolbar(self, groups, mini)
        self.toolbar.create()
        self.nav = nav.Navigator(self, bool(self.settings.get("navigator", True)))
        self.nav.create()
        self.tabs = tabs.Tabs(self)
        self.tabs.create()
        self.glass = waiting.Hourglass(self)
        self.glass.create()
        self.panels = panels.Panels(self, APP_NAME, resource("app.ico"))
        self.toolbar.pinned = self.settings.get("toolbar_pinned", False)
        self.toolbar.set_mini(self.settings.get("toolbar_mini", True))
        self.apply_theme()
        if self.on_top:
            self._apply_on_top()

    # ---- always on top (A) ------------------------------------------------------------
    def _apply_on_top(self):
        flags = 0x0001 | 0x0002 | 0x0010  # SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
        user32.SetWindowPos(self.hwnd, wt.HWND(-1 if self.on_top else -2), 0, 0, 0, 0, flags)

    def set_on_top(self, on):
        self.on_top = on
        self.settings["on_top"] = on
        self._apply_on_top()
        self.show_note("always on top" if on else "not on top any more")

    def open_help(self):
        """The help page in the web browser. A viewer that is always on top lets it through until it is used again."""
        path = next((p for p in (resource("help", "index.html"), resource("docs", "help.html")) if os.path.isfile(p)), None)
        if path is None:
            self.show_note("the help file is missing: it belongs in the help folder beside the program")
            return
        if self.on_top:
            user32.SetWindowPos(self.hwnd, wt.HWND(-2), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)  # as in _apply_on_top
        self.show_note("the help opens in your web browser")

        def work():  # starting a browser can take a moment, and the picture must go on
            try:
                os.startfile(path)
            except OSError as e:
                self.inbox.put({"cmd": "note", "text": "can't open the help (%s): %s" % (e.strerror or e, path)})
        threading.Thread(target=work, daemon=True).start()

    def bring_to_front(self):
        super().bring_to_front()  # passes through topmost and back to normal
        if getattr(self, "on_top", False):
            self._apply_on_top()

    # ---- touch toolbar ----------------------------------------------------------------
    def _toolbar_groups(self):
        B, key = toolbar.Button, self._key
        has_file = lambda: bool(self.path)  # noqa: E731
        has_view = lambda: bool(self.path or self.live)  # noqa: E731
        has_model = lambda: self.mode == "model"  # noqa: E731
        can_turn = lambda: self.turnable() is not None  # noqa: E731
        can_zoom = lambda: self.zoomable() is not None  # noqa: E731
        is_flat = lambda: has_view() and not has_model()  # noqa: E731  (a picture or video, not a model)
        has_video = lambda: self.video is not None and not getattr(self.video, "live", False)  # noqa: E731
        is_depth = lambda: has_view() and self.mode in ("depth", "model")  # noqa: E731

        def turns():  # Space and Play work the turntable
            return can_turn() and self.video is None and not self.slideshow

        def plays():  # or play an animated model
            return self.animated()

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
            self.ask_quit()

        def mini():
            self.toolbar.set_mini(not self.toolbar.mini)
            self.settings["toolbar_mini"] = self.toolbar.mini

        return [
            [B("open", "\uE8E5", "Open", self.open_dialog),
             B("url", "\uE774", "Link / live", self.open_url_dialog),
             B("history", "\uE81C", "History", lambda: self.history_menu(self._history_anchor())),
             B("prev", "\uE892", "Previous", lambda: self.step_file(-1), has_file),
             B("next", "\uE893", "Next", lambda: self.step_file(1), has_file),
             B("slides", "\uE786", "Slideshow", lambda: self.set_slideshow(not self.slideshow),
               toggled=lambda: self.slideshow),
             B("interval", "\uE916", lambda: "%d s" % self.slide_secs, interval),
             B("playlist", "\uE90B", "Play list", lambda: self.panels.toggle_playlist(),
               toggled=lambda: self.in_playlist),
             B("layers", "\uE7C4", "Layers", lambda: self.panels.toggle_layers(), toggled=lambda: len(self.layers) > 1)],
            [B("copy", "\uE8C8", "Copy", lambda: self.copy_menu(self._button_anchor("copy")), lambda: has_view() and not self.card_args),
             B("paste", "\uE77F", "Paste", self.paste, clipboard.has_content),
             B("undo", "\uE7A7", "Undo", self.undo, lambda: self.undos.can()),
             B("redo", "\uE7A6", "Redo", lambda: self.undo(False), lambda: self.undos.can(False)),
             B("clear", "\uE75C", "Clear", self.clear_canvas, lambda: bool(self.scene_layers()))],
            [B("play", lambda: "\uE769" if (self.model.playing if plays() else self.spin if turns() else self.playing) else "\uE768",
               lambda: ("Pause" if self.model.playing else "Play") if plays() else ("Stop" if self.spin else "Turn") if turns()
               else "Pause" if self.playing else "Play",
               lambda: key(core.VK_SPACE), lambda: self.video is not None or self.slideshow or can_turn()),
             B("back", "\uEB9E", "−10 s", lambda: key(core.VK_OEM_4), has_video, repeat=True),
             B("fwd", "\uEB9D", "+10 s", lambda: key(core.VK_OEM_6), has_video, repeat=True),
             B("mute", lambda: "\uE74F" if self.muted else "\uE767", lambda: "Muted" if self.muted else "Sound",
               lambda: key(core.VK_M), lambda: self.video is not None and self.video.audio is not None,
               lambda: self.muted)],
            [B("layout", "\uE80A", "Layout", lambda: key(ord("L")), is_flat),
             B("format", "\uE799", lambda: {"auto": "Auto size", "half": "Half size", "full": "Full size"}[self.format_choice],
               lambda: key(ord("H")), is_flat),
             B("swap", "\uE8AB", "Swap eyes", lambda: key(ord("S")), has_view, lambda: self.opts["swap"]),
             B("fit", "\uE9A6", lambda: self.opts["fit"].capitalize(), lambda: key(ord("F")), has_view)],
            [B("d-", "\uE738", "3D −", lambda: key(core.VK_DOWN), is_depth, repeat=True),
             B("d+", "\uE710", "3D +", lambda: key(core.VK_UP), is_depth, repeat=True),
             B("f-", "\uE70D", "Focus −", lambda: key(core.VK_NEXT), is_depth, repeat=True),
             B("f+", "\uE70E", "Focus +", lambda: key(core.VK_PRIOR), is_depth, repeat=True),
             B("c-", "\uE76B", "Conv ←", lambda: self._converge(-4), is_flat, repeat=True),
             B("c+", "\uE76C", "Conv →", lambda: self._converge(4), is_flat, repeat=True),
             B("c0", "\uE777", "Reset", lambda: key(ord("0")), lambda: is_flat() and self.opts["convergence"] != 0),
             B("model", "\uE81E", lambda: "%s %d%%" % (depth_models.MODELS[self.model_dl[0]]["name"], self.model_dl[2]) if self.model_dl
               else "AI " + self.model_short(), self.toggle_depth_model,
               toggled=lambda: self.model_key != depth_models.DEFAULT),
             B("scene", "\uE890", "3D scene", self.toggle_scene, lambda: self.sharp_cfg is not None,
               toggled=lambda: self.scene_on),
             B("flat", "\uE8B9", lambda: "2D" if self.flat else "3D", self.toggle_flat, has_view,
               lambda: self.flat),
             B("plugins", "\uEA86", "Plugins", self.plugins_window, toggled=lambda: bool(self.plugins.active(False))),
             B("aisearch", "\uE721", "AI search", self.ai_search, toggled=lambda: bool(self.ai_search_plugin() and
               self.ai_search_plugin().busy), shown=lambda: self.ai_search_plugin() is not None)],
            [B("z-", "\uE71F", "Zoom −", lambda: self.zoom_model(1 / 1.1), can_zoom, repeat=True),
             B("z+", "\uE8A3", "Zoom +", lambda: self.zoom_model(1.1), can_zoom, repeat=True),
             B("zone", "\uE7A8", "Zoom zone", self.pick_zone, can_zoom, lambda: self.zone is not None),
             B("goto", "\uE816", "Go to", self.arm_goto, has_model, lambda: self.going),
             B("home", "\uE80F", "Reset view", self.reset_model, can_zoom),
             B("nav", "\uE7AD", "Navigation", self.toggle_nav, can_zoom, lambda: self.nav is not None and self.nav.on),
             B("pano", "\uE909", "Panorama", lambda: self.pano_menu(self._button_anchor("pano")), is_flat,
               lambda: self.pano is not None),
             B("proj", "\uE7B3", lambda: pano.VIEW_NAMES[self.pano.proj] if self.pano else "View", self.next_proj,
               lambda: self.pano is not None),
             B("inside", "\uE707", lambda: "Inside" if has_model() and self.model and self.model.inside else "Outside",
               lambda: key(ord("I")), has_model, lambda: bool(has_model() and self.model and self.model.inside)),
             B("up", "\uE74A", lambda: "Up: " + (model_view.UP_NAMES[self.model.up] if has_model() and self.model else "Y"),
               lambda: key(ord("U")), has_model),
             B("ground", "\uE81D", lambda: world.NAMES[self.world.mode], lambda: key(ord("G")), has_model,
               lambda: self.world.mode != "off"),
             B("light", "\uE706", "Light", lambda: self.panels.toggle_light(),
               lambda: self.panels.light_open() or any(y.mode == "model" for y in self.layers), lambda: self.panels.light_open())],
            [B("save", "\uE792", "Save as", self.export_dialog, has_file, lambda: self.export is not None),
             B("savescene", "\uE74E", "Save scene", self.save_scene, lambda: bool(self.scene_layers())),
             B("record", lambda: "\uE71A" if self.recorder else "\uE7C8",
               lambda: "Stop rec" if self.recorder else "Record", self.toggle_record,
               lambda: bool(self.recorder) or (has_view() and not self.card_args), lambda: self.recorder is not None),
             B("batch", "\uE8F1", "Batch", self.open_batch),
             B("full", lambda: "\uE73F" if self.fullscreen else "\uE740",
               lambda: "Window" if self.fullscreen else "Full screen", lambda: self.set_fullscreen(not self.fullscreen)),
             B("ontop", "", "On top", lambda: self.set_on_top(not self.on_top), toggled=lambda: self.on_top),
             B("help", "\uE897", "Help", self.open_help),
             B("about", "\uE946", "About", lambda: self.splash and self.splash.about()),
             B("keys", "\uE765", "Keys", lambda: key(VK_F1)),
             B("mini", lambda: "\uE712" if self.toolbar.mini else "\uE70E",
               lambda: "All buttons" if self.toolbar.mini else "Fewer", mini),
             B("pin", lambda: "\uE77A" if self.toolbar.pinned else "\uE718",
               lambda: "Pinned" if self.toolbar.pinned else "Pin", pin, toggled=lambda: self.toolbar.pinned),
             B("hide", "\uE921", "Hide", lambda: self.toolbar.hide()),
             B("quit", "\uE7E8", "Quit", quit_app)],
        ]

    # ---- 3D models: turn, move, zoom ----------------------------------------------------
    def _aspect(self):
        cw, ch = self.client_size()
        return cw / ch

    def animated(self):
        """Whether the layer shows a 3D model that has an animation."""
        return self.mode == "model" and self.model is not None and self.model.model.animation is not None

    def turnable(self):
        """What the mouse and the navigation tools turn: the 3D model or the panorama on screen, or None."""
        return self.model if self.mode == "model" else self.pano if self.frames or self.video else None

    def zoomable(self):
        """What can be zoomed: the same, or the ordinary picture or video on screen."""
        v = self.turnable()
        if v is None and self.mode != "model" and self.frames and (self.path or self.live) and not self.card_args:
            v = self.look
        return v

    def _look_key(self, vk, ctrl):
        """The keys that zoom an ordinary picture or video. True if this was one."""
        if ctrl:
            return False
        if vk == ord("Z") or vk == core.VK_ESCAPE and self.zone is not None:
            self.arm_zone()
        elif vk == ord("X"):
            self.toggle_nav()
        elif vk == core.VK_HOME and self.video is None:
            self.reset_model()
        elif vk in (VK_OEM_PLUS, VK_ADD, VK_OEM_MINUS, VK_SUBTRACT) and not self.slideshow:
            self.zoom_model(1.1 if vk in (VK_OEM_PLUS, VK_ADD) else 1 / 1.1)
        else:
            return False
        return True

    def _converge(self, step):
        self.opts["convergence"] += step
        self.dirty = True
        self._title()

    def zoom_model(self, factor, at=(0.5, 0.5)):
        """at: for an ordinary picture, the place in the window that stays where it is."""
        if self.zoomable() is not None:
            self.change_views(lambda v: v.zoom_by(factor, at) if v is self.look else v.zoom_by(factor))
            if self.zoomable() is self.look:
                self.nav.poke()
            self._title()

    def pan_model(self, dx, dy):
        """Move the model by pixels on the screen, right and down."""
        cw, ch = self.client_size()
        size = self.active.frame()[2]
        dx, dy = dx / size, dy / size
        if self.active.card():
            c, s = (f(math.radians(self.active.turned[2])) for f in (math.cos, math.sin))
            dx, dy = c * dx - s * dy, s * dx + c * dy

        def move(v):
            if v is self.look:
                v.drag(dx / cw, dy / ch)
            elif v is self.pano:
                v.drag(dx / ch, dy / ch, cw / ch)
            else:
                unit = 2.0 * model_view.window(cw / ch, self.opts)[1] / ch
                v.move(dx * unit, -dy * unit, self.opts)
        self.change_views(move)

    def reset_model(self):
        self._set_zone(None)
        self.ground_step()  # what stands there now is what is to be seen
        self.change_views(lambda v: v.glide(v.away if v is self.look else lambda: v.reset(self._aspect())))

    def hide_controls(self):
        """The bottom bar's Hide button, on and off: nothing but the picture and, at the bottom edge, the bottom bar,
        until it is clicked again (or T)."""
        self.bar_next = 0.0
        if self.bare:
            self.bare = False
            self.glass.say("", 0)  # "Controls hidden" is no longer true
            self.toolbar.show()
            self.nav.refresh()
            return
        self.bare = True
        self.toolbar.hide()
        self.bar_seen = time.perf_counter()  # the bar stays a moment, with the button to bring them back
        self.glass.say("Controls hidden. Move the mouse to the bottom and click the eye, or press T, "
                       "to bring them back.")

    def toggle_nav(self):
        self.nav.set_on(not self.nav.on)  # while the controls are hidden, it shows once they are back
        self.settings["navigator"] = self.nav.on
        self._title()

    def arm_zone(self):
        """Zoom to a zone: the next drag on the picture draws it. Again: not after all."""
        if self.zoomable() is None:
            self.show_note("nothing to zoom: open a picture, video or 3D model first")
            return
        self._set_zone(() if self.zone is None else None)

    def pick_zone(self):
        """The buttons' Zoom zone: the toolbar makes room, so that all of the picture can be picked."""
        self.arm_zone()
        if self.zone is not None and not self.toolbar.pinned:
            self.toolbar.hide()
            self.bar_next = 0.0

    def _set_zone(self, zone):
        """Its hint is not a note: the toolbar would come with it and cover a part of the picture."""
        if (zone is None) != (self.zone is None):
            if self.glass is not None:
                self.glass.say("Drag a rectangle around what to zoom to. Esc leaves it." if zone is not None else "", 8.0)
            self.note, self.note_clear = "" if zone is None else "drag a rectangle around what to zoom to", 0.0
        self.zone = zone
        self._title()

    def _end_zone(self):
        zone = self.zone
        self._set_zone(None)
        cw, ch = self.client_size()
        v = self.zoomable()
        if zone and v is not None and min(abs(zone[2] - zone[0]), abs(zone[3] - zone[1])) >= 8:
            part = [min(1.0, max(0.0, v)) for i in (0, 2) for v in self.in_layer(zone[i] / cw, zone[i + 1] / ch)]
            if min(abs(part[2] - part[0]), abs(part[3] - part[1])) < 0.005:
                return  # beside the layer
            self.change_views(lambda v: v.glide(lambda: v.zoom_to(*part, cw / ch, self.opts)))

    # ---- steering a 3D model with the mouse -------------------------------------------------
    # The ways of dairin0d's Mouselook Navigation for Blender, written anew for this viewer: what you grab stays under the
    # mouse, one drag can turn, move, zoom and fly by turns, and Esc takes all of it back.
    def steers(self):
        """Whether a drag on the picture is steering a 3D model now."""
        return self.drag is not None and self.drag[0] in ("turn", "move") and self.active.mode == "model" and \
            self.active.model is not None and not self.active.card_args

    def _steering(self):
        """What the drag does now: turn, move or zoom."""
        if WM_RBUTTONDOWN in self.extra:
            return "move"
        if self.extra:
            return "zoom"
        if not self.flown:  # with those, Shift and Ctrl are for the speed
            if user32.GetKeyState(VK_CONTROL) < 0:
                return "zoom"
            if user32.GetKeyState(core.VK_SHIFT) < 0:
                return "move"
        return "turn" if self.button == WM_LBUTTONDOWN else "move"

    def _take_hold(self, x, y):
        """Remember what is at this place in the window, and how everything is looked at, for Esc."""
        a = self.active
        with self.on(a):
            spot = self._place_seen(x, y)
        self.grip = {"layer": a, "body": a.model.body, "spot": spot or (None, None), "what": None, "pins": {}, "raw": {},
                     "views": [(y.model, {k: getattr(y.model, k) for k in y.model.CAMERA}) for y in self.layers
                               if y.mode == "model" and y.model is not None]}

    def _held_by(self, v):
        """(place, normal) the mouse has hold of, for this view; Nones if it isn't on this one's model."""
        return self.grip["spot"] if self.grip and getattr(v, "body", None) is self.grip["body"] else (None, None)

    def _steer(self, x0, y0, x, y):
        """The mouse went from one place in the window to another, in pixels."""
        if self.grip is None:
            self._take_hold(x0, y0)
        g, what, (cw, ch) = self.grip, self._steering(), self.client_size()
        if what != g["what"]:
            g["what"], g["pins"], g["raw"] = what, {}, {}
        (u0, v0), (u1, v1) = (self.in_layer(px / cw, py / ch) for px, py in ((x0, y0), (x, y)))
        snap = user32.GetKeyState(0x12) < 0

        def go(v):
            opts, (place, normal) = self.opts, self._held_by(v)
            if not hasattr(v, "pin"):  # a panorama or a picture linked to it
                if what == "zoom":
                    v.zoom_by(math.exp(3.0 * (y0 - y) / ch))
                elif what == "turn":
                    v.drag((x - x0) / ch, (y - y0) / ch, cw / ch)
                return
            if what == "zoom":
                v.zoom_at(math.exp(3.0 * (y0 - y) / ch), place, normal, opts)
                return
            pin = None
            if place is not None and (what == "move" or v.around()):
                pin = g["pins"].get(id(v)) or v.hold(place, opts)
            if what == "turn":
                v.yaw, v.pitch = g["raw"].get(id(v), (v.yaw, v.pitch))
                v.drag((x - x0) / ch, (y - y0) / ch, cw / ch, opts)
                g["raw"][id(v)] = v.yaw, v.pitch
                if snap:  # catches at every eighth of a turn
                    v.yaw, v.pitch = (45.0 * round(a / 45.0) for a in (v.yaw, v.pitch))
                if pin:
                    v.pin(place, pin, opts)
            elif pin:
                v.gliding = None
                hw, hh = model_view.window(cw / ch, opts)
                pin = pin[0] + 2.0 * (u1 - u0) * hw / v.dist(), pin[1] - 2.0 * (v1 - v0) * hh / v.dist(), pin[2]
                v.pin(place, pin, opts, True)
            else:
                hw, hh = model_view.window(cw / ch, opts)
                v.move(2.0 * (u1 - u0) * hw, -2.0 * (v1 - v0) * hh, opts)
            g["pins"][id(v)] = pin
        self.change_views(go, turn=what == "turn")
        self.dirty = True

    def fly_step(self, dt):
        """Every frame: the keys held while a mouse button is down on a 3D model."""
        if self.drag is None or not self.steers():
            if self.grip is not None and self.drag is None:
                self._let_go()
            return
        way = [sum(vk in self.flown for vk in FLY[k + 1]) - sum(vk in self.flown for vk in FLY[k]) for k in (0, 2, 4)]
        way = [min(1, max(-1, w)) for w in way]
        if not any(way):
            return
        if self.grip is None:
            self._take_hold(*self.drag[1:3])
        self.drag[3] = True  # not a tap any more
        fast = user32.GetKeyState(core.VK_SHIFT) < 0, user32.GetKeyState(VK_CONTROL) < 0
        secs = min(dt, 0.1) * self.fly_speed * 4.0 ** (fast[0] - fast[1])
        self.change_views(lambda v: v.fly(*way, secs, *self._held_by(v), self.opts) if hasattr(v, "fly") else None)
        self.grip["pins"] = {}
        self.dirty = True

    def _let_go(self):
        if self.flown:
            self.fly_free = time.perf_counter() + 0.6  # let go of the mouse a little before the keys
        self.grip = None
        self.extra.clear()

    def _steer_back(self):
        """Esc while the button is down: everything as it was before the drag."""
        if self.grip is not None:
            for v, was in self.grip["views"]:
                v.__dict__.update(was)
            for y in self.layers:
                y.dirty = y.dirty or y.mode == "model"
        self.drag = ["done", 0, 0, True]  # until the button is up
        self._let_go()
        self.flown.add(core.VK_ESCAPE)  # until it is up it does nothing else, such as quit

    def _fly_key(self, vk):
        """True if the key is for the drag, and not what it does otherwise."""
        if self.steers():
            if vk == core.VK_ESCAPE:
                self._steer_back()
                return True
            if vk in FLY_KEYS:
                self.flown.add(vk)
                return True
        return vk in self.flown or vk in FLY_KEYS and time.perf_counter() < self.fly_free

    def _wheel_model(self, factor, x, y):
        """The wheel over a 3D model: to what is under the mouse."""
        m, now, s = self.active.model, time.perf_counter(), self.wheel_spot
        seen = lambda: (id(m), m.yaw, m.pitch, m.roll, m.zoom, m.away, tuple(m.pivot))
        if s is None or now - s[2] > 0.8 or max(abs(x - s[0]), abs(y - s[1])) > 3 or s[3] != seen():
            with self.on(self.active):
                s = (x, y, now, None, *(self._place_seen(x, y) or (None, None)))
        ahead = [False]

        def go(v):
            if not hasattr(v, "zoom_at"):
                v.zoom_by(factor)
                return
            on = getattr(v, "body", None) is m.body
            more = v.zoom_at(factor, *(s[4:] if on else (None, None)), self.opts)
            if v is m:
                ahead[0] = more
        self.change_views(go)
        self.wheel_spot = (x, y, now, seen(), *s[4:]) if ahead[0] else None
        if self.grip is not None:
            self.grip["pins"] = {}
        self._title()

    def _cross(self):
        """While a model is steered from outside, the place it turns around or that is held: as Go to's ring."""
        if self.grip is None or not self.steers() or not self.drag[3] or self.active is not self.grip["layer"]:
            return False
        m, (place, normal) = self.active.model, self.grip["spot"]
        if m.inside:
            return False
        if self.grip["what"] == "turn" and not m.around():
            place, normal = m.pivot, m.rotation()[2]
        if place is None:
            place, normal = m.pivot, m.rotation()[2]
        if self.guide is None or self.guide[2] or not (np.array_equal(self.guide[1][1], place) and
                                                       np.array_equal(self.guide[1][2], normal)):
            self._set_guide([self.active, (place, place, normal), False])
        return True

    # ---- Go to: click a place in a 3D model (C) -----------------------------------------------
    def arm_goto(self):
        """From now on a click on a 3D model goes there. Again: not any more."""
        if not self.going and (self.mode != "model" or self.model is None):
            self.show_note("Go to is for 3D models")
            return
        self.going = not self.going
        self._set_zone(None)
        self.guide_key = None
        if self.glass is not None:
            self.glass.say("Click a place to go there. Dragging still turns the view. Esc ends it." if self.going else "", 8.0)
        self.nav.poke()
        self._title()

    def goes(self):
        """Whether a click goes to a place now."""
        return self.going and self.zone is None and self.active.mode == "model" and self.active.model is not None and \
            not self.active.card_args

    def _place_seen(self, x, y):
        """The surface of the current layer's model at a place in the window, in pixels: (place, normal) or None."""
        one, (cw, ch) = self.cur, self.client_size()
        u, v = one.place_at(x / cw, y / ch, cw / ch)
        if not (0.0 <= u <= 1.0 and 0.0 <= v <= 1.0):
            return None
        m = one.model
        eyes = [(0.0, 0.0, m.dist())] if self.flat else m.eyes(one.scene_eyes, cw / ch, one.opts)
        views = [o.model for o in self.layers if o.grounded and o.visible and o.model is not None] if one.grounded else [m]
        return self.model_renderer().pick(m, views, u, v, np.mean(eyes, 0), cw / ch, one.opts, self.world if one.grounded else None)

    def _floor_below(self):
        """The current layer's: how far below your eyes the floor is; None from outside, or if there is none."""
        m = self.cur.model
        if not m.inside:
            return None
        key = id(m.model), m.up, tuple(m.pivot)
        if key != self.floor_key:
            self.floor = self.model_renderer().floor_below(m, self._aspect(), self.cur.opts)
            self.floor_key = key
        return self.floor

    def _way_to(self, spot):
        """From where you are to that place, as the line shows it: from your feet, or from what is in the middle of the picture."""
        m = self.cur.model
        if m.inside:
            up = m.upright()[1]
            below = max(float((m.pivot - spot[0]) @ up), 0.05 * m.body.radius)
            return (m.pivot - up * (self._floor_below() or below), *spot)
        cw, ch = self.client_size()
        px, py = self.cur.point(0.5, 0.5, cw / ch)[:2]
        mid = self._place_seen(px * cw, py * ch)
        return (m.pivot.copy() if mid is None else mid[0], *spot)

    def _set_guide(self, guide):
        if guide is None and self.guide is None:
            return
        self.guide = guide
        for y in self.layers:
            if y.mode == "model":
                y.dirty = True

    def go_to(self, x, y):
        """Go to what is at this place in the window."""
        with self.on(self.active):
            spot = self._place_seen(x, y)
            way = self._way_to(spot) if spot is not None else None
        if spot is None:
            self.glass.say("Nothing there to go to: click on the model.", 3.0)  # a note would bring the toolbar over it
            return
        a = self.active.model

        def go(v):
            if not hasattr(v, "go_to"):
                return  # a picture linked to it
            there = spot if v is a or v.body is a.body else self._place_seen(x, y)
            if there is not None:
                drop = self._floor_below()
                v.glide(lambda: v.go_to(*there, drop, self.cur.opts), model_view.TRAVEL)
        self.change_views(go)
        if a.gliding:  # not if the layer is locked
            self._set_guide([self.active, way, True])

    def _mouse_in_picture(self):
        """Where the mouse is over the picture itself, in pixels, or None."""
        p = wt.POINT()
        user32.GetCursorPos(ctypes.byref(p))
        if waiting._u.WindowFromPoint(p) != self.hwnd:
            return None
        user32.ScreenToClient(self.hwnd, ctypes.byref(p))
        cw, ch = self.client_size()
        return (p.x, p.y) if 0 <= p.x < cw and 0 <= p.y < ch else None

    def goto_step(self):
        """Every frame: the line follows the mouse, and stays while you are on the way."""
        if self._cross():
            self.guide_key = None
            return
        if self.guide is not None and self.guide[2]:
            y = self.guide[0]
            if y is self.active and y.mode == "model" and y.model is not None and y.model.gliding:
                return
            self._set_guide(None)
            self.guide_key = None
        at = self._mouse_in_picture() if self.goes() and not (self.drag and self.drag[3]) else None
        if at is None:
            self._set_guide(None)
            self.guide_key = None
            return
        y = self.active
        m = y.model
        key = at, y.id, id(m.model), m.up, m.inside, m.camera(), m.model.posed, self.client_size(), y.frame(), self.flat, self.ground_key
        if key == self.guide_key:
            return
        self.guide_key = key
        with self.on(y):
            spot = self._place_seen(*at)
            self._set_guide(None if spot is None else [y, self._way_to(spot), False])

    def draw_over(self, w, h):
        """The rectangle of a zone being drawn."""
        if not self.zone:
            return
        GL = core.GL
        x0, x1 = sorted((self.zone[0], self.zone[2]))
        y0, y1 = sorted((h - self.zone[1], h - self.zone[3]))
        t = max(2, int(round(2 * self.toolbar.scale())))
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, 0)
        GL.glColorMask(True, True, True, True)
        GL.glEnable(GL.GL_SCISSOR_TEST)
        for grow, col in ((t // 2, (0.0, 0.0, 0.0)), (0, (1.0, 1.0, 1.0))):  # a dark edge shows it on a bright picture
            GL.glClearColor(*col, 1.0)
            for a, b, c, d in ((x0, y0, x1, y0), (x0, y1, x1, y1), (x0, y0, x0, y1), (x1, y0, x1, y1)):
                GL.glScissor(a - t // 2 - grow, b - t // 2 - grow, c - a + t + 2 * grow, d - b + t + 2 * grow)
                GL.glClear(GL.GL_COLOR_BUFFER_BIT)
        GL.glClearColor(0.0, 0.0, 0.0, 0.0)
        GL.glDisable(GL.GL_SCISSOR_TEST)

    def _model_key(self, vk, ctrl):
        """The keys that work differently for a 3D model. True if this was one."""
        m, shift = self.model, user32.GetKeyState(core.VK_SHIFT) < 0
        if m is None or ctrl:
            return False
        if vk == core.VK_SPACE and not self.slideshow:
            if self.animated() and not shift:  # Space plays the animation, Shift+Space turns it round
                m.playing = not m.playing
            else:
                self.spin = not self.spin
        elif vk in (core.VK_OEM_4, core.VK_OEM_6) and self.animated() and not m.model.points:
            m.next_clip(1 if vk == core.VK_OEM_6 else -1)
            self.show_note("animation: " + m.clip_name())
        elif vk in (core.VK_OEM_COMMA, core.VK_OEM_PERIOD) and self.animated():  # a frame at a time, paused
            m.step(-1 if vk == core.VK_OEM_COMMA else 1)
        elif vk == core.VK_HOME:
            self.reset_model()
        elif vk == ord("X"):
            self.toggle_nav()
        elif vk == ord("Z"):
            self.arm_zone()
        elif vk == core.VK_ESCAPE and self.zone is not None:
            self.arm_zone()
        elif vk == ord("C") or vk == core.VK_ESCAPE and self.going:
            self.arm_goto()
        elif vk in (core.VK_LEFT, core.VK_RIGHT):
            self.turn_views((-1 if vk == core.VK_LEFT else 1) * (45 if shift else 5))
        elif vk in (VK_OEM_PLUS, VK_ADD, VK_OEM_MINUS, VK_SUBTRACT) and not self.slideshow:
            self.zoom_model(1.1 if vk in (VK_OEM_PLUS, VK_ADD) else 1 / 1.1)
        elif vk == ord("U"):
            m.next_up(self._aspect())
        elif vk == ord("G") and not ctrl:
            self.next_ground()
        elif vk == ord("I"):
            self.world.leave(m)
            m.set_inside(not m.inside, self._aspect())
            self.show_note("inside: drag to look around, wheel or W A S D while dragging to walk" if m.inside else "from outside: drag to turn it")
        elif vk in (core.VK_OEM_4, core.VK_OEM_6) and m.model.points:
            m.point_scale = min(8.0, max(0.125, m.point_scale * (1.25 if vk == core.VK_OEM_6 else 0.8)))
        elif vk == ord("L") and shift:
            self.lamp_here()
        elif vk == ord("L"):
            self.panels.toggle_light()
        elif vk == ord("H"):
            self.show_note("layouts are for pictures and videos, not 3D models")
        elif vk not in (ord("0"), core.VK_OEM_COMMA, core.VK_OEM_PERIOD, core.VK_OEM_4, core.VK_OEM_6):
            return False
        self.dirty = True
        self._title()
        return True

    # ---- plugins (J, W) -------------------------------------------------------------------
    def plugins_window(self):
        self.panels.toggle_plugins()

    def set_plugins(self, on):
        """W: all plugins off, or those that are on again."""
        self.plugins.s["on"] = on
        names = ", ".join(p.name for p in self.plugins.plugins if self.plugins.enabled(p))
        self.show_note(("plugins on: %s" % names if names else "no plugin is turned on: press J") if on else "without plugins")
        self.plugins_changed()

    def ai_search_plugin(self):
        """The Ollama chat plugin, while it is turned on; else None."""
        mgr = self.plugins
        if not mgr.on:
            return None
        return next((p for p in mgr.plugins if p.id == AI_SEARCH_PLUGIN and mgr.enabled(p)), None)

    def ai_search(self):
        """The AI search button: the Ollama chat window, or that window to the front when it is open already."""
        p = self.ai_search_plugin()
        if p is None:
            self.show_note("AI search: turn on the Ollama chat plugin first (J)")
            return
        if p.busy:
            hwnd = user32.FindWindowW(None, AI_SEARCH_TITLE)
            if hwnd:
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                user32.SetForegroundWindow(hwnd)
                return
        self.plugin_action(p, "chat")

    def plugin_action(self, p, key):
        """One of a plugin's actions on the picture on screen, as F12 copies it. The plugin may show a window of its own
        and take its time: the viewer goes on meanwhile, and opens the files it gives back.
        None when it started; else why it didn't, which is also shown."""
        a = next((a for a in p.manifest["actions"] if a["key"] == key), {"label": key, "picture": True})
        label = a["label"].rstrip(".…")
        if p.busy:
            why = "%s is still at work: finish it in its own window first" % p.name
            self.show_note(why)
            return why
        shown = (self.path or self.live) and not self.card_args and self.frames and self.mode != "model"
        if not shown and a.get("picture", True):
            why = "%s: open a picture or video first" % label
            self.show_note(why)
            return why
        src = opts = None
        if shown:
            src, opts = self.view_source("2d")
            opts["pad169"] = False
        mgr = self.plugins
        info = {"eye": "mono", "video": self.video is not None, "stream": 0, "frame": 0, "action": key,
                "path": "" if self.stacked() else self.path or self.live or "", "window": int(self.hwnd or 0),
                "colors": {k: v for k, v in vars(theme.Colors(self.theme)).items() if isinstance(v, str)}}
        params, python = mgr.params(p), mgr.python(p)
        p.busy = True  # before the thread starts: a second press is too soon
        self.show_note("%s: starting %s…" % (label, p.name), 4)

        def work():
            try:
                rgb = None if src is None else np.ascontiguousarray(convert.render("2d", src, opts, None)[0][1])
                result = p.act(key, rgb, params, info, python,
                               lambda item: self.inbox.put({"cmd": "plugin_show", "plugin": p, "label": label, "item": item}))
                self.inbox.put({"cmd": "plugin_done", "plugin": p, "label": label, "result": result})
            except Exception as e:
                traceback.print_exc()
                p.busy = False
                self.inbox.put({"cmd": "plugin_note", "text": "%s (%s) failed: %s" % (label, p.name, e), "plugin": p})
        threading.Thread(target=work, daemon=True).start()
        return None

    def plugin_done(self, p, label, result):
        """What an action gave back: settings to keep, files to open, and a few words."""
        if self.panels and self.panels.plugins is not None:
            self.panels.plugins.finished(p, label, result)
        if not result:
            return
        mgr = self.plugins
        kinds = {q["key"]: q for q in p.manifest["params"]}
        changed = False
        for k, v in result.get("params", {}).items():
            if k in kinds and v != mgr.params(p)[k]:
                mgr.item(p).setdefault("params", {})[k] = plugin_host.clean(kinds[k], v, kinds[k]["default"])
                changed = True
        if changed:
            self.save_state()
            if self.panels and self.panels.plugins is not None and self.panels.plugins.cur is p:
                self.panels.plugins.forget()
                self.panels.plugins.details()
        self.plugin_open(label, result)

    def plugin_open(self, label, result):
        """Open what a plugin's action gave back, or asked for with ctx.show while at work: files, and web links (pictures,
        videos, YouTube), as new layers or in place of what is on screen."""
        items = [f if download.is_url(f) else os.path.abspath(f) for f in result.get("open", [])
                 if download.is_url(f) or os.path.exists(f)]
        if result.get("open") and not items:
            self.show_note("%s: the files it made are not there" % label)
        elif items:
            if result.get("layers", True):
                self.open_layers(items)
            else:
                self.open_address(items[0])
                if items[1:]:
                    self.open_layers(items[1:])
        if result.get("note"):
            self.show_note(result["note"], 8)

    def plugins_changed(self):
        """Another plugin, order or setting: show the picture with it."""
        self.save_state()
        if self.panels:
            self.panels.plugins_refresh()
        for y in self.each():
            if self.mode == "model" or self.card_args or not (self.path or self.live):
                pass
            elif self.video is None:
                self.reload()
            elif not (self.playing and y.visible) and not getattr(self.video, "live", False):
                self.seek_to(self.video.shown)  # the same frame again; while it plays, the next ones have it
        self._title()

    def _frames(self, frame_fn, layout, path=""):
        """A video's or stream's frame_fn with the plugins in it. None: the two halves of a frame."""
        return plugin_host.Frames(self.plugins.chain(video=True, path=path), layout, frame_fn or live.split_fn(layout))

    def _still_chain(self, token, path):
        return self.plugins.chain(path=path, status=lambda text: self._status(token, text),
                                  stop=lambda: not any(y.load_token == token for y in list(self.layers)))

    # ---- panoramas ------------------------------------------------------------------------
    def _pano_id(self, path=None):
        path = path or self.path
        return os.path.normcase(os.path.abspath(path)) if path and not webvideo.is_page(path) and \
            not live.is_source(path) else path or self.live

    def set_pano_kind(self, kind):
        """What the file on screen holds, whatever was found (Y)."""
        key = self._pano_id()
        self.pano_kinds.pop(key, None)
        if kind != "auto":
            self.pano_kinds[key] = kind
            while len(self.pano_kinds) > 500:  # the oldest go first
                self.pano_kinds.pop(next(iter(self.pano_kinds)))
        self.settings["panoramas"] = self.pano_kinds
        self.reload()

    def pano_menu(self, anchor=None):
        """Y: a menu of the ways a file can hold a panorama, the one in use ticked."""
        if self.refuse():
            return
        if not (self.path or self.live) or self.mode == "model":
            self.show_note("panorama formats are for pictures and videos")
            return
        keys = list(pano.KINDS)
        now = self.pano_kinds.get(self._pano_id(), "auto")
        menu = user32.CreatePopupMenu()
        for i, k in enumerate(keys):
            text = pano.KINDS[k]
            if k == "auto" and now == "auto" and not self.card_args:
                text += " (%s)" % (self.pano.source.name() if self.pano is not None else "not a panorama")
            user32.AppendMenuW(menu, MF_STRING | (MF_CHECKED if k == now else 0), i + 1, text)
            if k == "off":
                user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        if anchor is None:
            o = wt.POINT(0, 0)
            user32.ClientToScreen(self.hwnd, ctypes.byref(o))
            anchor = (o.x + int(40 * self.toolbar.scale()), o.y + int(40 * self.toolbar.scale()))
        user32.SetForegroundWindow(self.hwnd)  # or the menu does not close when you tap elsewhere
        user32.SetTimer(self.hwnd, 1, 15, None)  # the menu runs its own message loop: keep weaving
        try:
            pick = user32.TrackPopupMenu(menu, TPM_RETURNCMD | TPM_NONOTIFY, int(anchor[0]), int(anchor[1]),
                                         0, self.hwnd, None)
        finally:
            user32.KillTimer(self.hwnd, 1)
            user32.DestroyMenu(menu)
            user32.PostMessageW(self.hwnd, 0, 0, 0)  # WM_NULL, as TrackPopupMenu asks
        if 1 <= pick <= len(keys) and keys[pick - 1] != now:
            self.set_pano_kind(keys[pick - 1])

    def next_proj(self):
        """V: the next way to draw the panorama."""
        if self.refuse():
            return
        if self.pano is None:
            self.show_note("views are for panoramas: press Y if this is one")
            return
        self._set_zone(None)
        self.pano_proj = pano.VIEWS[(pano.VIEWS.index(self.pano.proj) + 1) % len(pano.VIEWS)]
        self.pano.set_proj(self.pano_proj, self._aspect())
        self.nav.poke()
        self.dirty = True
        self._title()

    def _pano_key(self, vk, ctrl):
        """The keys that work differently for a panorama. True if this was one."""
        v, shift = self.pano, user32.GetKeyState(core.VK_SHIFT) < 0
        if ctrl:
            return False
        if vk == core.VK_SPACE and self.video is None and not self.slideshow:
            self.spin = not self.spin
        elif vk == core.VK_HOME and self.video is None:
            self.reset_model()
        elif vk == ord("X"):
            self.toggle_nav()
        elif vk == ord("Z") or vk == core.VK_ESCAPE and self.zone is not None:
            self.arm_zone()
        elif vk in (core.VK_LEFT, core.VK_RIGHT):
            self.turn_views((-1 if vk == core.VK_LEFT else 1) * (45 if shift else 5))
        elif vk in (VK_OEM_PLUS, VK_ADD, VK_OEM_MINUS, VK_SUBTRACT) and not self.slideshow:
            self.zoom_model(1.1 if vk in (VK_OEM_PLUS, VK_ADD) else 1 / 1.1)
        elif vk in (core.VK_OEM_4, core.VK_OEM_6) and v.can_widen() and self.video is None:
            v.widen(1.05 if vk == core.VK_OEM_6 else 1 / 1.05)
        else:
            return False
        self.dirty = True
        self._title()
        return True

    def _pano_still(self, token, path, choice):
        """(the message for a panorama picture or None, its picture if it was read on the way)."""
        kind, tags, rgb = self.pano_kinds.get(self._pano_id(path), "auto"), {}, None
        if kind == "off":
            return None, None
        faces = pano.find_faces(path) if kind in ("auto", "cube") else None
        if faces:
            self._status(token, "joining the cube's faces\u2026")
            kind, rgb, choice = "cube", pano.join_faces(faces), "2d" if choice == "auto" else choice
        else:
            partner = media.find_partner(path) if choice == "auto" else None
            if path.lower().endswith(".mpo") and kind == "auto" and choice == "auto":
                return None, None
            if partner is None:
                rgb = media.read_image(path)
            if kind == "auto":
                kind, tags = pano.detect_photo(*((path, rgb) if partner is None else
                                                 (partner[1], media.read_image(partner[1]))))
            else:
                tags = pano.photo_tags(path)
        if kind is None:
            return None, rgb
        return pano.load_still(path, kind, tags, rgb, choice, self.depth_estimator,
                               lambda text: self._status(token, text), self.max_tex,
                               self._still_chain(token, path)), rgb

    def _pano_video(self, token, key, name, frame, choice, found=(None, None)):
        """The part of the message that makes a video a panorama, or None. frame: one of its pictures (RGB)."""
        kind, lay = self.pano_kinds.get(key, "auto"), None
        if kind == "off":
            return None
        if kind == "auto":
            kind, lay = found
            if kind is None:
                return None
        h, w = frame.shape[:2]
        lay = choice if choice != "auto" else lay or pano.eye_layout(kind, w, h, name)
        source = pano.make_source(kind, w, h, lay)
        msg = dict(pano=source, layout="sbs" if lay == "2d" else lay, par=(1.0, 1.0), resolved=(lay, False),
                   mode="depth" if lay in ("2d", "depth") else "stereo")
        if lay == "2d":
            self._status(token, "starting AI depth\u2026")
            est = self.depth_estimator()
            msg["frame_fn"] = pano.VideoFrames(source, est)
            msg["device"] = est.device
        return msg

    def _model_mouse(self, msg, wp, lp):
        """Dragging a 3D model, or looking around in a panorama: the left button (or a finger) turns it, the right
        or middle one, or Shift with the left, moves it. True when the message needs nothing more."""
        x, y = ctypes.c_short(lp & 0xFFFF).value, ctypes.c_short(lp >> 16 & 0xFFFF).value
        if self.steers() or self.drag is not None and self.drag[0] == "done":
            if msg in DOWN_OF.values():  # another button too: it moves or zooms while that is down
                if msg != self.button:
                    self.extra.add(msg)
                return True
            if msg in DOWN_OF and DOWN_OF[msg] != self.button:
                self.extra.discard(DOWN_OF[msg])
                return True
        if msg in (WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MBUTTONDOWN):
            alt = user32.GetKeyState(0x12) < 0
            if self.drag is None:
                self.button, self.grip = msg, None
                self.extra.clear()
                self.flown.clear()
            if self.drag is None and msg == WM_LBUTTONDOWN and self.zone is None and not alt and self.on_lamp(x, y):
                self.drag = ["lamp", x, y, False]
                user32.SetCapture(self.hwnd)
                return False
            if self.drag is None and self.zone is None and (len(self.layers) > 1 or self.active.moved() or alt):
                cw, ch = self.client_size()
                if not self.covers(self.active, x / cw, y / ch):  # beside the one picked: the one you touch
                    y_ = next((y_ for y_ in reversed(self.layers) if y_.visible and self.covers(y_, x / cw, y / ch)), None)
                    if y_ is not None:
                        self.select_layer(y_)
                if alt and msg != WM_LBUTTONDOWN and not self.active.blank() and not self.active.card_args:
                    self.drag = ["lift" if msg == WM_RBUTTONDOWN else "wind", x, y, False]
                    self.wind = x, y
                    self.lifted = 0.0
                    self.grab_layer()
                    user32.SetCapture(self.hwnd)
                    return False
                if msg == WM_LBUTTONDOWN and not self.active.blank() and not self.active.card_args and \
                        (alt or self.turnable() is None and not self.look.on()) and \
                        self.covers(self.active, x / cw, y / ch):  # Alt: also what is turned or panned without it
                    self.drag = ["layer", x, y, False]
                    self.tabs.free = self.grab_layer()
                    user32.SetCapture(self.hwnd)
                    return False
            if self.drag is None and msg == WM_LBUTTONDOWN and self.zone is None and self.active.mode == "model" and \
                    self.active.model is not None and user32.GetKeyState(VK_CONTROL) < 0:
                self.drag = ["lamp" if self.world.light.s["lamp"] and self.lamp_layer() else "light", x, y, False]
                if self.drag[0] == "lamp" and self.lamp_spot() is None:  # out of sight: it comes to the mouse
                    self.lamp_here(x / self.client_size()[0], y / self.client_size()[1])
                user32.SetCapture(self.hwnd)
                return False
            if self.drag is None and (self.turnable() is not None or self.zoomable() is not None and
                                      (self.look.on() or self.zone is not None)):
                move = msg != WM_LBUTTONDOWN or user32.GetKeyState(core.VK_SHIFT) < 0
                self.drag = ["move" if move else "turn" if self.zone is None else "zone", x, y, False]
                if self.drag[0] == "zone":
                    self.zone = (x, y, x, y)
                user32.SetCapture(self.hwnd)
            return False
        if self.drag is None:
            return False
        if msg == WM_CAPTURECHANGED:
            if self.drag[0] == "zone" and self.zone:
                self.zone = ()
            self.drag = None
        elif msg == WM_MOUSEMOVE:
            what, x0, y0, far = self.drag
            if what == "done":
                return True
            if not far and max(abs(x - x0), abs(y - y0)) < 5 * self.toolbar.scale():
                return True  # it may still be a tap
            self.drag = [what, x, y, True]
            if what == "lift":
                self.lifted += (y0 - y) / self.client_size()[1]
                self.lift_layer(self.lifted)
                return True
            if what == "lamp":
                cw, ch = self.client_size()
                self.move_lamp((x - x0) / cw, (y - y0) / ch)
                return True
            if what == "light":  # it goes with the mouse, as if seen from above the ground
                light, ch = self.world.light, self.client_size()[1]
                light.set("side", light.s["side"] + (x - x0) / ch * 200.0)
                light.set("height", light.s["height"] - (y - y0) / ch * 100.0)
                return True
            if what == "wind":
                ch = self.client_size()[1]
                self.turn_layer((x - self.wind[0]) / ch, (y - self.wind[1]) / ch)
                return True
            if what == "layer":
                if self.refuse():
                    self.drag[1:3] = x, y
                    return True
                cw, ch = self.client_size()
                self.tabs.free = self.tabs.free[0] + (x - x0) / cw, self.tabs.free[1] + (y - y0) / ch
                self.place_layer(*self.tabs.free)
                return True
            v = self.zoomable()
            if v is None:
                return True
            if what == "zone":
                if self.zone:
                    self.zone = (*self.zone[:2], x, y)
                return True
            if self.steers():
                self._steer(x0, y0, x, y)
                return True
            cw, ch = self.client_size()
            if v is self.look:
                self.pan_model(x - x0, y - y0)
            elif what == "turn":
                ax, ay = self.in_layer(x / cw, y / ch)
                self.change_views(lambda v: v.drag((x - x0) / ch, (y - y0) / ch, cw / ch, at=((ax - 0.5) * cw / ch, ay - 0.5))
                                  if v is self.pano else v.drag((x - x0) / ch, (y - y0) / ch, cw / ch, self.opts), turn=True)
            else:
                self.pan_model(x - x0, y - y0)
            self.dirty = True
            return True
        elif msg in (WM_LBUTTONUP, WM_RBUTTONUP, WM_MBUTTONUP):
            (what, _, _, far), self.drag = self.drag, None
            user32.ReleaseCapture()
            self._let_go()
            if what == "zone":
                self._end_zone()
                return True
            if what == "turn" and not far and self.goes():
                self.go_to(x, y)
                return True
            return far  # a tap goes on to show or hide the toolbar
        return False

    def model_failed(self, e):
        super().model_failed(e)
        self.resolved, self.status = ("", False), ""
        self.show_card("Can't show this 3D model", str(e))
        self._title()

    def view_source(self, fmt, height=2160):
        """What is on screen, as convert.render takes it, and the settings to render it with."""
        o = self.opts
        if self.stacked():  # all layers, with their 3D settings in them
            return self.clean_pair(height), convert.default_opts(ref_w=self.eye_w)
        opts = convert.default_opts(**{k: o[k] for k in ("depth_strength", "depth_focus", "swap", "convergence")})
        opts["ref_w"] = self.eye_w
        if self.mode == "model":  # drawn now, as it is turned; formats with one picture or a depth map get those
            opts["convergence"] = 0
            return self.model_frame(depth=fmt in (None, "2d", "rgbd", "depthmap")), opts
        if self.pano is not None:  # what is seen of it now
            if self.mode == "stereo" and not self.pano.round():
                opts["convergence"] -= pano.STEREO_BACK * self.eye_w
            return self.pano_frame(height), opts
        frame = self.frames[self.frame_i % len(self.frames)]
        if self.look.on() and fmt is not None:  # the part that is seen
            frame, k = self.look.cut(frame, self.mode == "stereo")
            opts["depth_strength"] *= k
        return {"frames": [frame], "mode": self.mode, "par": tuple(o["par"])}, opts

    def clean_pair(self, height):
        """The picture as it is, without the lamp's sign and the line of Go to."""
        if not self.lamp_shown() and self.guide is None:
            return self.screen_pair(height)
        self.no_lamp = True
        try:
            self.ground_step()
            with self.on(self.active):
                self.draw_picture()
            return self.screen_pair(height)
        finally:
            self.no_lamp = False

    def toggle_flat(self):
        self.flat = not self.flat
        self.dirty = True
        self.scene_eyes = None
        self.show_note("2D: the picture shows flat" if self.flat else "3D")

    def set_model(self, view):
        if view is not self.model and self.cur is self.active:
            self._set_zone(None)
            if self.nav is not None:
                self.nav.poke()
        super().set_model(view)

    def _title(self):
        with self.on(self.active):
            super()._title()
        if getattr(self, "toolbar", None):
            self.toolbar.refresh()

    def set_fullscreen(self, fullscreen):
        super().set_fullscreen(fullscreen)
        if getattr(self, "toolbar", None):
            self.toolbar.refresh()

    def apply_theme(self):
        """Title bar and on-screen cards follow Windows' app mode (Settings > Personalization > Colors)."""
        self.theme = theme.now()
        theme.native(self.theme)
        theme.title_bar(self.hwnd, self.theme)
        # repaint the frame now, not on the next activation
        user32.SetWindowPos(self.hwnd, None, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0020)
        if self.card_args:
            self.show_card(*self.card_args)
        if self.toolbar:
            self.toolbar.refresh()

    def _proc(self, hwnd, msg, wp, lp):
        if msg == WM_SETTINGCHANGE and lp and ctypes.wstring_at(lp) == "ImmersiveColorSet":
            if self.theme != theme.now():
                self.apply_theme()
            return 0
        if msg == 0x0006 and wp & 0xFFFF and getattr(self, "on_top", False):  # WM_ACTIVATE: on top again after the help
            self._apply_on_top()
        if msg == weblink.WM_COPYDATA:  # a leiasr:// link from the browser, passed on by a second start
            item = weblink.received(lp) if lp else None
            if item:
                self.inbox.put(dict(item, cmd="web"))
                return 1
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
            if len(self.layers) < layers.MAX and user32.GetKeyState(VK_CONTROL) < 0:
                self.open_layers(paths)  # with Ctrl: on top of what is there
                return 0
            path = next((p for p in paths if opens(p)), None) or first_in_folders(paths)
            if path:
                self.open(path)
            elif paths:
                self.show_card("Can't open that file", os.path.basename(paths[0]) +
                               " is not a picture, video or 3D model this viewer knows.")
            return 0
        if self.nav is not None and msg in (WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MBUTTONDOWN, WM_MOUSEMOVE, 0x020A):
            if msg != WM_MOUSEMOVE or lp != self.mouse_at:  # Windows also sends moves when nothing moved
                self.nav.poke()
            if msg == WM_MOUSEMOVE:
                self.mouse_at = lp
        if msg == toolbar.WM_SETCURSOR and self.glass is not None and self.glass.instead and (lp & 0xFFFF) == 1:
            user32.SetCursor(None)  # the hourglass is there instead
            return 1
        if msg == toolbar.WM_SETCURSOR and self.zone is not None and (lp & 0xFFFF) == 1:  # HTCLIENT
            user32.SetCursor(user32.LoadCursorW(None, ctypes.c_void_p(32515)))  # IDC_CROSS
            return 1
        if msg == toolbar.WM_SETCURSOR and (lp & 0xFFFF) == 1 and self.goes():
            user32.SetCursor(user32.LoadCursorW(None, ctypes.c_void_p(32515)))
            return 1
        if msg == WM_LBUTTONDBLCLK and self.goes():
            msg = WM_LBUTTONDOWN  # two places clicked quickly, not full screen
        if msg == 0x0101:  # WM_KEYUP
            self.flown.discard(wp)
        if self.active.mode == "model" and (msg in (0x0206, 0x0209) or msg == WM_LBUTTONDBLCLK and self.steers()):
            msg -= 2  # the second of two quick presses is a press like any other
        if msg in (WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MBUTTONDOWN, WM_MOUSEMOVE, WM_LBUTTONUP, WM_RBUTTONUP,
                   WM_MBUTTONUP, WM_CAPTURECHANGED) and self._model_mouse(msg, wp, lp):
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
            if self.bare:  # the controls stay hidden: the bottom bar comes, with the button that brings them back
                self.bar_seen, self.bar_next = time.perf_counter(), 0.0
            else:
                self.toolbar.toggle()
            return 0
        if msg == WM_MOUSEMOVE and self.toolbar:  # only the bottom edge answers the mouse: it brings the bottom bar
            y = ctypes.c_short(lp >> 16 & 0xFFFF).value
            edge = max(48 * self.toolbar.scale(), self.client_size()[1] * 0.06)
            if self.zone is None and y > self.client_size()[1] - edge:
                self.bar_seen = time.perf_counter()
        if msg in (core.WM_SIZE, WM_MOVE, core.WM_EXITSIZEMOVE) and self.toolbar:
            if msg == core.WM_SIZE and wp == 1:  # minimized
                self.toolbar.hide()
            else:
                self.toolbar.refresh()
                self.nav.refresh()
                self.tabs.tick(time.perf_counter())
        if msg == 0x020A:  # WM_MOUSEWHEEL
            delta = ctypes.c_short(wp >> 16 & 0xFFFF).value
            if user32.GetKeyState(0x12) < 0:  # with Alt: along the third axis; with Ctrl too: the size
                if not self.active.blank() and not self.active.card_args and wp & 0x0008:
                    self.size_layer(1.1 ** (delta / 120.0))
                elif not self.active.blank() and not self.active.card_args:
                    self.grab_layer()
                    self.lift_layer(0.04 * delta / 120.0)
                return 0
            p = wt.POINT(ctypes.c_short(lp & 0xFFFF).value, ctypes.c_short(lp >> 16 & 0xFFFF).value)
            user32.ScreenToClient(self.hwnd, ctypes.byref(p))
            if self.on_lamp(p.x, p.y) or self.world.light.s["lamp"] and user32.GetKeyState(VK_CONTROL) < 0 and \
                    self.active.mode == "model" and self.lamp_spot():
                self.push_lamp(1.1 ** (delta / 120.0))
                return 0
            if self.steers() and self.flown:  # as you fly, the wheel is the speed
                self.fly_speed = min(8.0, max(0.125, self.fly_speed * 1.25 ** (delta / 120.0)))
                self.glass.say("Speed \u00d7%.2g" % self.fly_speed, 1.5)
            elif self.active.mode == "model" and self.active.model is not None and not self.active.card_args:
                self._wheel_model(1.15 ** (delta / 120.0), p.x, p.y)
            elif self.turnable() is not None:
                self.zoom_model(1.15 ** (delta / 120.0))
            elif self.zoomable() is not None and (self.look.on() or wp & 0x0008):  # with Ctrl; a pinch comes so too
                p = wt.POINT(ctypes.c_short(lp & 0xFFFF).value, ctypes.c_short(lp >> 16 & 0xFFFF).value)
                user32.ScreenToClient(self.hwnd, ctypes.byref(p))
                cw, ch = self.client_size()
                self.zoom_model(1.15 ** (delta / 120.0), self.in_layer(p.x / cw, p.y / ch))
                self.wheel_free = time.perf_counter() + 0.7
            elif time.perf_counter() < self.wheel_free:
                self.wheel_free = time.perf_counter() + 0.7  # still the same turn of the wheel that zoomed out
            else:
                self.step_file(-1 if delta > 0 else 1)
            return 0
        return super()._proc(hwnd, msg, wp, lp)

    def _key(self, vk):
        if self._fly_key(vk):
            return
        ctrl = user32.GetKeyState(VK_CONTROL) < 0
        if ctrl and vk == ord("S"):
            self.save_scene()
            return
        if ctrl and vk == ord("N"):
            self.clear_canvas()
            return
        if ctrl and vk in (ord("Z"), ord("Y")):
            self.undo(vk == ord("Z") and user32.GetKeyState(core.VK_SHIFT) >= 0)
            return
        sizes = self.mode == "model" or self.pano is not None and self.video is None
        if not ctrl and (vk in (ord("L"), ord("H")) and self.mode != "model" or self.mode == "model" and vk in (ord("U"), ord("I")) or
                         sizes and vk in (core.VK_OEM_4, core.VK_OEM_6)) and self.refuse():
            return
        if self.mode == "model" and self._model_key(vk, ctrl):
            return
        if self.mode != "model" and self.turnable() is not None and self._pano_key(vk, ctrl):
            return
        if self.zoomable() is self.look and self._look_key(vk, ctrl):
            return
        if vk == ord("O"):
            self.open_dialog()
        elif vk == ord("0") and not ctrl and self.active.linked:
            if not self.refuse():
                for y in self.together():
                    y.put("convergence", 0)
                self.mark = None
                self._title()
        elif vk == ord("N") or (vk == core.VK_RIGHT and ctrl):
            self.step_file(1)
        elif vk == ord("P") or (vk == core.VK_LEFT and ctrl):
            self.step_file(-1)
        elif vk == ord("L") and ctrl:
            self.panels.toggle_playlist()
        elif vk == ord("U") and ctrl:
            self.open_url_dialog()
        elif vk == 0x2D:  # Insert
            if self.live:
                self.show_note("a camera, stream or online video can't go in the play list")
            else:
                self.add_to_playlist([self.path] if self.path else [])
        elif vk == ord("R") and not ctrl:
            self.toggle_record()
        elif vk == ord("L"):
            i = media.LAYOUTS.index(self.layout_choice)
            self.layout_choice = media.LAYOUTS[(i + 1) % len(media.LAYOUTS)]
            self.reload()
        elif vk == ord("H") and ctrl:
            self.history_menu(self._history_anchor())
        elif vk == ord("A"):
            self.set_on_top(not self.on_top)
        elif vk == ord("J") and not ctrl:
            self.plugins_window()
        elif vk == VK_F7:
            self.panels.toggle_layers()
        elif vk == VK_TAB and not ctrl:
            self.next_layer()
        elif vk == ord("W") and not ctrl:
            self.set_plugins(not self.plugins.on)
        elif vk == ord("D"):
            self.toggle_depth_model()
        elif vk == ord("G"):
            self.toggle_scene()
        elif vk == ord("3"):
            self.toggle_flat()
        elif vk == ord("K"):
            self.opts["lookaround"] = not self.opts["lookaround"]
            self.show_note("look-around %s" % ("on: move your head to look around" if self.opts["lookaround"]
                                               else "off: the scene stays put"))
            self.dirty = True
        elif vk == ord("H"):
            self.format_choice = FORMATS[(FORMATS.index(self.format_choice) + 1) % len(FORMATS)]
            self.settings["format"] = self.format_choice
            self.reload()
        elif vk == ord("T"):
            if self.bare:  # as the bottom bar's eye: the controls come back
                self.hide_controls()
            else:
                self.toolbar.toggle()
        elif vk == ord("E"):
            self.export_dialog()
        elif vk == ord("B"):
            self.open_batch()
        elif vk == ord("C") and ctrl:
            self.copy_menu()
        elif vk == ord("V") and ctrl:
            self.paste()
        elif vk == ord("V"):
            self.next_proj()
        elif vk == ord("Y") and not ctrl:
            self.pano_menu()
        elif vk == VK_F5:
            self.set_slideshow(not self.slideshow)
        elif vk == VK_F12:
            self.snapshot()
        elif vk in (VK_OEM_PLUS, VK_ADD, VK_OEM_MINUS, VK_SUBTRACT) and self.slideshow:
            i = min(range(len(SLIDE_SECONDS)), key=lambda j: abs(SLIDE_SECONDS[j] - self.slide_secs))
            i += 1 if vk in (VK_OEM_PLUS, VK_ADD) else -1
            self.slide_secs = SLIDE_SECONDS[max(0, min(len(SLIDE_SECONDS) - 1, i))]
            self.settings["slide_seconds"] = self.slide_secs
            self._title()
        elif vk == core.VK_ESCAPE and self.slideshow:
            self.set_slideshow(False)  # Esc ends the slideshow first, then quits
        elif vk == core.VK_ESCAPE:
            self.ask_quit()
        elif vk == VK_F1 and ctrl:
            self.open_help()
        elif vk in (VK_F1, 0xBF):  # F1, /?
            if self.help_shown and (self.path or self.live):
                self.reload()
            elif self.help_shown:
                self.show_blank()
            else:
                self.show_help()
        elif vk == ord("Q"):
            return  # Q would close; a viewer key so easily hit by accident is not worth it
        else:
            super()._key(vk)

    def _title_prefix(self):
        if not self.path and not self.live:
            return APP_NAME + " | " + self._layer_name() + self._rec_status()
        lay, half = self.resolved
        name = media.LAYOUT_NAMES.get(lay, lay)
        if self.layout_choice == "auto" and lay and lay != "model":
            name = "auto: " + name
        if lay and lay not in ("2d", "depth", "model"):  # half/full only matters for two-view layouts
            name += " | " + ("Half" if half else "Full")
            if self.format_choice == "auto":
                name += " (auto)"
        if self.pano is not None:
            name += " | " + self.pano.title()
        pos = ""
        if len(self.files) > 1 and self.path in self.files:
            pos = " [%d/%d%s]" % (self.files.index(self.path) + 1, len(self.files),
                                  " in the play list" if self.in_playlist else "")
        status = (" | " + self.status) if self.status else ""
        used = [p.name for p in self.plugins.active(self.video is not None) if not p.out] if self.mode != "model" else []
        if used:
            status += " | plugins: " + ", ".join(used)
        if self.zoomable() is self.look and self.look.on():
            status += " | zoom \u00d7%.1f" % self.look.z
        if self.slideshow:
            status += " | slideshow %d s%s" % (self.slide_secs, "" if self.playing else " paused")
        if self.animated():
            status += " | %s%s" % (self.model.clip_name(), "" if self.model.playing else " paused")
        if self.export_status:
            status += " | " + self.export_status
        if self.note:
            status += " | " + self.note
        status += self._rec_status()
        shown = os.path.basename(self.path) if self.path else live.describe(self.live)
        return "%s%s%s | %s%s | " % (self._layer_name(), shown, pos, name, status)

    def _layer_name(self):
        """Which layer the keys and the title are for, when there are several."""
        n, y = len(self.layers), self.active
        how = ", ".join(t for t, on in (("linked", y.linked), ("locked", y.locked)) if on)
        if n == 1:
            return "locked: " if y.locked else ""
        return "layer %d of %d%s: " % (self.layers.index(y) + 1, n, " (%s)" % how if how else "")

    def _rec_status(self):
        if not self.recorder:
            return ""
        s = int(self.recorder.seconds())
        return " | \u25cf REC %d:%02d to %s" % (s // 60, s % 60, self.recorder.name)

    # ---- file handling ----------------------------------------------------------------
    def open_dialog(self):
        if self.choosing:  # its window is already open
            return
        exts = ";".join("*" + e for e in sorted(media.IMAGE_EXT | media.VIDEO_EXT | media.MODEL_EXT | {scenefile.EXT}))
        flt = "Pictures, videos, 3D models and scenes\0%s\0Scenes\0*.leiascene\0Pictures\0%s\0Videos\0%s\0003D models\0%s\0Play lists\0*.m3u8;*.m3u\0All files\0*.*\0\0" % (
            exts, ";".join("*" + e for e in sorted(media.IMAGE_EXT)),
            ";".join("*" + e for e in sorted(media.VIDEO_EXT)), ";".join("*" + e for e in sorted(media.MODEL_EXT)))
        buf = ctypes.create_unicode_buffer(32768)
        ofn = OPENFILENAMEW()
        ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
        ofn.hwndOwner = self.hwnd
        ofn.lpstrFilter = flt
        ofn.lpstrFile = ctypes.cast(buf, wt.LPWSTR)
        ofn.nMaxFile = 32768
        start = os.path.dirname(self.path) if self.path else self.settings.get("last_dir")
        ofn.lpstrInitialDir = start
        ofn.lpstrTitle = "Open a picture, video or 3D model"
        ofn.Flags = 0x00080000 | 0x00001000 | 0x00000800 | 0x00000008  # EXPLORER|FILEMUSTEXIST|PATHMUSTEXIST|NOCHANGEDIR
        # The dialog runs its own message loop; keep weaving from a timer meanwhile.
        user32.SetTimer(self.hwnd, 1, 15, None)
        self.choosing = True
        try:
            with tkloop.locked(self.hwnd):
                ok = comdlg32.GetOpenFileNameW(ctypes.byref(ofn))
        finally:
            self.choosing = False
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
            gap = self.pl_gap if self.in_playlist else None
            if gap is not None:  # the file on screen was taken out of the play list: carry on from there
                self.open(files[(gap if d > 0 else gap - 1) % len(files)], keep_list=True, front=False)
                return
            i = 0
        self.open(files[(i + d) % len(files)], keep_list=True, front=False)

    def open(self, path, keep_list=False, front=True):
        path = os.path.abspath(path)
        if scenefile.is_scene(path):
            self.open_scene(path)
            return
        if self.refuse(self.cur):
            if self.slideshow:
                self.set_slideshow(False)
            return
        if panels.is_playlist(path):  # an .m3u / .m3u8 file: load it and play it
            self.load_playlist(path, play=True)
            return
        self.dl_token = next(self.tokens)  # a download still running is no longer wanted
        self.dl_busy = None
        self.live = None
        if self.cur.saved and self.cur.saved.get("path") not in (None, path):  # another file than the scene has here
            self.cur.saved = None
        if self.cur.saved is None:  # of a scene, only the scene itself is kept in the history
            self._remember(path, stepping=keep_list)
            self.settings["last_dir"] = os.path.dirname(path)
        if not keep_list or path not in self.files:
            self.files = media.folder_files(path)
            self.in_playlist = False
        self.path = path
        self.reload(front)
        if self.panels:  # the play list marks the file on screen
            self.panels.refresh()

    def reload(self, front=False):
        if not self.path and not self.live:
            if not self.card_args:
                self.show_help()
            return
        self.help_shown = False
        self.cur.error = ""
        self.slide_ready = False
        self.load_token = next(self.tokens)
        token, path = self.load_token, self.path or self.live
        if self.video is not None and getattr(self.video, "live", False):
            self.video.close()  # a camera opens only once: free it for the new connection
            self.video = None
        self.status = "connecting\u2026" if self.live else "loading\u2026"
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
        except plugin_host.Stopped:
            pass  # another file, or other settings, meanwhile
        except Exception as e:
            traceback.print_exc()
            if webvideo.is_page(path):
                self._post(token, {"cmd": "card", "title": "Can't play this video",
                                   "subtitle": "%s: %s" % (live.describe(path), e)})
            elif live.is_source(path):
                self._post(token, {"cmd": "card", "title": "Can't open this live source",
                                   "subtitle": "%s: %s" % (live.describe(path), e)})
            else:
                self._post(token, {"cmd": "card", "title": "Can't open this file",
                                   "subtitle": "%s: %s" % (os.path.basename(path), e)})

    def _status(self, token, text):
        self._post(token, {"cmd": "status", "text": text})

    def _build(self, token, path, choice, half_choice):
        if webvideo.is_page(path):
            return self._build_web(token, path, choice, half_choice)
        if live.is_source(path):
            return self._build_live(token, path, choice, half_choice)
        k = media.kind(path)
        if k is None:
            raise RuntimeError("not a picture, video or 3D model")
        base = {"cmd": "show", "path": path}
        if k == "model":
            t = time.perf_counter()
            model = model3d.load(path, lambda text: self._status(token, text))
            print("[LeiaSR] %s: %s, read in %.0f ms" % (os.path.basename(path), model.summary(),
                                                        (time.perf_counter() - t) * 1000), flush=True)
            blank = np.zeros((2, 2, 3), np.uint8)  # the model itself is drawn by composite_model
            return dict(base, mode="model", frames=[(blank, blank)], par=(1.0, 1.0), resolved=("model", False),
                        model=model)
        if k == "video":
            f, found = None, (None, None)
            kind = self.pano_kinds.get(self._pano_id(path), "auto")
            if kind != "off":
                f = media.video_sample(path)
                if f is None:
                    raise RuntimeError("could not decode the video")
                rgb = f[..., ::-1].copy()
                if kind == "auto":
                    found = pano.detect_video(path, rgb)
                got = self._pano_video(token, self._pano_id(path), path, rgb, choice, found)
                if got:
                    return dict(base, video=path, **dict(got, frame_fn=self._frames(got.get("frame_fn"), got["layout"], path)))
            lay, half = convert.video_layout(path, choice, half_choice, f)
            msg = dict(base, video=path, layout="sbs" if lay == "2d" else lay,
                       mode="depth" if lay in ("2d", "depth") else "stereo",
                       par=media.par_for(lay, half), resolved=(lay, half))
            if lay == "2d":
                self._status(token, "starting AI depth\u2026")
                import depth
                est = self.depth_estimator()
                msg["frame_fn"] = depth.VideoDepth(est)
                msg["device"] = est.device
            msg["frame_fn"] = self._frames(msg.get("frame_fn"), msg["layout"], path)
            return msg
        t = time.perf_counter()
        got, rgb = self._pano_still(token, path, choice)
        if got:
            print("[LeiaSR] %s: panorama, %s, %s, in %.0f ms" % (os.path.basename(path), got["pano"].name(),
                  got["resolved"][0], (time.perf_counter() - t) * 1000), flush=True)
            if got["resolved"][0] == "2d":
                got["device"] = self.estimator.device
            return dict(base, **got)
        msg = dict(base, **convert.load_still(path, choice, half_choice, self.depth_estimator,
                                              lambda text: self._status(token, text), rgb,
                                              self._still_chain(token, path)))
        original = msg.pop("original", None)
        if msg["resolved"][0] == "2d":
            print("[LeiaSR] AI depth (%s) for %s in %.0f ms on %s" % (self.model_name(), os.path.basename(path),
                  (time.perf_counter() - t) * 1000, self.estimator.device), flush=True)
            msg["device"] = self.estimator.device
            if self.scene_on:  # the depth views stay as they are for saving, copying and recording
                try:
                    svc = self.sharp_service()
                    guide, guide_name = None, ""
                    est = self.estimator
                    if hasattr(est, "still_size") and depth_models.MODELS[self.model_key].get("kind") == "torch":
                        # Depth Pro 2 picked with D: SHARP takes its shapes. The scene is kept: plugins stay out of it
                        guide, guide_name = (lambda: est.predict(original, *est.still_size)), est.name
                    msg["scene"] = svc.scene(path, lambda text: self._status(token, text), guide, guide_name)
                    msg["scene_device"] = svc.device
                    msg["scene_guide"] = guide_name
                except Exception as e:
                    traceback.print_exc()
                    self._post(token, {"cmd": "note", "text": "Apple SHARP failed, showing AI depth: %s" % e})
        return msg

    def _build_web(self, token, url, choice, half_choice):
        """A video site's page: yt-dlp finds the video's own address, which then plays like a
        video file (seeking, sound), or live when it is a live broadcast."""
        self._status(token, "finding the video\u2026")
        info = webvideo.resolve(url)
        if info["live"]:
            return self._build_live(token, info["video"], choice, half_choice, name=info["title"])
        self._status(token, "loading %s\u2026" % (info["title"] or "the video"))
        name = re.sub(r"[\\/.]", " ", info["title"])
        lay, half = choice, False
        want = self.pano_kinds.get(url, "auto")
        if choice == "auto" or want != "off":
            f = media.video_sample(info["video"])
            if f is None:
                raise RuntimeError("could not decode the video")
            f = f[..., ::-1].copy()
            kind, lay = pano.web_tags(info)  # what the site says about it
            if kind is None:
                kind = pano.kind_from_name(name, f.shape[1], f.shape[0]) or \
                    ("equirect" if pano.looks_equirect(f) else None)
            got = self._pano_video(token, url, name, f, choice, (kind, lay))
            lay = choice
            if got:
                fn = self._frames(got.pop("frame_fn", None), got["layout"], url)
                return dict(got, cmd="show", path=None, live=core.VideoSource(
                    info["video"], got["layout"], frame_fn=fn, audio_path=info["audio"], duration=info["duration"]))
        if choice == "auto":  # the title often says the layout ("3D SBS"), as a file name does
            lay, half = media.detect_layout(f, name)
        elif choice != "2d":
            half = media.layout_from_name(name)[1] or False
        if half_choice is not None:
            half = half_choice
        half = half and lay not in ("2d", "depth")
        layout = "sbs" if lay == "2d" else lay
        msg = {"cmd": "show", "path": None, "layout": layout,
               "mode": "depth" if lay in ("2d", "depth") else "stereo",
               "par": media.par_for(lay, half), "resolved": (lay, half)}
        frame_fn = None
        if lay == "2d":
            self._status(token, "starting AI depth\u2026")
            import depth
            est = self.depth_estimator()
            frame_fn = depth.VideoDepth(est)
            msg["device"] = est.device
        msg["live"] = core.VideoSource(info["video"], layout, frame_fn=self._frames(frame_fn, layout, url), audio_path=info["audio"],
                                       duration=info["duration"])
        return msg

    def _build_live(self, token, source, choice, half_choice, name=""):
        """A camera or stream: its layout comes from the first picture, as for a video file."""
        src = live.LiveSource(source, name)
        try:
            first = src.first_frame(25.0)
            rgb = first[..., ::-1].copy()
            got = self._pano_video(token, source, name, rgb, choice,
                                   ("equirect" if pano.looks_equirect(rgb) else None, None))
            if got:
                src.start(self._frames(got.pop("frame_fn", None), got["layout"], source))
                return dict(got, cmd="show", path=None, live=src)
            lay, half = choice, False
            if choice == "auto":
                import cv2
                lay, half = media.detect_layout(cv2.cvtColor(first, cv2.COLOR_BGR2RGB))
            if half_choice is not None:
                half = half_choice
            half = half and lay not in ("2d", "depth")
            layout = "sbs" if lay == "2d" else lay
            msg = {"cmd": "show", "path": None, "live": src, "layout": layout,
                   "mode": "depth" if lay in ("2d", "depth") else "stereo",
                   "par": media.par_for(lay, half), "resolved": (lay, half)}
            if lay == "2d":
                self._status(token, "starting AI depth\u2026")
                import depth
                est = self.depth_estimator()
                src.start(self._frames(depth.VideoDepth(est), layout, source))
                msg["device"] = est.device
            else:
                src.start(self._frames(None, layout, source))
            return msg
        except BaseException:
            src.close()
            raise

    # ---- live: cameras, streams, scanners (Ctrl+U) --------------------------------------
    def open_live(self, source):
        """Show a camera ("camera:Name") or a stream link live."""
        if self.refuse(self.cur):
            return
        self.dl_token = next(self.tokens)
        if self.slideshow:
            self.set_slideshow(False)
        if not source.startswith(live.CAMERA_PREFIX):
            self.recent_urls = ([source] + [u for u in self.recent_urls if u != source])[:10]
            self.settings["recent_urls"] = self.recent_urls
        else:
            self.settings["last_camera"] = source[len(live.CAMERA_PREFIX):]
        self.live, self.path = source, None
        self.files, self.in_playlist = [], False
        self.reload(front=True)
        if self.panels:
            self.panels.refresh()

    def scan(self):
        """Windows' scan dialog; the scanned picture opens like a file."""
        self.dl_token = token = next(self.tokens)
        self.dl_url = ""
        self.show_note("scanning: choose the scanner and press Scan in the Windows dialog", 0)

        def work():
            try:
                path = live.scan()
                self.inbox.put({"cmd": "dl_done", "dl": token, "path": path})
            except live.ScanCancelled:
                self.inbox.put({"cmd": "dl_note", "dl": token, "text": "scan cancelled", "secs": 4})
            except Exception as e:
                traceback.print_exc()
                self.inbox.put({"cmd": "dl_note", "dl": token, "text": "can't scan: %s" % e, "secs": 12})
        threading.Thread(target=work, daemon=True).start()

    # ---- record (R) -------------------------------------------------------------------
    def toggle_record(self):
        if self.recorder:
            self.stop_record()
        elif not self.stacked() and not self.live and (not self.path or self.card_args or not self.frames):
            self.show_note("nothing to record: open a picture, video, camera or stream first")
        else:
            self.panels.record_dialog()

    def start_record(self, target, fmt):
        est_box = []

        def depth_fn(img):  # image | depth of a stereo source needs AI depth of its left view
            if not est_box:
                import depth
                est_box.append(depth.VideoDepth(self.depth_estimator()))
            return est_box[0].depth(img)
        if record.is_stream_target(target):
            self.rec_targets = ([target] + [u for u in self.rec_targets if u != target])[:10]
            self.settings["record_targets"] = self.rec_targets
        self.settings["record_format"] = fmt
        self.recorder = record.Recorder(target, fmt, depth_fn)
        self.rec_key, self.rec_s, self.rec_at = None, -1, 0.0
        self.show_note("recording: press R to stop", 4)

    def stop_record(self, why=""):
        r, self.recorder = self.recorder, None
        if r is None:
            return
        r.stop()
        self.rec_done = r
        self.show_note(why or "finishing the recording\u2026", 0 if not why else 12)

    def _record_step(self):
        r = self.recorder
        if r is not None:
            if r.error:
                self.stop_record("recording stopped: %s" % r.error)
                message_box("Recording to %s stopped:\n\n%s" % (r.name, r.error))
            elif self.stacked():
                now = time.perf_counter()
                if self.stack.count != self.rec_key and now - self.rec_at >= 1 / 31.0:
                    self.rec_key, self.rec_at = self.stack.count, now
                    r.push(self.screen_pair(), convert.default_opts())
            elif self.mode == "model" and self.model is not None and not self.card_args:
                o, now = self.opts, time.perf_counter()
                key = (self.model.key(), self.world.light.key(), o["depth_strength"], o["depth_focus"], o["swap"], self._aspect(),
                       self.model_r.version() if self.model_r else 0)
                if key != self.rec_key and now - self.rec_at >= 1 / 31.0:
                    self.rec_key, self.rec_at = key, now
                    opts = convert.default_opts(depth_strength=o["depth_strength"], depth_focus=o["depth_focus"],
                                                swap=o["swap"])
                    r.push(self.model_frame(1080, depth=r.fmt in ("2d", "rgbd"), now=False), opts)
            elif self.pano is not None and self.frames and not self.card_args:
                o, now = self.opts, time.perf_counter()
                key = (id(self.frames[self.frame_i % len(self.frames)]), self.pano.key(), o["depth_strength"],
                       o["depth_focus"], o["swap"], o["convergence"], self._aspect())
                if key != self.rec_key and now - self.rec_at >= 1 / 31.0:
                    self.rec_key, self.rec_at = key, now
                    if r.fmt in ("2d", "rgbd"):
                        src, opts = self.view_source(None, 1080)
                    else:
                        src, opts = self.pano_pair(), convert.default_opts()
                    r.push(src, opts)
            elif self.frames and not self.card_args:
                frame = self.frames[self.frame_i % len(self.frames)]
                o = self.opts
                zoom, now = self.look.on(), time.perf_counter()
                key = (id(frame), self.mode, o["depth_strength"], o["depth_focus"], o["swap"], o["convergence"],
                       self.look.key() if zoom else None)
                if key != self.rec_key and (self.rec_key is None or key[0] != self.rec_key[0] or
                                            now - self.rec_at >= 1 / 31.0):
                    self.rec_key, self.rec_at = key, now
                    opts = convert.default_opts(depth_strength=o["depth_strength"], depth_focus=o["depth_focus"],
                                                swap=o["swap"], convergence=o["convergence"])
                    opts["ref_w"] = self.eye_w
                    if zoom:
                        frame, k = self.look.cut(frame, self.mode == "stereo")
                        opts["depth_strength"] *= k
                    r.push({"frames": [frame], "mode": self.mode, "par": tuple(o["par"])}, opts,
                           640 if self.video else 1280)
            s = int(r.seconds())
            if s != self.rec_s:
                self.rec_s = s
                self._title()
        done = getattr(self, "rec_done", None)
        if done is not None and done.done:
            self.rec_done = None
            if done.error:
                self.show_note("recording failed: %s" % done.error, 12)
            elif done.stream:
                self.show_note("stream to %s ended (%d frames)" % (done.name, done.frames), 8)
            else:
                print("[LeiaSR] recorded %s: %d frames, %d dropped, %s" % (done.target, done.frames, done.dropped,
                                                                          done.codec), flush=True)
                self.show_note("saved %s" % done.name, 10)

    # ---- export (E) and batch convert (B) ----------------------------------------------
    def export_dialog(self):
        if self.live:
            self.show_note("a camera, stream or online video is saved with Record (R)")
            return
        if not self.path:
            self.show_card("Nothing to save yet", "Open a picture, video or 3D model first (O), then press E.")
            return
        if self.pano is not None and self.video and self.pano.source.depth_source() is not self.pano.source and \
                self.resolved[0] == "2d":
            self.show_note("a cubemap video can't be converted to 3D as a file: record what you see with R")
            return
        if self.export:
            if theme.message(self.hwnd, "An export is still running. Stop it?", APP_NAME, 0x24) == 6:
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
            with tkloop.locked(self.hwnd):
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
                    half={"half": True, "full": False}.get(self.format_choice),
                    pad169=self.settings.get("batch", {}).get("pad169", True))
        src = None
        if self.pano is not None and video:  # the whole of it, as the file holds it
            opts["layout"] = self.resolved[0]
        if self.stacked() and video:
            self.show_note("saving only the video of this layer: Record (R) saves what you see", 12)
        if self.stacked() and not video or self.mode == "model" or self.pano is not None and not video:
            try:
                src, now = self.view_source(fmt)
            except Exception as e:
                traceback.print_exc()
                message_box("Could not draw it to save it:\n\n%s" % e)
                return
            opts["convergence"] = now["convergence"]
        self.export = convert.Converter(self.depth_estimator, self.plugins)
        self.export_thread = threading.Thread(target=self._export, args=(self.export, self.path, out, fmt, opts, src),
                                              daemon=True)
        self.export_thread.start()

    def _export(self, conv, path, out, fmt, opts, src=None):
        def note(text):
            self.inbox.put({"cmd": "export", "text": text})
        name = os.path.basename(out)
        note("saving %s\u2026" % name)
        try:
            written = conv.convert(path, out, fmt, opts,
                                   progress=lambda f: note("saving %s %d%%" % (name, f * 100)),
                                   status=lambda text: note("saving %s: %s" % (name, text)), src=src)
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

    # ---- history (Ctrl+H) -------------------------------------------------------------
    def _remember(self, path, stepping=False):
        """Most recent first. Next / previous and slideshows move through a folder: they
        update that visit's entry, so the list keeps where you were, not every file passed."""
        key = os.path.normcase(path)
        h = [p for p in self.history if os.path.normcase(p) != key]
        if stepping and h and os.path.normcase(os.path.dirname(h[0])) == os.path.normcase(os.path.dirname(path)):
            h.pop(0)
        self.history = ([path] + h)[:HISTORY_MAX]
        self.settings["history"] = self.history

    def history_menu(self, anchor=None):
        """The recent files as a menu (it works with touch too), with Clear history at the end.
        anchor: screen point for the menu's top-left corner."""
        shown = [p for p in self.history if os.path.isfile(p)][:HISTORY_SHOWN]
        menu = user32.CreatePopupMenu()
        cur = os.path.normcase(self.path or "")
        for i, p in enumerate(shown):
            folder = os.path.basename(os.path.dirname(p)) or os.path.dirname(p)
            text = "%s\t%s" % (os.path.basename(p).replace("&", "&&"), folder.replace("&", "&&"))
            flags = MF_STRING | (MF_CHECKED if os.path.normcase(p) == cur else 0)
            user32.AppendMenuW(menu, flags, i + 1, text)
        if not shown:
            user32.AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, "No files opened yet")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING | (0 if self.history else MF_GRAYED), 1000, "Clear history")
        if anchor is None:
            o = wt.POINT(0, 0)
            user32.ClientToScreen(self.hwnd, ctypes.byref(o))
            anchor = (o.x + int(40 * self.toolbar.scale()), o.y + int(40 * self.toolbar.scale()))
        user32.SetForegroundWindow(self.hwnd)  # or the menu does not close when you tap elsewhere
        user32.SetTimer(self.hwnd, 1, 15, None)  # the menu runs its own message loop: keep weaving
        try:
            pick = user32.TrackPopupMenu(menu, TPM_RETURNCMD | TPM_NONOTIFY, int(anchor[0]), int(anchor[1]),
                                         0, self.hwnd, None)
        finally:
            user32.KillTimer(self.hwnd, 1)
            user32.DestroyMenu(menu)
            user32.PostMessageW(self.hwnd, 0, 0, 0)  # WM_NULL, as TrackPopupMenu asks
        if pick == 1000:
            self.clear_history()
        elif 1 <= pick <= len(shown):
            self.open(shown[pick - 1])

    def clear_history(self):
        n = len(self.history)
        if theme.message(self.hwnd, "Clear the list of %d recent file%s?" % (n, "" if n == 1 else "s"),
                              APP_NAME, 0x24) != 6:  # MB_YESNO | MB_ICONQUESTION -> IDYES
            return
        self.history = []
        self.settings["history"] = []
        self.save_state()
        self.show_note("history cleared")

    def _history_anchor(self):
        """Under the toolbar's History button when it is showing."""
        r = self.toolbar.button_rect("history") if self.toolbar else None
        return (r[0], r[3]) if r else None

    # ---- open URL (Ctrl+U) -------------------------------------------------------------
    def open_url_dialog(self):
        """Asks for a link. Its box shows the bottom bar's address; a link newly copied (not one
        already opened) is filled in instead (handy on a tablet)."""
        prefill = ""
        try:
            got = clipboard.read(self.hwnd)
            if got and got[0] == "text":
                prefill = next((ln.strip() for ln in got[1].splitlines()
                                if download.is_url(ln) or live.is_stream_url(ln.strip())), "")
            if prefill in self.recent_urls or prefill == self.address():
                prefill = ""
        except Exception:
            pass
        self.panels.open_url_dialog(prefill)

    def open_web(self, item):
        """A link sent from the browser (leiasr://): open it, or add it to the play list."""
        if user32.IsIconic(self.hwnd):
            user32.ShowWindow(self.hwnd, 9)  # SW_RESTORE
        if item["do"] == "playlist" and not live.is_link_source(item["url"]):
            self.open_url(item["url"], item.get("ref", ""), then="playlist")
        else:
            if item["do"] == "playlist":
                self.show_note("a stream or online video can't go in the play list; playing it instead", 6)
            self.open_url(item["url"], item.get("ref", ""))
            self.bring_to_front()

    # ---- bottom bar: timeline and address box ------------------------------------------
    def address(self):
        """The address of what is on screen: its link, or the file's path."""
        if self.live:
            return self.live
        if self.path:
            return self.link_of.get(os.path.normcase(self.path), self.path)
        return ""

    def _bar_step(self, now):
        if not self.panels or now < self.bar_next:
            return
        self.bar_next = now + 0.1
        addr = self.address()
        if addr != self.bar_addr and self.panels.set_address(addr):
            self.bar_addr = addr
        if self.panels.bar is not None and self.panels.bar.busy():
            self.toolbar.last_use = self.bar_seen = now  # typing, dragging or the mouse there keeps it up
        # with the toolbar, or by itself while the mouse is at the bottom edge or on it, and a moment after
        wanted = self.toolbar.visible or now - self.bar_seen < toolbar.HIDE_AFTER
        visible = wanted and self.zone is None and not user32.IsIconic(self.hwnd)
        if not visible and self.panels.bar is None:
            return
        s = self.toolbar.scale()
        cw, ch = self.client_size()
        o = wt.POINT(0, 0)
        user32.ClientToScreen(self.hwnd, ctypes.byref(o))
        w = min(cw - int(40 * s), int(1400 * s))
        v = self.video
        timeline = None
        if v is not None and not getattr(v, "live", False) and getattr(v, "duration", 0) > 0:
            timeline = (v.shown, v.duration)
        lacked = self.panels.bar.left_out if self.panels.bar else set()
        self.panels.update_bar(visible, (o.x + (cw - w) // 2, o.y + ch - int(12 * s), w), self.theme,
                               timeline, (self.volume, self.muted), self._player_state())
        if self.panels.bar and self.panels.bar.left_out != lacked:
            self.toolbar.refresh()  # it has the buttons the bar has no room for

    def _bar_lacks(self, key):
        """Whether the bottom bar has no room for this button now."""
        return bool(self.panels and self.panels.bar) and key in self.panels.bar.left_out

    def _player_state(self):
        """The bottom bar's player buttons: ({key: whether it applies to what is on screen}, whether it plays)."""
        seeks = self.video is not None and not getattr(self.video, "live", False)
        turns = self.video is None and not self.slideshow and self.turnable() is not None
        can = {"prev": bool(self.path), "next": bool(self.path), "back": seeks, "fwd": seeks,
               "play": bool(self.path) or self.video is not None or turns, "flat": bool(self.path or self.live)}
        p = self.ai_search_plugin()
        if p is not None:
            can["aisearch"] = True
        if turns and self.animated():
            return can, self.model.playing
        return can, self.spin if turns else self.playing and (self.video is not None or self.slideshow)

    def bar_button(self, key):
        """A button of the bottom bar, done by the main loop: one that opens a window must not do so inside Tk's."""
        self.inbox.put({"cmd": "bar", "key": key})

    def _bar_pressed(self, key):
        self.bar_next = 0.0
        if key == "quit":
            self.ask_quit()
        elif key == "aisearch":
            self.ai_search()
        elif not self._player_state()[0].get(key):
            return
        elif key == "flat":
            self.toggle_flat()
        elif key in ("prev", "next"):
            self.step_file(-1 if key == "prev" else 1)
        elif key in ("back", "fwd"):
            self._key(core.VK_OEM_4 if key == "back" else core.VK_OEM_6)
        elif self.video is None and not self.slideshow and self.turnable() is None:
            self.set_slideshow(True)  # a picture: its folder plays
        else:
            self._key(core.VK_SPACE)

    def set_volume(self, v):
        """The viewer's own sound level (0-1), apart from Windows' volume; kept for next time."""
        self.volume = v
        self.muted = self.active.hushed = False
        self.active.heard = True
        self.settings["volume"] = round(v, 2)
        for y in self.each():
            self._apply_volume()
        self._title()

    def toggle_mute(self):
        self.muted, self.active.hushed = not self.muted, False
        self.active.heard = not self.muted
        self._apply_volume()
        self._title()

    def seek_to(self, t):
        if self.video is not None and not getattr(self.video, "live", False):
            self.video.seek(t)
            self.dirty = True

    def choose_file(self, cmd="choose"):
        """Open link (or Add layer: "choose_layers") without a link: the Open dialog, from the main loop and not from inside Tk's."""
        self.inbox.put({"cmd": cmd})

    def open_address(self, text):
        """Open what was typed or pasted in the address box: a link or a path. False if it is
        neither."""
        if text.startswith(live.CAMERA_PREFIX):
            self.open_live(text)
        elif download.is_url(text) or live.is_link_source(text):
            self.open_url(text)
        elif os.path.isfile(text) and opens(text):
            self.open(text)
        elif os.path.isdir(text) and first_in_folders([text]):
            self.open(first_in_folders([text]))
        else:
            return False
        return True

    def open_url(self, url, referer="", then="open"):
        """Download a picture or video from a direct link, then open it (or add it to the play
        list). Stream links play live, and video site links (YouTube) stream from the site."""
        url = url.strip()
        if live.is_link_source(url):
            self.open_live(url)
            return
        if then != "playlist" and self.refuse(self.cur):
            return
        self.dl_url, self.cur.error = url, ""
        self.recent_urls = ([url] + [u for u in self.recent_urls if u != url])[:10]
        self.settings["recent_urls"] = self.recent_urls
        self.dl_token = token = next(self.tokens)
        name = os.path.basename(url.split("?")[0].rstrip("/")) or url
        self.show_note("downloading %s\u2026" % name, 0)
        self.dl_busy = (token, self.note)

        def note(text, secs=0):
            self.inbox.put({"cmd": "dl_note", "dl": token, "text": text, "secs": secs})

        def progress(done, total):
            mb = done / 1048576.0
            note("downloading %s %s" % (name, "%d%%" % (done * 100 // total) if total else "%.1f MB" % mb))

        def work():
            try:
                path = download.fetch(url, progress, lambda: not any(y.dl_token == token for y in list(self.layers)), referer)
                if then == "playlist":  # the download folder is cleared after a day
                    path = download.keep(path)
                self.inbox.put({"cmd": "dl_done", "dl": token, "path": path, "then": then})
            except download.Cancelled:
                pass
            except download.IsStream:
                self.inbox.put({"cmd": "dl_live", "dl": token, "url": url})
            except download.NotMedia as e:
                note("can't open the link: %s" % e, 12)
            except Exception as e:
                traceback.print_exc()
                note("download failed: %s" % e, 12)
        threading.Thread(target=work, daemon=True).start()

    # ---- play list (Ctrl+L) -----------------------------------------------------------
    def playlist_changed(self, gap=None):
        self.settings["playlist"] = self.playlist
        self.pl_gap = gap
        if self.in_playlist:
            self.files = list(self.playlist)
            if not self.files:
                self.in_playlist = False
        self._title()
        if self.panels:
            self.panels.refresh()

    def add_to_playlist(self, paths):
        have = {os.path.normcase(p) for p in self.playlist}
        new = []
        for p in paths:
            if os.path.normcase(p) not in have and media.kind(p):
                have.add(os.path.normcase(p))
                new.append(p)
        self.playlist.extend(new)
        self.playlist_changed()
        if len(paths) == 1 and not new:
            self.show_note("%s is already in the play list" % os.path.basename(paths[0]))
        elif new:
            self.show_note("added %s to the play list (%d)" % (
                os.path.basename(new[0]) if len(new) == 1 else "%d files" % len(new), len(self.playlist)))

    def play_playlist(self, i=0, slideshow=True):
        """Show entry i with next / previous (and the slideshow) going through the play list."""
        if not self.playlist:
            self.show_note("the play list is empty")
            return
        i = max(0, min(i, len(self.playlist) - 1))
        self.files = list(self.playlist)
        self.in_playlist = True
        self.open(self.playlist[i], keep_list=True)
        if slideshow:
            self.set_slideshow(True)
        if self.panels:
            self.panels.refresh()

    def load_playlist(self, path, play=False):
        try:
            files = panels.read_m3u(path)
        except OSError as e:
            self.show_note("can't read %s: %s" % (os.path.basename(path), e))
            return
        if not files:
            self.show_note("%s lists no pictures or videos found on this PC" % os.path.basename(path))
            return
        self.playlist[:] = files
        self.settings["playlist_dir"] = os.path.dirname(path)
        self.playlist_changed()
        self.show_note("play list %s: %d files" % (os.path.basename(path), len(files)))
        if play:
            self.play_playlist(0, slideshow=True)

    # ---- clipboard (Ctrl+C / Ctrl+V) --------------------------------------------------
    def show_note(self, text, secs=6.0):
        """A short message on the title and the toolbar's status line (the title bar is
        hidden in fullscreen, so the toolbar comes up to show it). secs=0 keeps it."""
        self.note = text
        self.note_clear = time.perf_counter() + secs if secs else 0.0
        self._title()
        if self.bare and text and self.glass:
            self.glass.say(text, secs or 6.0)
        if self.toolbar:
            self.toolbar.show()

    def _button_anchor(self, name):
        """Under a toolbar button when it is showing."""
        r = self.toolbar.button_rect(name) if self.toolbar else None
        return (r[0], r[3]) if r else None

    def copy_menu(self, anchor=None):
        """Copy (Ctrl+C): a menu of what to copy, like Save's format list. The last pick is
        ticked and kept; arrow keys and Enter, or the underlined letter, pick from the keyboard."""
        if not (self.path or self.live) or self.card_args or not self.frames:
            self.show_note("nothing to copy: open a picture or video first")
            return
        if self.copying:
            return
        first = "&File and picture" if self.path else "&Picture (2D)"
        items = [("file", first)] + [(f, _mnemonic(convert.FORMAT_NAMES[f], k)) for f, k in COPY_FORMATS]
        last = self.settings.get("copy_format", "file")
        menu = user32.CreatePopupMenu()
        for i, (key, text) in enumerate(items):
            user32.AppendMenuW(menu, MF_STRING | (MF_CHECKED if key == last else 0), i + 1, text)
            if i == 0:
                user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        if anchor is None:
            o = wt.POINT(0, 0)
            user32.ClientToScreen(self.hwnd, ctypes.byref(o))
            anchor = (o.x + int(40 * self.toolbar.scale()), o.y + int(40 * self.toolbar.scale()))
        user32.SetForegroundWindow(self.hwnd)  # or the menu does not close when you tap elsewhere
        user32.SetTimer(self.hwnd, 1, 15, None)  # the menu runs its own message loop: keep weaving
        try:
            pick = user32.TrackPopupMenu(menu, TPM_RETURNCMD | TPM_NONOTIFY, int(anchor[0]), int(anchor[1]),
                                         0, self.hwnd, None)
        finally:
            user32.KillTimer(self.hwnd, 1)
            user32.DestroyMenu(menu)
            user32.PostMessageW(self.hwnd, 0, 0, 0)  # WM_NULL, as TrackPopupMenu asks
        if 1 <= pick <= len(items):
            key = items[pick - 1][0]
            self.settings["copy_format"] = key
            self.copy(None if key == "file" else key)

    def copy(self, fmt=None):
        """fmt None: the file and its picture (for a video, the frame on screen); a camera or
        stream gives just the picture. Otherwise the picture in that 3D format, as shown now."""
        if not (self.path or self.live) or self.card_args or not self.frames:
            self.show_note("nothing to copy: open a picture or video first")
            return
        if self.copying:
            return
        src, opts = self.view_source(fmt)
        opts["pad169"] = self.settings.get("batch", {}).get("pad169", True)
        path = None if self.stacked() else self.path  # of several layers, just the picture
        video = bool(path) and media.kind(path) == "video"
        depth_fn = None
        if fmt == "rgbd" and src["mode"] != "depth":  # a stereo picture: AI depth of the left view
            import depth
            est = self.depth_estimator
            depth_fn = lambda rgb: depth.image_depth(est(), rgb)
        self.copying = True
        self.show_note("copying…", 0)

        def work():
            try:
                if fmt:
                    items = clipboard.encode_picture(convert.render(fmt, src, opts, depth_fn)[0][1])
                    done = "copied as %s" % convert.FORMAT_NAMES[fmt].lower()
                elif path is None:  # a camera, a stream or layers: just the picture
                    items = clipboard.encode_picture(convert.render("2d", src, opts, None)[0][1])
                    done = "copied this picture"
                else:
                    items = clipboard.encode_files([path])
                    items.update(clipboard.encode_picture(convert.render("2d", src, opts, None)[0][1]))
                    done = "copied %s%s" % (os.path.basename(path), " and this frame" if video else "")
                self.inbox.put({"cmd": "clip", "items": items, "done": done})
            except Exception as e:
                traceback.print_exc()
                self.inbox.put({"cmd": "note", "text": "copy failed: %s" % e})
        threading.Thread(target=work, daemon=True).start()

    def snapshot(self):
        """F12: the frame on screen to the clipboard as a picture, at its own size and shape (no
        padding): the picture of a 2D file, the left view of a stereo one."""
        if not (self.path or self.live) or self.card_args or not self.frames:
            self.show_note("nothing to snapshot: open a picture or video first")
            return
        if self.copying:
            return
        src, opts = self.view_source("2d")
        opts["pad169"] = False
        at = " at %s" % panels.clock(self.video.shown) if self.video is not None and \
            not getattr(self.video, "live", False) else ""
        self.copying = True

        def work():
            try:
                items = clipboard.encode_picture(convert.render("2d", src, opts, None)[0][1])
                self.inbox.put({"cmd": "clip", "items": items, "done": "snapshot%s copied" % at})
            except Exception as e:
                traceback.print_exc()
                self.inbox.put({"cmd": "note", "text": "snapshot failed: %s" % e})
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
            url = next((ln for ln in data if download.is_url(ln) or live.is_stream_url(ln)), None)
            if url:
                self.open_url(url)
                return
            data = [os.path.expandvars(p) for p in data if p]
        paths = [p for p in data if os.path.exists(p)]
        path = next((p for p in paths if os.path.isfile(p) and opens(p)),
                    None) or first_in_folders(paths)
        if path:
            self.open(path)
        elif paths:
            self.show_note("can't open %s: not a picture, video or 3D model" % os.path.basename(paths[0].rstrip("\\/")))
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

    def _waiting_for(self, now):
        """(what the viewer is busy with, whether that goes on in the background), or ("", False)."""
        if not self.slide_ready and not self.help_shown and (self.path or self.live):
            return self.status, False
        if self.dl_busy and self.dl_busy[0] == self.dl_token:
            return self.dl_busy[1], False
        text = self.video.waiting(self.playing, now) if self.video is not None else ""
        if text:
            return text, False
        if self.model_dl:
            return "downloading the %s depth model %d%%" % (depth_models.MODELS[self.model_dl[0]]["name"], self.model_dl[2]), True
        if self.export:
            return self.export_status, True
        for y in self.each():
            if y is not self.active and y.visible:
                text = self.dl_busy[1] if self.dl_busy else self.status if not self.slide_ready and not y.blank() else ""
                if text:
                    return "layer %d: %s" % (self.layers.index(y) + 1, text), True
        return ("copying\u2026" if self.copying else ""), True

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
            self._bar_step(now)
        if self.glass:
            text, patient = self._waiting_for(now)
            self.glass.tick(now, text, patient, 3.0 if self.slideshow else waiting.DELAY)
        if self.export_clear and now > self.export_clear:
            self.export_clear = 0.0
            self.export_status = ""
            self._title()
        if self.panels:
            self.panels.breathe()
        if self.note_clear and now > self.note_clear:
            self.note_clear = 0.0
            self.note = ""
            self._title()
        self.sync()
        for y in self.each():
            self._move(dt)
        self.fly_step(dt)
        self.goto_step()
        if self.nav:
            self.nav.tick(now)
            self.tabs.tick(now)
        super().step()
        self._record_step()

    def _move(self, dt):
        """What moves in a layer besides a video: a model that turns, a view that glides."""
        v = self.video
        if v is not None and getattr(v, "live", False) and v.error != self.live_error:
            self.live_error = v.error  # lost, reconnecting, back
            self._title()
        turned = self.turnable()
        if self.spin and turned is not None and (turned is self.model or self.video is None and not self.slideshow) and \
                (self.cur is not self.active or (self.drag is None or self.drag[0] != "turn") and self.nav.held is None) and \
                not turned.gliding:
            turned.spin(min(dt, 0.1))
            self.dirty = True
        if turned is not None and turned.glide_on(min(dt, 0.1)):
            self.dirty = True
        if self.animated() and self.model.animate(min(dt, 0.1)):
            self.dirty = True
        if self.look.on() and self.zoomable() is self.look:
            stereo = self.mode == "stereo" and not self.flat
            if self.look.glide_on(min(dt, 0.1)):
                self.dirty = True
                if self.look.gliding is None:
                    self._title()
            if self.look.settle(self.frames[self.frame_i % len(self.frames)] if stereo else None,
                                self.video is not None, min(dt, 0.1)):
                self.dirty = True

    # ---- layers (F7, Tab) ---------------------------------------------------------------
    @contextlib.contextmanager
    def on(self, layer):
        """Work on another layer for a moment."""
        was, self.cur = self.cur, layer
        try:
            yield
        finally:
            self.cur = was

    def each(self):
        """for y in self.each(): the body works on that layer."""
        for y in list(self.layers):
            with self.on(y):
                yield y

    def select_layer(self, layer):
        """The keys, the toolbar and the bottom bar are for this one from now on."""
        if layer is self.active or layer not in self.layers:
            return
        self.sync()
        self._set_zone(None)
        self.drag = self.mark = None
        self.active = self.cur = layer
        self.bar_addr, self.bar_next = None, 0.0
        self.nav.poke()
        self._title()
        self.panels.refresh()

    def next_layer(self):
        if len(self.layers) < 2:
            self.show_note("there is one layer: press F7 to add more")
            return
        i = (self.layers.index(self.active) + 1) % len(self.layers)
        self.select_layer(self.layers[i])
        self.show_note("layer %d of %d: %s" % (i + 1, len(self.layers), self.layer_title(self.active)), 3)

    def layer_title(self, y):
        if y.path:
            return os.path.basename(y.path)
        return live.describe(y.live) if y.live else os.path.basename(y.dl_url.split("?")[0].rstrip("/")) or "empty"

    def add_layer(self):
        """A layer for the next file, above the one picked, and pick it. None: there are too many."""
        if self.active.blank():
            return self.active
        if len(self.layers) >= layers.MAX:
            self.show_note("there are %d layers, which is the most" % layers.MAX)
            return None
        old, new = self.active, layers.Layer()
        new.opts = dict(old.opts, par=(1.0, 1.0), convergence=0)
        new.format_choice = old.format_choice
        with self.on(new):
            self.make_textures()
        if old.help_shown or old.card_args:  # the list of keys covers everything: back to its file
            self.reload()
        self.layers.insert(self.layers.index(old) + 1, new)
        self.select_layer(new)
        return new

    def open_layers(self, items):
        """Each file, folder, link or camera in a layer of its own. -> those that can't be opened."""
        bad = []
        one = next((t for t in items if scenefile.is_scene(t) and os.path.isfile(t)), None)
        if one:  # it has layers of its own, and takes the place of all
            self.open_scene(one)
            return bad
        for text in items:
            before = self.active
            new = self.add_layer()
            if new is None:
                bad.append(text)
            elif not self.open_address(text):
                bad.append(text)
                if new is not before:
                    self.remove_layer(new)
                    self.select_layer(before)
        if bad and len(self.layers) < layers.MAX:
            self.show_note("can't open %s" % ", ".join(os.path.basename(b) or b for b in bad), 10)
        return bad

    def remove_layer(self, layer):
        """Only this one, also when it is linked."""
        if layer not in self.layers or self.refuse(layer):
            return
        i = self.layers.index(layer)
        last = len(self.layers) == 1
        if layer is self.active and not last:
            self.select_layer(self.layers[i - 1 if i else 1])
        if last:
            new = layers.Layer()
            new.opts, new.format_choice = dict(layer.opts, par=(1.0, 1.0)), layer.format_choice
            with self.on(new):
                self.make_textures()
            self.layers.append(new)
            self.select_layer(new)
        self.undos.leaving(layer)
        with self.on(layer):
            self.set_scene(None)
            core.Viewer.set_model(self, None)
        self.layers.remove(layer)
        layer.close()
        if last:
            self.set_slideshow(False)
            self.show_help()
        elif not any(y.sounds() for y in self.layers):  # one that was silent because of it may be heard now
            y = next((y for y in [self.active] + self.layers if y.hushed), None)
            if y is not None:
                y.muted = y.hushed = False
                with self.on(y):
                    self._apply_volume()
        self.seen = None
        self._title()
        self.panels.refresh()

    def close_pressed(self):
        self.ask_quit()

    def client_rect(self):
        """The 3D window's inside on the screen: (left, top, width, height) in pixels."""
        o = wt.POINT(0, 0)
        user32.ClientToScreen(self.hwnd, ctypes.byref(o))
        return (o.x, o.y) + tuple(self.client_size())

    def quit_for_update(self):
        """The update is ready to be put in place: close without asking, so that it can start."""
        self.running = False

    def ask_quit(self):
        """Quit, Esc, the window's X and Alt+F4: close the viewer, after asking. No is the answer that Enter gives, so a key hit by accident
        changes nothing."""
        if self.panels is None or self.panels.busy:
            return  # a dialog of the viewer's is open already
        if self.panels.modal(dialogs.yes_no, None, "Quit", "Close %s?\n\nYour settings are kept." % APP_NAME,
                             warning=True):
            self.running = False

    def clear_canvas(self):
        """Ctrl+N: close everything that is open, after asking, and go on with a blank canvas."""
        on = self.scene_layers()
        if not on:
            self.show_note("nothing is open", 4)
            return
        what = self.layer_title(on[0]) if len(on) == 1 else "all %d layers" % len(on)
        if not self.panels.modal(dialogs.yes_no, None, "Clear the canvas", "Close %s and start with a blank canvas?\n\n"
                                 "Your files stay where they are. Undo (Ctrl+Z) opens them again." % what):
            return
        self.wipe()
        self.show_note("cleared: Ctrl+Z brings it back")

    def wipe(self):
        """Every layer goes, also locked ones. Undo can bring them back as they were."""
        self.sync()
        self.scene_token = next(self.tokens)  # a scene still being read is no longer wanted
        self.set_slideshow(False)
        self._set_zone(None)
        self.drag = None
        specs = {y.id: self.layer_spec(y) for y in self.scene_layers()}
        seen = self.scene_camera or next((scenefile.camera(y.model) for y in [self.active] + self.layers
                                          if y.grounded and y.model is not None), None)
        for d in specs.values():
            d["camera"] = seen
        for y in self.layers:
            y.locked = y.linked = y.hushed = False  # hushed: none is to be heard once another is gone
        for y in list(self.layers):
            self.remove_layer(y)
        self.undos.specs.update(specs)  # with their locks and links, which are off by now
        self.mark = self.grabbed = self.seen = self.scene_camera = None
        self.scene_name = ""
        self.show_blank()

    def show_blank(self):
        self.help_shown = False
        self.show_card("")
        self._title()

    # ---- scenes (Ctrl+S) ----------------------------------------------------------------
    UNPACKED = os.path.join(DATA_DIR, "unpacked")  # what packed scenes hold

    def open_scene(self, path):
        """Everything in a scene file, in place of what is open."""
        path = os.path.abspath(path)
        self.scene_token = token = next(self.tokens)
        self.show_note("opening %s\u2026" % os.path.basename(path), 0)

        def work():
            def progress(part, last=[0.0]):
                if time.perf_counter() - last[0] > 0.2:
                    last[0] = time.perf_counter()
                    self.inbox.put({"cmd": "scene_note", "scene_token": token,
                                    "text": "unpacking %s %d%%" % (os.path.basename(path), part * 100)})
            try:
                data, good, missing = scenefile.read(path, self.UNPACKED, progress)
                self.inbox.put({"cmd": "scene", "scene_token": token, "path": path, "data": data, "good": good, "missing": missing})
            except Exception as e:
                if not isinstance(e, (OSError, scenefile.SceneError)):
                    traceback.print_exc()
                self.inbox.put({"cmd": "scene_error", "scene_token": token,
                                "text": "Can't open %s:\n\n%s" % (os.path.basename(path), e)})
        threading.Thread(target=work, daemon=True).start()

    def put_scene(self, msg):
        data, good, missing = msg["data"], msg["good"], msg["missing"]
        name = os.path.basename(msg["path"])
        if not good:
            self.show_note("", 0.1)
            message_box("Can't open %s:\n\n%s" % (name, "its files weren't found: " + ", ".join(missing) if missing else "it is empty"))
            return
        self.set_slideshow(False)
        for y in self.layers:
            y.locked = y.linked = False
        while len(self.layers) > 1:
            self.remove_layer(self.layers[-1])
        if not self.active.blank():
            self.remove_layer(self.active)
        self.world.light = world.Light(data.get("light"))
        self.world.mode = self.settings["ground"] = scenefile.ground(data)
        self.world.forget()
        self.scene_camera = data.get("camera") if isinstance(data.get("camera"), dict) else None
        self.scene_name = msg["path"]
        put = []
        for d in good:
            y = self.add_layer()
            y.saved = d
            scenefile.prepare(y, d)
            if d.get("panorama") in pano.KINDS and d["panorama"] != "auto":
                self.pano_kinds[self._pano_id(d.get("path") or d["link"])] = d["panorama"]
            if not self.open_address(d.get("path") or d["link"]):
                missing.append(d.get("link") or os.path.basename(d["path"]))
                y.saved = None
                if len(self.layers) > 1:
                    self.remove_layer(y)
                continue
            put.append((y, d))
        # models are placed by age, so each gets the one it had
        ids = sorted(y.id for y, _ in put)
        for i, (y, d) in zip(ids, sorted(put, key=lambda p: scenefile.number(p[1].get("age"), 0, 1e9, 0))):
            y.id = i
        for y, d in put:
            y.linked, y.locked = d.get("linked") is True, d.get("locked") is True
        picked = [y for y, d in put if d.get("picked") is True]
        if picked:
            self.select_layer(picked[0])
        self.mark = self.grabbed = self.seen = None
        self.undos.clear()
        self._remember(msg["path"])
        self.settings["last_dir"] = os.path.dirname(msg["path"])
        self.show_note("opened %s%s" % (name, ", without " + ", ".join(missing) if missing else ""), 12 if missing else 6)
        self.panels.refresh()

    def layer_spec(self, y):
        """What brings a layer back after it was removed."""
        with self.on(y):
            d = dict(y.saved or scenefile.describe(y, self.pano_kinds.get(self._pano_id(), "auto")))
        d.update({k: getattr(y, k) for k in ("linked", "locked", *scenefile.PLACE)}, turned=list(y.turned))
        for k in ("path", "link"):
            d.pop(k, None)
        d.update({"path": y.path} if y.path else {"link": y.live or y.dl_url})
        return d

    def bring_back(self, id_, d):
        y = self.add_layer()
        if y is None:
            return
        d = dict(d)
        seen = d.pop("camera", None)  # everything was cleared: how the ground was seen goes with it
        if seen and not any(o.grounded for o in self.layers):
            self.scene_camera = seen
        y.saved, what = dict(d), d.get("path") or d["link"]
        scenefile.prepare(y, d)
        if self.open_address(what):
            y.id, y.linked, y.locked = id_, d["linked"], d["locked"]
            return
        y.saved = None
        if len(self.layers) > 1:
            self.remove_layer(y)
        self.show_note("can't open %s any more" % os.path.basename(what), 8)

    def scene_layers(self):
        return [y for y in self.layers if y.path or y.live or y.dl_busy]

    def scene_data(self):
        """(what a scene file holds, without the files; for each layer (its file, what its model uses) or its link; whether some
        of them are only here for a short time)."""
        ages, out, files, brief = sorted(y.id for y in self.layers), [], [], False
        for y in self.scene_layers():
            with self.on(y):
                d = y.saved or scenefile.describe(y, self.pano_kinds.get(self._pano_id(), "auto"))  # not there yet: as it was
                d = {k: v for k, v in d.items() if k not in ("path", "link", "file", "at", "packed")}
                d.update({k: getattr(y, k) for k in ("linked", "locked", *scenefile.PLACE)}, turned=list(y.turned), age=ages.index(y.id), picked=y is self.active)
            out.append(d)
            link = y.live or (self.link_of.get(os.path.normcase(y.path)) if y.path else y.dl_url)
            if y.path:
                model = y.model.model if y.mode == "model" and y.model is not None else None
                files.append((y.path, list(model.files) if model else [], link))
                brief = brief or not link and os.path.normcase(y.path).startswith(tuple(os.path.normcase(p) + os.sep for p in (
                    self.UNPACKED, os.path.join(tempfile.gettempdir(), APP_NAME))))
            else:
                files.append(link)
        data = {"ground": self.world.mode, "light": dict(self.world.light.s), "layers": out}
        one = next((y for y in [self.active] + self.layers if y.grounded and y.model is not None), None)
        if self.scene_camera:  # still being opened
            data["camera"] = self.scene_camera
        elif one is not None:
            data["camera"] = scenefile.camera(one.model)
        return data, files, brief

    def save_scene(self):
        """Ctrl+S: all layers with their places, the light and the view, to open again; or a 3D file for other programs."""
        if self.choosing:
            return
        if not self.scene_layers():
            self.show_note("nothing to save yet: open a picture, video or 3D model first")
            return
        if self.scene_busy is not None and self.scene_busy.is_alive():
            self.show_note("a scene is still being saved")
            return
        first = self.scene_name or self.scene_layers()[0].path or os.path.join(self.settings.get("last_dir") or "", "scene")
        folder = self.settings.get("scene_dir") or os.path.dirname(first)
        pick = [min(len(SCENE_TYPES) - 1, max(0, int(self.settings.get("scene_type", 0) or 0)))]
        self.choosing = True
        try:
            out = self.panels.modal(dialogs.save_file, None, "Save the scene",
                [(text, "*" + ext) for ext, text in SCENE_TYPES], folder if os.path.isdir(folder) else None,
                os.path.splitext(os.path.basename(first))[0], None, pick)
        finally:
            self.choosing = False
        if not out:
            return
        stem, ext = os.path.splitext(out)
        want = SCENE_TYPES[pick[0]][0]
        path = out if ext.lower() == want else (stem if ext.lower() in [e for e, _ in SCENE_TYPES] else out) + want
        if path != out and os.path.exists(path) and theme.message(
                self.hwnd, "%s is there already. Replace it?" % os.path.basename(path), APP_NAME, 0x4 | 0x30 | 0x100) != 6:
            return
        self.settings.update(scene_dir=os.path.dirname(path), scene_type=pick[0])
        self.write_scene(path, pick[0] == 1)

    def write_scene(self, path, packed=False):
        """path: a .leiascene, or a .glb, .obj, .stl or .ply for other programs."""
        name, after = os.path.basename(path), ""
        kind = os.path.splitext(path)[1].lower()
        other = kind in [e for e, _ in SCENE_TYPES[2:]]  # a 3D file for other programs
        if any(y.path and os.path.normcase(os.path.abspath(y.path)) == os.path.normcase(os.path.abspath(path)) for y in self.layers):
            message_box("Choose another name: that file is part of the scene.")
            return
        try:
            if other:
                items, light, camera, left = self.scene_solids()
                if not items:
                    message_box("There is nothing to put in a 3D file: it can hold 3D models and pictures, but not %s." % (
                        " or ".join(sorted(set(left.values()))) or "this"))
                    return
                after = ", without " + ", ".join("%s (%s)" % i for i in left.items()) if left else ""
            else:
                data, files, brief = self.scene_data()
                if brief and not packed:
                    packed, after = True, ", with its files in it: some are only on this PC for a short time"
                files = [f if isinstance(f, str) else f[2] if f[2] and not packed else f[:2] for f in files]
        except Exception as e:
            traceback.print_exc()
            message_box("Could not save %s:\n\n%s" % (name, e))
            return
        self.show_note("saving %s\u2026" % name, 0)

        def note(text, secs=0):
            self.inbox.put({"cmd": "scene_note", "text": text, "secs": secs})

        def progress(part, last=[0.0]):
            if time.perf_counter() - last[0] > 0.2:
                last[0] = time.perf_counter()
                note("saving %s %d%%" % (name, part * 100))

        def work():
            try:
                if kind == ".glb":
                    import glb_out
                    glb_out.write(path, items, light, camera, progress, lambda: not self.running)
                elif other:
                    import mesh_out
                    skipped = dict(left, **mesh_out.write(path, items, progress, lambda: not self.running))
                    if skipped:
                        note("saved %s, without %s" % (name, ", ".join("%s (%s)" % i for i in skipped.items())), 12)
                        return
                else:
                    scenefile.write(path, data, files, packed, progress, lambda: not self.running)
                note("saved %s%s" % (name, after), 12 if after else 6)
            except Exception as e:
                if self.running:
                    traceback.print_exc()
                    self.inbox.put({"cmd": "scene_error", "text": "Could not save %s:\n\n%s" % (name, e)})
        if not other:
            self.scene_name = path
            self._remember(os.path.abspath(path))
        self.scene_busy = threading.Thread(target=work, daemon=True)
        self.scene_busy.start()

    def scene_solids(self):
        """For glb_out.write: (what is in the scene, the light, the camera, {name: why it is left out})."""
        import glb_out
        left, shown = {}, [y for y in self.layers if y.visible and y.opacity > 0 and y.frames and not y.card_args]
        for y in self.layers:
            if y not in shown and not y.blank():
                left[self.layer_title(y)] = "hidden layers" if not y.visible or y.opacity <= 0 else "what isn't loaded"
        models = [y for y in shown if y.mode == "model" and y.model is not None]
        for y in [y for y in models if y.model.model.splats is not None]:
            left[self.layer_title(y)] = "Gaussian splats"
        on = [y for y in self.layers if y.grounded]
        if on:  # as they stand there
            w = self.world
            for y in models:
                if y not in on and self.layer_title(y) not in left:
                    left[self.layer_title(y)] = "models seen from inside"
        else:
            w, on = world.World("file" if self.world.mode == "file" else "stand"), models
        places = dict(zip(on, w.places(on))) if on else {}
        unit = 1.0 / w.unit if w.mode == "file" and on else 1.0  # back to the size in the files
        solid = [y for y in models if y in places and self.layer_title(y) not in left]
        items = {y: glb_out.Solid(self.layer_title(y), y.model.model, places[y].up, places[y].size * unit, places[y].at * unit, y.opacity)
                 for y in solid}
        aspect, hw, hh = self._aspect(), *model_view.window(self._aspect(), {})
        one = next((y for y in [self.active] + on if y.grounded), None)
        body = world.Body([y.model.model for y in on], [places[y] for y in on]) if on else None
        if one is not None:
            f = one.model.frame(aspect, one.opts)
            rot, scale, pivot = one.model.ground(f, self.world)[:3]
            hw, hh, dist, shift = f.hw, f.hh, f.dist, f.shift
        else:
            rot, scale, pivot = np.eye(3), 1.0 / body.radius if body else 1.0, body.center if body else np.zeros(3)
            dist, shift = model_view.EYE_DIST, 0.0

        def there(q):
            """From before the eyes to the world."""
            return ((np.asarray(q, float) - (0.0, 0.0, shift)) @ rot / scale + pivot) * unit
        eye = there((0.0, 0.0, dist))
        mid = body.center * unit if body else there((0.0, 0.0, 0.0))
        reach, away = body.radius * unit if body else 0.0, float(np.linalg.norm(eye - mid))
        near, far = max(away - reach, 0.1 * dist / scale * unit), away + reach
        lowest = min((self.layers.index(y) for y in solid), default=-1)
        for y in shown:
            if y in models:
                continue
            if y.pano is not None:
                left[self.layer_title(y)] = "panoramas"
                continue
            with self.on(y):
                try:
                    frame, par, mode = self.frames[self.frame_i % len(self.frames)], tuple(self.opts["par"]), self.mode
                    if self.look.on():
                        frame = self.look.cut(frame, mode == "stereo")[0]
                    opts = convert.default_opts(swap=self.opts["swap"], pad169=False)
                    src = {"frames": [(np.array(frame[0]), np.array(frame[1]))], "mode": mode, "par": par}
                except Exception:
                    traceback.print_exc()
                    left[self.layer_title(y)] = "what can't be drawn"
                    continue
            i = self.layers.index(y)
            # as big from here as on the screen: behind the models if it lies under them, else before them
            deep = far * (1.05 + 0.05 * (lowest - i)) if i < lowest else min(dist / scale * unit, 0.95 * near) * (1.0 - 0.02 * i)
            deep *= scale / unit / dist  # in screen distances
            if i > lowest:
                deep *= 1.0 - 0.2 * y.z
            (a, b), (c, d) = self.picture_part(y)
            corners = []
            for u, v in ((a, b), (c, b), (c, d), (a, d)):
                if y.plane is not None and one is not None:
                    corners.append(there(y.plane.at(u, v)))
                    continue
                px, py, t = y.point(u, v, aspect)
                t *= deep
                corners.append(there(((px - 0.5) * 2 * hw * t, (0.5 - py) * 2 * hh * t, dist - t * dist)))
            items[y] = glb_out.Card(self.layer_title(y), corners, lambda src=src, opts=opts: convert.render("2d", src, opts, None)[0][1],
                                    y.opacity)
        light = self.world.light
        sees = 4.0 * max(far, *(float(np.linalg.norm(c.corners - eye, axis=1).max()) for c in items.values() if isinstance(c, glb_out.Card)), away)
        shine = (None, light.color() * 0.72, np.array(light.s["at"]) * unit, light.s["reach"] / 100.0 * unit) if light.s["lamp"] else \
            (light.way(), light.color() * 0.72)
        return ([items[y] for y in self.layers if y in items], shine,
                (eye, rot.T, 2.0 * math.atan(hh / dist), hw / hh, sees), left)

    # where the layers are in the window
    def in_layer(self, x, y):
        """A place in the window, 0 to 1, as a place in the picked layer's own frame."""
        return self.active.place_at(x, y, self._aspect())

    def picture_box(self, y):
        """Where a layer's picture is in the window: x, y, width, height, from 0 to 1. Of a model or panorama: all of its frame."""
        spots = [y.point(u, v, self._aspect())[:2] for u, v in itertools.product(*zip(*self.picture_part(y)))]
        (x0, x1), (y0, y1) = ((min(s), max(s)) for s in zip(*spots))
        return x0, y0, x1 - x0, y1 - y0

    def picture_part(self, y):
        """The corners of a layer's picture in its own frame: (left, top), (right, bottom)."""
        a, b, c, d = 0.0, 0.0, 1.0, 1.0
        if y.grounded and y.model is not None:
            a, b, c, d = y.model.screen_box(self._aspect(), y.opts)
        if y.mode != "model" and y.pano is None and y.frames and not y.card_args:
            v = y.look
            bx, by, bw, bh = v.base
            a, b = (max(0.0, 0.5 + (p - m) * v.z) for p, m in ((bx, v.x if v.on() else 0.5), (by, v.y if v.on() else 0.5)))
            c, d = (min(1.0, 0.5 + (p - m) * v.z) for p, m in ((bx + bw, v.x if v.on() else 0.5), (by + bh, v.y if v.on() else 0.5)))
        return (a, b), (max(a, c), max(b, d))

    def covers(self, y, px, py):
        u, v = y.place_at(px, py, self._aspect())
        (x0, y0), (x1, y1) = self.picture_part(y)
        return x0 <= u < x1 and y0 <= v < y1

    def grab_layer(self):
        """Where the picked layer is, as place_layer() takes it, at the start of a drag."""
        a = self.active
        self.grabbed = a, (a.gx, a.gz), a.gy if a.grounded else a.z, {y: world.turn(*y.turned) for y in self.together()}
        self.wound = 0.0, 0.0
        return (0.0, 0.0) if a.grounded else (a.x, a.y)

    def place_layer(self, x, y):
        """The middle of the picked layer there, with the linked ones along. A little of it stays in the window, and it
        catches at the window's middle."""
        a = self.active
        if self.refuse():
            return
        self.sync()
        cw, ch = self.client_size()
        if a.grounded:  # over the ground, from where it was grabbed
            if self.grabbed is None or self.grabbed[0] is not a:
                self.grab_layer()
            unit = a.model.slide(8 * self.toolbar.scale() / cw, 0.0, cw / ch, a.opts)
            near = math.hypot(*unit)
            at = [g + d for g, d in zip(self.grabbed[1], a.model.slide(x, y, cw / ch, a.opts))]
            home = math.hypot(*at) < near
            a.gx, a.gz = (0.0 if home else round(float(min(world.FAR, max(-world.FAR, v))), 5) for v in at)
            self.sync()
            return
        near, far = 8 * self.toolbar.scale(), 0.45 + a.size / 2
        a.x = 0.0 if abs(x) * cw < near else round(min(far, max(-far, x)), 5)
        a.y = 0.0 if abs(y) * ch < near else round(min(far, max(-far, y)), 5)
        self.sync()

    def lift_layer(self, up):
        """Along the third axis, by a drag up the screen since grab_layer(), in windows: a 3D model on the ground goes up or
        down, anything else out of the screen, towards you, or into it."""
        a = self.active
        if self.refuse():
            return
        self.sync()
        if self.grabbed is None or self.grabbed[0] is not a:
            self.grab_layer()
        if a.grounded:
            self.set_lift(self.grabbed[2] + a.model.lift(up, self._aspect(), a.opts),
                          a.model.lift(8 * self.toolbar.scale() / self.client_size()[1], self._aspect(), a.opts))
        else:
            self.set_lift(self.grabbed[2] + up * 2.5, 0.04)

    def set_lift(self, v, near=0.0):
        """How high the picked model is over the ground, or how far the picked layer is before the screen. It catches at 0
        from as far as near."""
        a = self.active
        if self.refuse():
            return
        self.sync()
        k = "gy" if a.grounded else "z"
        lo, hi = layers.LIMITS[k]
        setattr(a, k, 0.0 if abs(v) < near else round(float(min(hi, max(lo, v))), 5))
        self.sync()

    def own_view(self):
        """The view that is turned in place of the picked layer, when that is a panorama, or a model without the ground."""
        return None if self.active.grounded else self.turnable()

    def layer_angles(self):
        """How the picked layer is turned around the vertical, tilted and leaning, in degrees."""
        v = self.own_view()
        return self.active.turned if v is None else (v.yaw, v.pitch, v.roll)

    def turn_layer(self, dx, dy):
        """Turn the picked layer's picture or model, and those linked to it, by a drag since grab_layer(), in window heights
        (right and down). It catches when it is square with the axes."""
        a = self.active
        if self.refuse():
            return
        if self.grabbed is None or self.grabbed[0] is not a:
            self.grab_layer()
        was, self.wound = self.wound, (dx, dy)
        if self.own_view() is not None:
            self.change_views(lambda v: v.turn((dx - was[0]) * 200.0, (dy - was[1]) * 200.0), turn=True)
            return
        self.sync()
        view = a.model if a.grounded else a.tie["to"].model if a.tie is not None else None
        side = world.turn(-view.yaw if view is not None else 0.0, 0.0, 0.0)  # tilted as seen from here
        by = side @ world.turn(0.0, dy * 200.0, 0.0) @ side.T @ world.turn(dx * 200.0, 0.0, 0.0)
        for y, m in self.grabbed[3].items():
            stand = world.turn(y.tie["yaw"] if y.tie is not None else 0.0, 0.0, 0.0)
            t = world.angles(stand.T @ by @ stand @ m)
            if all(abs(v - round(v / 90.0) * 90.0) < 3.0 for v in t):
                t = (round(v / 90.0) * 90.0 for v in t)
            self._set_turned(y, t)
        self.mark = None

    @staticmethod
    def _set_turned(y, t):
        y.turned = tuple(round(float((v + 180.0) % 360.0 - 180.0), 2) + 0.0 for v in t)

    def set_angle(self, which, value):
        """which: 0 around the vertical, 1 tilted towards you, 2 leaning left. Those linked to the layer turn as far."""
        if self.refuse():
            return
        by = value - self.layer_angles()[which]
        if self.own_view() is not None:
            self.change_views(lambda v: v.set_roll(v.roll + by) if which == 2 else v.turn(*((by, 0.0) if which == 0 else (0.0, by))),
                              turn=True)
            return
        self.sync()
        for y in self.together():
            self._set_turned(y, [v + by * (i == which) for i, v in enumerate(y.turned)])
        self.mark = self.grabbed = None

    def size_layer(self, factor):
        a = self.active
        if self.refuse():
            return
        self.sync()
        lo, hi = layers.LIMITS["grow"]
        a.grow = round(min(hi, max(lo, a.grow + math.log2(factor))), 4)
        if abs(a.grow) < 0.01:
            a.grow = 0.0
        self.sync()

    def put_back(self):
        """The picked layer, and those linked to it, over the whole window again."""
        if self.refuse():
            return
        self.sync()
        for y in self.together():
            y.turned = 0.0, 0.0, 0.0
            y.x = y.y = y.z = y.gx = y.gy = y.gz = y.grow = 0.0
            y.tie = None
        self.mark = self.grabbed = None

    def move_layer(self, layer, up):
        """One place up (1) or down (-1), with the ones linked to it."""
        if self.refuse(layer) or not self.can_move(layer, up):
            return
        for y in sorted(self.together(layer), key=self.layers.index, reverse=up > 0):
            i = self.layers.index(y)
            self.layers.insert(i + up, self.layers.pop(i))
        self._title()

    def step_layer(self, layer, up):
        """The same from its tab, with a word about it."""
        if self.refuse(layer):
            return
        if not self.can_move(layer, up):
            many = len(self.together(layer)) > 1
            self.show_note(("a linked layer" if many else "it") + (" is on top already" if up > 0 else " is at the bottom already"), 3)
            return
        self.move_layer(layer, up)
        self.show_note("%s is layer %d of %d now" % (self.layer_title(layer), self.layers.index(layer) + 1, len(self.layers)), 3)

    def can_move(self, layer, up):
        at = [self.layers.index(y) for y in self.together(layer)]
        return max(at) < len(self.layers) - 1 if up > 0 else min(at) > 0

    def together(self, layer=None):
        """What a change to this layer (the active one) is for: itself, and if it is linked, the other linked ones that
        aren't locked."""
        layer = layer or self.active
        return [layer] + [y for y in self.layers if layer.linked and y.linked and y is not layer and not y.locked]

    def refuse(self, layer=None):
        """True, and a word about it, when the layer (the active one) is locked."""
        layer = layer or self.active
        if not layer.locked or layer.blank():
            return False
        text = "%s is locked: unlock it on its tab" % self.layer_title(layer)
        if self.note != text:
            self.show_note(text, 4)
        return True

    def switch_layer(self, what):
        """Show or hide, link or unlink, lock or unlock the picked layer."""
        y = self.active
        self.sync()
        if what == "show":
            y.visible = not y.visible
            self.sync()
        elif what == "link":
            y.linked = not y.linked
        else:
            y.locked = not y.locked
        self._title()

    def change_views(self, change, turn=False):
        """change(v) for the view of the active layer and of those linked to it: how a model or panorama is turned, what
        is zoomed in to. turn: only for what can be turned."""
        if self.refuse():
            return
        a = self.active
        for y in self.together():
            if a.grounded and y.tie is not None or a.tie is not None and y.grounded and not turn:
                continue  # the picture goes with the view by itself; and zooming in to a picture is for that alone
            with self.on(y):
                v = self.turnable() if turn else self.zoomable()
                if v is not None:
                    change(v)
                    self.dirty = True

    def turn_views(self, angle):
        self.change_views(lambda v: v.turn(angle), turn=True)

    def sync(self):
        """What was changed in the active layer since the last time: do it to the linked ones too, or undo it if it is
        locked. The keys, the buttons and the Layers window just change the layer."""
        y, old = self.active, self.mark
        v = y.video
        now = {k: y.get(k) for k in (*layers.LIMITS, *layers.SAME, "visible", "playing")}
        now["video"] = v, getattr(v, "gen", None), v.position() if hasattr(v, "position") else 0.0
        if old is not None and old[0] is y:
            was = old[1]
            keep = [k for k in (*layers.LIMITS, *layers.SAME) if now[k] != was[k]]
            if keep and self.refuse():
                for k in keep:
                    y.put(k, was[k])
                    now[k] = was[k]
                self._title()
                keep = []
            others = [o for o in self.layers if y.linked and o.linked and o is not y]
            for o in others:
                mixed = y.grounded and o.tie is not None  # tie_step() moves it along
                for k in keep if not o.locked else ():
                    if k in layers.SAME:
                        o.put(k, now[k])
                    elif not (mixed and k in scenefile.PLACE and k != "opacity" or y.tie is not None and o.grounded and k in "xyz"):
                        o.change(k, now[k] - was[k])
                if y.tie is not None and o.grounded and not o.locked and any(k in keep for k in "xyz"):
                    self._move_with(o, *(now[k] - was[k] for k in "xyz"))
                for k in ("visible", "playing"):  # a locked layer can be shown and played
                    if now[k] != was[k]:
                        setattr(o, k, now[k])
                if v is not None and was["video"][0] is v and now["video"][1] != was["video"][1] and \
                        getattr(o.video, "gen", None) is not None:
                    to = v.sought
                    o.video.seek(0.0 if to == 0.0 else o.video.position() + to - was["video"][2])
        self.mark = y, now

    def _move_with(self, o, dx, dy, dz):
        """A picture was moved by so much of the window, and towards you: the model linked to it, over the ground."""
        v = o.model
        x, z = v.slide(dx, dy, self._aspect(), o.opts) if dx or dy else (0.0, 0.0)
        yaw, way = math.radians(v.yaw), -1.0 if v.pitch < 0.0 else 1.0
        o.change("gx", x - math.sin(yaw) * way * dz)
        o.change("gz", z + math.cos(yaw) * way * dz)

    def tie_step(self):
        """A picture or video linked to a 3D model on the ground is in the world too, standing there like a board: it goes where the
        model goes, and is seen as from where you look. A locked one only moves in view, as a locked model does."""
        coming = any(y.saved for y in self.layers)  # of a scene
        to = None if coming else min((y for y in self.layers if y.linked and y.grounded and y.model.place is not None),
                                     key=lambda y: (y.locked, y.id), default=None)
        for y in self.layers:
            if to is None or not y.linked or not y.flat():
                y.tie = y.plane = None
                y.hung = y.hung if coming else None
                continue
            m, t, place = to.model, y.tie, to.model.place
            f = m.frame(self._aspect(), to.opts)
            foot = np.array([place.at[0], to.gy, place.at[2]])  # it doesn't move when the model grows
            unit = f.scale / place.size  # view units in one of the world's
            put = y.x, y.y, y.grow, y.z

            def away(p):
                return f.dist - m.from_world(p, f)[2]

            def big(far):
                return math.log2(unit * f.dist / max(far, 1e-9) / f.hh)
            if t is not None and t.pop("new", False):  # from the history
                t.update(to=to, model=m.model, at=foot, size=place.size, put=put)
            if t is None and y.hung:
                t = {"to": to, "model": m.model, "at": foot, "size": place.size, "put": put, "yaw": y.hung[0], "by": y.hung[1:4],
                     "grow": y.hung[4]}
            y.hung = None
            if t is None or t["to"] is not to or t["model"] is not m.model or t["put"][:3] != put[:3]:  # moved by hand, as far away as it is
                same = t is not None and t["to"] is to and t["model"] is m.model
                if same:
                    far = away(foot + t["by"])
                else:  # so that it covers what it covered: just before the models, or behind them if it lies under this one
                    i, way = self.layers.index(y), 1.0 if self.layers.index(to) > self.layers.index(y) else -1.0
                    far = way * max(way * away(o.model.place.at) + 1.05 * o.model.model.radius * o.model.place.size * unit
                                    for j, o in enumerate(self.layers)
                                    if o.grounded and o.visible and (j > i) == (way > 0) or o is to)
                far = max(far, 0.3 * f.dist)
                p = m.to_world(np.array([2 * y.x * f.hw, -2 * y.y * f.hh, -f.dist]) * far / f.dist + (0.0, 0.0, f.dist), f)
                t = {"to": to, "model": m.model, "by": tuple(round(float(c), 6) for c in p - foot),
                     "yaw": t["yaw"] if t is not None else round(-m.yaw, 3), "grow": round(y.grow - big(far) - math.log2(place.size), 6)}
            elif t["put"][3] != y.z:  # towards you, over the ground
                a, by = math.radians(m.yaw), (y.z - t["put"][3]) * (-1.0 if m.pitch < 0.0 else 1.0)
                t["by"] = tuple(round(float(c), 6) for c in np.add(t["by"], (-math.sin(a) * by, 0.0, math.cos(a) * by)))
            elif y.locked and (t["size"] != place.size or np.any(t["at"] != foot)):  # it stays at its place
                t["by"] = tuple(round(float(c), 6) for c in np.add(t["by"], t["at"]) - foot)
                t["grow"] = round(t["grow"] + math.log2(t["size"] / place.size), 6)
            t["at"], t["size"] = foot, place.size
            y.tie, p = t, foot + t["by"]
            q, far = m.from_world(p, f), away(p)
            turned = f.rot @ place.up.T @ world.turn(t["yaw"], 0.0, 0.0) @ world.turn(*y.turned)
            tall = 2.0 * 2.0 ** t["grow"] * place.size * unit
            y.plane = layers.Plane(q, turned[:, 0] * tall * f.hw / f.hh, turned[:, 1] * tall, f.hw, f.hh, f.dist)
            if far > 0.05 * f.dist:  # else behind you
                now = {"x": q[0] * f.dist / far / f.hw / 2, "y": -q[1] * f.dist / far / f.hh / 2,
                       "grow": t["grow"] + big(far) + math.log2(place.size)}
                for k, v in now.items():
                    lo, hi = layers.LIMITS[k]
                    v = round(float(min(hi, max(lo, v))), 5)
                    if abs(v - getattr(y, k)) > 2e-5:
                        setattr(y, k, v)
                        if self.mark is not None and self.mark[0] is y:  # not a change to pass on
                            self.mark[1][k] = v
            t["put"] = y.x, y.y, y.grow, y.z

    def undo(self, back=True):
        """Ctrl+Z, and Ctrl+Y to do it again."""
        self.sync()
        self.drag = None
        name = self.undos.go(back)
        self.show_note(("undone: " if back else "done again: ") + name if name else "nothing to undo" if back else "nothing to do again", 4)
        self._title()
        self.panels.refresh()

    def play_layers(self, on):
        for y in self.each():
            self.playing = on
            if self.animated():
                self.model.playing = on
        self._title()
        self.dirty = True

    def animation(self, what, value=None):
        """The active layer's animation, from the Layers window: play (on or off), step (frames), clip (+1 / -1), seek
        (seconds)."""
        m = self.model
        if not self.animated():
            return
        if what == "play":
            m.playing = (not m.playing) if value is None else bool(value)
        elif what == "step":
            m.step(value)
        elif what == "clip":
            m.next_clip(value)
            self.show_note("animation: " + m.clip_name())
        elif what == "seek":
            m.seek(value)
        self._title()
        self.dirty = True

    def stacked(self):
        """Whether the picture is put together from layers, and isn't just one file."""
        if self.active.card_args:
            return False
        shown = [y for y in self.layers if y.visible]
        return len(shown) != 1 or shown[0] is not self.active or shown[0].opacity < 1.0 or \
            shown[0].frame() != (0.0, 0.0, 1.0, 1.0) or shown[0].nearer() != 0.0 or shown[0].card() or shown[0].plane is not None

    # the ground the 3D models stand on (G)
    def next_ground(self):
        self.world.mode = world.MODES[(world.MODES.index(self.world.mode) + 1) % len(world.MODES)]
        self.settings["ground"] = self.world.mode
        self.ground_step()
        self.show_note({"stand": "the models stand on the ground, around the origin",
                        "file": "the models are where their files have them; the lines are %g apart" % (
                            self.world.cell / self.world.unit),
                        "off": "no ground: each model by itself"}[self.world.mode], 6)
        self.dirty = True

    def ground_step(self):
        """All models seen from outside stand on one ground and are seen alike: what was done to one of them, the picked
        one first, shows in the others."""
        w, on = self.world, []
        self._light_alone()
        for y in self.layers:
            there = w.mode != "off" and y.mode == "model" and y.model is not None and bool(y.frames) and \
                not y.card_args and not y.model.inside
            if there:
                on.append(y)
            elif y.grounded and y.model is not None:
                w.leave(y.model)
                y.dirty = True
            y.grounded = there
        if not on:
            if not any(y.saved for y in self.layers):
                self.scene_camera = None
            w.forget()
            self.ground_key = None
            return
        last = self.ground_key and self.ground_key[0]
        by = [self.active] if self.active in on else []
        # not one that has just come: its view would replace that of the others
        by += [y for y in on if y not in by]
        old = [y for y in by if y.model.body is w.body and w.body is not None]
        first = next((y for y in old if y.model.camera() != last), (old or by)[0])
        w.update(on, first)
        if self.scene_camera and not any(y.saved for y in self.layers):
            scenefile.set_camera(first.model, self.scene_camera)
            self.scene_camera = None
        share = {k: first.opts[k] if self.active not in on else self.active.opts[k] for k in self.KEEP if k != "convergence"}
        for y in on:
            if y is not first:
                y.model.follow(first.model)
            y.opts.update(share)
        key = (first.model.camera(), w.light.key(), w.placed, w.members, tuple(sorted(share.items())),
               [(y.id, y.visible, y.opacity >= 1.0) for y in on], self.lamp_shown())
        if key != self.ground_key:
            self.ground_key = key
            for y in on:
                y.dirty = True

    # ---- the lamp: a light with a place ------------------------------------------------------
    def _models(self):
        return [y for y in self.layers if y.mode == "model" and y.model is not None and y.frames and not y.card_args]

    def _light_alone(self):
        """Models that aren't on the ground get the light too. For the lamp, each is where it would stand there."""
        w, models = self.world, self._models()
        alone = [y for y in models if y.model.inside or w.mode == "off"]
        if not alone:
            return
        lamp = w.light.s["lamp"]
        self.lone.mode = "file" if w.mode == "file" else "stand"
        places = self.lone.places(models) if lamp else [None] * len(models)
        for y, p in zip(models, places):
            if y in alone:
                y.model.spot = p
                key = w.light.key(), p and p.key, lamp and self.lamp_shown()
                if y.model.lit_key != key:
                    y.model.lit_key, y.dirty = key, True

    def lamp_layer(self):
        """The layer through which the lamp is seen and moved: the picked one, if it is a 3D model."""
        on = [y for y in self._models() if y.visible and (y.grounded or y.model.spot is not None)]
        return self.active if self.active in on else on[-1] if on else None

    def lamp_shown(self):
        """Its sign is in the picture while the Light window is open, and for a moment after it was moved."""
        return self.world.light.s["lamp"] and not self.no_lamp and self.recorder is None and (
            self.panels.light_open() or self.drag is not None and self.drag[0] == "lamp" or time.perf_counter() < self.lamp_until)

    def lamp_spot(self):
        """(where the lamp is in the window, 0 to 1, and before the eyes), or None when it can't be seen."""
        y = self.lamp_layer()
        if y is None or self.world.light.s["at"] is None:
            return None
        f = y.model.frame(self._aspect(), y.opts)
        q = y.model.from_world(self.world.light.s["at"], f)
        away = f.dist - q[2]
        if away < 0.03 * f.dist:
            return None
        px, py, _ = y.point(0.5 + q[0] * f.dist / away / f.hw / 2, 0.5 - q[1] * f.dist / away / f.hh / 2, self._aspect())
        return (px, py, q) if 0.0 <= px <= 1.0 and 0.0 <= py <= 1.0 else None

    def on_lamp(self, x, y):
        """Whether its sign is shown at this place in the window."""
        at = self.lamp_spot() if self.lamp_shown() else None
        if at is None:
            return False
        cw, ch = self.client_size()
        return math.hypot(at[0] * cw - x, at[1] * ch - y) < max(22 * self.toolbar.scale(), 0.025 * ch)

    def _put_lamp(self, y, f, q):
        self.world.light.put(y.model.to_world(q, f))
        self.lamp_until = time.perf_counter() + 2.5

    def move_lamp(self, dx, dy):
        """Across the picture, by parts of the window, as far from the eyes as it is."""
        y = self.lamp_layer()
        if y is None:
            return
        f = y.model.frame(self._aspect(), y.opts)
        q = y.model.from_world(self.world.light.s["at"], f)
        k, size = 2.0 * max(f.dist - q[2], 0.03 * f.dist) / f.dist, y.frame()
        self._put_lamp(y, f, q + (dx / size[2] * k * f.hw, -dy / size[3] * k * f.hh, 0.0))

    def push_lamp(self, factor):
        """Away from the eyes, or nearer."""
        y = self.lamp_layer()
        if y is None:
            return
        f = y.model.frame(self._aspect(), y.opts)
        eye = np.array([0.0, 0.0, f.dist])
        way = y.model.from_world(self.world.light.s["at"], f) - eye
        far = -way[2] / f.dist
        if far > 0.0:
            self._put_lamp(y, f, eye + way * min(1e3, max(0.04, far * factor)) / far)

    def lamp_here(self, x=0.5, y=0.32):
        """Shift+L: the light becomes a lamp, and comes to where you look: between you and what is there. x, y: in the window."""
        self.world.light.s["lamp"], was = True, self.world.light.s["at"]
        if was is None:
            self.world.light.s["at"] = (0.0, 0.0, 0.0)
        self._light_alone()
        one = self.lamp_layer()
        if one is None:
            self.world.light.s.update(lamp=False, at=was)
            self.show_note("a lamp needs a 3D model to shine on")
            return
        f = one.model.frame(self._aspect(), one.opts)
        away = 0.6 * one.model.ahead(self._aspect(), one.opts) / f.dist
        x, y = one.place_at(x, y, self._aspect())
        eye = np.array([0.0, 0.0, f.dist])
        way = np.array([(2 * x - 1) * f.hw, (1 - 2 * y) * f.hh, -f.dist])
        seen = [o for o in self._models() if o.visible and o.grounded] if one.grounded else [one]
        hits = [o.model.first_hit(eye + way, o.model.frame(self._aspect(), o.opts)) for o in seen if o.model.model.splats is None]
        # not in or behind a wall; what is too near to be drawn doesn't count
        away = min([away] + [0.7 * t for t in hits if t is not None and t * f.dist > 0.4 * f.nearest])
        self._put_lamp(one, f, eye + way * away)
        if was is None:  # as strong there as it should be
            place = one.model.place or one.model.spot
            far = np.linalg.norm(one.model.from_world(self.world.light.s["at"], f) - (0.0, 0.0, f.dist * (1 - away / 0.6)))
            self.world.light.set("reach", round(float(100.0 * far * place.size / f.scale)))
        self.show_note("lamp: drag it, or hold Ctrl and drag; Ctrl+wheel for nearer or further away", 6)

    def composite_model(self):
        """The ground is drawn once, with the model farthest back, and models hide what is behind them in others."""
        r, y = self.model_renderer(), self.cur
        on = [o for o in self.layers if o.grounded and o.visible]
        if y in on:
            r.world = self.world if y is on[-1 if self._under_ground(y) else 0] else None
            r.before = [o.model for o in on[:on.index(y)] if o.opacity >= 1.0 and o.model.model.splats is None]
            r.sheets = self._sheets_under(y)
            r.casters = [o.model for o in on if o.opacity > 0.5]
            r.mark_lamp = self.lamp_shown() and y is next((o for o in reversed(on) if o.model.model.splats is None), None)
        else:
            r.casters = [y.model]
            r.mark_lamp = self.lamp_shown() and y is self.lamp_layer()
        r.lit = self.world
        if self.guide is not None and not self.no_lamp and self.recorder is None:
            to = self.guide[0]  # on the ground: in the last model drawn, so that no other covers it
            if to.grounded and to in on:
                to = next((o for o in reversed(on) if o.model.model.splats is None), to)
            r.guide = self.guide[1] if y is to else None
        try:
            super().composite_model()
        finally:
            r.world = r.lit = r.guide = None
            r.mark_lamp = False
            r.before, r.casters, r.sheets = [], [], []

    def _corners(self, y):
        """Of a picture in the world: in its own frame, around it."""
        (a, b), (c, d) = self.picture_part(y)
        return (a, b), (c, b), (c, d), (a, d)

    def _sheets_under(self, y):
        return [[o.plane.at(*c) for c in self._corners(o)] for o in self.layers[:self.layers.index(y)]
                if o.plane is not None and o.visible and o.opacity >= 1.0]

    def draw_hung(self, y, through):
        """A picture in the world, as seen from where the models are. through: there is something under it."""
        r, to = self.model_renderer(), y.tie["to"]
        under = self.layers[:self.layers.index(y)]
        fbo = self.stack.target(y, self.tex_w, self.tex_h, "seen")
        eyes = [(0.0, 0.0, to.model.dist())] * 2 if self.flat else to.model.eyes(to.scene_eyes, self._aspect(), to.opts)
        GL = core.GL
        GL.glBindTexture(GL.GL_TEXTURE_2D, y.fb[1])
        GL.glGenerateMipmap(GL.GL_TEXTURE_2D)
        GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER, GL.GL_LINEAR_MIPMAP_LINEAR)
        GL.glTexParameterf(GL.GL_TEXTURE_2D, 0x84FE, 8.0)  # GL_TEXTURE_MAX_ANISOTROPY: sharp also when seen from the side
        GL.glGetError()
        r.before = [o.model for o in under if o.grounded and o.visible and o.opacity >= 1.0 and o.model.model.splats is None]
        r.sheets, r.hole = self._sheets_under(y), through
        part = self._corners(y)
        try:
            r.draw_sheet(to.model, [y.plane.at(*c) for c in part], part, y.fb[1], y.plane.flattened(), eyes, fbo, self.eye_w, self.eye_h,
                         self.model_scale, self._aspect(), to.opts)
        finally:
            r.before, r.sheets, r.hole = [], [], False

    def _under_ground(self, y):
        """Whether the eyes are below it."""
        v = y.model
        f = v.frame(self._aspect(), y.opts)
        rot, scale, pivot = v.ground(f, self.world)[:3]
        return (rot.T @ (0.0, 0.0, f.dist - f.shift) / scale + pivot)[1] < 0.0

    def model_frame(self, *args, **kw):
        r = self.model_renderer()
        r.world, r.lit, r.casters = self.world if self.cur.grounded else None, self.world, [self.model]
        try:
            return super().model_frame(*args, **kw)
        finally:
            r.world = r.lit = None
            r.casters = []

    def model_news(self):
        return self.news

    def advance(self, now, dt):
        self.news = super().model_news()  # it tells only once, and is for all models
        for y in self.each():
            playing = self.playing
            if not y.visible:  # a hidden video waits, and leaves the graphics card to the others
                self.playing = False
            try:
                super().advance(now, dt)
            finally:
                if not y.visible:
                    self.playing = playing
        self.ground_step()
        self.tie_step()
        self.undos.poll(now)

    def draw_picture(self):
        stacked = self.stacked()
        window = (self.client_size(), self.flat, stacked, None if stacked else self.active)
        if window != self.seen:
            self.seen = window
            for y in self.layers:
                y.dirty, y.scene_eyes = True, None
                if not stacked:
                    y.free()
            self.stack.last = None
        if not stacked:
            super().draw_picture()
            return
        shown, new, moved = [], False, set()
        hung = [(y.id, i, y.opacity >= 1.0, y.plane.key, self.picture_part(y)) for i, y in enumerate(self.layers)
                if y.plane is not None and y.visible]
        if hung != self.hung:  # they hide other parts of the models now
            self.hung = hung
            for y in self.layers:
                y.dirty = y.dirty or y.grounded
        for y in self.each():
            if not y.visible:
                continue
            through = bool(shown) or y.plane is not None  # over another: nothing around its picture
            if self.frames and (self.dirty or through != y.through):
                fbo = self.fbo
                try:
                    self.fbo, self.hole = self.stack.target(y, self.tex_w, self.tex_h), through
                    self.composite()
                    y.held, y.through, new = True, through, True
                    moved.add(y)
                finally:
                    self.fbo, self.hole = fbo, False
                self.dirty = False
            if y.held:
                shown.append(y)
        for i, y in enumerate(shown):
            if y.plane is not None and (y.seen is None or y in moved or any(o.grounded for o in moved) or y.id not in self.drawn_hung):
                self.draw_hung(y, i > 0)
                new = True
        self.drawn_hung = {y.id for y in shown if y.plane is not None}
        now = [(y.id, y.opacity, y.frame(), y.nearer(), y.card() and y.turned, y.plane and y.plane.key) for y in shown]
        if new or now != self.stack.last:
            self.stack.last = now
            self.stack.draw(shown, self.fbo, self.tex_w, self.tex_h, self.flat, self._aspect())

    # ---- messages ---------------------------------------------------------------------
    def show_card(self, title, subtitle="", lines=()):
        if len(self.layers) > 1 and not lines:  # one layer's trouble must not cover the others
            self.cur.error = "%s: %s" % (title, subtitle) if subtitle else title
            self.show_note(self.cur.error, 12)
            if self.video:
                self.video.close()
                self.video = None
            self.frames, self.cur.held, self.seen = [], False, None
            return
        self.card_args = (title, subtitle, lines)
        self.look.reset()
        self._set_zone(None)
        cw, ch = self.client_size()
        h = 1080  # drawn at the window's shape so no bars show around it
        w = max(1900, int(round(h * cw / max(ch, 1))))  # the longest help line needs ~1800 px
        card = render_card(title, subtitle, lines, w, h, self.theme)
        if self.video:
            self.video.close()
            self.video = None
        self.mode = "stereo"
        self.pano = None
        self.frames = [(card, card)]
        self.frame_i = 0
        self.fps = 0.0
        self.opts["par"] = (1.0, 1.0)
        self.tex_dirty = True
        self.dirty = True

    def show_help(self):
        self.help_shown = True
        self.show_card(APP_NAME, "Glasses-free 3D for photos, videos and 3D models", HELP_LINES)
        self._title()

    def handle(self, msg):
        """A message from a thread goes to the layer that waits for it."""
        for key, name in (("token", "load_token"), ("dl", "dl_token")):
            if msg.get(key) is not None:
                y = next((y for y in self.layers if getattr(y, name) == msg[key]), None)
                if y is None:  # superseded by a newer file
                    if msg.get("live"):
                        msg["live"].close()
                elif y is self.cur:
                    self._handle(msg)
                else:
                    with self.on(y):
                        self._handle(msg)
                return
        self._handle(msg)

    def _handle(self, msg):
        cmd = msg.get("cmd")
        if cmd == "choose":
            self.open_dialog()
        elif cmd == "bar":
            self._bar_pressed(msg["key"])
        elif cmd == "choose_layers":
            self.panels.add_layer_files()
        elif cmd == "scene":
            if msg["scene_token"] == self.scene_token:
                self.put_scene(msg)
        elif cmd == "scene_note":
            if msg.get("scene_token", self.scene_token) == self.scene_token:
                self.show_note(msg["text"], msg.get("secs", 0))
        elif cmd == "scene_error":
            if msg.get("scene_token", self.scene_token) == self.scene_token:
                self.show_note("", 0.1)
                message_box(msg["text"])
        elif cmd == "export":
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
        elif cmd == "plugin_note":
            self.show_note(msg["text"], 12)
            if msg.get("plugin") is not None and self.panels and self.panels.plugins is not None:
                self.panels.plugins.failed(msg["plugin"], msg["text"])
        elif cmd == "plugin_show":
            self.plugin_open(msg["label"], msg["item"])
        elif cmd == "plugin_done":
            msg["plugin"].busy = False
            self.plugin_done(msg["plugin"], msg["label"], msg["result"])
        elif cmd == "dl_note":
            if msg["dl"] == self.dl_token:
                self.dl_busy = None if msg.get("secs", 0) else (msg["dl"], msg["text"])  # with a time: it failed
                self.show_note(msg["text"], msg.get("secs", 0))
                if msg.get("secs", 0) and len(self.layers) > 1 and not self.path and not self.live:
                    self.cur.error = msg["text"]  # for the list of layers
        elif cmd == "dl_done":
            if msg["dl"] == self.dl_token:
                self.dl_busy = None
                self.show_note("", 0.1)
                if self.dl_url:
                    self.link_of[os.path.normcase(os.path.abspath(msg["path"]))] = self.dl_url
                if msg.get("then") == "playlist":
                    self.add_to_playlist([msg["path"]])
                else:
                    self.open(msg["path"])
        elif cmd == "model_note":
            if self.model_dl:
                self.model_dl[2] = msg["pct"]
                self.show_note(msg["text"], 0)
        elif cmd == "model_done":
            self.model_dl = None
            if msg.get("error"):
                self.show_note(msg["error"], 12)
                self.toolbar.refresh()
            else:
                self.set_depth_model(msg["key"])
        elif cmd == "web":
            self.open_web(msg)
        elif cmd == "dl_live":  # the link turned out to be a live stream
            if msg["dl"] == self.dl_token:
                self.show_note("", 0.1)
                self.open_live(msg["url"])
        elif cmd == "status":
            self.status = msg["text"]
            self._title()
        elif cmd == "card":
            self.cur.saved = None
            self.slide_ready, self.slide_elapsed = True, 0.0
            self.status = ""
            self.resolved = ("", False)
            self.show_card(msg["title"], msg.get("subtitle", ""))
            self._title()
        elif cmd == "show":
            self.slide_ready, self.slide_elapsed = True, 0.0
            self.resolved = msg.pop("resolved", ("", False))
            self.card_args, self.cur.error = None, ""
            if len(self.layers) > 1:
                msg["front"] = False
            self.status = ("AI depth (%s) on %s" % (self.model_name(), msg["device"])) if msg.get("device") else ""
            if msg.get("scene") is not None:
                self.status = "3D scene (Apple SHARP%s%s), %s splats" % (
                    " + " + msg["scene_guide"] if msg.get("scene_guide") else "",
                    ", " + msg["scene_device"] if msg.get("scene_device") else "", format(len(msg["scene"]), ","))
            if msg.get("model") is not None:
                m = msg["model"]
                self.status = m.summary() + "".join("; " + n for n in m.notes)
                msg["model"] = model_view.View(m, self._aspect())
            if msg.get("pano") is not None:
                msg["pano"] = pano.View(msg["pano"], self._aspect(), self.pano_proj)
            if self.cur is self.active:
                self._set_zone(None)
            if self.look_id != self._pano_id():  # the same file again, as with another depth model, stays zoomed in
                self.look_id = self._pano_id()
                self.look.reset()
            super().handle(msg)
            saved, self.cur.saved = self.cur.saved, None
            if saved is not None:
                scenefile.restore(self.cur, saved, self._aspect())
                self.muted, self.cur.hushed = saved.get("muted") is True or saved.get("hushed") is True, saved.get("hushed") is True
                self._apply_volume()
            elif self.cur.sounds() and not self.cur.heard and any(y.sounds() for y in self.layers if y is not self.cur):
                self.muted = self.cur.hushed = True  # one sound is enough
                self._apply_volume()
            self.nav.poke()
            self._title()
        else:
            super().handle(msg)

    def save_state(self):
        disk = load_settings()
        if "batch" in disk:  # written by the batch converter meanwhile
            self.settings["batch"] = disk["batch"]
        self.settings["light"] = dict(self.world.light.s)
        self.settings["opts"] = {k: self.opts[k] for k in self.KEEP}
        self.settings["fullscreen"] = self.fullscreen
        save_settings(self.settings)

    def run(self, initial_path=None, slideshow=False, more=()):
        """more: what else to open, each in a layer over the one before."""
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
        web = getattr(self, "first_web", None)
        if web:
            self.show_help()
            self.open_web(web)
        elif initial_path and live.is_source(initial_path):  # camera:Name, or a stream link
            self.open_live(initial_path)
        elif initial_path and download.is_url(initial_path):
            self.show_help()
            self.open_url(initial_path)
        elif initial_path:
            self.open(initial_path)
            if slideshow:
                self.set_slideshow(True)
        else:
            self.show_help()
        if more:
            self.open_layers(more)
        threading.Thread(target=scenefile.clean, args=(self.UNPACKED,), daemon=True).start()
        self.toolbar.show()  # shown at start so touch users find it; it hides itself
        self.splash = splash.Splash(self, APP_NAME, APP_VERSION, APP_RELEASED, resource("app.ico"), APP_DIR,
                                    os.path.join(DATA_DIR, "update.log"))
        self.splash.at_start()
        print("[LeiaSR] %s %s ready on %dx%d monitor" % (APP_NAME, APP_VERSION, self.mon["w"], self.mon["h"]),
              flush=True)
        msg = wt.MSG()
        try:
            while self.running:
                if not self.panels.pump():
                    while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, core.PM_REMOVE):
                        user32.TranslateMessage(ctypes.byref(msg))
                        user32.DispatchMessageW(ctypes.byref(msg))
                self.step()
        finally:
            self.save_state()
            if self.recorder or getattr(self, "rec_done", None):  # finish the file properly
                r = self.recorder or self.rec_done
                self.stop_record()
                r.thread.join(15.0)
            if self.scene_busy is not None:
                self.scene_busy.join(10.0)
            if self.export:  # stop it and let it delete its half-written file
                self.export.cancel.set()
                self.export_thread.join(5.0)
            for y in self.layers:
                if y.video:
                    y.video.close()
            if self.panels:
                self.panels.close()
            if self.sharp:
                self.sharp.close()
            if hasattr(self.estimator, "close"):
                self.estimator.close()
            self.plugins.close()
            # Settings are saved and recordings finished. Releasing the 3D runtime has been seen
            # to hang inside the LeiaSR SDK; don't leave a process without a window behind.
            threading.Thread(target=_exit_watchdog, args=(8.0,), daemon=True).start()
            self.sr.stop()
            core.opengl32.wglMakeCurrent(None, None)
            core.opengl32.wglDeleteContext(self.hglrc)
            user32.DestroyWindow(self.hwnd)


def _exit_watchdog(secs):
    time.sleep(secs)
    print("[LeiaSR] the 3D runtime did not shut down within %d s; ending the process" % secs, flush=True)
    os._exit(0)


def convert_cli(a):
    """--convert: headless batch conversion; progress goes to stdout (the log in the exe)."""
    files = convert.collect(a.file, a.recursive, [a.out] if a.out else [])
    if not files:
        print("No pictures or videos found in: %s" % " ".join(a.file), flush=True)
        return 2
    opts = convert.default_opts(depth_strength=a.strength, depth_focus=a.focus, swap=a.swap,
                                layout=a.layout, half={"half": True, "full": False}.get(a.half),
                                quality=a.quality, pad169=not a.no_pad)
    model = a.model or load_settings().get("depth_model", depth_models.DEFAULT)
    if model not in depth_models.MODELS or not depth_models.available(model):
        print("The %s depth model is not available; using Small" % model, flush=True)
        model = depth_models.DEFAULT
    plugs = None
    if a.plugins:
        settings = load_settings()
        settings["plugins"] = dict(settings.get("plugins") or {}, on=True)  # W in the viewer doesn't count here
        plugs = plugin_host.Manager(settings, APP_DIR, DATA_DIR)
        print("Plugins: %s" % (", ".join(p.name for p in plugs.active(False)) or "none is turned on in the viewer"), flush=True)
    conv = convert.Converter(_shared_estimator(model), plugs)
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
    if plugs:
        plugs.close()
    return 1 if failed else 0


def model_path(key):
    """The depth model's file; the bundled Small one when the chosen one isn't on disk."""
    return depth_models.find(key) or depth_models.find(depth_models.DEFAULT) or resource(
        "models", depth_models.MODELS[depth_models.DEFAULT]["file"])


def make_estimator(key):
    """The depth model: Depth Anything V2 with ONNX Runtime, or Apple Depth Pro 2 in its PyTorch helper."""
    m = depth_models.MODELS.get(key, {})
    if m.get("kind") == "torch" and depth_models.TORCH:
        return depthpro.DepthProEstimator(depth_models.TORCH, m["checkpoint"], DATA_DIR)
    import depth
    return depth.DepthEstimator(model_path(key))


def _shared_estimator(key=depth_models.DEFAULT):
    lock, box = threading.Lock(), []

    def get():
        with lock:
            if not box:
                box.append(make_estimator(key))
            return box[0]
    return get


def main():
    ap = argparse.ArgumentParser(prog=APP_NAME)
    ap.add_argument("file", nargs="*",
                    help="picture, video, 3D model, folder, play list, link or camera:Name to open (or files to convert)")
    ap.add_argument("--monitor", type=int, default=-1, help="display index (-1 = primary)")
    ap.add_argument("--fullscreen", action="store_true")
    ap.add_argument("--windowed", action="store_true")
    ap.add_argument("--slideshow", action="store_true", help="start a slideshow of the file's folder")
    ap.add_argument("--layers", action="store_true", help="open all the files and links at once, each in a layer over the one before")
    ap.add_argument("--no-plugins", action="store_true", help="start with plugins off (W turns them on), if one gives trouble")
    ap.add_argument("--batch", action="store_true", help="open the batch converter window")
    ap.add_argument("--register", action="store_true",
                    help="let browsers open leiasr:// links with this viewer (done at every start of the app)")
    ap.add_argument("--unregister", action="store_true", help="remove the leiasr:// link handler")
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
    cv.add_argument("--model", choices=depth_models.KEYS,
                    help="AI depth model (default: the one picked in the viewer; Large must be downloaded there)")
    cv.add_argument("--quality", type=int, default=95, help="JPEG/WebP quality")
    cv.add_argument("--no-pad", action="store_true",
                    help="keep the picture's own shape (default: pad each view to 16:9 with black bars)")
    cv.add_argument("--plugins", action="store_true", help="use the plugins that are turned on in the viewer")
    cv.add_argument("--recursive", action="store_true", help="include subfolders")
    cv.add_argument("--overwrite", action="store_true", help="replace existing output files")
    a = ap.parse_args()
    if a.unregister:
        weblink.unregister()
        print("leiasr:// links are no longer handled")
        return
    if FROZEN or a.register:  # the portable app keeps the handler pointing at wherever it is now
        try:
            exe = sys.executable
            script = None if FROZEN else os.path.abspath(__file__)
            if not FROZEN and os.path.basename(exe).lower() == "python.exe":
                exe = os.path.join(os.path.dirname(exe), "pythonw.exe")
            weblink.register(weblink.command_for(exe, script), '"%s",0' % sys.executable if FROZEN
                             else resource("app.ico"))
        except OSError as e:
            print("[LeiaSR] could not register leiasr:// links: %s" % e, flush=True)
        if a.register:
            print("leiasr:// links now open with " + weblink.registered_command())
            return
    web = None
    if a.file and weblink.is_link(a.file[0]):
        try:
            web = weblink.parse(a.file[0])
        except ValueError as e:
            message_box("Can't open the link from the browser: %s" % e)
            return
        a.file = [web["url"]]
    settings = load_settings()
    if a.convert:
        sys.exit(convert_cli(a))
    if a.batch:
        import batch_ui
        batch_ui.run(a.file, settings, SETTINGS, _shared_estimator(settings.get("depth_model", depth_models.DEFAULT)), APP_NAME, resource("app.ico"),
                     plugin_host.Manager(settings, APP_DIR, DATA_DIR))
        return
    path = None
    if a.file:
        path = (a.file[0] if opens(a.file[0]) or live.is_source(a.file[0])
                or download.is_url(a.file[0]) else first_in_folders(a.file[:1]))
    fullscreen = a.fullscreen or (not a.windowed and settings.get("fullscreen", False))
    try:
        app = App(a.monitor, fullscreen, settings)
        if a.no_plugins:
            app.plugins.s["on"] = False
        if web:  # opened (or added to the play list) as if it came from a running viewer
            app.first_web, path = web, None
        app.run(path, a.slideshow, a.file[1:] if a.layers else ())
    except Exception as e:
        traceback.print_exc()
        message_box(str(e) + "\n\nLog: " + LOG)
        sys.exit(1)


if __name__ == "__main__":
    main()
