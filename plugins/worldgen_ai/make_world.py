"""Makes one world with WorldGen's demo.py, saves it and ends: run by plugin.py with WorldGen's own Python.

demo.py generates a world, then shows it on a web page until it is stopped. This runs the same generation
(demo.ViserServer.generate_world, with WorldGen made as demo.py makes it) and saves the scene as demo.py's
--save_scene does: splat.ply, or mesh.glb for a mesh. It adds a meta.json that demo.py's viewer reads.
The last line it prints is "RESULT <file>".

    python make_world.py --demo G:\\AI\\WorldGen\\demo.py --out G:\\AI\\WorldGen\\outputs\\scene_1 -p "A cozy bedroom"
"""

import argparse
import json
import os
import sys
import time
import types


def say(text):
    print(text, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--prompt", "-p", default="")
    ap.add_argument("--image", "-i", default=None)
    ap.add_argument("--resolution", "-r", type=int, default=1600)
    ap.add_argument("--mesh", action="store_true")
    ap.add_argument("--sharp", action="store_true")
    ap.add_argument("--low_vram", choices=["auto", "on", "off"], default="auto")
    a = ap.parse_args()

    root = os.path.dirname(os.path.abspath(a.demo))
    os.chdir(root)  # demo.py's own folder, as its launcher runs it
    for p in (root, os.path.join(root, "src")):
        if p not in sys.path:
            sys.path.insert(0, p)
    say("Loading WorldGen from %s" % root)
    import torch
    import open3d as o3d
    import demo  # its imports set up WorldGen's offline model folder
    from worldgen import WorldGen

    if not torch.cuda.is_available():
        raise SystemExit("WorldGen needs an NVIDIA graphics card with CUDA, and PyTorch doesn't see one.")
    gb = torch.cuda.get_device_properties(0).total_memory / 1024 ** 3
    low = {"on": True, "off": False}.get(a.low_vram, gb < 24)  # demo.py's own rule when left to it
    say("%s, %.0f GB: %s" % (torch.cuda.get_device_name(0), gb, "low VRAM mode" if low else "full VRAM mode"))

    mode = "i2s" if a.image else "t2s"
    t = time.time()
    say("Loading the models (%s)..." % ("picture to scene" if a.image else "text to scene"))
    wg = WorldGen(mode=mode, use_sharp=a.sharp, inpaint_bg=False, resolution=a.resolution,
                  device=torch.device("cuda"), low_vram=low)
    say("Loaded in %d s. Generating the world..." % (time.time() - t))

    t = time.time()
    args = types.SimpleNamespace(prompt=a.prompt, image=a.image, pano_image=None)
    me = types.SimpleNamespace(args=args, worldgen=wg, return_mesh=a.mesh and not a.sharp)
    scene = demo.ViserServer.generate_world(me)  # demo.py's own steps, without its web page
    say("Generated in %d s. Saving..." % (time.time() - t))

    os.makedirs(a.out, exist_ok=True)
    if me.return_mesh:
        out = os.path.join(a.out, "mesh.glb")
        if not o3d.io.write_triangle_mesh(out, scene):
            raise SystemExit("Open3D couldn't write %s" % out)
        kind = "mesh"
    else:
        out = os.path.join(a.out, "splat.ply")
        scene.save(out)
        kind = "gs"
    meta = {"name": os.path.basename(os.path.normpath(a.out)), "type": kind,
            "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            "scene": {"prompt": a.prompt, "image": a.image, "resolution": a.resolution, "mode": mode,
                      "use_sharp": a.sharp, "inpaint_bg": False, "output_dir": os.path.abspath(a.out)}}
    with open(os.path.join(a.out, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)
    say("RESULT " + out)


if __name__ == "__main__":
    main()
