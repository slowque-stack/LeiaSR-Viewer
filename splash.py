"""
The splash screen: what the viewer is, its version and when it came out, and whether GitHub has a newer one.

It shows over the 3D window when the viewer starts, and from About on the toolbar. Without a newer version it goes
away by itself after a few seconds (not while the mouse is on it). With one it stays, and offers to update: the
built viewer downloads the new zip and puts it in place of itself (updates.py); running from source, the release
page opens. "Show this at start" switches the start-up splash off; the check for a newer version still runs then,
and the splash comes only when there is one, unless you skipped that version.
"""

import ctypes
import ctypes.wintypes as wt
import datetime
import os
import queue
import threading
import tkinter as tk
from tkinter import ttk

import updates

SECONDS = 7  # shown at start, with nothing to offer
ABOUT = ("Made for Leia 3D displays. It shows photos, videos, panoramas, cameras, streams and 3D models in 3D, "
         "whether they are side by side already or 2D. 2D pictures and videos get their depth from AI as you watch; Apple SHARP turns a photo into "
         "a scene to look around in. Plugins add upscaling, cut-outs, 3D worlds and AI search.")


def nice_date(iso):
    try:
        d = datetime.date.fromisoformat(iso[:10])
    except (TypeError, ValueError):
        return iso or ""
    return "%d %s %d" % (d.day, d.strftime("%B"), d.year)


class Splash:
    def __init__(self, app, name, version, released, icon, app_dir, log):
        self.app, self.name, self.version, self.released = app, name, version, released
        self.icon, self.app_dir, self.log = icon, app_dir, log
        self.top = None
        self.found = None       # GitHub's newest release, once known
        self.done = queue.Queue()
        self.cancel = False
        self.close_job = None
        self.check_failed = False
        self.busy = False       # downloading
        self.polling = False    # _poll is waiting for the threads' answers

    @property
    def settings(self):
        return self.app.settings

    # ---- when it shows ---------------------------------------------------------------------------------
    def at_start(self):
        """The viewer has started: the splash, unless switched off; and the check for a newer version."""
        failed = self._last_update_failed()
        if self.settings.get("splash", True) or failed:
            self.show(auto_close=not failed)
        if failed:
            self._say("The last update didn't work: %s. This is still version %s." % (failed, self.version),
                      self.app.panels.colors.bad)
            return  # the offer comes with the next start, or About
        if self.settings.get("update_check", True):
            self.check(quiet=not self.settings.get("splash", True))

    def _last_update_failed(self):
        """What the update script wrote when it failed, once: the log is put aside after it was read."""
        try:
            with open(self.log, encoding="utf-8-sig", errors="replace") as f:
                said = [ln.strip() for ln in f if ln.strip().startswith("update failed:")]
        except OSError:
            return None
        try:
            os.replace(self.log, self.log + ".old")
        except OSError:
            pass
        return said[-1][len("update failed:"):].strip().rstrip(".") if said else None

    def about(self):
        """About on the toolbar: the splash, and a new check."""
        if self.top is not None and self.top.winfo_exists():
            self.close()
            return
        self.show(auto_close=False)
        self.check(quiet=False)

    # ---- the window ------------------------------------------------------------------------------------
    def show(self, auto_close):
        panels = self.app.panels
        root = panels._tk()
        c, px = panels.colors, panels.px
        if self.top is not None and self.top.winfo_exists():
            self.top.lift()
            return
        self.top = top = tk.Toplevel(root)
        top.withdraw()
        top.overrideredirect(True)  # no title bar: a card over the picture
        top.configure(bg=c.track)
        top.bind("<Escape>", lambda e: self.close())
        body = tk.Frame(top, bg=c.bg, padx=int(26 * px), pady=int(22 * px))
        body.pack(fill="both", expand=True, padx=1, pady=1)
        body.columnconfigure(1, weight=1)
        wrap = int(520 * px)

        self.picture = self._icon(int(72 * px))
        if self.picture is not None:
            tk.Label(body, image=self.picture, bg=c.bg).grid(row=0, column=0, rowspan=2, sticky="nw",
                                                             padx=(0, int(16 * px)))
        tk.Label(body, text=self.name, bg=c.bg, fg=c.fg, font=("Segoe UI Semibold", 22), anchor="w").grid(
            row=0, column=1, sticky="sw")
        tk.Label(body, text="Glasses-free 3D for photos, videos and 3D models", bg=c.bg, fg=c.accent,
                 font=("Segoe UI", 11), anchor="w").grid(row=1, column=1, sticky="nw")
        tk.Label(body, text=ABOUT, bg=c.bg, fg=c.fg, font=("Segoe UI", 10), justify="left", anchor="w",
                 wraplength=wrap).grid(row=2, column=0, columnspan=2, sticky="w", pady=(int(16 * px), int(12 * px)))
        when = nice_date(self.released)
        tk.Label(body, text="Version %s%s" % (self.version, " · released %s" % when if when else ""),
                 bg=c.bg, fg=c.dim, font=("Segoe UI Semibold", 10), anchor="w").grid(
            row=3, column=0, columnspan=2, sticky="w")

        self.status = tk.Label(body, text="", bg=c.bg, fg=c.dim, font=("Segoe UI", 10), justify="left", anchor="w",
                               wraplength=wrap)
        self.status.grid(row=4, column=0, columnspan=2, sticky="w", pady=(int(4 * px), 0))
        self.bar = ttk.Progressbar(body, mode="determinate", maximum=1000)
        self.bar.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(int(8 * px), 0))
        self.bar.grid_remove()
        self.offer = tk.Frame(body, bg=c.bg)
        self.offer.grid(row=6, column=0, columnspan=2, sticky="w", pady=(int(10 * px), 0))

        foot = tk.Frame(body, bg=c.bg)
        foot.grid(row=7, column=0, columnspan=2, sticky="ew", pady=(int(18 * px), 0))
        foot.columnconfigure(1, weight=1)
        self.at_start_var = tk.BooleanVar(value=bool(self.settings.get("splash", True)))
        ttk.Checkbutton(foot, text="Show this at start", variable=self.at_start_var,
                        command=self._at_start_changed).grid(row=0, column=0, sticky="w")
        link = tk.Label(foot, text="GitHub", bg=c.bg, fg=c.accent, cursor="hand2", font=("Segoe UI", 10, "underline"))
        link.grid(row=0, column=1, sticky="e", padx=int(12 * px))
        link.bind("<Button-1>", lambda e: self._open_page(updates.PAGE))
        self.close_button = ttk.Button(foot, text="Close", command=self.close)
        self.close_button.grid(row=0, column=2, sticky="e")

        for w in [top] + _all(top):
            w.bind("<Enter>", self._hold, add="+")
            w.bind("<Leave>", self._let_go, add="+")
        self.auto_close = auto_close
        self._place()
        panels.own(top)
        top.deiconify()
        top.lift()
        top.focus_force()
        if self.found is not None:
            self._show_found()
        if auto_close:
            self._close_later()
        self._start_polling()

    def _icon(self, size):
        try:
            from PIL import Image, ImageTk
            im = Image.open(self.icon)
            sizes = sorted(im.info.get("sizes") or [im.size])
            im.size = max(sizes)  # the biggest picture in the .ico
            im = im.convert("RGBA")
            im.thumbnail((size, size), Image.LANCZOS)
            return ImageTk.PhotoImage(im)
        except Exception:
            return None

    def _place(self):
        top = self.top
        top.update_idletasks()
        w, h = top.winfo_reqwidth(), top.winfo_reqheight()
        x0, y0, cw, ch = self.app.client_rect()
        top.geometry("+%d+%d" % (x0 + max(0, (cw - w) // 2), y0 + max(0, (ch - h) // 2)))

    def close(self):
        self.cancel = True
        if self.top is not None:
            had_focus = self.top.focus_displayof() is not None
            try:
                self.top.destroy()
            except tk.TclError:
                pass
            if had_focus:  # the keyboard back to the 3D window, not to whatever window Windows picks next
                ctypes.windll.user32.SetForegroundWindow(wt.HWND(self.app.hwnd))
        self.top = None

    def _close_later(self):
        if self.close_job is not None:
            self.top.after_cancel(self.close_job)
        self.close_job = self.top.after(SECONDS * 1000, self._auto_close)

    def _auto_close(self):
        self.close_job = None
        if self.top is not None and self.auto_close and not self._offering() and not self.busy:
            self.close()

    def _hold(self, e):
        if self.close_job is not None and self.top is not None:
            self.top.after_cancel(self.close_job)
            self.close_job = None

    def _let_go(self, e):
        if self.top is None or not self.auto_close:
            return
        x, y = self.top.winfo_pointerxy()
        if self.top.winfo_containing(x, y) is None:  # really left, not only into a child
            self._close_later()

    def _offering(self):
        return self.found is not None and self._is_new(self.found)

    def _at_start_changed(self):
        self.settings["splash"] = bool(self.at_start_var.get())
        self.app.save_state()

    def _say(self, text, color=None):
        if self.top is not None:
            self.status.configure(text=text, fg=color or self.app.panels.colors.dim)

    # ---- the check -------------------------------------------------------------------------------------
    def check(self, quiet):
        """Ask GitHub on a thread. quiet: show the splash only if there is something to offer."""
        self.quiet = quiet
        self._say("Looking for a newer version…")

        def work():
            try:
                self.done.put(("found", updates.latest(self.version)))
            except Exception as e:
                self.done.put(("failed", e))
        self.check_failed = False
        threading.Thread(target=work, daemon=True).start()
        self._start_polling()

    def _start_polling(self):
        if not self.polling:
            self.polling = True
            self.app.panels._tk().after(150, self._poll)

    def _poll(self):
        try:
            while True:
                what, value = self.done.get_nowait()
                getattr(self, "_" + what)(value)
        except queue.Empty:
            pass
        root = self.app.panels.root
        self.polling = root is not None and (self.top is not None or self.busy or not self._answered())
        if self.polling:
            root.after(150, self._poll)

    def _answered(self):
        return self.found is not None or self.check_failed

    def _is_new(self, found):
        return updates.newer(found["version"], self.version)

    def _found(self, found):
        self.found = found
        new = self._is_new(found)
        if self.top is None:
            if new and self.quiet and found["version"] != self.settings.get("skip_version"):
                self.show(auto_close=False)
            return
        self._show_found()

    def _show_found(self):
        f, c = self.found, self.app.panels.colors
        for w in self.offer.winfo_children():
            w.destroy()
        if not self._is_new(f):
            self._say("This is the newest version.")
            return
        self.auto_close = False
        mb = f["size"] / 1048576 if f["size"] else 0
        self._say("Version %s is out%s.%s" % (f["version"], ", released %s" % nice_date(f["date"]) if f["date"] else "",
                                             " The download is %.0f MB." % mb if mb else ""), c.accent)
        installs = bool(f["zip"]) and updates.can_install(self.app_dir)
        ttk.Button(self.offer, text="Update now" if installs else "Download", command=self.update_now).pack(
            side="left")
        ttk.Button(self.offer, text="What's new", command=lambda: self._open_page(f["url"])).pack(
            side="left", padx=(int(6 * self.app.panels.px), 0))
        ttk.Button(self.offer, text="Skip this version", command=self.skip).pack(
            side="left", padx=(int(6 * self.app.panels.px), 0))
        self._place()

    def _failed(self, e):
        self.check_failed = True
        self._say("GitHub couldn't be asked for a newer version (%s)." % (getattr(e, "reason", None) or e))

    def skip(self):
        self.settings["skip_version"] = self.found["version"]
        self.app.save_state()
        self.close()

    @staticmethod
    def _open_page(url):
        try:
            os.startfile(url)
        except OSError:
            pass

    # ---- updating --------------------------------------------------------------------------------------
    def update_now(self):
        f = self.found
        if not (f["zip"] and updates.can_install(self.app_dir)):
            self._open_page(f["url"])  # from source, or a folder this user can't change: the release page
            self.close()
            return
        self.busy, self.cancel = True, False
        for w in self.offer.winfo_children():
            w.destroy()
        ttk.Button(self.offer, text="Cancel", command=self._cancel_download).pack(side="left")
        self.bar.grid()
        self._say("Downloading version %s…" % f["version"])

        def work():
            try:
                path = updates.download(f["zip"], lambda d, t: self.done.put(("progress", (d, t))),
                                        lambda: self.cancel, self.version)
                self.done.put(("downloaded", path))
            except updates.Cancelled:
                self.done.put(("cancelled", None))
            except Exception as e:
                self.done.put(("download_failed", e))
        threading.Thread(target=work, daemon=True).start()

    def _cancel_download(self):
        self.cancel = True

    def _progress(self, value):
        done, total = value
        if self.top is not None and total:
            self.bar.configure(value=done * 1000 // total)
            self._say("Downloading version %s: %d of %d MB" % (self.found["version"], done >> 20, total >> 20))

    def _cancelled(self, _):
        self.busy = False
        if self.top is not None:
            self.bar.grid_remove()
            self._show_found()

    def _download_failed(self, e):
        self.busy = False
        if self.top is not None:
            self.bar.grid_remove()
            self._show_found()
            self._say("The download failed: %s" % e, self.app.panels.colors.bad)

    def _downloaded(self, path):
        self._say("Version %s is downloaded. The viewer closes now, and starts again as the new version in a "
                  "moment." % self.found["version"])
        self.top.update()
        try:
            updates.install(path, self.app_dir, self.log)
        except OSError as e:
            self.busy = False
            self._say("The update couldn't start: %s" % e, self.app.panels.colors.bad)
            return
        self.app.quit_for_update()


def _all(w):
    out = []
    for c in w.winfo_children():
        out.append(c)
        out.extend(_all(c))
    return out
