# SPDX-License-Identifier: GPL-3.0-or-later
"""Flugwerk-Worker: Ist die Blender-Erweiterung import_3dm da und lässt sie sich einschalten?

Läuft nur in Blender:  blender -b --factory-startup --python check_import_3dm.py
Wird von 'flugwerk doctor' aufgerufen, damit ein Fehlen auffällt, BEVOR man ein Modell vorbereitet.
Benutzt genau dieselbe Einschalt-Funktion wie prepare_scene.py – so prüft der Doctor das,
was später wirklich gebraucht wird.
"""

import json
import os
import sys
import traceback

import addon_utils

# Blender nimmt den Ordner dieses Skripts nicht automatisch in den Suchpfad auf.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from prepare_scene import PrepareFailed, enable_import_3dm  # noqa: E402

RESULT_PREFIX = "FLUGWERK_RESULT "


def report(data: dict) -> None:
    print(RESULT_PREFIX + json.dumps(data), flush=True)


def addon_version() -> str:
    """Version der import_3dm-Kopie, die gerade eingeschaltet ist.

    Gibt es mehrere Kopien, überspringt enable_import_3dm kaputte. Darum nicht einfach die
    erste gefundene nehmen, sondern die, die Blender als eingeschaltet meldet.
    """
    for module in addon_utils.modules():
        if module.__name__.split(".")[-1] != "import_3dm":
            continue
        _default, loaded = addon_utils.check(module.__name__)
        if loaded:
            version = addon_utils.module_bl_info(module).get("version") or ()
            return ".".join(str(part) for part in version) or "?"
    return "?"


def main() -> None:
    try:
        rhino3dm = enable_import_3dm()
        report(
            {
                "ok": True,
                "import_3dm": addon_version(),
                "rhino3dm": getattr(rhino3dm, "__version__", "?"),
            }
        )
    except PrepareFailed as exc:
        report({"ok": False, "error": str(exc)})
        sys.exit(1)
    except Exception as exc:  # noqa: BLE001 - jeder Fehler soll als klare Meldung zurückkommen
        traceback.print_exc()
        report({"ok": False, "error": f"Check of import_3dm aborted: {exc}"})
        sys.exit(1)


main()
