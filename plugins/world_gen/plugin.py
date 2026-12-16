"""A 3D world, made by Windows PowerShell and opened in the viewer.

The plugin only starts PowerShell with world.ps1, beside this file. world.ps1 does the work and writes an OBJ
with colours, which the viewer opens like any other 3D model. It also runs on its own:

    powershell -NoProfile -ExecutionPolicy Bypass -File world.ps1 -Out C:\\Worlds\\a.obj -Biome Islands -Seed 7
"""

import os
import shutil
import subprocess
import time

import cv2
import numpy as np

POWERSHELL = r"C:\WINDOWS\System32\WindowsPowerShell\v1.0\powershell.exe"
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW: no console flashes up


class Plugin:
    def __init__(self, ctx):
        self.ctx = ctx

    def action(self, key, rgb, p, info):
        ps = self.powershell(p["powershell"])
        folder = os.path.expandvars(p["folder"].strip()) or os.path.join(self.ctx.data, "worlds")
        os.makedirs(folder, exist_ok=True)
        seed = p["seed"] if p["seed"] >= 0 else int(time.time() * 1000) % 100000
        kind = "picture" if key == "picture" else p["biome"].lower()
        name = "%s-%d-%s" % (kind, seed, time.strftime("%Y%m%d-%H%M%S"))
        out = os.path.join(folder, name + ".obj")
        args = [ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                "-File", os.path.join(self.ctx.folder, "world.ps1"),
                "-Out", out, "-Seed", str(seed), "-Biome", p["biome"], "-Detail", str(p["detail"]),
                "-Height", "%g" % p["height"], "-Water", "%g" % p["water"], "-Roughness", "%g" % p["roughness"],
                "-HillSize", "%g" % p["hills"], "-Trees", "%g" % p["trees"], "-Rocks", "%g" % p["rocks"],
                "-Clouds", "%g" % p["clouds"]]
        pic = None
        if key == "picture":
            if rgb is None or rgb.size == 0:
                raise RuntimeError("There is no picture on screen to make a world from.")
            pic = os.path.join(folder, name + ".rgbh")
            self.heightmap(rgb, p["detail"], p["bright"] == "Dark is high", pic)
            args += ["-Picture", pic]

        self.ctx.log("world: " + " ".join('"%s"' % a if " " in a else a for a in args))
        try:
            run = subprocess.run(args, capture_output=True, timeout=900, creationflags=NO_WINDOW, cwd=self.ctx.folder)
        except subprocess.TimeoutExpired:
            raise RuntimeError("PowerShell took more than 15 minutes. Try less Detail.")
        finally:
            if pic and os.path.exists(pic):
                os.remove(pic)
        said = run.stdout.decode("utf-8", "replace").splitlines()
        err = [ln for ln in run.stderr.decode("utf-8", "replace").splitlines() if ln.strip()]
        for ln in said + err:
            self.ctx.log("world: " + ln)
        if run.returncode or not os.path.isfile(out):
            why = err[-1] if err else said[-1] if said else "PowerShell ended with code %d" % run.returncode
            raise RuntimeError("The world wasn't made: %s" % why)
        return {"open": [out], "layers": p["open"] == "As a new layer",
                "note": "Made the world: %s, seed %d" % ("from the picture" if key == "picture" else p["biome"], seed)}

    @staticmethod
    def powershell(picked):
        """The powershell.exe to use: the one picked, else Windows' own, else one on the PATH."""
        for path in (os.path.expandvars(picked or ""), POWERSHELL,
                     os.path.expandvars(r"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"),
                     shutil.which("powershell") or "", shutil.which("pwsh") or ""):
            if path and os.path.isfile(path):
                return path
        raise RuntimeError("Windows PowerShell wasn't found at %s. Pick powershell.exe under PowerShell, in this "
                           "plugin's settings." % (picked or POWERSHELL))

    @staticmethod
    def heightmap(rgb, detail, dark_high, path):
        """The picture for world.ps1: its width and height in points (int32), then r, g, b and height for each, a byte each.
        The longer side gets detail squares, so the land keeps the picture's proportions."""
        h, w = rgb.shape[:2]
        if w >= h:
            cw, ch = detail + 1, max(9, int(round(detail * h / w)) + 1)
        else:
            cw, ch = max(9, int(round(detail * w / h)) + 1), detail + 1
        small = cv2.resize(np.ascontiguousarray(rgb[..., :3]), (cw, ch), interpolation=cv2.INTER_AREA)
        grey = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY).astype(np.float32)
        grey = cv2.GaussianBlur(grey, (0, 0), max(1.0, detail / 120))  # hills, not every speck
        if dark_high:
            grey = 255 - grey
        grey = (grey - grey.min()) * (255.0 / max(float(grey.max() - grey.min()), 1.0))
        data = np.dstack([small, np.clip(grey + 0.5, 0, 255).astype(np.uint8)])
        with open(path, "wb") as f:
            f.write(np.array([cw, ch], "<i4").tobytes())
            f.write(data.tobytes())
