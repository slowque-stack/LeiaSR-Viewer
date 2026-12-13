"""
Windows' own file dialogs and message boxes, for the viewer's tkinter windows (through Panels.modal).

Not tkinter's filedialog and messagebox: those wait inside Tk, which goes on calling Python meanwhile. The 3D window is
drawn from a timer then, and talks to Tk as well; Tk loses track of Python's thread state and the program dies
("PyEval_RestoreThread"). Called through ctypes, Tk just waits.
"""

import ctypes
import ctypes.wintypes as wt
import os
import uuid

import theme

user32 = ctypes.WinDLL("user32", use_last_error=True)
comdlg32 = ctypes.WinDLL("comdlg32", use_last_error=True)
EXPLORER, MUST_EXIST, PATH_MUST_EXIST, NO_CHANGE_DIR = 0x00080000, 0x00001000, 0x00000800, 0x00000008
ASK_OVERWRITE, HIDE_READ_ONLY, MANY = 0x00000002, 0x00000004, 0x00000200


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


def _ask(call, owner, title, types, folder, name, flags, ext=None, first=None):
    """types: [(label, "*.a;*.b")]. -> the buffer with what was picked, or None. first: [the type shown, from 0], changed to the
    one picked."""
    buf = ctypes.create_unicode_buffer(name or "", 65536)
    ofn = OPENFILENAMEW()
    ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
    ofn.hwndOwner = owner
    ofn.lpstrFilter = "".join("%s\0%s\0" % t for t in types) + "\0"
    ofn.lpstrFile = ctypes.cast(buf, wt.LPWSTR)
    ofn.nMaxFile = len(buf)
    ofn.lpstrInitialDir = folder or None
    ofn.lpstrTitle = title
    ofn.lpstrDefExt = ext
    ofn.nFilterIndex = first[0] + 1 if first else 0
    ofn.Flags = EXPLORER | PATH_MUST_EXIST | NO_CHANGE_DIR | HIDE_READ_ONLY | flags
    ok = call(ctypes.byref(ofn))
    if first:
        first[0] = max(0, ofn.nFilterIndex - 1)
    return buf if ok else None


def open_file(owner, title, types, folder=None):
    """-> the path, or ""."""
    buf = _ask(comdlg32.GetOpenFileNameW, owner, title, types, folder, "", MUST_EXIST)
    return buf.value if buf else ""


def open_files(owner, title, types, folder=None):
    buf = _ask(comdlg32.GetOpenFileNameW, owner, title, types, folder, "", MUST_EXIST | MANY)
    parts = buf[:].split("\0\0", 1)[0].split("\0") if buf else []  # one path, or the folder and then the names
    return [parts[0].rstrip("\\") + "\\" + n for n in parts[1:]] if len(parts) > 1 else [p for p in parts if p]


def save_file(owner, title, types, folder=None, name="", ext=None, first=None):
    """ext, without its dot, is added to a name that has none. first: see _ask."""
    buf = _ask(comdlg32.GetSaveFileNameW, owner, title, types, folder, name, ASK_OVERWRITE, ext, first)
    return buf.value if buf else ""


def yes_no(owner, title, text, warning=False):
    """warning: No is the answer that Enter gives."""
    return theme.message(owner, text, title, 0x4 | (0x30 | 0x100 if warning else 0x20)) == 6


def error(owner, title, text):
    theme.message(owner, text, title, 0x10)


def tell(owner, title, text):
    theme.message(owner, text, title, 0x40)


class SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [("hwnd", wt.HWND), ("wFunc", wt.UINT), ("pFrom", wt.LPCWSTR), ("pTo", wt.LPCWSTR), ("fFlags", wt.WORD),
                ("fAnyOperationsAborted", wt.BOOL), ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wt.LPCWSTR)]


def recycle(owner, path):
    """Move a file or folder to the Recycle Bin. -> whether it went. Windows asks if it doesn't fit in there."""
    op = SHFILEOPSTRUCTW(owner, 3, path + "\0", None, 0x40 | 0x10 | 0x4 | 0x400 | 0x4000)  # delete: ALLOWUNDO |
    # NOCONFIRMATION | SILENT | NOERRORUI | WANTNUKEWARNING
    done = ctypes.WinDLL("shell32").SHFileOperationW(ctypes.byref(op))
    return done == 0 and not op.fAnyOperationsAborted and not os.path.lexists(path)


# ---- a folder: the same dialog as for files, which only COM offers ------------------------------------
def _guid(s):
    return ctypes.create_string_buffer(uuid.UUID(s).bytes_le, 16)


def _call(obj, n, *args):
    """Method n of a COM object. Pointers, strings and numbers only."""
    table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    types = [ctypes.c_wchar_p if isinstance(a, str) else ctypes.c_uint if isinstance(a, int) else ctypes.c_void_p
             for a in args]
    return ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *types)(table[n])(obj, *args)


def open_folder(owner, title, folder=None):
    """-> the path, or ""."""
    ole32, shell32 = ctypes.WinDLL("ole32"), ctypes.WinDLL("shell32")
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    ole32.CoCreateInstance.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.c_void_p, ctypes.c_void_p]
    shell32.SHCreateItemFromParsingName.argtypes = [wt.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    started = ole32.CoInitializeEx(None, 2) >= 0  # COINIT_APARTMENTTHREADED
    dlg, item, name = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    try:
        if ole32.CoCreateInstance(_guid("dc1c5a9c-e88a-4dde-a5a1-60f82a20aef7"), None, 1,
                                  _guid("d57c7288-d4ad-4768-be02-9d969532d960"), ctypes.byref(dlg)) < 0:
            return ""
        _call(dlg, 9, 0x20 | 0x40 | 0x800 | 0x8)  # SetOptions: folders, on disk, that exist; keep the current directory
        _call(dlg, 17, title)
        if folder and shell32.SHCreateItemFromParsingName(
                folder, None, _guid("43826d1e-e718-42ee-bc55-a1e261c37bfe"), ctypes.byref(item)) >= 0:
            _call(dlg, 12, item)  # SetFolder
            _call(item, 2)
            item = ctypes.c_void_p()
        if _call(dlg, 3, wt.HWND(owner)) != 0 or _call(dlg, 20, ctypes.byref(item)) < 0:  # Show, GetResult
            return ""
        if _call(item, 5, 0x80058000, ctypes.byref(name)) < 0:  # GetDisplayName: its path
            return ""
        path = ctypes.wstring_at(name.value)
        ole32.CoTaskMemFree(name)
        return path
    finally:
        for o in (item, dlg):
            if o:
                _call(o, 2)  # Release
        if started:
            ole32.CoUninitialize()
