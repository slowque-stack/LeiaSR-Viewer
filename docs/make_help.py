"""
Fills the toolbar table of docs/help.html from the buttons and their bubbles in app.py, and checks the page: links,
ids, pictures, and that every key in the F1 list is in it. Run it after changing a button or the help:

    .venv\\Scripts\\python docs\\make_help.py
"""

import html
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAGE = os.path.join(ROOT, "docs", "help.html")
sys.path.insert(0, ROOT)
# buttons whose name changes with what is on screen
NAMES = {"interval": "5 s", "play": "Play, Pause, Turn", "mute": "Sound", "format": "Auto size", "fit": "Contain", "model": "AI Small",
         "flat": "3D, 2D", "proj": "View", "inside": "Inside, Outside", "up": "Up", "ground": "Ground, File places, No ground", "light": "Light", "mini": "All buttons, Fewer", "pin": "Pin",
         "full": "Full screen, Window", "record": "Record, Stop rec"}
ICONS = {"mute": "", "play": "", "record": "", "full": "", "mini": "", "pin": ""}


def table():
    import app
    rows = ["<tr><th>Button</th><th>What it does</th><th>Key</th></tr>"]
    for group in app.App._toolbar_groups(object.__new__(app.App)):
        for b in group:
            if b.key in app.BAR_HAS:
                continue  # in the bar under the picture, which has a section of its own
            title, text, keys = app.TOOLBAR_TIPS[b.key]
            name = NAMES.get(b.key) or b.label
            icon = ICONS.get(b.key) or b.glyph
            rows.append('<tr><td><i class="g" aria-hidden="true">&#x%X;</i>%s</td><td>%s</td><td>%s</td></tr>' % (
                ord(icon), html.escape(name), html.escape(text), html.escape(keys)))
    return "\n".join(rows)


def main():
    with open(PAGE, encoding="utf-8") as f:
        t = f.read()
    t = re.sub(r"(<!-- buttons:.*?-->\n).*?(<!-- /buttons -->)", lambda m: m[1] + table() + "\n" + m[2], t, flags=re.S)
    with open(PAGE, "w", encoding="utf-8", newline="\n") as f:
        f.write(t)
    body = t[:t.index("<script>")]
    ids = re.findall(r'\bid="([^"]+)"', body)
    bad = ["id used twice: " + i for i in set(ids) if ids.count(i) > 1]
    bad += ["link to nothing: #" + i for i in set(re.findall(r'href="#([^"]+)"', body)) - set(ids)]
    bad += ["no picture: " + s for s in re.findall(r'src="([^"]+)"', body) if not os.path.exists(os.path.join(ROOT, "docs", s))]
    import app
    keys = set(re.findall(r"\b(?:Ctrl\+[A-Z]\d*|F\d+|Insert|Home|PgUp|PgDn|Space|Esc)\b|(?<![\w+])[A-Z](?=  |$| )",
                          "  ".join(v for _, v in app.HELP_LINES)))
    bad += ["key not in the help: " + k for k in sorted(keys) if "<kbd>%s</kbd>" % k not in body]
    print("\n".join(bad) or "help.html: %d sections, %d links, all fine" % (body.count("<section"), body.count('href="#')))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
