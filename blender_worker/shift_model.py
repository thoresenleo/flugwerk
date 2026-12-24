# SPDX-License-Identifier: GPL-3.0-or-later
"""Flugwerk-Hilfsskript für Tests (T-026): verschobene Kopie eines Rhino-Modells speichern.

So entsteht aus einem Modell am Ursprung eins "in Landeskoordinaten", ohne Rhino:
    blender -b --python shift_model.py -- --input a.3dm --output b.3dm --dy 5400000

Verschoben wird in Metern (umgerechnet in die Einheit der Datei), mit rhino3dm in doppelter
Genauigkeit. Objekte in Block-Definitionen bleiben, ihre Einfügungen werden verschoben.
Am Ende steht genau eine Zeile  FLUGWERK_RESULT {json}  auf stdout.
"""

import argparse
import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from prepare_scene import PrepareFailed, enable_import_3dm, report  # noqa: E402


def parse_args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    for axis in ("dx", "dy", "dz"):
        parser.add_argument(f"--{axis}", type=float, default=0.0, help="Meter")
    return parser.parse_args(argv)


def shift(input_path: str, output_path: str, meters: tuple) -> dict:
    r3d = enable_import_3dm()
    model = r3d.File3dm.Read(input_path)
    if model is None:
        raise PrepareFailed(f"Not a readable Rhino file: {input_path}")
    scale = float(r3d.UnitSystem.UnitScale(model.Settings.ModelUnitSystem, r3d.UnitSystem.Meters))
    in_blocks = set()
    for idef in model.InstanceDefinitions:
        in_blocks.update(str(guid) for guid in idef.GetObjectIds())
    vector = r3d.Vector3d(*(v / scale for v in meters))
    moved = 0
    for obj in model.Objects:
        if str(obj.Attributes.Id) in in_blocks:
            continue
        if not obj.Geometry.Translate(vector):
            raise PrepareFailed(f"Object {obj.Attributes.Id} could not be moved.")
        moved += 1
    if os.path.abspath(output_path) == os.path.abspath(input_path):
        raise PrepareFailed("The copy must not overwrite the original.")
    if not model.Write(output_path, 0):
        raise PrepareFailed(f"Could not save {output_path}.")
    return {"ok": True, "moved": moved, "output": output_path}


def main() -> None:
    try:
        args = parse_args()
        report(shift(args.input, args.output, (args.dx, args.dy, args.dz)))
    except PrepareFailed as exc:
        report({"ok": False, "error": str(exc)})
        sys.exit(1)
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        report({"ok": False, "error": f"Shifting aborted: {exc}"})
        sys.exit(1)


if __name__ == "__main__":
    main()
