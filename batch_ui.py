"""
Batch convert window: many pictures and videos from any 3D (or 2D) format to another.
Started by the viewer's B key or `LeiaSR Viewer.exe --batch [files or folders]`; runs as its
own process so the 3D window keeps playing while it works.
"""

import ctypes
import json
import os
import queue
import threading
import time
import traceback
import tkinter as tk
from tkinter import ttk

import convert
import dialogs
import media
import theme

INPUT_LAYOUTS = [("auto", "Auto-detect")] + [(k, media.LAYOUT_NAMES[k]) for k in media.LAYOUTS if k != "auto"]
INPUT_VIEWS = [("auto", "Auto-detect"), ("half", "Half (squeezed)"), ("full", "Full size")]


def _save_batch_settings(path, values):
    """Merge into the viewer's settings.json under "batch"; the viewer keeps that key."""
    try:
        with open(path, encoding="utf-8") as f:
            s = json.load(f)
    except (OSError, ValueError):
        s = {}
    s["batch"] = values
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(s, f, indent=2)
    except OSError:
        pass


def _short(path, src):
    """Output path relative to its source file's folder when it is inside it."""
    try:
        rel = os.path.relpath(path, os.path.dirname(src))
    except ValueError:  # another drive
        return path
    return path if rel.startswith("..") else rel


class BatchWindow:
    def __init__(self, root, inputs, settings, settings_path, estimator, app_name, plugins=None):
        self.root = root
        self.plugins = plugins  # a plugin_host.Manager, with the plugins as they are on in the viewer
        self.settings_path = settings_path
        self.estimator = estimator
        self.q = queue.Queue()
        self.worker = None
        self.conv = None
        b = settings.get("batch", {})
        o = settings.get("opts", {})
        root.title("%s - Batch convert" % app_name)
        self.px = root.winfo_fpixels("1i") / 96.0
        self.theme = None

        self.inputs = []
        self.recursive = tk.BooleanVar(value=b.get("recursive", False))
        self.layout = tk.StringVar(value=dict(INPUT_LAYOUTS).get(b.get("layout", "auto"), "Auto-detect"))
        self.views = tk.StringVar(value=dict(INPUT_VIEWS).get(b.get("half", "auto"), "Auto-detect"))
        fmt = b.get("format", settings.get("export_format", "sbs"))
        self.fmt = tk.StringVar(value=convert.FORMAT_NAMES.get(fmt, convert.FORMAT_NAMES["sbs"]))
        self.img_ext = tk.StringVar(value=b.get("image_ext", ".jpg"))
        self.vid_ext = tk.StringVar(value=b.get("video_ext", ".mp4"))
        self.out_mode = tk.StringVar(value="folder" if b.get("out_dir") else "next")
        self.out_dir = tk.StringVar(value=b.get("out_dir", ""))
        self.strength = tk.DoubleVar(value=o.get("depth_strength", 3.0))
        self.focus = tk.DoubleVar(value=o.get("depth_focus", 0.5))
        self.swap = tk.BooleanVar(value=False)
        self.overwrite = tk.BooleanVar(value=b.get("overwrite", False))
        self.pad169 = tk.BooleanVar(value=b.get("pad169", True))
        self.status = tk.StringVar(value="Add pictures, videos or folders, pick a format, then Convert.")

        pad = dict(padx=8, pady=4)
        main = ttk.Frame(root, padding=10)
        main.pack(fill="both", expand=True)
        main.columnconfigure(1, weight=1)

        # files
        ttk.Label(main, text="Convert").grid(row=0, column=0, sticky="nw", **pad)
        lf = ttk.Frame(main)
        lf.grid(row=0, column=1, sticky="nsew", **pad)
        lf.columnconfigure(0, weight=1)
        lf.rowconfigure(0, weight=1)
        main.rowconfigure(0, weight=1)
        self.listbox = tk.Listbox(lf, height=8, selectmode="extended", activestyle="none")
        sb = ttk.Scrollbar(lf, orient="vertical", command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=sb.set)
        self.listbox.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        bf = ttk.Frame(lf)
        bf.grid(row=0, column=2, sticky="n", padx=(8, 0))
        for text, cmd in (("Add files…", self.add_files), ("Add folder…", self.add_folder),
                          ("Remove", self.remove), ("Clear", self.clear)):
            ttk.Button(bf, text=text, command=cmd, width=14).pack(fill="x", pady=2)
        ttk.Checkbutton(lf, text="Include subfolders", variable=self.recursive).grid(row=1, column=0, sticky="w",
                                                                                    pady=(4, 0))

        # input
        ttk.Label(main, text="Input layout").grid(row=1, column=0, sticky="w", **pad)
        f = ttk.Frame(main)
        f.grid(row=1, column=1, sticky="w", **pad)
        ttk.Combobox(f, textvariable=self.layout, values=[n for _, n in INPUT_LAYOUTS], state="readonly",
                     width=26).pack(side="left")
        ttk.Label(f, text="Views").pack(side="left", padx=(16, 6))
        ttk.Combobox(f, textvariable=self.views, values=[n for _, n in INPUT_VIEWS], state="readonly",
                     width=16).pack(side="left")

        # output
        ttk.Label(main, text="Output format").grid(row=2, column=0, sticky="w", **pad)
        f = ttk.Frame(main)
        f.grid(row=2, column=1, sticky="w", **pad)
        ttk.Combobox(f, textvariable=self.fmt, values=[n for _, n, _, _ in convert.OUT_FORMATS],
                     state="readonly", width=36).pack(side="left")
        ttk.Label(f, text="Pictures as").pack(side="left", padx=(16, 6))
        ttk.Combobox(f, textvariable=self.img_ext, values=convert.IMAGE_OUT_EXT, state="readonly",
                     width=6).pack(side="left")
        ttk.Label(f, text="Videos as").pack(side="left", padx=(16, 6))
        ttk.Combobox(f, textvariable=self.vid_ext, values=convert.VIDEO_OUT_EXT, state="readonly",
                     width=6).pack(side="left")

        ttk.Label(main, text="Save to").grid(row=3, column=0, sticky="nw", **pad)
        f = ttk.Frame(main)
        f.grid(row=3, column=1, sticky="ew", **pad)
        f.columnconfigure(1, weight=1)
        ttk.Radiobutton(f, text="A “converted” folder next to each file", value="next",
                        variable=self.out_mode).grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Radiobutton(f, text="This folder:", value="folder", variable=self.out_mode).grid(row=1, column=0,
                                                                                          sticky="w")
        ttk.Entry(f, textvariable=self.out_dir).grid(row=1, column=1, sticky="ew", padx=6)
        ttk.Button(f, text="Browse…", command=self.browse_out).grid(row=1, column=2)

        ttk.Label(main, text="3D from depth").grid(row=4, column=0, sticky="w", **pad)
        f = ttk.Frame(main)
        f.grid(row=4, column=1, sticky="w", **pad)
        ttk.Label(f, text="Strength").pack(side="left")
        ttk.Spinbox(f, from_=0.0, to=20.0, increment=0.1, textvariable=self.strength, width=6).pack(side="left",
                                                                                                   padx=6)
        ttk.Label(f, text="Focus").pack(side="left", padx=(10, 0))
        ttk.Spinbox(f, from_=0.0, to=1.0, increment=0.02, textvariable=self.focus, width=6).pack(side="left",
                                                                                                padx=6)
        ttk.Checkbutton(f, text="Swap eyes", variable=self.swap).pack(side="left", padx=(10, 0))
        ttk.Label(main, text="Strength and focus shape the two eye views made from 2D pictures and depth maps; "
                             "stereo files keep their own views.", style="Dim.TLabel",
                  wraplength=int(600 * self.px), justify="left").grid(row=5, column=1, sticky="w", padx=8)

        f = ttk.Frame(main)
        f.grid(row=6, column=1, sticky="w", **pad)
        ttk.Checkbutton(f, text="Pad to 16:9 with black bars (the display stretches other shapes)",
                        variable=self.pad169).pack(side="left")
        ttk.Checkbutton(f, text="Replace files that already exist", variable=self.overwrite).pack(
            side="left", padx=(16, 0))
        used = [p.name for p in plugins.plugins if plugins.enabled(p)] if plugins else []
        self.use_plugins = tk.BooleanVar(value=bool(used) and plugins.on)
        if used:
            ttk.Checkbutton(main, text="Use the plugins that are on in the viewer: " + ", ".join(used),
                            variable=self.use_plugins).grid(row=7, column=1, sticky="w", **pad)

        # progress
        self.bar = ttk.Progressbar(main, maximum=1000)
        self.bar.grid(row=8, column=0, columnspan=2, sticky="ew", padx=8, pady=(12, 2))
        ttk.Label(main, textvariable=self.status).grid(row=9, column=0, columnspan=2, sticky="w", padx=8)
        lg = ttk.Frame(main)
        lg.grid(row=10, column=0, columnspan=2, sticky="nsew", padx=8, pady=4)
        lg.columnconfigure(0, weight=1)
        lg.rowconfigure(0, weight=1)
        main.rowconfigure(10, weight=1)
        self.log = tk.Text(lg, height=7, state="disabled", wrap="none", font=("Segoe UI", 9))
        ls = ttk.Scrollbar(lg, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=ls.set)
        self.log.grid(row=0, column=0, sticky="nsew")
        ls.grid(row=0, column=1, sticky="ns")

        f = ttk.Frame(main)
        f.grid(row=11, column=0, columnspan=2, sticky="e", padx=8, pady=(8, 0))
        self.go = ttk.Button(f, text="Convert", command=self.start)
        self.go.pack(side="left", padx=4)
        self.stop_btn = ttk.Button(f, text="Stop", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left", padx=4)
        ttk.Button(f, text="Close", command=self.close).pack(side="left", padx=4)

        root.protocol("WM_DELETE_WINDOW", self.close)
        for p in inputs:
            self._add(p)
        self.follow_theme()
        root.update_idletasks()
        root.minsize(root.winfo_reqwidth(), root.winfo_reqheight())  # everything in sight
        root.after(100, self.poll)

    def follow_theme(self):
        """Dark or light, as Windows says; looked at again now and then, as it can change."""
        if self.theme != theme.now():
            self.theme = theme.now()
            theme.native(self.theme)
            theme.paint(self.root, theme.style(self.root, self.theme, self.px))
        self.root.after(1000, self.follow_theme)

    def _ask(self, fn, *a, **kw):
        """One of dialogs' functions, for this window."""
        return fn(int(self.root.wm_frame(), 16), *a, **kw)

    # ---- inputs ---------------------------------------------------------------------
    def _add(self, p):
        p = os.path.abspath(p)
        if p in self.inputs or not (os.path.isdir(p) or media.kind(p) in ("image", "video")):
            return
        self.inputs.append(p)
        self.listbox.insert("end", (p + os.sep + "  (folder)") if os.path.isdir(p) else p)

    def _start_dir(self):
        return os.path.dirname(self.inputs[-1]) if self.inputs else os.path.expanduser("~")

    def add_files(self):
        pics = ";".join("*" + e for e in sorted(media.IMAGE_EXT))
        vids = ";".join("*" + e for e in sorted(media.VIDEO_EXT))
        for p in self._ask(dialogs.open_files, "Add pictures and videos",
                           [("Pictures and videos", pics + ";" + vids), ("Pictures", pics), ("Videos", vids), ("All files", "*.*")],
                           self._start_dir()):
            self._add(p)

    def add_folder(self):
        p = self._ask(dialogs.open_folder, "Add a folder", self._start_dir())
        if p:
            self._add(p)

    def remove(self):
        for i in reversed(self.listbox.curselection()):
            self.listbox.delete(i)
            del self.inputs[i]

    def clear(self):
        self.listbox.delete(0, "end")
        self.inputs.clear()

    def browse_out(self):
        p = self._ask(dialogs.open_folder, "Save converted files in", self.out_dir.get() or self._start_dir())
        if p:
            self.out_dir.set(os.path.abspath(p))
            self.out_mode.set("folder")

    # ---- running --------------------------------------------------------------------
    def _log(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _key(self, pairs, name):
        return next(k for k, n in pairs if n == name)

    def start(self):
        if self.worker:
            return
        fmt = next(k for k, n, _, _ in convert.OUT_FORMATS if n == self.fmt.get())
        out_dir = self.out_dir.get().strip() if self.out_mode.get() == "folder" else None
        if self.out_mode.get() == "folder" and not out_dir:
            self._ask(dialogs.tell, self.root.title(), "Choose the folder to save to.")
            return
        try:
            strength, focus = float(self.strength.get()), float(self.focus.get())
        except (tk.TclError, ValueError):
            self._ask(dialogs.tell, self.root.title(), "Strength and focus must be numbers.")
            return
        files = convert.collect(self.inputs, self.recursive.get(), [out_dir] if out_dir else [])
        if not files:
            self._ask(dialogs.tell, self.root.title(), "There are no pictures or videos to convert.")
            return
        half = self._key(INPUT_VIEWS, self.views.get())
        opts = convert.default_opts(depth_strength=strength, depth_focus=min(1.0, max(0.0, focus)),
                                    swap=self.swap.get(), layout=self._key(INPUT_LAYOUTS, self.layout.get()),
                                    half={"half": True, "full": False}.get(half), pad169=self.pad169.get())
        _save_batch_settings(self.settings_path, dict(
            format=fmt, image_ext=self.img_ext.get(), video_ext=self.vid_ext.get(), out_dir=out_dir or "",
            recursive=self.recursive.get(), overwrite=self.overwrite.get(), layout=opts["layout"], half=half,
            pad169=opts["pad169"]))
        if self.use_plugins.get():
            self.plugins.s["on"] = True
        self.conv = convert.Converter(self.estimator, self.plugins if self.use_plugins.get() else None)
        self.go.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.bar["value"] = 0
        self._log("Converting %d file%s to %s" % (len(files), "" if len(files) == 1 else "s",
                                                 convert.FORMAT_NAMES[fmt]))
        self.worker = threading.Thread(target=self._run, daemon=True,
                                       args=(self.conv, files, fmt, opts, out_dir, self.img_ext.get(),
                                             self.vid_ext.get(), self.overwrite.get()))
        self.worker.start()

    def _run(self, conv, files, fmt, opts, out_dir, img_ext, vid_ext, overwrite):
        put = self.q.put
        n = len(files)
        done = skipped = failed = 0
        t0 = time.perf_counter()
        for i, f in enumerate(files):
            if conv.cancel.is_set():
                break
            name = os.path.basename(f)
            prefix = "%d/%d  %s" % (i + 1, n, name)
            put(("progress", i / n, prefix))
            if media.kind(f) == "video" and fmt not in convert.VIDEO_FORMATS:
                skipped += 1
                put(("log", "skipped %s: %s is for pictures only" % (name, convert.FORMAT_NAMES[fmt])))
                continue
            out = convert.default_output(f, fmt, convert.out_dir_for(f, out_dir), img_ext, vid_ext)
            if not overwrite and any(os.path.exists(p) for p in convert.output_paths(out, fmt)):
                skipped += 1
                put(("log", "skipped %s: %s exists" % (name, os.path.basename(out))))
                continue
            try:
                written = conv.convert(
                    f, out, fmt, opts,
                    progress=lambda x, i=i, prefix=prefix: put(("progress", (i + x) / n,
                                                                "%s  %d%%" % (prefix, x * 100))),
                    status=lambda text, prefix=prefix: put(("progress", None, "%s  %s" % (prefix, text))))
                done += 1
                put(("log", "%s → %s" % (name, ", ".join(_short(w, f) for w in written))))
            except convert.Cancelled:
                break
            except Exception as e:
                traceback.print_exc()
                failed += 1
                put(("log", "FAILED %s: %s" % (name, e)))
        stopped = conv.cancel.is_set()
        summary = "%s: %d converted, %d skipped, %d failed in %.0f s" % (
            "Stopped" if stopped else "Done", done, skipped, failed, time.perf_counter() - t0)
        put(("finished", None if stopped else 1.0, summary))

    def poll(self):
        self.root.after(100, self.poll)
        try:
            while True:
                kind, a, *rest = self.q.get_nowait()
                if kind == "log":
                    self._log(a)
                    try:
                        print("[batch] " + a, flush=True)
                    except (UnicodeError, OSError, ValueError):
                        pass
                elif kind in ("progress", "finished"):
                    if a is not None:
                        self.bar["value"] = int(a * 1000)
                    self.status.set(rest[0])
                    if kind == "finished":
                        self._log(rest[0])
                        self.worker = None
                        self.go.configure(state="normal")
                        self.stop_btn.configure(state="disabled")
        except queue.Empty:
            pass

    def stop(self):
        if self.conv:
            self.conv.cancel.set()
            self.status.set("Stopping after the current step…")

    def close(self):
        if self.worker:
            if not self._ask(dialogs.yes_no, self.root.title(), "A conversion is running. Stop it and close?"):
                return
            self.conv.cancel.set()
            self.worker.join(10.0)  # let it delete its half-written file
        if self.plugins:
            self.plugins.close()
        self.root.destroy()


def run(inputs, settings, settings_path, estimator, app_name, icon=None, plugins=None):
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # sharp text on scaled displays
    except Exception:
        pass
    root = tk.Tk()
    if icon and os.path.isfile(icon):
        try:
            root.iconbitmap(icon)
        except tk.TclError:
            pass
    if settings.get("on_top"):  # the viewer stays on top: this window must too, or it is hidden
        root.attributes("-topmost", True)
    BatchWindow(root, inputs, settings, settings_path, estimator, app_name, plugins)
    root.mainloop()
