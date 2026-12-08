"""
The Windows clipboard for the viewer: copy files and pictures out, read pictures, files and
file paths in.
"""

import ctypes
import ctypes.wintypes as wt
import io
import struct
import time

import numpy as np

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32.OpenClipboard.argtypes = [wt.HWND]
user32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
user32.SetClipboardData.restype = wt.HANDLE
user32.GetClipboardData.argtypes = [wt.UINT]
user32.GetClipboardData.restype = wt.HANDLE
user32.IsClipboardFormatAvailable.argtypes = [wt.UINT]
user32.RegisterClipboardFormatW.argtypes = [wt.LPCWSTR]
user32.RegisterClipboardFormatW.restype = wt.UINT
kernel32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wt.HGLOBAL
kernel32.GlobalLock.argtypes = [wt.HGLOBAL]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = [wt.HGLOBAL]
kernel32.GlobalFree.argtypes = [wt.HGLOBAL]
kernel32.GlobalSize.argtypes = [wt.HGLOBAL]
kernel32.GlobalSize.restype = ctypes.c_size_t

CF_UNICODETEXT, CF_DIB, CF_HDROP, CF_DIBV5 = 13, 8, 15, 17
GMEM_MOVEABLE = 0x0002
CF_PNG = user32.RegisterClipboardFormatW("PNG")
CF_DROPEFFECT = user32.RegisterClipboardFormatW("Preferred DropEffect")
DROPEFFECT_COPY = 1


def _open(hwnd):
    """Another program may hold the clipboard for a moment: retry briefly."""
    for _ in range(20):
        if user32.OpenClipboard(hwnd):
            return True
        time.sleep(0.025)
    return False


def _put(fmt, data):
    h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not h:
        raise MemoryError("no memory for the clipboard")
    p = kernel32.GlobalLock(h)
    ctypes.memmove(p, data, len(data))
    kernel32.GlobalUnlock(h)
    if not user32.SetClipboardData(fmt, h):
        kernel32.GlobalFree(h)  # still ours if the clipboard did not take it
        raise ctypes.WinError(ctypes.get_last_error())


def encode_picture(rgb):
    """RGB uint8 -> {format: bytes}: a DIB for every program, PNG for those that prefer it."""
    from PIL import Image
    im = Image.fromarray(np.ascontiguousarray(rgb))
    bmp = io.BytesIO()
    im.save(bmp, "BMP")
    png = io.BytesIO()
    im.save(png, "PNG", compress_level=1)  # fast: big side-by-side pictures
    return {CF_DIB: bmp.getvalue()[14:], CF_PNG: png.getvalue()}  # a DIB is a BMP minus its file header


def encode_files(paths):
    """Files as Explorer copies them: paste puts copies of them where it is pasted."""
    names = ("\0".join(paths) + "\0\0").encode("utf-16-le")
    return {CF_HDROP: struct.pack("<IiiII", 20, 0, 0, 0, 1) + names,  # DROPFILES, wide names
            CF_DROPEFFECT: struct.pack("<I", DROPEFFECT_COPY)}


def write(hwnd, items):
    """Replace the clipboard's contents with {format: bytes}."""
    if not _open(hwnd):
        raise RuntimeError("the clipboard is busy in another program")
    try:
        user32.EmptyClipboard()
        for fmt, data in items.items():
            _put(fmt, data)
    finally:
        user32.CloseClipboard()


def has_content():
    """Something paste could open: a picture, files or text."""
    return any(user32.IsClipboardFormatAvailable(f)
               for f in (CF_HDROP, CF_DIB, CF_DIBV5, CF_PNG, CF_UNICODETEXT))


def _text(hwnd):
    if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT) or not _open(hwnd):
        return None
    try:
        h = user32.GetClipboardData(CF_UNICODETEXT)
        p = kernel32.GlobalLock(h) if h else None
        if not p:
            return None
        try:
            return ctypes.wstring_at(p)
        finally:
            kernel32.GlobalUnlock(h)
    finally:
        user32.CloseClipboard()


def read(hwnd):
    """("files", [paths]) | ("image", PIL image) | ("text", str) | None."""
    from PIL import ImageGrab
    try:
        got = ImageGrab.grabclipboard()  # files, or a picture from PNG / DIB
    except Exception:
        got = None
    if isinstance(got, list) and got:
        return "files", got
    if got is not None and hasattr(got, "size"):
        return "image", got
    text = _text(hwnd)
    return ("text", text) if text and text.strip() else None
