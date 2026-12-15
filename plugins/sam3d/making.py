"""Picks -> 3D files, as SAM 3D Studio's "Make 3D" makes them, in a folder of its outputs."""

import json
import os
import random
import re
import time
import traceback

import numpy as np
from PIL import Image

OBJECT, PERSON = "object", "person"


class Stopped(Exception):
    """Stop was pressed."""


def label(i, item):
    return "%d · %s → %s" % (i + 1, item["name"], item["kind"])


def make(se, engine, root, image, chosen, settings, say, stopped):
    """chosen: [(number from 0, pick)]. say(part done 0..1, what); stopped(): whether to stop before the next part.
    -> {"folder", "scene", "parts": {label: .glb}, "splats": {label: .ply}, "problems": [text]}"""
    import trimesh
    for kind, name in ((OBJECT, "SAM 3D Objects"), (PERSON, "SAM 3D Body")):
        if any(it["kind"] == kind for _, it in chosen):
            se.need(name)
    se.need("MoGe")
    seed = settings["seed"]
    seed = random.randrange(2 ** 31) if seed < 0 else int(seed)
    steps, textured, hands = int(settings["steps"]), settings["quality"] == "Textured", bool(settings["hands"])
    folder = os.path.join(root, "outputs", time.strftime("%Y-%m-%d_%H%M%S"))
    os.makedirs(folder, exist_ok=True)
    Image.fromarray(image).save(os.path.join(folder, "photo.png"))
    objects = [(i, it) for i, it in chosen if it["kind"] == OBJECT]
    persons = [(i, it) for i, it in chosen if it["kind"] == PERSON]
    total, done = len(objects) + bool(persons) + 1, 0
    scene, parts, splats, results, problems = trimesh.Scene(), {}, {}, [], []

    for i, it in objects:
        if stopped():
            raise Stopped()
        say(done / total, "Object %d: %s" % (i + 1, it["name"]))
        stem = "%d_%s" % (i + 1, re.sub(r"[^a-z0-9]+", "-", it["name"].lower()).strip("-") or "thing")
        try:
            r = engine.object(image, it["mask"], seed, steps, textured)
            path = os.path.join(folder, stem + ".glb")
            r["mesh"].export(path)
            splat = os.path.join(folder, stem + "_splat.ply")
            r["splat"].save_ply(splat)
            parts[label(i, it)], splats[label(i, it)] = path, splat
            scene.add_geometry(r["placed"], node_name=stem, geom_name=stem)
            results.append(r)
        except se.NotReady:
            raise
        except Exception as e:  # one bad object shouldn't lose the others
            traceback.print_exc()
            problems.append("%s: %s: %s" % (label(i, it), type(e).__name__, e))
        done += 1

    if persons:
        if stopped():
            raise Stopped()
        say(done / total, "%d %s" % (len(persons), "person" if len(persons) == 1 else "people"))
        try:
            people = engine.people(image, [it["mask"] for _, it in persons], hands)
            Image.fromarray(se.draw_people(image, people, people[0]["faces"])).save(os.path.join(folder, "bodies_over_photo.png"))
            for n, ((i, it), p) in enumerate(zip(persons, people)):
                stem, color = "%d_person" % (i + 1), se.SKIN[n % len(se.SKIN)]
                scale = engine.fit_to_depth(image, p) if results else 1.0
                path = os.path.join(folder, stem + ".glb")
                se.person_mesh(p, color=color, centred=True).export(path)
                se.save_person_params(p, scale, os.path.join(folder, stem + "_pose"))
                parts[label(i, it)] = path
                scene.add_geometry(se.person_mesh(p, scale, color), node_name=stem, geom_name=stem)
        except se.NotReady:
            raise
        except Exception as e:
            traceback.print_exc()
            problems.append("People: %s: %s" % (type(e).__name__, e))
        done += 1

    say(done / total, "Putting the scene together")
    scene_path = None
    if scene.geometry:
        scene.apply_translation(-scene.bounds.mean(axis=0))
        scene_path = os.path.join(folder, "scene.glb")
        scene.export(scene_path)
    if len(results) > 1:
        path = os.path.join(folder, "scene_objects_splat.ply")
        try:
            engine.scene_splat(results, path)
            splats = {"All objects together": path, **splats}
        except Exception as e:
            traceback.print_exc()
            problems.append("Combined splat: %s: %s" % (type(e).__name__, e))
    engine.free()
    with open(os.path.join(folder, "settings.json"), "w", encoding="utf8") as f:
        json.dump({"seed": seed, "steps": steps, "quality": settings["quality"], "hands": hands, "problems": problems,
                   "made_by": "LeiaSR Viewer, SAM 3D plugin",
                   "things": [{"number": i + 1, "name": it["name"], "kind": it["kind"], "points": it["points"],
                               "labels": it["labels"]} for i, it in chosen]}, f, indent=1)
    for i, it in chosen:
        Image.fromarray(it["mask"].astype(np.uint8) * 255).save(os.path.join(folder, "%d_mask.png" % (i + 1)))
    say(1.0, "Done")
    return {"folder": folder, "scene": scene_path, "parts": parts, "splats": splats, "problems": problems}
