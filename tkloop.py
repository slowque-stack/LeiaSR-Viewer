"""
The viewer's own windows and tkinter's in one thread.

While Tcl works, tkinter notes which Python thread it belongs to, and takes that note away again when a call into Tcl is
over. So two things end the program ("PyEval_RestoreThread"):
- a window procedure of ours that Tcl's message loop calls, and that uses tkinter: when it is done the note is gone, and
  the next event handler of tkinter finds none. wrap() has such a call go through a Tcl command, which puts the note back.
- tkinter's windows getting messages from a loop outside Tcl, when that makes Tk call Python, as it does while a window is
  dragged. So Tcl's loop is the only one while there are tkinter windows (Panels.pump), and those are locked while a
  dialog of Windows runs its own (locked()).
"""

import contextlib
import ctypes
import ctypes.wintypes as wt
import sys
import traceback

user32 = ctypes.WinDLL("user32")
ENUM = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
user32.EnumThreadWindows.argtypes = [wt.DWORD, ENUM, wt.LPARAM]
user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.EnableWindow.argtypes = [wt.HWND, wt.BOOL]
user32.IsWindowEnabled.argtypes = [wt.HWND]

_tcl = _interp = None
_calls = []


def start(root):
    global _tcl, _interp
    k = ctypes.WinDLL("kernel32")
    k.GetModuleHandleW.restype, k.GetModuleHandleW.argtypes = ctypes.c_void_p, [wt.LPCWSTR]
    _tcl = ctypes.CDLL("tcl86t.dll", handle=k.GetModuleHandleW("tcl86t.dll"))  # the one tkinter has loaded
    _tcl.Tcl_Eval.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    _interp = root.tk.interpaddr()
    root.tk.createcommand("leiasr_window", lambda: _calls[-1]())


def stop():
    global _interp
    _interp = None


def wrap(proc):
    """proc, a window procedure, so that Tcl's message loop may call it too."""
    def call(hwnd, msg, wp, lp):
        # called by Windows; what Python was doing is what led there: a function of tkinter, or of our own
        if _interp is None or not sys._getframe(1).f_globals.get("__name__", "").startswith("tkinter"):
            return proc(hwnd, msg, wp, lp)
        got = [0]

        def run():
            try:
                got[0] = proc(hwnd, msg, wp, lp)
            except Exception:
                traceback.print_exc()
        _calls.append(run)
        try:
            _tcl.Tcl_Eval(_interp, b"leiasr_window")
        finally:
            _calls.pop()
        return got[0]
    return call


@contextlib.contextmanager
def locked(owner=None):
    """While a dialog of Windows is open: no clicks for tkinter's windows. The dialog does that for its owner itself."""
    windows = []

    @ENUM
    def found(hwnd, _):
        name = ctypes.create_unicode_buffer(32)
        user32.GetClassNameW(hwnd, name, 32)
        if name.value == "TkTopLevel" and hwnd != owner and user32.IsWindowEnabled(hwnd):
            windows.append(hwnd)
        return True
    user32.EnumThreadWindows(ctypes.WinDLL("kernel32").GetCurrentThreadId(), found, 0)
    for h in windows:
        user32.EnableWindow(h, False)
    try:
        yield
    finally:
        for h in windows:
            user32.EnableWindow(h, True)
