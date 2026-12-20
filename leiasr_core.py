"""
LeiaSR (Simulated Reality) stereo viewer core, vendored from ComfyUI-LeiaSR-Viewer
(sr_viewer.py @ 5ce9a0d) with hooks for the standalone app: per-frame callbacks for
video, a title prefix, and an optional bring-to-front.

Opens a borderless OpenGL window on the 3D monitor (e.g. Samsung Odyssey 3D G90XF),
feeds a side-by-side (L|R) texture to the LeiaSR runtime's PredictingGLWeaver and
lets the runtime do eye-tracked lenticular weaving every frame.

It talks to the installed LeiaSR runtime DLLs directly through ctypes (the exported
C++ API in SimulatedRealityCore / SimulatedRealityOpenGL), so no SDK headers or C++
compiler are required.

Run by the ComfyUI node as a separate process (so a driver/runtime crash can never take
ComfyUI down). It listens on 127.0.0.1 for images from the node.

Standalone test:
    python sr_viewer.py --image some_sbs.png
    python sr_viewer.py --left l.png --right r.png
    python sr_viewer.py --video movie_sbs.mp4 --layout sbs

Keys:  Esc/Q close | S swap eyes | Left/Right convergence (Shift = x5) | 0 reset
       F cycle fit (contain/cover/stretch) | Space pause/play | , . step frame
       [ ] seek video -/+10 s | Home restart video | M mute
"""

import argparse
import ctypes
import ctypes.wintypes as wt
import math
import os
import queue
import sys
import threading
import time
import traceback

import av
import numpy as np
import cv2

import tkloop

# Some ComfyUI node packs set PYOPENGL_PLATFORM=egl for offscreen rendering; this window needs WGL.
os.environ.pop("PYOPENGL_PLATFORM", None)
import OpenGL  # noqa: E402

# The SR weaver issues its own GL calls; a stale error flag from it must not make
# PyOpenGL raise on our next unrelated call.
OpenGL.ERROR_CHECKING = False
from OpenGL import GL  # noqa: E402

AUTHKEY = b"comfyui-leiasr-viewer"

# --------------------------------------------------------------------------------------
# Win32 plumbing
# --------------------------------------------------------------------------------------
user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
opengl32 = ctypes.WinDLL("opengl32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000
WS_OVERLAPPEDWINDOW = 0x00CF0000
WS_EX_APPWINDOW = 0x00040000
CS_OWNDC = 0x0020
WM_SIZE, WM_CLOSE, WM_ERASEBKGND, WM_KEYDOWN = 0x0005, 0x0010, 0x0014, 0x0100
WM_SYSCOMMAND, WM_TIMER, WM_ENTERSIZEMOVE, WM_EXITSIZEMOVE = 0x0112, 0x0113, 0x0231, 0x0232
SC_KEYMENU, SC_CLOSE = 0xF100, 0xF060
GWL_STYLE = -16
SWP_NOZORDER, SWP_FRAMECHANGED, SWP_SHOWWINDOW = 0x0004, 0x0020, 0x0040
PM_REMOVE = 1
SW_SHOW = 5
VK_SHIFT, VK_ESCAPE, VK_SPACE, VK_LEFT, VK_RIGHT = 0x10, 0x1B, 0x20, 0x25, 0x27
VK_PRIOR, VK_NEXT, VK_UP, VK_DOWN, VK_F11 = 0x21, 0x22, 0x26, 0x28, 0x7A
VK_M = 0x4D
VK_HOME, VK_OEM_COMMA, VK_OEM_PERIOD, VK_OEM_4, VK_OEM_6 = 0x24, 0xBC, 0xBE, 0xDB, 0xDD


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("style", wt.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON), ("hCursor", wt.HANDLE),
                ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HICON)]


class PIXELFORMATDESCRIPTOR(ctypes.Structure):
    _fields_ = [("nSize", wt.WORD), ("nVersion", wt.WORD), ("dwFlags", wt.DWORD),
                ("iPixelType", ctypes.c_ubyte), ("cColorBits", ctypes.c_ubyte),
                ("cRedBits", ctypes.c_ubyte), ("cRedShift", ctypes.c_ubyte),
                ("cGreenBits", ctypes.c_ubyte), ("cGreenShift", ctypes.c_ubyte),
                ("cBlueBits", ctypes.c_ubyte), ("cBlueShift", ctypes.c_ubyte),
                ("cAlphaBits", ctypes.c_ubyte), ("cAlphaShift", ctypes.c_ubyte),
                ("cAccumBits", ctypes.c_ubyte), ("cAccumRedBits", ctypes.c_ubyte),
                ("cAccumGreenBits", ctypes.c_ubyte), ("cAccumBlueBits", ctypes.c_ubyte),
                ("cAccumAlphaBits", ctypes.c_ubyte), ("cDepthBits", ctypes.c_ubyte),
                ("cStencilBits", ctypes.c_ubyte), ("cAuxBuffers", ctypes.c_ubyte),
                ("iLayerType", ctypes.c_ubyte), ("bReserved", ctypes.c_ubyte),
                ("dwLayerMask", wt.DWORD), ("dwVisibleMask", wt.DWORD),
                ("dwDamageMask", wt.DWORD)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT),
                ("dwFlags", wt.DWORD)]


user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND,
                                   wt.HMENU, wt.HINSTANCE, wt.LPVOID]
user32.CreateWindowExW.restype = wt.HWND
user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
user32.RegisterClassExW.restype = wt.ATOM
user32.GetDC.argtypes = [wt.HWND]
user32.GetDC.restype = wt.HDC
user32.PeekMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT]
user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.DestroyWindow.argtypes = [wt.HWND]
user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, ctypes.c_void_p]
user32.SetTimer.restype = ctypes.c_size_t
user32.KillTimer.argtypes = [wt.HWND, ctypes.c_size_t]
user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, wt.UINT]
user32.keybd_event.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte, wt.DWORD, ctypes.c_void_p]
user32.GetKeyState.argtypes = [ctypes.c_int]
user32.GetKeyState.restype = ctypes.c_short
user32.SetWindowTextW.argtypes = [wt.HWND, wt.LPCWSTR]
user32.LoadCursorW.argtypes = [wt.HINSTANCE, wt.LPVOID]
user32.LoadCursorW.restype = wt.HANDLE
user32.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.POINTER(MONITORINFO)]
MONITORENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HMONITOR, wt.HDC, ctypes.POINTER(wt.RECT),
                                     wt.LPARAM)
user32.EnumDisplayMonitors.argtypes = [wt.HDC, ctypes.POINTER(wt.RECT), MONITORENUMPROC,
                                       wt.LPARAM]
gdi32.ChoosePixelFormat.argtypes = [wt.HDC, ctypes.POINTER(PIXELFORMATDESCRIPTOR)]
gdi32.SetPixelFormat.argtypes = [wt.HDC, ctypes.c_int, ctypes.POINTER(PIXELFORMATDESCRIPTOR)]
gdi32.SwapBuffers.argtypes = [wt.HDC]
opengl32.wglCreateContext.argtypes = [wt.HDC]
opengl32.wglCreateContext.restype = ctypes.c_void_p
opengl32.wglMakeCurrent.argtypes = [wt.HDC, ctypes.c_void_p]
opengl32.wglDeleteContext.argtypes = [ctypes.c_void_p]
kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
kernel32.GetModuleHandleW.restype = wt.HMODULE


def set_dpi_aware():
    try:  # per-monitor v2 -> real pixel sizes on a 200%-scaled 4K panel
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            user32.SetProcessDPIAware()


def list_monitors():
    mons = []

    def cb(hmon, hdc, rect, lp):
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        user32.GetMonitorInfoW(hmon, ctypes.byref(mi))
        r = mi.rcMonitor
        mons.append(dict(x=r.left, y=r.top, w=r.right - r.left, h=r.bottom - r.top,
                         primary=bool(mi.dwFlags & 1)))
        return True

    user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(cb), 0)
    return mons


# --------------------------------------------------------------------------------------
# LeiaSR runtime via ctypes (exported C++ symbols, MSVC x64 ABI: `this` is first arg)
# --------------------------------------------------------------------------------------
SR_BIN_CANDIDATES = [
    os.environ.get("LEIASR_BIN", ""),
    r"C:\Program Files\LeiaSR\Platform\bin",
    r"C:\Program Files\Simulated Reality\Platform\bin",
]

# NetworkMode 2 = client of the SR Service. Modes 0/1 give the weaver no switchable-lens
# hint, so it silently falls back to 2D (left view only).
SR_NETWORK_CLIENT = 2


class SR_point3d(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double), ("z", ctypes.c_double)]


class SR_eyePair(ctypes.Structure):  # as the runtime fills it: two 8-byte fields, then the eyes in mm
    _fields_ = [("frameTime", ctypes.c_uint64), ("_reserved", ctypes.c_uint64),
                ("left", SR_point3d), ("right", SR_point3d), ("_spare", ctypes.c_double * 8)]


class LeiaSR:
    def __init__(self):
        self.bin = next((p for p in SR_BIN_CANDIDATES
                         if p and os.path.isfile(os.path.join(p, "SimulatedRealityCore.dll"))),
                        None)
        if not self.bin:
            raise RuntimeError("LeiaSR runtime not found (looked in %s). Install the LeiaSR "
                               "platform or set LEIASR_BIN." % SR_BIN_CANDIDATES[1:])
        os.add_dll_directory(self.bin)
        core = ctypes.CDLL(os.path.join(self.bin, "SimulatedRealityCore.dll"))
        gl = ctypes.CDLL(os.path.join(self.bin, "SimulatedRealityOpenGL.dll"))
        vp, u32 = ctypes.c_void_p, ctypes.c_uint

        def bind(dll, sym, restype, *argtypes):
            fn = dll[sym]
            fn.restype, fn.argtypes = restype, list(argtypes)
            return fn

        self._ctx_create = bind(core, "?create@SRContext@SR@@SAPEAV12@W4NetworkMode@12@@Z", vp, ctypes.c_int)
        self._ctx_init = bind(core, "?initialize@SRContext@SR@@QEAAXXZ", None, vp)
        self._ctx_delete = bind(core, "?deleteSRContext@SRContext@SR@@SAXPEAV12@@Z", None, vp)
        self._weaver_ctor = bind(gl, "??0PredictingGLWeaver@SR@@QEAA@AEAVSRContext@1@IIPEAUHWND__@@@Z", vp, vp, vp, u32, u32, vp)
        self._weaver_dtor = bind(gl, "??1PredictingGLWeaver@SR@@QEAA@XZ", None, vp)
        self._set_input = bind(gl, "?setInputFrameBuffer@GLWeaverBase@SR@@QEAAXII@Z", None, vp, u32, u32)
        self._weave = bind(gl, "?weave@GLWeaverBase@SR@@QEAAXII@Z", None, vp, u32, u32)
        try:  # eye positions, for views drawn from where the eyes are (SHARP scenes)
            ft = ctypes.CDLL(os.path.join(self.bin, "SimulatedRealityFaceTrackers.dll"))
            self._tracker_create = bind(ft, "?create@PredictingEyeTracker@SR@@SAPEAV12@AEAVSRContext@2@@Z", vp, vp)
            self._tracker_start = bind(ft, "?start@PredictingEyeTracker@SR@@UEAAXXZ", None, vp)
            self._tracker_predict = bind(ft, "?predict@PredictingEyeTracker@SR@@QEAAX_KAEAUSR_eyePair@@@Z",
                                         None, vp, ctypes.c_uint64, vp)
        except (OSError, AttributeError) as e:
            print("[LeiaSR] eye positions unavailable: %s" % e, flush=True)
            self._tracker_create = None
        self.tracker = None
        self._eyes = SR_eyePair()
        self.ctx = None
        self.weaver = None

    def start(self, hwnd, tex_w, tex_h):
        """Must be called with the GL context current."""
        try:
            self.ctx = self._ctx_create(SR_NETWORK_CLIENT)
        except OSError as e:
            raise RuntimeError("Could not connect to the SR Service (is 'Simulated Reality "
                               "Service' running and the 3D display connected?): %s" % e)
        # Caller-allocated storage for the C++ object; generously larger than its sizeof.
        self._weaver_mem = ctypes.create_string_buffer(1 << 16)
        self.weaver = ctypes.addressof(self._weaver_mem)
        self._weaver_ctor(self.weaver, self.ctx, tex_w, tex_h, hwnd)
        if self._tracker_create:  # made before the context is initialised, like the weaver
            try:
                self.tracker = self._tracker_create(self.ctx)
            except OSError as e:
                print("[LeiaSR] eye tracker unavailable: %s" % e, flush=True)
        self._ctx_init(self.ctx)
        if self.tracker:
            self._tracker_start(self.tracker)

    def eyes(self):
        """((left x, y, z), (right x, y, z)) in mm from the screen's centre (x right, y up, z towards
        you), or None while no face is seen (the runtime then puts both eyes at one default spot)."""
        if not self.tracker:
            return None
        e = self._eyes
        self._tracker_predict(self.tracker, 0, ctypes.byref(e))
        if abs(e.left.x - e.right.x) < 1.0 and abs(e.left.y - e.right.y) < 1.0:
            return None
        return (e.left.x, e.left.y, e.left.z), (e.right.x, e.right.y, e.right.z)

    def set_input(self, fbo, tex):
        self._set_input(self.weaver, fbo, tex)

    def weave(self, w, h):
        self._weave(self.weaver, w, h)

    def stop(self):
        if self.weaver:
            self._weaver_dtor(self.weaver)
            self.weaver = None
        if self.ctx:
            self._ctx_delete(self.ctx)
            self.ctx = None


# --------------------------------------------------------------------------------------
# GPU compositing: fit each view into its half of the SBS texture, or synthesize both
# views from a 2D image + depth map (occlusion-aware backward search along each row).
# --------------------------------------------------------------------------------------
FITS = ["contain", "cover", "stretch"]

VERT = """
#version 130
varying vec2 uv;
void main() { uv = gl_MultiTexCoord0.xy; gl_Position = gl_Vertex; }
"""

FRAG = """
#version 130
uniform sampler2D img;
uniform sampler2D dep;
uniform vec4 rect;    // image placement in canvas uv (x0, y0, w, h), y down
uniform int mode;     // 0 = stereo view, 1 = image + depth
uniform float sgn;    // +1 left eye, -1 right eye
uniform float k;      // half disparity per unit depth, in image widths
uniform float zoom;   // how much the picture is enlarged: its edges are looked for in steps as big as without
uniform float focus;  // depth value that sits on the screen plane
uniform float hole;   // 1: nothing around the picture, so that a layer below shows there; 0: black
uniform sampler2D span;  // the least and the greatest depth that can be met from each place, see SPAN
varying vec2 uv;
const int N = 64;

float shift(float d) { return sgn * k * (d - focus); }

void main() {
    vec2 p = (vec2(uv.x, 1.0 - uv.y) - rect.xy) / rect.zw;
    vec2 gx = dFdx(p), gy = dFdy(p);  // mip level from the unshifted image, not the warp
    if (mode == 1) {
        // Find source x whose shifted position lands on p.x; prefer the nearest surface,
        // and fill disocclusions from the background side of a depth edge.
        float reach = k * max(focus, 1.0 - focus) + 1e-6;
        float stp = 2.0 * reach * zoom / float(N);
        float x0 = p.x - reach;
        // Only where x plus one of the shifts around here makes p.x can there be anything to find: the same is
        // found as in all N steps, and away from depth edges that takes only a few.
        vec2 s = texture2D(span, p).rg;
        s = vec2(shift(s.x), shift(s.y));
        int from = max(1, int(floor((reach - max(s.x, s.y)) / stp)) - 1);
        int to = min(N, int(ceil((reach - min(s.x, s.y)) / stp)) + 2);
        float xa = x0 + stp * float(from - 1);
        float pd = texture2D(dep, vec2(xa, p.y)).r;
        float pe = xa + shift(pd) - p.x;
        float edge = 3.0 / float(textureSize(img, 0).x);
        float best = -1.0;
        float bx = p.x;
        for (int i = from; i <= to; i++) {
            float cx = x0 + stp * float(i);
            float cd = texture2D(dep, vec2(cx, p.y)).r;
            float ce = cx + shift(cd) - p.x;
            if (pe * ce <= 0.0) {
                float rank = min(pd, cd);
                if (rank > best) {
                    best = rank;
                    if (abs(pd - cd) * k > 2.0 * stp)  // depth edge: stretch background,
                        bx = pd < cd ? cx - stp - edge : cx + edge;  // clear of its AA rim
                    else
                        bx = mix(cx - stp, cx, pe / (pe - ce + (pe == ce ? 1.0 : 0.0)));
                }
            }
            pd = cd;
            pe = ce;
        }
        p.x = bx;
    }
    if (p.x < 0.0 || p.x > 1.0 || p.y < 0.0 || p.y > 1.0)
        gl_FragColor = vec4(0.0, 0.0, 0.0, 1.0 - hole);
    else
        gl_FragColor = vec4(textureGrad(img, p, gx, gy).rgb, 1.0);
}
"""

# The least and the greatest depth that FRAG can meet when it looks from anywhere in a small tile of the picture.
SPAN_SIZE = 240, 135
SPAN = """
#version 130
uniform sampler2D dep;
uniform vec2 tiles;
uniform vec2 look;  // how far it looks to the left and to the right, in picture widths
void main() {
    ivec2 size = textureSize(dep, 0);
    vec2 at = floor(gl_FragCoord.xy), full = vec2(size);
    ivec2 a = ivec2(floor((at / tiles - vec2(look.x, 0.0)) * full)) - 2;
    ivec2 b = ivec2(ceil(((at + 1.0) / tiles + vec2(look.y, 0.0)) * full)) + 2;
    a = clamp(a, ivec2(0), size - 1);
    b = clamp(b, ivec2(0), size - 1);
    vec2 s = vec2(1.0, 0.0);
    for (int y = a.y; y <= b.y; y++)
        for (int x = a.x; x <= b.x; x++) {
            float d = texelFetch(dep, ivec2(x, y), 0).r;
            s = vec2(min(s.x, d), max(s.y, d));
        }
    gl_FragColor = vec4(s, 0.0, 1.0);
}
"""


def to_rgb8(a):
    a = np.asarray(a)
    if a.dtype != np.uint8:
        a = np.clip(a.astype(np.float32) * (255.0 if a.max() <= 1.0 else 1.0), 0, 255)
        a = a.astype(np.uint8)
    if a.ndim == 2:
        a = np.stack([a] * 3, -1)
    if a.shape[2] == 4:
        a = a[..., :3]
    return np.ascontiguousarray(a)


def compile_program(vs, fs):
    prog = GL.glCreateProgram()
    for src, kind in ((vs, GL.GL_VERTEX_SHADER), (fs, GL.GL_FRAGMENT_SHADER)):
        sh = GL.glCreateShader(kind)
        GL.glShaderSource(sh, src)
        GL.glCompileShader(sh)
        if not GL.glGetShaderiv(sh, GL.GL_COMPILE_STATUS):
            raise RuntimeError("shader compile failed: %s" % GL.glGetShaderInfoLog(sh))
        GL.glAttachShader(prog, sh)
    GL.glLinkProgram(prog)
    if not GL.glGetProgramiv(prog, GL.GL_LINK_STATUS):
        raise RuntimeError("shader link failed: %s" % GL.glGetProgramInfoLog(prog))
    return prog


def new_texture(mipmaps, nearest=False):
    tex = GL.glGenTextures(1)
    GL.glBindTexture(GL.GL_TEXTURE_2D, tex)
    filt = GL.GL_NEAREST if nearest else GL.GL_LINEAR
    GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER,
                       GL.GL_LINEAR_MIPMAP_LINEAR if mipmaps else filt)
    GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MAG_FILTER, filt)
    GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_S, GL.GL_CLAMP_TO_EDGE)
    GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_T, GL.GL_CLAMP_TO_EDGE)
    return tex


def split_frame(f, layout, invert=False):
    """BGR video frame -> (left, right) RGB views, or (image RGB, depth u8) for "depth"."""
    if layout in ("tb", "bt"):
        h = f.shape[0] // 2
        a, b = f[:h], f[h:2 * h]
    else:
        w = f.shape[1] // 2
        a, b = f[:, :w], f[:, w:2 * w]
    if layout in ("sbs_rl", "bt"):
        a, b = b, a
    a = cv2.cvtColor(a, cv2.COLOR_BGR2RGB)
    if layout == "depth":
        b = 255 - b[..., 1] if invert else np.ascontiguousarray(b[..., 1])
    else:
        b = cv2.cvtColor(b, cv2.COLOR_BGR2RGB)
    return a, b


# --------------------------------------------------------------------------------------
# Audio: PyAV decode -> winmm waveOut (no extra dependency)
# --------------------------------------------------------------------------------------
winmm = ctypes.WinDLL("winmm")
AUDIO_RATE = 48000
WHDR_DONE = 1


class WAVEFORMATEX(ctypes.Structure):
    _fields_ = [("wFormatTag", wt.WORD), ("nChannels", wt.WORD), ("nSamplesPerSec", wt.DWORD),
                ("nAvgBytesPerSec", wt.DWORD), ("nBlockAlign", wt.WORD), ("wBitsPerSample", wt.WORD),
                ("cbSize", wt.WORD)]


class WAVEHDR(ctypes.Structure):
    pass


WAVEHDR._fields_ = [("lpData", ctypes.c_void_p), ("dwBufferLength", wt.DWORD),
                    ("dwBytesRecorded", wt.DWORD), ("dwUser", ctypes.c_size_t), ("dwFlags", wt.DWORD),
                    ("dwLoops", wt.DWORD), ("lpNext", ctypes.POINTER(WAVEHDR)), ("reserved", ctypes.c_size_t)]


class MMTIME(ctypes.Structure):
    _fields_ = [("wType", wt.UINT), ("sample", wt.DWORD), ("pad", wt.DWORD)]


winmm.waveOutOpen.argtypes = [ctypes.POINTER(ctypes.c_void_p), wt.UINT, ctypes.POINTER(WAVEFORMATEX),
                              ctypes.c_size_t, ctypes.c_size_t, wt.DWORD]
for _fn in ("waveOutPrepareHeader", "waveOutUnprepareHeader", "waveOutWrite"):
    getattr(winmm, _fn).argtypes = [ctypes.c_void_p, ctypes.POINTER(WAVEHDR), wt.UINT]
winmm.waveOutGetPosition.argtypes = [ctypes.c_void_p, ctypes.POINTER(MMTIME), wt.UINT]
winmm.waveOutSetVolume.argtypes = [ctypes.c_void_p, wt.DWORD]
winmm.waveOutReset.argtypes = winmm.waveOutClose.argtypes = [ctypes.c_void_p]


class WaveOut:
    """16-bit stereo PCM out of the default device; position() counts samples actually played."""

    def __init__(self, n_bufs=12):
        fmt = WAVEFORMATEX(1, 2, AUDIO_RATE, AUDIO_RATE * 4, 4, 16, 0)
        self.h = ctypes.c_void_p()
        if winmm.waveOutOpen(ctypes.byref(self.h), 0xFFFFFFFF, ctypes.byref(fmt), 0, 0, 0):
            raise RuntimeError("no audio output device")
        self.hdrs = [WAVEHDR() for _ in range(n_bufs)]
        self.data = [None] * n_bufs
        for hd in self.hdrs:
            hd.dwFlags = WHDR_DONE

    def write(self, pcm, abort):
        """Queue PCM bytes; blocks while all buffers are playing. False if aborted."""
        while True:
            i = next((i for i, hd in enumerate(self.hdrs) if hd.dwFlags & WHDR_DONE), None)
            if i is not None:
                break
            if abort():
                return False
            time.sleep(0.005)
        hd, sz = self.hdrs[i], ctypes.sizeof(WAVEHDR)
        if self.data[i] is not None:
            winmm.waveOutUnprepareHeader(self.h, hd, sz)
        self.data[i] = ctypes.create_string_buffer(pcm, len(pcm))
        hd.lpData, hd.dwBufferLength, hd.dwFlags = ctypes.addressof(self.data[i]), len(pcm), 0
        winmm.waveOutPrepareHeader(self.h, hd, sz)
        winmm.waveOutWrite(self.h, hd, sz)
        return True

    def position(self):
        t = MMTIME(2)  # TIME_SAMPLES
        winmm.waveOutGetPosition(self.h, ctypes.byref(t), ctypes.sizeof(t))
        return t.sample / AUDIO_RATE

    def reset(self):
        winmm.waveOutReset(self.h)  # marks every queued buffer done, position back to 0

    def set_volume(self, v):
        x = int(round(min(max(v, 0.0), 1.0) * 0xFFFF))
        winmm.waveOutSetVolume(self.h, x | x << 16)  # right | left

    def close(self):
        self.reset()
        for hd, d in zip(self.hdrs, self.data):
            if d is not None:
                winmm.waveOutUnprepareHeader(self.h, hd, ctypes.sizeof(WAVEHDR))
        winmm.waveOutClose(self.h)


class AudioSource:
    """Plays a file's first audio track from a requested time; the video follows its clock."""

    def __init__(self, path):
        self.c = av.open(path)
        self.stream = self.c.streams.audio[0]
        self.out = WaveOut()
        self.req = None        # ("play", t) or ("stop",)
        self.state = "stopped"  # stopped / playing / eof
        self.base = 0.0
        self.alive = True
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def play(self, t):
        self.state, self.base, self.req = "playing", t, ("play", t)

    def stop(self):
        self.state, self.req = "stopped", ("stop",)

    def time(self):
        return self.base + self.out.position()

    def _pcm(self, t):
        self.c.seek(int(max(0.0, t) * av.time_base))
        rs = av.AudioResampler(format="s16", layout="stereo", rate=AUDIO_RATE)
        acc, n = [], 0
        for frame in self.c.decode(self.stream):
            ft = frame.time
            for o in rs.resample(frame):
                a = o.to_ndarray().reshape(-1, 2)
                if ft is not None:  # drop what precedes t after the keyframe seek
                    skip = int(round((t - ft) * AUDIO_RATE))
                    ft += len(a) / AUDIO_RATE
                    if skip >= len(a):
                        continue
                    a = a[max(skip, 0):]
                acc.append(a)
                n += len(a)
                if n >= AUDIO_RATE // 20:
                    yield np.concatenate(acc).tobytes()
                    acc, n = [], 0
        if acc:
            yield np.concatenate(acc).tobytes()

    def _run(self):
        pcm = None
        while self.alive:
            req, self.req = self.req, None
            if req:
                if pcm:
                    pcm.close()
                    pcm = None
                self.out.reset()
                if req[0] == "play":
                    pcm = self._pcm(req[1])
            if pcm is None:
                time.sleep(0.01)
                continue
            try:
                chunk = next(pcm)
            except StopIteration:
                pcm = None
                self.state = "eof"
                continue
            self.out.write(chunk, lambda: self.req is not None or not self.alive)

    def close(self):
        self.alive = False
        self.thread.join(2.0)
        if not self.thread.is_alive():
            self.out.close()
            self.c.close()


class VideoSource:
    """Decodes a video file on a background thread, a few frames ahead of the playback clock."""

    def __init__(self, path, layout, invert=False, temp=False, frame_fn=None, audio_path=None, duration=0.0):
        """audio_path: where the sound is when it is not in the video (a video site streams the
        two apart); duration: the length when the video does not say (a streamed one)."""
        self.cap = cv2.VideoCapture(path, cv2.CAP_FFMPEG)
        if not self.cap.isOpened():
            raise RuntimeError("cannot open video " + path)
        self.path, self.temp = path, temp
        self.layout, self.invert = layout, invert
        self.frame_fn = frame_fn or (lambda f: split_frame(f, layout, invert))
        self.fps = self.cap.get(cv2.CAP_PROP_FPS) or 30.0
        self.duration = self.cap.get(cv2.CAP_PROP_FRAME_COUNT) / self.fps or duration
        self.q = queue.Queue(maxsize=4)
        self.gen = 0
        self.seek_req = None
        self.sought, self.seeking = 0.0, False
        self.clock = 0.0      # playback position, grows across loops
        self.shown = 0.0      # file time of the frame on screen
        self.pending = None
        self.force = True     # show the next frame whatever its timestamp (start / after seek)
        self.lap = 0.0        # clock - file time of the frame on screen
        self.audio = None
        audio_path = audio_path or path
        with av.open(audio_path) as c:
            has_audio = bool(c.streams.audio)
        if has_audio:
            try:
                self.audio = AudioSource(audio_path)
            except Exception as e:  # play silent rather than not at all
                print("[LeiaSR] audio disabled: %s" % e, flush=True)
        self.audio_hold = 0.0  # no hard resync before this time
        self.cost = 0.0       # seconds frame_fn takes (smoothed): AI depth can be slower than the video
        self.doing = "read"   # what the thread is at: "read", or "make" (frame_fn)
        self.fresh = time.perf_counter()  # when there was last a new picture
        self.alive = True
        self.thread = threading.Thread(target=self._decode, daemon=True)
        self.thread.start()

    def _decode(self):
        gen, lap, last, got = 0, 0.0, 0.0, False
        cost = 0.0
        while self.alive:
            self.doing = "read"
            if self.seek_req is not None:
                t, gen = self.seek_req
                self.seek_req = None
                self.cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
                lap, got = 0.0, False
            if not self.cap.grab():
                if not got:
                    break  # nothing decodable from here
                lap += last + 1.0 / self.fps  # loop
                self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                got = False
                continue
            first = not got
            got = True
            last = self.cap.get(cv2.CAP_PROP_POS_MSEC) / 1000.0
            # a frame that would only be ready after its time is skipped, so a video whose frames
            # take longer to make than they last shows fewer of them but stays with the sound
            if not first and not self.force and lap + last < self.clock + cost:
                continue
            ok, f = self.cap.retrieve()
            if not ok:
                continue
            t0 = time.perf_counter()
            self.doing = "make"
            try:
                pair = self.frame_fn(f)
            except Exception as e:  # keep playing; a bad frame should not end the video
                print("[LeiaSR] frame failed: %s" % e, flush=True)
                continue
            took = min(time.perf_counter() - t0, 1.0)
            if not first:  # the first frame after a start or seek includes warming up (Depth Pro 2: ~20 s)
                cost = self.cost = took if cost == 0.0 else cost + 0.3 * (took - cost)
            item = (gen, lap + last, last, pair)
            while self.alive and self.seek_req is None:
                try:
                    self.q.put(item, timeout=0.05)
                    break
                except queue.Full:
                    pass

    def seek(self, t):
        t = min(max(0.0, t), max(0.0, self.duration - 1.0 / self.fps))
        self.gen += 1
        self.seek_req = (t, self.gen)  # the reading thread takes it away
        self.sought, self.seeking = t, True
        self.clock, self.pending, self.force = t, None, True

    def position(self):
        """Where it is in the file, in seconds."""
        return self.sought if self.seeking else self.clock - self.lap

    def poll(self):
        """Newest decoded frame that is due at the clock, or None."""
        out = None
        while True:
            if self.pending is None:
                try:
                    self.pending = self.q.get_nowait()
                except queue.Empty:
                    return out
            gen, t, file_t, pair = self.pending
            if gen != self.gen:
                self.pending = None
                continue
            if self.force:
                self.force, self.clock, self.seeking = False, t, False
            elif t > self.clock:
                return out
            out, self.shown, self.lap, self.pending = pair, file_t, t - file_t, None
            self.fresh = time.perf_counter()

    def late(self, now):
        """No new picture for longer than they usually take."""
        return now - self.fresh > max(1.0, 3.0 / self.fps, 3.0 * self.cost)

    def waiting(self, playing, now):
        """What keeps the next picture from coming, or ""."""
        if not self.thread.is_alive():
            return ""
        if not self.force and (not playing or not self.late(now)):
            return ""
        return "making the 3D picture\u2026" if self.doing == "make" else "buffering\u2026"

    def sync_audio(self, playing, now):
        """Keep the audio on the video's position and slave the video clock to the sound card."""
        if not playing:
            self.fresh = now
        elif not self.force and self.late(now) and self.doing == "read" and self.pending is None and self.q.empty():
            self.force = True  # the stream stalled: wait with the sound too, and go on where the picture stopped
        a = self.audio
        if a is None:
            return
        vf = self.clock - self.lap
        if not playing or self.force:  # the sound waits for the picture after a start or seek
            if a.state != "stopped":
                a.stop()
        elif a.state == "stopped" or (a.state == "eof" and vf < a.time() - 0.5):
            a.play(vf)
            self.audio_hold = now + 1.0
        elif a.state == "playing" and now > self.audio_hold:
            d = a.time() - vf
            if abs(d) > 0.25:  # seek, loop or a stall
                a.play(vf)
                self.audio_hold = now + 1.0
            else:
                self.clock += 0.05 * d

    def close(self):
        if self.audio:
            self.audio.close()
        self.alive = False
        self.thread.join(2.0)
        if not self.thread.is_alive():
            self.cap.release()
        if self.temp:
            try:
                os.remove(self.path)
            except OSError:
                pass


# --------------------------------------------------------------------------------------
# Viewer
# --------------------------------------------------------------------------------------
class Viewer:
    def __init__(self, monitor=-1, fullscreen=True):
        self.inbox = queue.Queue()
        self.mode = "stereo"  # "stereo": frames are (left, right); "depth": (image, depth u16)
        self.frames = []
        self.frame_i = 0
        self.video = None
        self.last_tick = time.perf_counter()
        self.title_s = -1  # video second shown in the title
        self.muted = False
        self.volume = 1.0
        self.fps = 0.0
        self.playing = True
        self.last_step = time.perf_counter()
        self.opts = dict(fit="contain", par=(1.0, 1.0), convergence=0, swap=False,
                         depth_strength=3.0, depth_focus=0.5, lookaround=True)
        self.flat = False       # 2D: both eyes get the same view, so the picture shows flat
        self.look = None      # zoom for ordinary pictures and videos, see picture.View
        self.scene = None       # a SHARP scene (scene.Scene) drawn instead of the depth views
        self.scene_eyes = None  # the eye positions it was last drawn for
        self.scene_scale = 0.5  # eye views drawn at this fraction of the panel size, then scaled up
        self.model = None       # a 3D model on screen (model_view.View), in mode "model"
        self.model_scale = 0.5  # as scene_scale, for models
        self.pano = None        # where you look in a panorama (pano.View), when the frames hold one
        self.node_opts = {}     # opts as the node last sent them; the difference is what the viewer keys changed
        self.node_id = None     # the ComfyUI node whose content is shown, so its widgets can follow the keys
        self.dirty = True       # recomposite the SBS texture
        self.tex_dirty = False  # upload the current frame
        self.running = True
        self.monitor = monitor
        self.fullscreen = fullscreen
        self.in_sizemove = False
        self.hole = False       # leave what is around the picture see-through: it is drawn over another one

    # ---- window ------------------------------------------------------------------
    def create_window(self):
        set_dpi_aware()
        mons = list_monitors()
        if not mons:
            raise RuntimeError("No monitors found")
        if 0 <= self.monitor < len(mons):
            m = mons[self.monitor]
        else:
            m = next((x for x in mons if x["primary"]), mons[0])
        self.mon = m
        w, h = m["w"] * 2 // 3, m["h"] * 2 // 3
        self.win_rect = (m["x"] + (m["w"] - w) // 2, m["y"] + (m["h"] - h) // 2, w, h)
        self._wndproc = WNDPROC(tkloop.wrap(self._proc))
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.style = CS_OWNDC | 0x0008  # CS_DBLCLKS
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(32512))
        wc.lpszClassName = "LeiaSRStandaloneViewer"
        user32.RegisterClassExW(ctypes.byref(wc))
        style, rect = self._placement(self.fullscreen)
        self.hwnd = user32.CreateWindowExW(WS_EX_APPWINDOW, wc.lpszClassName,
                                           "LeiaSR Viewer", style, *rect,
                                           None, None, hinst, None)
        if not self.hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        self.hdc = user32.GetDC(self.hwnd)
        pfd = PIXELFORMATDESCRIPTOR()
        pfd.nSize = ctypes.sizeof(pfd)
        pfd.nVersion = 1
        pfd.dwFlags = 0x4 | 0x20 | 0x1  # DRAW_TO_WINDOW | SUPPORT_OPENGL | DOUBLEBUFFER
        pfd.cColorBits, pfd.cAlphaBits, pfd.cDepthBits = 32, 8, 24
        pf = gdi32.ChoosePixelFormat(self.hdc, ctypes.byref(pfd))
        gdi32.SetPixelFormat(self.hdc, pf, ctypes.byref(pfd))
        self.hglrc = opengl32.wglCreateContext(self.hdc)
        if not self.hglrc or not opengl32.wglMakeCurrent(self.hdc, self.hglrc):
            raise RuntimeError("Could not create an OpenGL context")
        try:
            from OpenGL.WGL.EXT.swap_control import wglSwapIntervalEXT
            wglSwapIntervalEXT(1)
        except Exception:
            pass
        self.bring_to_front()

    def _placement(self, fullscreen):
        if fullscreen:
            m = self.mon
            return WS_POPUP | WS_VISIBLE, (m["x"], m["y"], m["w"], m["h"])
        return WS_OVERLAPPEDWINDOW | WS_VISIBLE, self.win_rect

    def set_fullscreen(self, fullscreen):
        if fullscreen == self.fullscreen:
            return
        if fullscreen:  # remember the framed window so F11 returns to it
            r = wt.RECT()
            user32.GetWindowRect(self.hwnd, ctypes.byref(r))
            self.win_rect = (r.left, r.top, r.right - r.left, r.bottom - r.top)
        self.fullscreen = fullscreen
        style, rect = self._placement(fullscreen)
        user32.SetWindowLongPtrW(self.hwnd, GWL_STYLE, style)
        user32.SetWindowPos(self.hwnd, None, *rect,
                            SWP_NOZORDER | SWP_FRAMECHANGED | SWP_SHOWWINDOW)
        self.dirty = True

    def bring_to_front(self):
        # Launched from ComfyUI (a background process), so Windows' focus-steal guard
        # would otherwise leave the window behind the browser.
        flags = 0x0001 | 0x0002 | 0x0040  # SWP_NOSIZE | SWP_NOMOVE | SWP_SHOWWINDOW
        user32.ShowWindow(self.hwnd, SW_SHOW)
        user32.SetWindowPos(self.hwnd, wt.HWND(-1), 0, 0, 0, 0, flags)  # HWND_TOPMOST
        user32.SetWindowPos(self.hwnd, wt.HWND(-2), 0, 0, 0, 0, flags)  # HWND_NOTOPMOST
        user32.keybd_event(0x12, 0, 0, 0)  # tap Alt so SetForegroundWindow is honoured
        user32.SetForegroundWindow(self.hwnd)
        user32.keybd_event(0x12, 0, 2, 0)

    def client_size(self):
        r = wt.RECT()
        user32.GetClientRect(self.hwnd, ctypes.byref(r))
        return max(1, r.right - r.left), max(1, r.bottom - r.top)

    def _proc(self, hwnd, msg, wp, lp):
        if msg == WM_CLOSE:
            self.running = False
            return 0
        if msg == WM_ERASEBKGND:
            return 1
        if msg == WM_SIZE:
            self.dirty = True
            if self.in_sizemove:
                self.step()
        elif msg == WM_ENTERSIZEMOVE:
            # Dragging/resizing the frame runs a modal loop inside DefWindowProc; keep
            # weaving from a timer so the lenticular image stays live meanwhile.
            self.in_sizemove = True
            user32.SetTimer(hwnd, 1, 10, None)
        elif msg == WM_EXITSIZEMOVE:
            self.in_sizemove = False
            user32.KillTimer(hwnd, 1)
        elif msg == WM_TIMER:
            self.step()
            return 0
        elif msg == WM_KEYDOWN:
            self._key(wp)
            return 0
        elif msg == WM_SYSCOMMAND and (wp & 0xFFF0) == SC_KEYMENU:
            return 0  # the Alt tap in bring_to_front would otherwise enter a modal menu loop
        elif msg == WM_SYSCOMMAND and (wp & 0xFFF0) == SC_CLOSE:
            self.close_pressed()  # the window's X, Alt+F4, its menu or the taskbar's; WM_CLOSE from a program quits as before
            return 0
        return user32.DefWindowProcW(hwnd, msg, wp, lp)

    def close_pressed(self):
        self.running = False

    def _key(self, vk):
        shift = user32.GetKeyState(VK_SHIFT) < 0
        o = self.opts
        if vk in (VK_ESCAPE, ord("Q")):
            self.running = False
        elif vk == ord("S"):
            o["swap"] = not o["swap"]
        elif vk in (VK_LEFT, VK_RIGHT):
            o["convergence"] += (-1 if vk == VK_LEFT else 1) * (20 if shift else 4)
        elif vk == ord("0"):
            o["convergence"] = 0
        elif vk == ord("F"):
            o["fit"] = FITS[(FITS.index(o["fit"]) + 1) % len(FITS)]
        elif vk == VK_F11:
            self.set_fullscreen(not self.fullscreen)
        elif vk in (VK_UP, VK_DOWN):
            step = (1.0 if shift else 0.1) * (1 if vk == VK_UP else -1)  # the node widget's step
            o["depth_strength"] = round(max(0.0, o["depth_strength"] + step), 2)
        elif vk in (VK_PRIOR, VK_NEXT):
            step = 0.02 if vk == VK_PRIOR else -0.02
            o["depth_focus"] = round(min(1.0, max(0.0, o["depth_focus"] + step)), 2)
        elif vk == VK_SPACE:
            self.playing = not self.playing
        elif vk == VK_M:
            self.muted = not self.muted
            self._apply_volume()
        elif self.video and vk in (VK_OEM_COMMA, VK_OEM_PERIOD, VK_OEM_4, VK_OEM_6, VK_HOME):
            v = self.video
            if vk == VK_HOME:
                v.seek(0.0)
            elif vk in (VK_OEM_COMMA, VK_OEM_PERIOD):
                v.seek(v.shown + (1 if vk == VK_OEM_PERIOD else -1) / v.fps)
            else:
                v.seek(v.shown + (10.0 if vk == VK_OEM_6 else -10.0))
        elif vk in (VK_OEM_COMMA, VK_OEM_PERIOD) and self.frames:
            self.frame_i = (self.frame_i + (1 if vk == VK_OEM_PERIOD else -1)) % len(self.frames)
            self.tex_dirty = True
        else:
            return
        self.dirty = True
        self._title()

    def _apply_volume(self):
        if self.video and self.video.audio:
            self.video.audio.out.set_volume(0.0 if self.muted else self.volume)

    def _volume_label(self):
        if not self.video.audio:
            return ""
        return " muted" if self.muted else " vol %d%%" % round(self.volume * 100) if self.volume < 1.0 else ""

    def _title(self):
        o = self.opts
        t = self._title_prefix() + "fit=%s conv=%+dpx swap=%s" % (o["fit"], o["convergence"],
                                                            "on" if o["swap"] else "off")
        if self.mode == "model":
            t = self._title_prefix() + "depth=%.2f%% focus=%.2f swap=%s" % (
                o["depth_strength"], o["depth_focus"], "on" if o["swap"] else "off")
        if self.mode == "depth":
            t += " | depth=%.2f%% focus=%.2f" % (o["depth_strength"], o["depth_focus"])
        if self.video and getattr(self.video, "live", False):
            s = int(self.video.shown)
            t += " | LIVE %d:%02d%s%s" % (s // 60, s % 60, "" if self.playing else " paused",
                                          (" | " + self.video.error) if self.video.error else "")
        elif self.video:
            s, d = int(self.video.shown), int(self.video.duration)
            t += " | %d:%02d / %d:%02d%s%s" % (s // 60, s % 60, d // 60, d % 60, "" if self.playing else " paused",
                                               self._volume_label())
        elif len(self.frames) > 1:
            t += " | frame %d/%d" % (self.frame_i + 1, len(self.frames))
        user32.SetWindowTextW(self.hwnd, t)

    def _title_prefix(self):
        return "LeiaSR 3D Viewer | "

    # ---- GL ----------------------------------------------------------------------
    def create_gl(self):
        m = self.mon
        self.eye_w, self.eye_h = m["w"], m["h"]  # per-eye size = panel resolution
        self.tex_w, self.tex_h = self.eye_w * 2, self.eye_h
        self.tex = new_texture(False)
        GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_RGBA8, self.tex_w, self.tex_h, 0,
                        GL.GL_RGB, GL.GL_UNSIGNED_BYTE, None)
        self.fbo = GL.glGenFramebuffers(1)
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, self.fbo)
        GL.glFramebufferTexture2D(GL.GL_FRAMEBUFFER, GL.GL_COLOR_ATTACHMENT0,
                                  GL.GL_TEXTURE_2D, self.tex, 0)
        if GL.glCheckFramebufferStatus(GL.GL_FRAMEBUFFER) != GL.GL_FRAMEBUFFER_COMPLETE:
            raise RuntimeError("SBS framebuffer incomplete")
        GL.glClearColor(0, 0, 0, 1)
        GL.glClear(GL.GL_COLOR_BUFFER_BIT)
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, 0)
        GL.glPixelStorei(GL.GL_UNPACK_ALIGNMENT, 1)
        self.make_textures()
        self.prog = compile_program(VERT, FRAG)
        self.loc = {n: GL.glGetUniformLocation(self.prog, n)
                    for n in ("img", "dep", "rect", "mode", "sgn", "k", "zoom", "focus", "hole", "span")}
        self.span = None  # the depths around each place, for _draw_eyes: made on first use
        self.scene_r = None  # the splat renderer and its framebuffer, made on first use
        self.model_r = None  # the 3D model renderer, likewise
        self.pano_r = None  # the panorama renderer, likewise
        self.dressed = None  # the panorama the source textures are set up for
        self.max_tex = int(GL.glGetIntegerv(GL.GL_MAX_TEXTURE_SIZE))

    def make_textures(self):
        self.view_tex = [new_texture(True), new_texture(True)]  # left/right or image
        self.depth_tex = new_texture(False, nearest=True)  # filtered edges = fake depths

    def upload_frame(self):
        if self.pano is None and self.dressed is not None:
            for t in self.view_tex + [self.depth_tex]:
                self.pano_r.dress(t, None, depth=t is self.depth_tex)
            self.dressed = None
        a, b = self.frames[self.frame_i % len(self.frames)]
        views = [(self.view_tex[0], a)]
        if self.mode == "stereo":
            views.append((self.view_tex[1], b))
        for tex, img in views:
            GL.glBindTexture(GL.GL_TEXTURE_2D, tex)
            GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_RGBA8, img.shape[1], img.shape[0], 0,
                            GL.GL_RGB, GL.GL_UNSIGNED_BYTE, img)
            GL.glGenerateMipmap(GL.GL_TEXTURE_2D)
        if self.mode == "depth":
            u8 = b.dtype == np.uint8  # video depth is 8-bit
            GL.glBindTexture(GL.GL_TEXTURE_2D, self.depth_tex)
            GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_R8 if u8 else GL.GL_R16, b.shape[1], b.shape[0], 0,
                            GL.GL_RED, GL.GL_UNSIGNED_BYTE if u8 else GL.GL_UNSIGNED_SHORT, b)
        GL.glBindTexture(GL.GL_TEXTURE_2D, 0)

    def _rect(self, img, cw, ch, dx, side=0):
        o = self.opts
        h, w = img.shape[:2]
        ew, eh = w * o["par"][0], h * o["par"][1]
        if o["fit"] == "stretch":
            nw, nh = cw, ch
        else:
            s = (min if o["fit"] == "contain" else max)(cw / ew, ch / eh)
            nw, nh = ew * s, eh * s
        x, y, w, h = (cw - nw) / 2 / cw, (ch - nh) / 2 / ch, nw / cw, nh / ch
        if self.look is not None:  # zoomed in on a part of it
            x, y, w, h = self.look.place((x, y, w, h), side)
        return x + dx / cw, y, w, h

    def composite_scene(self):
        import scene as sc
        if self.scene_r is None:
            self.scene_r = sc.SceneRenderer()
            self.scene_fb = (None, 0, 0)
        w = max(16, int(self.eye_w * self.scene_scale))
        h = max(16, int(self.eye_h * self.scene_scale))
        fbo, fw, fh = self.scene_fb
        if (fw, fh) != (w, h):
            if fbo:
                GL.glDeleteFramebuffers(1, [fbo[0]])
                GL.glDeleteTextures([fbo[1]])
            tex = new_texture(False)
            GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_RGBA8, w * 2, h, 0, GL.GL_RGBA, GL.GL_UNSIGNED_BYTE, None)
            fb = GL.glGenFramebuffers(1)
            GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, fb)
            GL.glFramebufferTexture2D(GL.GL_FRAMEBUFFER, GL.GL_COLOR_ATTACHMENT0, GL.GL_TEXTURE_2D, tex, 0)
            fbo = (fb, tex)
            self.scene_fb = (fbo, w, h)
        first = not self.scene.uploaded
        t = time.perf_counter()
        self.scene_r.upload(self.scene)
        for cap in (GL.GL_BLEND, GL.GL_DEPTH_TEST, GL.GL_SCISSOR_TEST, GL.GL_CULL_FACE):
            GL.glDisable(cap)
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, fbo[0])
        GL.glClearColor(0, 0, 0, 0 if self.hole else 1)
        cw, ch = self.client_size()
        o = dict(self.opts)
        if self.look is not None:
            self._rect(self.frames[0][0], cw, ch, 0)  # tells it where the picture is
            o["zoom"] = self.look.z, self.look.x, self.look.y
        self.scene_r.draw(self.scene, sc.eye_positions(self.scene, self.scene_eyes, o), w, h, o, cw / ch)
        GL.glBindFramebuffer(GL.GL_READ_FRAMEBUFFER, fbo[0])
        GL.glBindFramebuffer(GL.GL_DRAW_FRAMEBUFFER, self.fbo)
        GL.glBlitFramebuffer(0, 0, w * 2, h, 0, 0, self.tex_w, self.tex_h, GL.GL_COLOR_BUFFER_BIT, GL.GL_LINEAR)
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, 0)
        if first:
            GL.glFinish()
            print("[LeiaSR] scene of %d splats on %s: first frame %.0f ms (%dx%d per eye)"
                  % (len(self.scene), GL.glGetString(GL.GL_RENDERER).decode(errors="replace"),
                     (time.perf_counter() - t) * 1000, w, h), flush=True)

    def set_scene(self, new):
        if self.scene is not None and self.scene is not new and self.scene_r is not None:
            self.scene_r.release(self.scene)
        self.scene = new
        self.scene_eyes = None

    # ---- panoramas -----------------------------------------------------------------
    def _draw_pano(self, w, h, over, depth, two):
        """The views of the panorama as ordinary pictures: [picture, picture or depth map or None] textures."""
        import pano
        if self.pano_r is None:
            self.pano_r = pano.PanoRenderer()
        v, r = self.pano, self.pano_r
        key = (v.source, v.source.wraps())
        if key != self.dressed:
            self.dressed = key
            for t in self.view_tex:
                r.dress(t, v.source)
            r.dress(self.depth_tex, v.source.depth_source(), depth=True)
        a = r.draw(v, "a", self.view_tex[0], w, h, over)
        return a, r.draw(v, "depth", self.depth_tex, w, h, over) if depth else \
            r.draw(v, "b", self.view_tex[1], w, h, over) if two else None

    def _pano_kind(self):
        """(it has a depth map, it has two views). Looking straight up or down there is no left and right for the
        eyes of a stereo panorama, so planets and tunnels of one show the left view."""
        return self.mode == "depth", self.mode == "stereo" and not self.pano.round()

    def composite_pano(self):
        """Draw the panorama's view as a picture a little wider than the window, then show that like any other."""
        import pano
        o = self.opts
        cw, ch = self.client_size()
        self.pano.aspect = cw / ch
        depth, two = self._pano_kind()
        depth, two = depth and not self.flat, two and not self.flat
        conv = 0.0 if self.flat else o["convergence"] / 2.0 / cw - (pano.STEREO_BACK / 2 if two else 0.0)
        reach = 0.5 * o["depth_strength"] / 100.0
        over = math.ceil((abs(conv) + (reach if depth else 0.0)) * 50 + 0.1) / 50
        a, b = self._draw_pano(int(round(cw * (1 + 2 * over))), ch, over, depth, two)
        rects = [(-over + dx, 1.0, 1 + 2 * over, -1.0) for dx in (conv, -conv)]  # drawn textures are bottom up
        if depth:
            sgn = -1.0 if o["swap"] else 1.0
            eyes = [(a, rects[0], sgn), (a, rects[1], -sgn)]
        else:
            left, right = (a, b if two else a) if not (o["swap"] and two) else (b, a)
            eyes = [(left, rects[0], 1.0), (right, rects[1], -1.0)]
        self._draw_eyes(eyes, depth, reach / (1 + 2 * over), b if depth else self.depth_tex)

    def pano_frame(self, height=2160):
        """What the window shows of the panorama, as a source for convert.render."""
        cw, ch = self.client_size()
        w, h = int(round(height * cw / ch / 2)) * 2, height
        if w > 3840:
            w, h = 3840, int(round(3840 * ch / cw / 2)) * 2
        self.pano.aspect = cw / ch
        depth, two = self._pano_kind()
        try:
            self._draw_pano(w, h, 0.0, depth, two)
            a = self.pano_r.read("a")
            b = self.pano_r.read("depth") if depth else self.pano_r.read("b") if two else a
        finally:
            self.dirty = True
        return {"frames": [(a, b)], "mode": self.mode, "par": (1.0, 1.0)}

    def pano_pair(self, height=1080):
        """The two eyes' views as they are on screen, with the 3D settings in them, as a source for convert.render.
        For recording: quicker than making them from the depth map again."""
        self.composite_pano()
        return self.screen_pair(height)

    def screen_pair(self, height=1080):
        """The two eyes' views as they were last drawn, as a source for convert.render."""
        import pano
        cw, ch = self.client_size()
        w, h = int(round(height * cw / ch / 2)) * 2, height
        if w > 3840:
            w, h = 3840, int(round(3840 * ch / cw / 2)) * 2
        if self.pano_r is None:
            self.pano_r = pano.PanoRenderer()
        out = []
        for i, name in enumerate(("left", "right")):
            fbo, _ = self.pano_r.target(name, w, h)
            GL.glBindFramebuffer(GL.GL_READ_FRAMEBUFFER, self.fbo)
            GL.glBindFramebuffer(GL.GL_DRAW_FRAMEBUFFER, fbo)
            GL.glBlitFramebuffer(i * self.eye_w, 0, (i + 1) * self.eye_w, self.eye_h, 0, 0, w, h,
                                 GL.GL_COLOR_BUFFER_BIT, GL.GL_LINEAR)
            out.append(self.pano_r.read(name))
        return {"frames": [tuple(out)], "mode": "stereo", "par": (1.0, 1.0)}

    # ---- 3D models -----------------------------------------------------------------
    def model_renderer(self):
        if self.model_r is None:
            import model_view
            self.model_r = model_view.ModelRenderer()
        return self.model_r

    def set_model(self, view):
        old, self.model = self.model, view
        if old is not None and self.model_r is not None and (view is None or old.model is not view.model):
            self.model_r.release(old.model)
        self.scene_eyes = None

    def composite_model(self):
        cw, ch = self.client_size()
        eyes = self.model.eyes(self.scene_eyes, cw / ch, self.opts)
        if self.flat:  # 2D: both eyes see it from straight in front
            eyes = [(0.0, 0.0, self.model.dist())] * 2
        r = self.model_renderer()
        r.hole = self.hole
        try:
            r.draw(self.model, eyes, self.fbo, self.eye_w, self.eye_h, self.model_scale, cw / ch, self.opts)
        finally:
            r.hole = False

    def model_frame(self, height=2160, depth=False, now=True):
        """The model as it is turned now, seen from straight in front, as a source for convert.render:
        a left and a right view, or (depth=True) a picture and its depth map. now: see ModelRenderer.picture."""
        cw, ch = self.client_size()
        w, h = int(round(height * cw / ch / 2)) * 2, height
        if w > 3840:
            w, h = 3840, int(round(3840 * ch / cw / 2)) * 2
        r, o = self.model_renderer(), self.opts
        try:
            if depth:
                frame = r.picture(self.model, (0.0, 0.0, self.model.dist()), w, h, o, depth=True, now=now)
            else:  # swapping the eyes is left to convert, as for files
                eyes = self.model.eyes(None, w / h, dict(o, swap=False))
                frame = tuple(r.picture(self.model, e, w, h, o, now=now) for e in eyes)
        finally:
            self.dirty = True
        return {"frames": [frame], "mode": "depth" if depth else "stereo", "par": (1.0, 1.0)}

    def model_failed(self, e):
        """The graphics card couldn't draw the model."""
        print("[LeiaSR] can't draw the 3D model: %s" % e, flush=True)

    def track_scene(self):
        """Redraw the scene when the eyes moved: about 0.3 mm is below what anyone can see."""
        e = self.sr.eyes() if getattr(self, "sr", None) else None
        if e is None:
            if self.scene_eyes is not None:
                self.scene_eyes = None
                self.dirty = True
            return
        e = np.asarray(e)
        old = self.scene_eyes
        if old is None or np.abs(e - old).max() > 0.3:
            self.scene_eyes = e
            self.dirty = True

    def composite(self):
        if self.mode == "model":
            if self.model is not None:
                try:
                    self.composite_model()
                except Exception as e:  # a model too big for the card must not take the viewer down
                    self.set_model(None)
                    self.model_failed(e)
            return
        if self.scene is not None and self.mode == "depth" and not self.flat:
            self.composite_scene()
            return
        if self.pano is not None:
            self.composite_pano()
            return
        o = self.opts
        cw, ch = self.client_size()
        a, b = self.frames[self.frame_i % len(self.frames)]
        conv = o["convergence"] / 2.0
        if self.flat:  # 2D: the same unshifted view for both eyes (for depth, the plain picture)
            tex = self.view_tex[1] if self.mode == "stereo" and o["swap"] else self.view_tex[0]
            img = b if self.mode == "stereo" and o["swap"] else a
            eyes = [(tex, self._rect(img, cw, ch, 0), 0.0)] * 2
        elif self.mode == "stereo":
            views = [(self.view_tex[0], a, 1), (self.view_tex[1], b, -1)]
            if o["swap"]:
                views.reverse()
            eyes = [(views[0][0], self._rect(views[0][1], cw, ch, conv, views[0][2]), 1.0),
                    (views[1][0], self._rect(views[1][1], cw, ch, -conv, views[1][2]), -1.0)]
        else:
            sgn = -1.0 if o["swap"] else 1.0
            eyes = [(self.view_tex[0], self._rect(a, cw, ch, conv), sgn),
                    (self.view_tex[0], self._rect(a, cw, ch, -conv), -sgn)]
        zoom = self.look.z if self.look is not None else 1.0  # the depth on the screen stays the same
        self._draw_eyes(eyes, self.mode == "depth", 0.5 * o["depth_strength"] / 100.0 / zoom, self.depth_tex, zoom)

    def _draw_span(self, depth_tex, k, zoom):
        """The least and the greatest depth around each place in the picture (SPAN) -> its texture."""
        w, h = SPAN_SIZE
        if self.span is None:
            tex = new_texture(False, nearest=True)
            GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_RG16, w, h, 0, GL.GL_RG, GL.GL_UNSIGNED_SHORT, None)
            fbo = GL.glGenFramebuffers(1)
            GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, fbo)
            GL.glFramebufferTexture2D(GL.GL_FRAMEBUFFER, GL.GL_COLOR_ATTACHMENT0, GL.GL_TEXTURE_2D, tex, 0)
            prog = compile_program(VERT, SPAN)
            self.span = prog, fbo, tex, [GL.glGetUniformLocation(prog, n) for n in ("dep", "tiles", "look")]
        prog, fbo, tex, loc = self.span
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, fbo)
        GL.glViewport(0, 0, w, h)
        GL.glUseProgram(prog)
        GL.glUniform1i(loc[0], 0)
        GL.glUniform2f(loc[1], w, h)
        reach = k * max(self.opts["depth_focus"], 1.0 - self.opts["depth_focus"]) + 1e-6  # as in FRAG
        GL.glUniform2f(loc[2], reach, reach * (2.0 * zoom - 1.0))
        GL.glActiveTexture(GL.GL_TEXTURE0)
        GL.glBindTexture(GL.GL_TEXTURE_2D, depth_tex)
        GL.glBegin(GL.GL_QUADS)
        for x, y in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
            GL.glVertex2f(x, y)
        GL.glEnd()
        return tex

    def _draw_eyes(self, eyes, depth, k, depth_tex, zoom=1.0):
        """Both eyes' views, [(texture, placement, left or right)], side by side into the texture to weave."""
        depth = depth and any(sgn for _, _, sgn in eyes)  # in 2D nothing is shifted
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, self.fbo)
        for cap in (GL.GL_BLEND, GL.GL_DEPTH_TEST, GL.GL_SCISSOR_TEST, GL.GL_CULL_FACE):
            GL.glDisable(cap)  # the weaver owns GL state between our passes
        if depth:
            span = self._draw_span(depth_tex, k, zoom)
            GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, self.fbo)
            GL.glActiveTexture(GL.GL_TEXTURE2)
            GL.glBindTexture(GL.GL_TEXTURE_2D, span)
        GL.glUseProgram(self.prog)
        GL.glUniform1i(self.loc["span"], 2)
        GL.glUniform1i(self.loc["img"], 0)
        GL.glUniform1i(self.loc["dep"], 1)
        GL.glUniform1i(self.loc["mode"], 1 if depth else 0)
        GL.glUniform1f(self.loc["k"], k)
        GL.glUniform1f(self.loc["zoom"], zoom)
        GL.glUniform1f(self.loc["focus"], self.opts["depth_focus"])
        GL.glUniform1f(self.loc["hole"], 1.0 if self.hole else 0.0)
        GL.glActiveTexture(GL.GL_TEXTURE1)
        GL.glBindTexture(GL.GL_TEXTURE_2D, depth_tex)
        GL.glActiveTexture(GL.GL_TEXTURE0)
        for i, (tex, rect, sgn) in enumerate(eyes):
            GL.glViewport(i * self.eye_w, 0, self.eye_w, self.eye_h)
            GL.glBindTexture(GL.GL_TEXTURE_2D, tex)
            GL.glUniform4f(self.loc["rect"], *rect)
            GL.glUniform1f(self.loc["sgn"], sgn)
            GL.glBegin(GL.GL_QUADS)
            for u, v in ((0, 0), (1, 0), (1, 1), (0, 1)):
                GL.glTexCoord2f(u, v)
                GL.glVertex2f(u * 2 - 1, v * 2 - 1)
            GL.glEnd()
        GL.glUseProgram(0)
        if depth:
            GL.glActiveTexture(GL.GL_TEXTURE2)
            GL.glBindTexture(GL.GL_TEXTURE_2D, 0)
            GL.glActiveTexture(GL.GL_TEXTURE0)
        GL.glBindTexture(GL.GL_TEXTURE_2D, 0)
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, 0)

    # ---- messages from ComfyUI ----------------------------------------------------
    def handle(self, msg):
        cmd = msg.get("cmd")
        if cmd == "close":
            self.running = False
        elif cmd == "show":
            if self.video:
                self.video.close()
                self.video = None
            self.mode = msg.get("mode", "stereo")
            if "live" in msg:  # a camera, a stream or a video site's video, already connected
                self.video = msg["live"]
                if getattr(self.video, "audio", None):
                    self._apply_volume()
                self.frames = []
            elif "video" in msg:
                self.video = VideoSource(msg["video"], msg["layout"], msg.get("depth_invert", False),
                                         msg.get("temp", False), msg.get("frame_fn"))
                self.volume = float(msg.get("volume", self.volume))
                self._apply_volume()
                self.frames = []
            elif self.mode == "depth":
                self.frames = [(to_rgb8(img), np.ascontiguousarray(d, np.uint16))
                               for img, d in msg["frames"]]
            else:
                self.frames = [(to_rgb8(l), to_rgb8(r)) for l, r in msg["frames"]]
            self.set_scene(msg.get("scene"))
            self.set_model(msg.get("model"))
            self.pano = msg.get("pano")
            self.frame_i = 0
            self.fps = float(msg.get("fps", 0) or 0)
            for k in self.opts:
                if k in msg:
                    self.opts[k] = msg[k]
            self.node_opts = msg.get("node_opts", {k: msg[k] for k in self.opts if k in msg})
            self.node_id = msg.get("node_id")
            if "fullscreen" in msg:
                self.set_fullscreen(bool(msg["fullscreen"]))
            self.tex_dirty = True
            self._title()
            if msg.get("front", True):
                self.bring_to_front()

    def serve(self, port):
        from multiprocessing.connection import Listener
        try:
            listener = Listener(("127.0.0.1", port), authkey=AUTHKEY)
        except OSError as e:
            print("[LeiaSR] port %d busy, IPC disabled: %s" % (port, e), flush=True)
            return

        def loop():
            while self.running:
                try:
                    conn = listener.accept()
                except Exception:
                    continue
                try:
                    msg = conn.recv()
                    if msg.get("cmd") == "ping":
                        conn.send({"ok": True, "monitor": self.monitor, "eye": (self.eye_w, self.eye_h),
                                   "opts": dict(self.opts), "node_opts": self.node_opts,
                                   "node_id": self.node_id})
                    else:
                        self.inbox.put(msg)
                        conn.send({"ok": True})
                except Exception as e:
                    try:
                        conn.send({"ok": False, "error": str(e)})
                    except Exception:
                        pass
                finally:
                    conn.close()

        threading.Thread(target=loop, daemon=True).start()

    # ---- main loop ---------------------------------------------------------------
    def step(self):
        while not self.inbox.empty():
            self.handle(self.inbox.get_nowait())
        now = time.perf_counter()
        dt, self.last_tick = now - self.last_tick, now
        self.advance(now, dt)
        self.draw_picture()
        w, h = self.client_size()
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, 0)
        GL.glViewport(0, 0, w, h)
        GL.glClear(GL.GL_COLOR_BUFFER_BIT)
        self.sr.weave(w, h)  # eye-tracked lenticular interlace into the back buffer
        self.draw_over(w, h)
        gdi32.SwapBuffers(self.hdc)

    def model_news(self):
        return self.model_r is not None and self.model_r.news()

    def advance(self, now, dt):
        """The next picture of a video, if it is time, and what else moves; a new picture goes to the graphics card."""
        if self.video:
            if self.playing:
                self.video.clock += dt
            pair = self.video.poll()
            self.video.sync_audio(self.playing, now)
            if pair:
                shown = int(self.video.shown)
                self.frames = [pair]
                self.tex_dirty = True
                if shown != self.title_s:
                    self.title_s = shown
                    self._title()
        if self.scene is not None or (self.model is not None and self.mode == "model"):
            self.track_scene()
        if self.model is not None and self.mode == "model":
            cw, ch = self.client_size()
            if self.model.settle(min(dt, 0.1), cw / ch, self.opts):
                self.dirty = True
            if self.model_news():
                self.dirty = True
        if self.fps > 0 and self.playing and len(self.frames) > 1:
            now = time.perf_counter()
            if now - self.last_step >= 1.0 / self.fps:
                self.frame_i = (self.frame_i + 1) % len(self.frames)
                self.last_step = now
                self.tex_dirty = True
                self._title()
        if self.frames and self.tex_dirty:
            self.upload_frame()
            self.tex_dirty = False
            self.dirty = True

    def draw_picture(self):
        """Into the texture to weave, if it changed."""
        if self.frames and self.dirty:
            self.composite()
            self.dirty = False

    def draw_over(self, w, h):
        """Draw in plain 2D on top of the woven picture."""

    def run(self, port=None, initial=None):
        self.create_window()
        self.create_gl()
        self.sr = LeiaSR()
        self.sr.start(self.hwnd, self.tex_w, self.tex_h)
        self.sr.set_input(self.fbo, self.tex)
        if initial:
            self.handle(initial)
        if port:
            self.serve(port)
        print("[LeiaSR] viewer ready on %dx%d monitor at (%d,%d)" %
              (self.mon["w"], self.mon["h"], self.mon["x"], self.mon["y"]), flush=True)
        self._title()
        msg = wt.MSG()
        try:
            while self.running:
                while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
                self.step()
        finally:
            if self.video:
                self.video.close()
            self.sr.stop()
            opengl32.wglMakeCurrent(None, None)
            opengl32.wglDeleteContext(self.hglrc)
            user32.DestroyWindow(self.hwnd)


def load_rgb(path):
    img = cv2.imread(path, cv2.IMREAD_COLOR)
    if img is None:
        raise SystemExit("cannot read " + path)
    return cv2.cvtColor(img, cv2.COLOR_BGR2RGB)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--monitor", type=int, default=-1)
    ap.add_argument("--windowed", action="store_true")
    ap.add_argument("--image", help="side-by-side L|R image, or the 2D image with --depth")
    ap.add_argument("--depth", help="depth map for --image (white = near)")
    ap.add_argument("--video", help="video file; views split per --layout")
    ap.add_argument("--layout", default="sbs", choices=["sbs", "sbs_rl", "tb", "bt", "depth"],
                    help="--video frame layout; depth = 2D image | depth map side by side")
    ap.add_argument("--left")
    ap.add_argument("--right")
    a = ap.parse_args()
    initial = None
    if a.video:
        initial = {"cmd": "show", "mode": "depth" if a.layout == "depth" else "stereo",
                   "video": os.path.abspath(a.video), "layout": a.layout}
    elif a.image and a.depth:
        d = cv2.imread(a.depth, cv2.IMREAD_GRAYSCALE | cv2.IMREAD_ANYDEPTH)
        d = (d.astype(np.float32) / np.iinfo(d.dtype).max * 65535).astype(np.uint16)
        initial = {"cmd": "show", "mode": "depth", "frames": [(load_rgb(a.image), d)]}
    elif a.image:
        sbs = load_rgb(a.image)
        hw = sbs.shape[1] // 2
        initial = {"cmd": "show", "frames": [(sbs[:, :hw], sbs[:, hw:2 * hw])]}
    elif a.left and a.right:
        initial = {"cmd": "show", "frames": [(load_rgb(a.left), load_rgb(a.right))]}
    try:
        Viewer(a.monitor, not a.windowed).run(port=a.port or None, initial=initial)
    except Exception:
        traceback.print_exc()
        sys.stdout.flush()
        sys.exit(1)


if __name__ == "__main__":
    main()
