"""AI search: a chat with an Ollama model that can make pictures and find YouTube videos and pictures on the web.

Its one action, "chat", opens the window (window.py) and stays in it until the window is closed. What you pick there
opens in the viewer at once, with ctx.show, while the chat goes on. The toolbar's AI search button starts the same
action, and is there only while this plugin is on.
"""

from . import window


class Plugin:
    def __init__(self, ctx):
        self.ctx = ctx
        self.history = []  # the conversation, kept for the next time the window opens

    def action(self, key, rgb, p, info):
        if key != "chat":
            raise RuntimeError("no action %r" % key)
        changed = window.Chat(self, rgb, p, info).run()
        return {"params": changed} if changed else None
