# SPDX-License-Identifier: GPL-3.0-or-later
"""Flugwerk-Worker: Rauchtest.

Läuft nur in Blender:  blender -b --python smoke_test.py -- --out C:/pfad/smoke.png
Baut eine Mini-Szene (Boden, Würfel, Sonne, Kamera) und rendert ein kleines Eevee-Bild.
So wissen wir, dass Rendern im Hintergrund auf diesem Rechner funktioniert.
"""

import argparse
import json
import os
import sys
import time
import traceback

import bpy
from mathutils import Vector

RESULT_PREFIX = "FLUGWERK_RESULT "


def report(data: dict) -> None:
    print(RESULT_PREFIX + json.dumps(data), flush=True)


def parse_args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    return parser.parse_args(argv)


def pick_eevee() -> str:
    """Eevee heißt je nach Blender-Version unterschiedlich."""
    engines = [item.identifier for item in bpy.types.RenderSettings.bl_rna.properties["engine"].enum_items]
    for name in ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE"):
        if name in engines:
            return name
    return "CYCLES"


def build_scene(out_path: str) -> str:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene

    bpy.ops.mesh.primitive_plane_add(size=20)
    bpy.ops.mesh.primitive_cube_add(size=2, location=(0, 0, 1))

    sun_data = bpy.data.lights.new("Sonne", "SUN")
    sun_data.energy = 3.0
    sun = bpy.data.objects.new("Sonne", sun_data)
    scene.collection.objects.link(sun)
    sun.rotation_euler = (0.9, 0.0, 0.8)

    cam_data = bpy.data.cameras.new("Camera")
    cam_data.lens = 28
    cam = bpy.data.objects.new("Camera", cam_data)
    scene.collection.objects.link(cam)
    cam.location = (7.0, -7.0, 4.0)
    direction = Vector((0.0, 0.0, 1.0)) - cam.location
    cam.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    scene.camera = cam

    world = bpy.data.worlds.new("Himmel")
    world.color = (0.6, 0.7, 0.85)
    scene.world = world

    engine = pick_eevee()
    scene.render.engine = engine
    scene.render.resolution_x = 320
    scene.render.resolution_y = 180
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.filepath = out_path
    return engine


def main() -> None:
    try:
        args = parse_args()
        out_path = os.path.abspath(args.out)
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        start = time.time()
        engine = build_scene(out_path)
        bpy.ops.render.render(write_still=True)
        report(
            {
                "ok": os.path.isfile(out_path),
                "engine": engine,
                "blender": bpy.app.version_string,
                "seconds": round(time.time() - start, 1),
                "out": out_path,
                "error": None if os.path.isfile(out_path) else "The render ran, but no file was produced.",
            }
        )
    except Exception as exc:  # noqa: BLE001 - jeder Fehler soll als klare Meldung zurückkommen
        traceback.print_exc()
        report({"ok": False, "error": f"Smoke test aborted: {exc}"})
        sys.exit(1)


main()
