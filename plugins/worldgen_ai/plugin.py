"""WorldGen's worlds in the viewer: a whole scene from a few words or from the picture on screen.

WorldGen (github.com/ZiYang-xie/WorldGen) has its own Python with PyTorch and its models, so the plugin doesn't
load it into the viewer: it runs make_world.py, beside this file, with WorldGen's Python. make_world.py does
what demo.py does to generate a world, saves it in a scene_... folder as demo.py does, and ends, which frees the
graphics memory again. The viewer then opens the splat.ply or mesh.glb.
"""

import os
import re
import subprocess
import threading
import time

import cv2

NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW: no console flashes up
PLACES = ["%WORLDGEN%", r"G:\AI\WorldGen", r"D:\AI\WorldGen", r"C:\AI\WorldGen", r"%USERPROFILE%\WorldGen"]
PYTHONS = [r"python\python.exe", r".venv\Scripts\python.exe", r"venv\Scripts\python.exe"]
HOURS = 2  # the longest one world may take


class Plugin:
    def __init__(self, ctx):
        self.ctx = ctx

    def action(self, key, rgb, p, info):
        demo = self.find_demo(p["demo"])
        root = os.path.dirname(demo)
        python = self.find_python(p["python"], root)
        prompt = p["prompt"].strip()
        if key == "prompt" and not prompt:
            raise RuntimeError("Describe it is empty: say what the world should look like.")
        if key == "picture" and (rgb is None or rgb.size == 0):
            raise RuntimeError("There is no picture on screen to make a world from.")

        stamp = time.strftime("%Y%m%d_%H%M%S")
        base = os.path.expandvars(p["folder"].strip()) or os.path.join(root, "outputs")
        out = os.path.join(base, "scene_" + stamp)
        os.makedirs(out, exist_ok=True)
        args = [python, "-u", os.path.join(self.ctx.folder, "make_world.py"), "--demo", demo, "--out", out,
                "--prompt", prompt, "--resolution", str(int(p["resolution"]) // 64 * 64),
                "--low_vram", {"Always": "on", "Never": "off"}.get(p["low_vram"], "auto")]
        if p["kind"] == "Mesh":
            args.append("--mesh")
        elif "ml-sharp" in p["kind"]:
            args.append("--sharp")
        if key == "picture":
            pic = os.path.join(out, "input.png")  # kept with the world, as what it was made from
            cv2.imwrite(pic, cv2.cvtColor(rgb[..., :3], cv2.COLOR_RGB2BGR))
            args += ["--image", pic]

        result, said = self.run(args, root)
        if not result or not os.path.isfile(result):
            self.tidy(out)
            why = next((ln for ln in reversed(said) if re.match(r"\w*(Error|Exception|Exit)\b|\w+Error:", ln)), None)
            why = why or (said[-1] if said else "it ended without saying why")
            raise RuntimeError("WorldGen didn't make the world: %s (more in this plugin's log)" % why)
        what = ("from the picture" if key == "picture" else "\u201c%s\u201d" % (prompt[:60] + ("\u2026" if len(prompt) > 60 else "")))
        return {"open": [result], "layers": p["open"] == "As a new layer",
                "note": "Made the world %s, in %s" % (what, os.path.basename(out))}

    def run(self, args, root):
        """make_world.py, its lines into the log as they come: (the file it made or None, what it said)."""
        self.ctx.log("worldgen: " + " ".join('"%s"' % a if " " in a else a for a in args))
        env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PYTHONNOUSERSITE="1")
        for k in ("PYTHONPATH", "PYTHONHOME"):  # the viewer's own Python must not leak into WorldGen's
            env.pop(k, None)
        proc = subprocess.Popen(args, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
        timer = threading.Timer(HOURS * 3600, proc.kill)
        timer.start()
        said, result, bar = [], None, ""
        try:
            for chunk in iter(lambda: proc.stdout.read1(65536), b""):
                for ln in re.split(r"[\r\n]+", chunk.decode("utf-8", "replace")):
                    ln = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", ln).strip()
                    if not ln:
                        continue
                    if re.search(r"\d+%\|", ln):  # a progress bar: only every tenth, and the last
                        step = re.search(r"(\d+)%\|", ln).group(1)
                        if step == bar or (int(step) % 10 and step != "100"):
                            continue
                        bar = step
                    said.append(ln)
                    self.ctx.log("worldgen: " + ln)
                    if ln.startswith("RESULT "):
                        result = ln[7:].strip()
            proc.wait()
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()
        if proc.returncode and not result:
            said.append("it ended with code %d" % proc.returncode)
        return result, said

    @staticmethod
    def tidy(out):
        """The scene folder of a world that wasn't made goes again, unless something else is in it."""
        try:
            pic = os.path.join(out, "input.png")
            if os.path.isfile(pic):
                os.remove(pic)
            os.rmdir(out)
        except OSError:
            pass

    @staticmethod
    def find_demo(picked):
        picked = os.path.expandvars(picked or "").strip().strip('"')
        if picked:
            path = os.path.join(picked, "demo.py") if os.path.isdir(picked) else picked
            if os.path.isfile(path):
                return os.path.abspath(path)
            raise RuntimeError("WorldGen's demo.py isn't at %s. Pick it under WorldGen's demo.py." % picked)
        for place in PLACES:
            path = os.path.join(os.path.expandvars(place), "demo.py")
            if "%" not in path and os.path.isfile(path):
                return os.path.abspath(path)
        raise RuntimeError("WorldGen wasn't found. Pick its demo.py under WorldGen's demo.py, in this plugin's settings.")

    @staticmethod
    def find_python(picked, root):
        picked = os.path.expandvars(picked or "").strip().strip('"')
        if picked:
            if os.path.isfile(picked):
                return picked
            raise RuntimeError("Its Python isn't at %s." % picked)
        for rel in PYTHONS:
            path = os.path.join(root, rel)
            if os.path.isfile(path):
                return path
        raise RuntimeError("WorldGen's Python wasn't found in %s (python, .venv or venv). Pick its python.exe "
                           "under Its Python, in this plugin's settings." % root)
