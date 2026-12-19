"""The AI search window: a chat with an Ollama model, in the viewer's colours, beside the viewer's window.

Four ways to ask, picked above the conversation:
  Ask AI          the model answers, and makes a picture or searches when that is what you want
  Make a picture  your words go straight to the picture model
  YouTube         your words are a YouTube search
  Pictures        your words are a search of free pictures on the web
Results are cards with a thumbnail: a click opens one in the viewer (ctx.show). A picture that was made opens at once.
The microphone button writes what you say into the box, and answers can be read aloud (voice.py).
The network work runs on threads; they hand what the window should do to it through a queue.
"""

import base64
import ctypes
import ctypes.wintypes as wt
import io
import json
import os
import queue
import random
import re
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk

from . import services as sv
from . import voice
from .bubbles import Bubbles

TITLE = "AI search – Ollama"  # the viewer finds the window by this, to bring it to the front
SD_WEBUI = "Stable Diffusion web UI"
NO_PICTURE_MODEL = "(none from Ollama)"
COMFY = "ComfyUI \u00b7 "  # before a checkpoint's name, or "workflow " and a file's
COMFY_DOWN = "ComfyUI (start it, then \u21bb)"
MODES = [("ask", "Ask AI"), ("make", "Make a picture"), ("youtube", "YouTube"), ("pictures", "Pictures")]
HINTS = {"ask": "Ask anything, or say “show me…”, “make a picture of…”, “find videos of…”",
         "make": "Describe the picture to make",
         "youtube": "Words to search YouTube for",
         "pictures": "Words to search free pictures for"}
TIPS = {  # title, text, key
    "model": ("Chat model", "The Ollama model that answers under Ask AI. Models that can see also get the picture on "
              "screen, so you can ask about it.", ""),
    "image_model": ("Pictures by", "What makes the pictures: a ComfyUI checkpoint or workflow, the Stable Diffusion web "
                    "UI, or an Ollama image model. It has to be running.", ""),
    "refresh": ("Look for models again", "Ask Ollama and ComfyUI again which models they have, after you added one or "
                "started ComfyUI.", ""),
    "ask": ("Ask AI", "Talk to the chat model. Ask it to make a picture, or to show or find something, and it does that "
            "too.", ""),
    "make": ("Make a picture", "Your words go straight to what is picked under Pictures by. The picture opens in the "
             "viewer and is saved.", ""),
    "youtube": ("YouTube", "Search YouTube with your words, without the chat model. Pick a video to play it in the "
                "viewer.", ""),
    "pictures": ("Pictures", "Search free pictures on the web with your words, without the chat model. Pick one to see "
                 "it in the viewer.", ""),
    "mic": ("Speak", "Say it instead of typing. Your words appear in the box, where you can correct them before you send "
            "them. Press again to stop; it also stops after a few seconds of quiet. Whisper hears you when this PC "
            "has it, else Windows' own speech recognition, which is far less exact. It all stays on this PC.", "F2"),
    "send": ("Send", "Send what is in the box, to what is picked above the conversation.",
             "Enter (Shift+Enter: a new line)"),
    "speak": ("Read answers aloud", "Windows reads each answer of the chat model to you. Switch it off to silence it. "
              "\U0001F50A beside an answer reads just that one, and stops it. The voice and its speed are in the "
              "plugin's settings.", "F3"),
    "layers": ("As a new layer", "Put what you pick on top of what is on screen, instead of in its place.", ""),
    "new": ("New chat", "Clear the conversation. The model forgets what was said.", ""),
}
SPEAKER = "\U0001F50A"  # reads the answer beside it
DARK = {"bg": "#202020", "btn": "#2d2d2d", "btn_hi": "#3a3a3a", "on": "#0067c0", "fg": "#f0f0f0",
        "accent": "#4cc2ff", "field": "#2b2b2b", "on_fg": "#ffffff", "track": "#454545", "dim": "#a0a0a0",
        "bad": "#ff8a80", "theme": "dark"}
THUMB_W, THUMB_H = 200, 120
COLUMNS = 2
HISTORY = 20  # messages of the conversation the model gets
SCHEMA = {"type": "object", "properties": {
    "reply": {"type": "string"},
    "action": {"type": "string", "enum": ["none", "make_image", "youtube", "images"]},
    "query": {"type": "string"}}, "required": ["reply", "action", "query"]}
SYSTEM = (
    "You are AI search, the assistant inside LeiaSR Viewer, a program that shows pictures and videos in 3D on a "
    "Leia 3D display. Besides talking, you can do one thing per answer, given as \"action\":\n"
    "- \"make_image\": make a new picture with an image generation model. \"query\" is a detailed English prompt for "
    "it: subject, setting, light, style, composition. Scenes with depth and a clear foreground look best in 3D.\n"
    "- \"youtube\": search YouTube. \"query\" holds the search words.\n"
    "- \"images\": search free photos and pictures on the web. \"query\" holds the search words.\n"
    "- \"none\": only talk; \"query\" is empty.\n"
    "Pick an action only when the user wants a picture or video made or found, or to see something. \"reply\" is "
    "what you say to the user, short: one or two sentences; with an action, say what you are doing. Answer in "
    "the user's language. Return JSON only.")

user32 = ctypes.WinDLL("user32", use_last_error=True)


class Chat:
    def __init__(self, plugin, rgb, params, info):
        self.plugin, self.ctx, self.rgb, self.p, self.info = plugin, plugin.ctx, rgb, dict(params), info
        self.c = dict(DARK, **{k: v for k, v in (info.get("colors") or {}).items() if isinstance(v, str)})
        self.ollama = sv.Ollama(self.p["host"])
        self.done = queue.Queue()   # from the threads: functions for the window's thread to run
        self.thumbs = queue.Queue()  # (url, label) for the thumbnail threads
        self.images = []            # the PhotoImages on screen: tkinter forgets them otherwise
        self.busy = False
        self.closed = False
        self.speaker = voice.Speaker(lambda key, error: self.later(lambda: self.spoken(error)))
        self.listener = None        # while the microphone is on
        self.whisper = None         # voice.Whisper, from the first time the microphone is used
        self.whisper_at = None      # (its Python, its models) once found; False: Windows' speech is used
        self.send_after = False     # Send was pressed while it listened: send once the last phrase is in
        self.answers = 0            # numbers the tags of the answers that can be read aloud

    # ---- the window ------------------------------------------------------------------------------------
    def run(self):
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except (AttributeError, OSError):
            pass
        self.tk = top = tk.Tk()
        top.withdraw()
        top.title(TITLE)
        self.px = top.winfo_fpixels("1i") / 96.0
        top.configure(bg=self.c["bg"])
        top.option_add("*Font", ("Segoe UI", 10))
        top.protocol("WM_DELETE_WINDOW", self.close)
        top.bind("<Escape>", lambda e: self.close())
        top.bind("<F2>", lambda e: self.listen())
        top.bind("<F3>", lambda e: self.toggle_speak())
        self.style()
        self.build()
        self.place()
        for _ in range(4):
            threading.Thread(target=self.thumb_worker, daemon=True).start()
        self.replay()
        self.background(self.load_models, busy=False)
        threading.Thread(target=self.find_whisper, daemon=True).start()
        top.after(60, self.poll)
        changed = {}
        try:
            top.mainloop()
            changed = self.changes()  # while its widgets are still there
        finally:
            self.closed = True
            self.speaker.stop()
            for v in (self.listener, self.whisper):
                if v is not None:
                    v.drop()
            for _ in range(4):
                self.thumbs.put(None)
            try:
                top.destroy()
            except tk.TclError:
                pass
        return changed

    def close(self):
        self.closed = True
        self.tk.quit()

    def style(self):
        c = self.c
        s = ttk.Style(self.tk)
        try:
            s.theme_use("clam")
        except tk.TclError:
            pass
        s.configure("TCombobox", fieldbackground=c["field"], background=c["btn"], foreground=c["fg"],
                    arrowcolor=c["fg"], bordercolor=c["track"], lightcolor=c["field"], darkcolor=c["field"],
                    selectbackground=c["field"], selectforeground=c["fg"])
        s.map("TCombobox", fieldbackground=[("readonly", c["field"])], foreground=[("readonly", c["fg"])],
              selectbackground=[("readonly", c["field"])], selectforeground=[("readonly", c["fg"])])
        self.tk.option_add("*TCombobox*Listbox.background", c["field"])
        self.tk.option_add("*TCombobox*Listbox.foreground", c["fg"])
        self.tk.option_add("*TCombobox*Listbox.selectBackground", c["on"])
        self.tk.option_add("*TCombobox*Listbox.selectForeground", c["on_fg"])
        s.configure("Vertical.TScrollbar", background=c["btn"], troughcolor=c["bg"], bordercolor=c["bg"],
                    arrowcolor=c["fg"], lightcolor=c["btn"], darkcolor=c["btn"])

    def button(self, parent, text, command, tip, **kw):
        c = self.c
        b = tk.Button(parent, text=text, command=self.tips.wrap(command), bg=c["btn"], fg=c["fg"], activebackground=c["btn_hi"],
                      activeforeground=c["fg"], disabledforeground=c["dim"], relief="flat", bd=0,
                      padx=int(10 * self.px), pady=int(4 * self.px), cursor="hand2", **kw)
        b.bind("<Enter>", lambda e: b.configure(bg=c["btn_hi"]) if b["state"] != "disabled" and b.on is False else None)
        b.bind("<Leave>", lambda e: b.configure(bg=c["btn"]) if b.on is False else None)
        b.on = False
        return self.tips.add(b, tip)

    def light(self, b, on):
        """A button that is a switch, shown on or off."""
        c = self.c
        b.on = on
        b.configure(bg=c["on"] if on else c["btn"], fg=c["on_fg"] if on else c["fg"],
                    activebackground=c["on"] if on else c["btn_hi"], activeforeground=c["on_fg"] if on else c["fg"])

    def build(self):
        top, px, c = self.tk, self.px, self.c
        pad = int(10 * px)
        self.tips = Bubbles(top, TIPS, px, c.get("theme", "dark"))
        top.columnconfigure(0, weight=1)
        top.rowconfigure(2, weight=1)

        head = tk.Frame(top, bg=c["bg"])
        head.grid(row=0, column=0, sticky="ew", padx=pad, pady=(pad, 0))
        head.columnconfigure(1, weight=1)
        lab = dict(bg=c["bg"], fg=c["dim"])
        tk.Label(head, text="Chat model", **lab).grid(row=0, column=0, sticky="w", padx=(0, pad))
        self.model = ttk.Combobox(head, state="readonly", values=[])
        self.model.grid(row=0, column=1, sticky="ew")
        self.tips.add(self.model, "model")
        tk.Label(head, text="Pictures by", **lab).grid(row=1, column=0, sticky="w", padx=(0, pad), pady=(int(4 * px), 0))
        self.image_model = ttk.Combobox(head, state="readonly", values=[])
        self.image_model.grid(row=1, column=1, sticky="ew", pady=(int(4 * px), 0))
        self.tips.add(self.image_model, "image_model")
        self.refresh = self.button(head, "↻", lambda: self.background(self.load_models, busy=False), "refresh")
        self.refresh.grid(row=0, column=2, rowspan=2, sticky="ns", padx=(int(6 * px), 0))

        bar = tk.Frame(top, bg=c["bg"])
        bar.grid(row=1, column=0, sticky="ew", padx=pad, pady=(pad, int(6 * px)))
        self.mode = "ask"
        self.mode_buttons = {}
        for i, (key, text) in enumerate(MODES):
            b = self.button(bar, text, lambda k=key: self.set_mode(k), key)
            b.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else int(4 * px), 0))
            bar.columnconfigure(i, weight=1)
            self.mode_buttons[key] = b

        mid = tk.Frame(top, bg=c["field"])
        mid.grid(row=2, column=0, sticky="nsew", padx=pad)
        mid.rowconfigure(0, weight=1)
        mid.columnconfigure(0, weight=1)
        self.text = tk.Text(mid, bg=c["field"], fg=c["fg"], wrap="word", relief="flat", bd=0, highlightthickness=0,
                            padx=int(10 * px), pady=int(8 * px), cursor="arrow", insertwidth=0,
                            spacing1=int(2 * px), spacing3=int(2 * px))
        self.text.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(mid, orient="vertical", command=self.text.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.text.configure(yscrollcommand=sb.set)
        self.text.tag_configure("you", foreground=c["accent"], font=("Segoe UI Semibold", 10),
                                spacing1=int(10 * px))
        self.text.tag_configure("ai", foreground=c["fg"])
        self.text.tag_configure("who", foreground=c["dim"], font=("Segoe UI", 8), spacing1=int(10 * px))
        self.text.tag_configure("note", foreground=c["dim"], font=("Segoe UI", 9, "italic"))
        self.text.tag_configure("bad", foreground=c["bad"])
        self.text.configure(state="disabled")
        # the wheel scrolls the conversation also over the result cards inside it
        top.bind_all("<MouseWheel>", self.wheel)

        foot = tk.Frame(top, bg=c["bg"])
        foot.grid(row=3, column=0, sticky="ew", padx=pad, pady=(int(8 * px), 0))
        foot.columnconfigure(0, weight=1)
        self.entry = tk.Text(foot, height=2, bg=c["field"], fg=c["fg"], insertbackground=c["fg"], relief="flat",
                             bd=0, highlightthickness=1, highlightbackground=c["track"], highlightcolor=c["on"],
                             wrap="word", padx=int(8 * px), pady=int(6 * px))
        self.entry.grid(row=0, column=0, sticky="ew")
        self.entry.bind("<Return>", self.enter)
        self.entry.bind("<KP_Enter>", self.enter)
        self.mic = self.button(foot, "\uE720", self.listen, "mic", font=("Segoe MDL2 Assets", 12))
        self.mic.grid(row=0, column=1, sticky="ns", padx=(int(6 * px), 0))
        self.send = self.button(foot, "Send", self.submit, "send")
        self.send.configure(bg=c["on"], fg=c["on_fg"], activebackground=c["on"])
        self.send.on = True
        self.send.grid(row=0, column=2, sticky="ns", padx=(int(6 * px), 0))

        low = tk.Frame(top, bg=c["bg"])
        low.grid(row=4, column=0, sticky="ew", padx=pad, pady=(int(6 * px), pad))
        low.columnconfigure(0, weight=1)
        self.status = tk.Label(low, text="", bg=c["bg"], fg=c["dim"], anchor="w")
        self.status.grid(row=0, column=0, sticky="ew")
        self.layers = tk.BooleanVar(value=self.p["open"] == "As a new layer")
        self.speak = tk.BooleanVar(value=bool(self.p.get("speak")))
        for i, (text, var, key, command) in enumerate((("Read aloud", self.speak, "speak", self.speak_changed),
                                                       ("As a new layer", self.layers, "layers", None))):
            b = tk.Checkbutton(low, text=text, variable=var, bg=c["bg"], fg=c["fg"], selectcolor=c["field"],
                               activebackground=c["bg"], activeforeground=c["fg"], bd=0, highlightthickness=0)
            b.configure(command=self.held_switch(b, command))
            b.grid(row=0, column=1 + i, padx=(pad, 0))
            self.tips.add(b, key)
        self.button(low, "New chat", self.new_chat, "new").grid(row=0, column=3, padx=(int(6 * px), 0))
        self.set_mode("ask")

    def held_switch(self, b, command):
        """A tick box's command. A finger held on it only wanted its bubble: the tick goes back."""
        def run():
            held, self.tips.held = self.tips.held, False
            self.tips.off()
            if held:
                b.toggle()
            elif command:
                command()
        return run

    def place(self):
        """At the right of the viewer's window, in front of it."""
        top, px = self.tk, self.px
        owner = int(self.info.get("window") or 0)
        r = wt.RECT()
        if owner and user32.GetWindowRect(owner, ctypes.byref(r)):
            area = (r.left, r.top, r.right, r.bottom)
        else:
            area = (0, 0, top.winfo_screenwidth(), top.winfo_screenheight())
        w = min(int(600 * px), top.winfo_screenwidth() - 40)
        h = max(int(560 * px), min(int((area[3] - area[1]) * 0.85), top.winfo_screenheight() - 80))
        x = max(0, area[2] - w - int(24 * px))
        y = max(0, area[1] + ((area[3] - area[1]) - h) // 2)
        top.geometry("%dx%d+%d+%d" % (w, h, x, y))
        top.minsize(int(440 * px), int(420 * px))
        top.update_idletasks()
        hwnd = int(top.wm_frame(), 16)
        dark = ctypes.c_int(1 if self.c.get("theme", "dark") == "dark" else 0)
        try:
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), 4)
        except (AttributeError, OSError):
            pass
        if owner:
            user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]
            user32.SetWindowLongPtrW(hwnd, -8, owner)  # GWLP_HWNDPARENT: in front of the viewer, and gone with it
        top.deiconify()
        top.lift()
        top.focus_force()
        user32.SetForegroundWindow(hwnd)
        self.entry.focus_set()

    def wheel(self, e):
        w = e.widget
        if isinstance(w, str) or w.winfo_class() in ("TCombobox", "Listbox", "ComboboxPopdown"):
            return
        if w is self.entry:
            return
        self.text.yview_scroll(int(-e.delta / 120) * 3, "units")

    # ---- threads ---------------------------------------------------------------------------------------
    def background(self, fn, busy=True):
        """fn on a thread; what goes wrong is said in the conversation. busy: Send waits for it."""
        def work():
            try:
                fn()
            except sv.Failed as e:
                self.later(lambda m=str(e): self.say(m, "bad"))
            except Exception as e:
                self.ctx.log("AI search: %s: %s" % (type(e).__name__, e))
                self.later(lambda m="%s: %s" % (type(e).__name__, e): self.say(m, "bad"))
            finally:
                if busy:
                    self.later(lambda: self.set_busy(False))
        if busy:
            self.set_busy(True)
        threading.Thread(target=work, daemon=True).start()

    def later(self, fn):
        self.done.put(fn)

    def poll(self):
        if self.closed:
            return
        try:
            while True:
                self.done.get_nowait()()
        except queue.Empty:
            pass
        self.tk.after(60, self.poll)

    def set_busy(self, busy, text=None):
        self.busy = busy
        self.send.configure(state="disabled" if busy else "normal", text="…" if busy else "Send")
        if busy:
            self.set_status(text or "Thinking…")
        elif self.status.cget("text").endswith("…") or "%" in self.status.cget("text"):
            self.set_status("")  # what it was doing is done; "Opened in the viewer…" and the like stay

    def set_status(self, text):
        self.status.configure(text=text)

    # ---- models ----------------------------------------------------------------------------------------
    def load_models(self):
        """Ollama's models, and ComfyUI's checkpoints; one of them not running doesn't keep the other away."""
        self.later(lambda: self.set_status("Asking Ollama and ComfyUI for their models…"))
        failed = None
        try:
            chat, pictures = self.ollama.models()
        except sv.Failed as e:
            chat, pictures, failed = [], [], e
        try:
            comfy = [COMFY + c for c in sv.ComfyUI(self.p["comfy_url"]).checkpoints()]
        except sv.Failed:
            comfy = [COMFY_DOWN]
        flow = self.p["comfy_workflow"].strip().strip('"')
        if flow:
            comfy.insert(0, COMFY + "workflow " + os.path.basename(flow))
        self.later(lambda: self.show_models(chat, pictures + comfy + [SD_WEBUI]))
        if failed is not None:
            raise failed

    def show_models(self, chat, kinds):
        want = self.model.get() or self.p["model"]
        self.model.configure(values=chat)
        self.model.set(want if want in chat else chat[0] if chat else "")
        want = self.image_model.get() or self.p["image_model"]
        self.image_model.configure(values=kinds)
        self.image_model.set(want if want in kinds else kinds[0])
        pictures = [k for k in kinds if k not in (SD_WEBUI, COMFY_DOWN)]
        if not chat and self.ollama.caps:
            self.say("Ollama has no chat model yet. Get one with “ollama pull gemma3” in a terminal, then press "
                     "↻. YouTube and Pictures work without one.", "bad")
        self.set_status("%d chat model%s, %d picture model%s" % (len(chat), "" if len(chat) == 1 else "s",
                                                                 len(pictures), "" if len(pictures) == 1 else "s"))

    def changes(self):
        """The settings to keep: those changed here."""
        out = {}
        if self.model.get() and self.model.get() != self.p["model"]:
            out["model"] = self.model.get()
        im = self.image_model.get()
        if im and im not in (NO_PICTURE_MODEL, COMFY_DOWN) and im != self.p["image_model"]:
            out["image_model"] = im
        opened = "As a new layer" if self.layers.get() else "In place of what is on screen"
        if opened != self.p["open"]:
            out["open"] = opened
        if self.speak.get() != bool(self.p.get("speak")):
            out["speak"] = self.speak.get()
        return out

    # ---- the conversation ------------------------------------------------------------------------------
    def set_mode(self, key):
        self.mode = key
        for k, b in self.mode_buttons.items():
            self.light(b, k == key)
        self.set_status(HINTS[key])
        self.entry.focus_set()

    def write(self, text, tag):
        t = self.text
        t.configure(state="normal")
        t.insert("end", text, tag)
        t.configure(state="disabled")
        t.see("end")

    def say(self, text, tag="ai", who=None):
        if who:
            self.write(("\n" if self.text.index("end-1c") != "1.0" else "") + who, "who")
            if tag == "ai" and voice.plain(text):
                self.speak_mark(text)
            self.write("\n", "who")
        self.write(text.strip() + "\n", tag)

    def speak_mark(self, text):
        """The loudspeaker beside an answer: a click reads it, another stops it."""
        self.answers += 1
        t, tag = self.text, "answer%d" % self.answers
        self.write("   " + SPEAKER + " ", ("who", tag))
        t.tag_bind(tag, "<Button-1>", lambda e: self.read(text, tag, again=True))
        t.tag_bind(tag, "<Enter>", lambda e: (t.configure(cursor="hand2"), t.tag_configure(tag, foreground=self.c["accent"])))
        t.tag_bind(tag, "<Leave>", lambda e: (t.configure(cursor="arrow"), t.tag_configure(tag, foreground=self.c["dim"])))

    # ---- voice -----------------------------------------------------------------------------------------
    def read(self, text, key, again=False):
        """Read an answer aloud. again: it was clicked, so when it is being read it stops instead."""
        if again and self.speaker.key == key:
            self.speaker.stop()
            return
        if self.listener is not None:
            if not again:
                return  # the microphone would hear it
            self.listener.stop()
        try:
            self.speaker.say(text, key, str(self.p.get("voice", "")), self.p.get("voice_rate", 0))
        except OSError as e:
            self.spoken(str(e))

    def spoken(self, error):
        if error:
            self.say("It can't be read aloud: " + error, "bad")

    def toggle_speak(self):
        self.speak.set(not self.speak.get())
        self.speak_changed()

    def speak_changed(self):
        if not self.speak.get():
            self.speaker.stop()
        self.set_status("Answers are read aloud" if self.speak.get() else "Answers are not read aloud")

    def find_whisper(self):
        """On a thread: where Whisper is on this PC."""
        at = None
        if not str(self.p.get("recognizer", "")).startswith("Windows"):
            try:
                at = voice.find_whisper(str(self.p.get("whisper_python", "")), str(self.p.get("whisper_model", "")),
                                        sys.executable, os.path.join(self.ctx.data, "whisper.json"))
            except ValueError as e:
                self.later(lambda m=str(e): self.say("Whisper: %s. Windows' speech recognition is used." % m, "bad"))
            except Exception as e:
                self.ctx.log("looking for Whisper: %s: %s" % (type(e).__name__, e))
        self.ctx.log("speech recognition: %s" % ("Whisper, %s with %s" % (at[0], at[1][0]) if at else "Windows"))
        self.whisper_at = at or False

    def start_listening(self):
        on, language = lambda m: self.later(lambda: self.hear(m)), str(self.p.get("language", ""))
        if self.whisper_at:
            try:
                if self.whisper is None or not self.whisper.alive():
                    self.whisper = voice.Whisper(*self.whisper_at, log=sys.stderr)
                return self.whisper.listen(on, language)
            except OSError as e:
                self.ctx.log("Whisper can't be started: %s" % e)
                self.whisper_at = False
        return voice.Listener(on, language)

    def listen(self):
        """The microphone button: on, or off after the phrase being said."""
        if self.listener is not None:
            self.listener.stop()
            self.set_status("Finishing…")
            return
        self.speaker.stop()  # or it would hear the answer
        self.send_after = False
        try:
            self.listener = self.start_listening()
        except OSError as e:
            self.say("Windows' speech recognition can't be started: %s" % e, "bad")
            return
        self.light(self.mic, True)
        self.set_status("Starting the microphone…")
        self.entry.focus_set()

    def hear(self, m):
        """What the microphone side says: the words so far, a finished phrase, or the end."""
        if "ready" in m:
            self.set_status("Listening: speak now. Your words appear once %s is loaded" % m["ready"] if m.get("loading")
                            else "Listening (%s): speak now" % m["ready"])
        elif "part" in m:
            self.put(m["part"], False)
        elif "text" in m:
            self.put(m["text"], True)
        else:
            self.listener = None
            self.put("", True)  # a phrase that was begun but not understood goes
            self.light(self.mic, False)
            self.set_status("")
            if "error" in m:
                self.say(m["error"], "bad")
                if self.whisper_at and "Whisper" in m["error"]:
                    self.whisper_at = False
                    self.say("Windows' speech recognition is used from now on. Press the microphone again.", "note")
                self.send_after = False
            elif self.send_after or (self.p.get("voice_send") and m["end"] == "quiet"):
                self.send_after = False
                self.submit()

    def put(self, words, final):
        """The phrase being said into the box at the cursor, in place of what was understood of it before."""
        t = self.entry
        spot = t.tag_ranges("heard")
        if spot:
            t.mark_set("insert", spot[0])
            t.delete(spot[0], spot[-1])
        if words:
            before = t.get("insert-1c") if t.compare("insert", ">", "1.0") else ""
            t.insert("insert", (" " if before and not before.isspace() else "") + words, () if final else "heard")
            t.tag_configure("heard", foreground=self.c["dim"])
            t.see("insert")

    def replay(self):
        """The conversation so far, when the window opens again."""
        for m in self.plugin.history:
            if m["role"] == "user":
                self.say(m["content"], "you", "You")
            else:
                self.say(m.get("shown", m["content"]), "ai", "AI")
        if not self.plugin.history:
            self.say("Ask for a picture, a video or anything else. Pick a result to see it in the viewer.", "note")

    def new_chat(self):
        self.speaker.stop()
        self.plugin.history = []
        t = self.text
        t.configure(state="normal")
        t.delete("1.0", "end")
        t.configure(state="disabled")
        self.images = []
        self.say("A new chat.", "note")

    def enter(self, e):
        if e.state & 0x1:  # Shift+Enter: a new line
            return None
        self.submit()
        return "break"

    def submit(self):
        if self.busy:
            return
        if self.listener is not None:  # the last words are still on their way
            self.send_after = True
            self.listener.stop()
            self.set_status("Finishing…")
            return
        text = self.entry.get("1.0", "end").strip()
        if not text:
            return
        self.speaker.stop()
        self.entry.delete("1.0", "end")
        self.say(text, "you", "You")
        mode = self.mode
        if mode == "ask":
            model = self.model.get()
            if not model:
                self.say("Pick a chat model above first (↻ asks Ollama again).", "bad")
                return
            self.background(lambda: self.ask(model, text))
        elif mode == "make":
            self.background(lambda: self.make(text))
        elif mode == "youtube":
            self.background(lambda: self.find_videos(text))
        else:
            self.background(lambda: self.find_pictures(text))

    # ---- what the model does ---------------------------------------------------------------------------
    def ask(self, model, text):
        """The model answers, and maybe asks for a picture or a search, which is done then."""
        hist = self.plugin.history
        hist.append({"role": "user", "content": text})
        system = SYSTEM + ("\n" + self.p["system"].strip() if self.p["system"].strip() else "")
        msgs = [{"role": "system", "content": system}] + [{"role": m["role"], "content": m["content"]}
                                                          for m in hist[-HISTORY:]]
        if self.p["see_picture"] and self.rgb is not None and self.ollama.can(model, "vision"):
            pic = self.encoded()
            if pic:
                msgs[-1]["images"] = [pic]
                msgs[-1]["content"] += "\n\n(The picture on screen in the viewer is attached.)"
        raw = self.ollama.chat(model, msgs, SCHEMA)
        try:
            ans = json.loads(raw)
            reply, action, query = str(ans.get("reply", "")), str(ans.get("action", "none")), str(ans.get("query", ""))
        except (ValueError, AttributeError):
            reply, action, query = raw, "none", ""
        query = query.strip()
        did = {"make_image": "made a picture of", "youtube": "searched YouTube for",
               "images": "searched pictures for"}.get(action) if query else None
        hist.append({"role": "assistant", "content": reply + (" [%s: %s]" % (did, query) if did else ""),
                     "shown": reply})
        self.later(lambda: self.answer(reply, model))
        if did is None:
            return
        if action == "make_image":
            self.make(query)
        elif action == "youtube":
            self.find_videos(query)
        else:
            self.find_pictures(query)

    def answer(self, reply, model):
        self.say(reply or "…", "ai", "AI · " + model)
        if self.speak.get() and voice.plain(reply):
            self.read(reply, "answer%d" % self.answers)

    def encoded(self):
        """The picture on screen as a JPEG in base64, no bigger than the models look at."""
        try:
            from PIL import Image
        except ImportError:
            return None
        im = Image.fromarray(self.rgb)
        im.thumbnail((1024, 1024))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=88)
        return base64.b64encode(buf.getvalue()).decode("ascii")

    def make(self, prompt):
        kind = self.image_model.get()
        if not kind or kind == NO_PICTURE_MODEL:
            raise sv.Failed("Ollama has no picture model. Its image models, such as x/z-image-turbo, run on Macs "
                            "only for now. On Windows, pick ComfyUI or the Stable Diffusion web UI under Pictures by.")
        if kind == COMFY_DOWN:
            raise sv.Failed("ComfyUI isn't running at %s. Start it (run_nvidia_gpu.bat in its folder), wait until it "
                            "says it is ready, and press \u21bb." % self.p["comfy_url"])
        p = self.p
        self.later(lambda: self.set_busy(True, text="Making the picture with %s…" % kind))
        t = time.perf_counter()
        if kind == SD_WEBUI:
            data = sv.sd_webui_picture(p["sd_url"], prompt, p["width"], p["height"], p["steps"], p["negative"])
        elif kind.startswith(COMFY):
            data = self.comfy(kind[len(COMFY):], prompt)
        else:
            def progress(done, total):
                self.later(lambda: self.set_status("Making the picture with %s: %d%%" % (kind, done * 100 // max(1, total))))
            data = self.ollama.picture(kind, prompt, p["width"], p["height"], p["steps"], progress)
        path = self.save(data, prompt)
        secs = time.perf_counter() - t
        shown = re.sub(r"\.(safetensors|ckpt|json)$", "", kind)  # without the file's ending
        item = {"title": prompt, "url": path, "thumb": path, "sub": "%s · %.0f s" % (shown, secs)}
        self.later(lambda: self.cards([item], "Made in %.0f s, and open in the viewer:" % secs))
        self.open(path, "made a picture")

    def comfy(self, what, prompt):
        """A picture from ComfyUI: around a checkpoint, or with the workflow file in the settings."""
        p = self.p
        args = (prompt, p["negative"], int(p["width"]) // 8 * 8, int(p["height"]) // 8 * 8, int(p["steps"]),
                random.randrange(1 << 48))
        if what.startswith("workflow "):
            wf = sv.ComfyUI.from_file(p["comfy_workflow"], *args)
        else:
            wf = sv.ComfyUI.basic(what, *args)

        def progress(secs):
            self.later(lambda: self.set_status("Making the picture with ComfyUI: %d s (its window shows the steps)"
                                               % secs))
        return sv.ComfyUI(p["comfy_url"]).picture(wf, progress, lambda: self.closed)

    def save(self, data, prompt):
        folder = os.path.expandvars(self.p["folder"].strip()) or os.path.join(os.path.expanduser("~"), "Pictures",
                                                                              "AI search")
        os.makedirs(folder, exist_ok=True)
        ext = ".jpg" if data[:3] == b"\xff\xd8\xff" else ".webp" if data[8:12] == b"WEBP" else ".png"
        slug = re.sub(r"[^\w]+", "_", prompt.lower()).strip("_")[:40] or "picture"
        path = os.path.join(folder, "%s_%s%s" % (time.strftime("%Y%m%d_%H%M%S"), slug, ext))
        with open(path, "wb") as f:
            f.write(data)
        return path

    def find_videos(self, query):
        q = query + (" 3D SBS" if self.p["youtube_3d"] and "3d" not in query.lower() else "")
        self.later(lambda: self.set_busy(True, text="Searching YouTube for “%s”…" % q))
        found = sv.youtube(q, int(self.p["results"]))
        self.later(lambda: self.cards(found, "YouTube, “%s”: pick one to play it" % q
                                      if found else "YouTube found nothing for “%s”." % q))

    def find_pictures(self, query):
        src = self.p["source"]
        self.later(lambda: self.set_busy(True, text="Searching %s for “%s”…" % (src, query)))
        found = sv.pictures(query, int(self.p["results"]), src)
        self.later(lambda: self.cards(found, "%s, “%s”: pick one to see it" % (src, query)
                                      if found else "%s found nothing for “%s”." % (src, query)))

    # ---- results ---------------------------------------------------------------------------------------
    def cards(self, items, head):
        self.say(head, "note")
        if not items:
            return
        c, px = self.c, self.px
        grid = tk.Frame(self.text, bg=c["field"])
        tw, th = int(THUMB_W * px), int(THUMB_H * px)
        for i, it in enumerate(items):
            card = tk.Frame(grid, bg=c["btn"], cursor="hand2", width=tw + int(12 * px))
            card.grid(row=i // COLUMNS, column=i % COLUMNS, padx=int(4 * px), pady=int(4 * px), sticky="nsew")
            pic = tk.Label(card, text="…", bg=c["track"], fg=c["dim"], width=tw, height=th, bd=0)
            pic.configure(image=self.blank(tw, th), compound="center")
            pic.pack(padx=int(6 * px), pady=(int(6 * px), int(4 * px)))
            title = tk.Label(card, text=_short(it["title"], 70), bg=c["btn"], fg=c["fg"], wraplength=tw,
                             justify="left", anchor="w")
            title.pack(fill="x", padx=int(6 * px))
            sub = tk.Label(card, text=_short(it.get("sub", ""), 60), bg=c["btn"], fg=c["dim"], wraplength=tw,
                           justify="left", anchor="w", font=("Segoe UI", 8))
            sub.pack(fill="x", padx=int(6 * px), pady=(0, int(6 * px)))
            for w in (card, pic, title, sub):
                w.bind("<Button-1>", lambda e, u=it["url"], t=it["title"]: self.open(u, t))
                w.bind("<Enter>", lambda e, k=card: _paint(k, c["btn_hi"]))
                w.bind("<Leave>", lambda e, k=card: _paint(k, c["btn"]))
            self.thumbs.put((it["thumb"], pic, tw, th))
        t = self.text
        t.configure(state="normal")
        t.window_create("end", window=grid)
        t.insert("end", "\n")
        t.configure(state="disabled")
        t.see("end")

    def blank(self, w, h):
        img = tk.PhotoImage(width=w, height=h)
        self.images.append(img)
        return img

    def thumb_worker(self):
        while True:
            job = self.thumbs.get()
            if job is None or self.closed:
                return
            url, label, w, h = job
            try:
                from PIL import Image
                data = open(url, "rb").read() if os.path.isfile(url) else sv.fetch(url)
                im = Image.open(io.BytesIO(data)).convert("RGB")
                im.thumbnail((w, h))
                self.later(lambda im=im, label=label: self.set_thumb(label, im))
            except Exception as e:
                self.ctx.log("thumbnail %s: %s" % (url, e))
                self.later(lambda label=label: _quiet(lambda: label.configure(text="no preview")))

    def set_thumb(self, label, im):
        from PIL import ImageTk
        if not label.winfo_exists():
            return
        img = ImageTk.PhotoImage(im)
        self.images.append(img)
        label.configure(image=img, text="")

    def open(self, url, what):
        """Into the viewer, now."""
        try:
            self.ctx.show([url], layers=self.layers.get(), note="AI search: " + _short(what, 50))
            self.later(lambda: self.set_status("Opened in the viewer: " + _short(what, 60)))
        except Exception as e:
            self.later(lambda m=str(e): self.say("It can't be opened: " + m, "bad"))


def _short(text, n):
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[:n - 1] + "…"


def _paint(card, color):
    """A card and its words in another colour; its thumbnail keeps its own."""
    card.configure(bg=color)
    for w in card.winfo_children():
        if not w.cget("image"):
            w.configure(bg=color)


def _quiet(fn):
    try:
        fn()
    except tk.TclError:
        pass
