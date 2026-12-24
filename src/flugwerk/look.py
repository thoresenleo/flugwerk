"""Realistischer Look (T-050 bis T-052): was der Kern entscheidet, bevor Blender rendert.

Der Kern schreibt job_dir/look.json. Der Blender-Worker liest sie und setzt nur um.
Darin steht:
- **Sonne** (T-051): Richtung und Höhe. Die Sonne steht 45° seitlich hinter der Kamera, so ist
  die Seite des Ziels, auf die man schaut, hell, und eine zweite Seite liegt im Schatten
  (docs/VIDEO-REGELN.md, Abschnitt 4). Von den zwei möglichen Seiten nehmen wir die, die
  näher an Süden liegt: So steht die Sonne wie in Mitteleuropa am Nachmittag.
- **Stimmung**: day (Sonne 28° hoch) oder evening (7°, warm).
- **Materialgruppen** (T-050): welche Rhino-Materialien und welche Ebenen Glas, Wasser,
  Metall, Holz, Pflanzen … sind. Grundlage ist die Namenstabelle aus materials.py.
- **Bodenebenen** (T-052): an deren Rand schließt die Wiese bis zum Horizont an.

Eine KI (oder du) kann die Zuordnung korrigieren, ohne Code zu ändern: In
job_dir/look_overrides.json eintragen, z. B.
    {"materials": {"Seepark Fenster": "glas"}, "layers": {"Dach": "metall"},
     "sun": {"azimuth_deg": 200}, "exposure": 0.3}
Flugwerk überschreibt diese Datei nie; sie gilt bei jedem neuen Rendern.

Winkel wie überall in Flugwerk: 0° = Osten, 90° = Norden, 180° = Westen, 270° = Süden.
Dieses Modul importiert kein bpy (Lizenzgrenze E-003).
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np

from flugwerk.analysis import GROUND_COVERAGE, GROUND_FLATNESS
from flugwerk.materials import CATEGORY_NAMES, category_for_layer

LOOK_JSON = "look.json"
OVERRIDES_JSON = "look_overrides.json"
FORMAT_VERSION = 1

MOODS = ("day", "evening")
# Sonnenhöhe je Stimmung. VIDEO-REGELN Abschnitt 4: Tag 20–35°, Abend 5–10°.
SUN_ELEVATION_DEG = {"day": 28.0, "evening": 7.0}
# Belichtung (Blender-Blendenstufen). Startwerte aus Standbild-Tests am Seepark (T-050-Übergabe).
EXPOSURE = {"day": 0.0, "evening": -0.3}  # abends: Glas spiegelt den hellen Himmel
# Sonne seitlich hinter der Kamera. VIDEO-REGELN: 30–60° seitlich zur Blickrichtung.
SUN_SIDE_DEG = 45.0
SOUTH_DEG = 270.0
# Zeigen die Blickrichtungen eines Flugs in alle Richtungen (ganze Runde), mitteln sie sich weg.
# Ist die gemittelte Richtung kürzer als dieser Anteil, zählt der Blick in der Mitte des Flugs.
MIN_MEAN_DIRECTION = 0.35
EXPOSURE_RANGE = (-3.0, 3.0)


class LookError(ValueError):
    """look.json oder look_overrides.json ist nicht brauchbar. Meldung auf Deutsch."""


def mean_view_direction(views: list[tuple[list[float], list[float]]]) -> np.ndarray:
    """Waagrechte Blickrichtung (Einheitsvektor x, y) aus (Kameraposition, Blickpunkt)-Paaren."""
    if not views:
        raise LookError("No camera given: the sun direction cannot be determined.")
    flat = []
    for location, look_at in views:
        d = np.asarray(look_at, dtype=float)[:2] - np.asarray(location, dtype=float)[:2]
        length = float(np.hypot(*d))
        flat.append(d / length if length > 1e-9 else np.zeros(2))
    flat = np.array(flat)
    mean = flat.mean(axis=0)
    if np.hypot(*mean) < MIN_MEAN_DIRECTION:
        mean = flat[len(flat) // 2]
    if np.hypot(*mean) < 1e-9:  # Kamera blickt senkrecht: dann von Süden
        return np.array([0.0, 1.0])
    return mean / np.hypot(*mean)


def choose_sun(views: list[tuple[list[float], list[float]]], mood: str = "day") -> dict:
    """Sonnenrichtung passend zur Kamera: seitlich hinter ihr, die Seite näher an Süden."""
    if mood not in MOODS:
        raise LookError(f"Unknown mood '{mood}'. Allowed: day or evening.")
    view = mean_view_direction(views)
    behind = math.degrees(math.atan2(-view[1], -view[0]))  # von der Zielmitte zur Kamera
    candidates = [(behind + side) % 360.0 for side in (SUN_SIDE_DEG, -SUN_SIDE_DEG)]
    azimuth = min(candidates, key=lambda a: (_angle_gap(a, SOUTH_DEG), a))
    return {
        "azimuth_deg": round(azimuth, 1),
        "elevation_deg": SUN_ELEVATION_DEG[mood],
        "reason": f"{SUN_SIDE_DEG:g}° to the side behind the camera, the side closer to south",
    }


def _angle_gap(a: float, b: float) -> float:
    return abs((a - b + 180.0) % 360.0 - 180.0)


def views_from_path(path: dict) -> list[tuple[list[float], list[float]]]:
    return [(entry["location"], entry["look_at"]) for entry in path["camera"]]


def ground_layer_paths(layers_json: dict) -> list[str]:
    """Bodenebenen (flach, fast so groß wie das Modell), gleiche Regel wie analysis.ground_layers.

    Hier aus layers.json gerechnet, damit look.json ohne mesh.npz geschrieben werden kann.
    Ohne Maße (alte oder von Hand gebaute layers.json) gibt es keinen Boden: Dann legt der
    Look nur die Wiese außen herum, falsch wird dabei nichts.
    """
    if "bbox" not in layers_json:
        return []
    lo = np.array(layers_json["bbox"]["min"], dtype=float)
    hi = np.array(layers_json["bbox"]["max"], dtype=float)
    extent = (hi - lo)[:2]
    result = []
    for layer in layers_json["layers"]:
        if "bbox" not in layer:
            continue
        a = np.array(layer["bbox"]["min"], dtype=float)
        b = np.array(layer["bbox"]["max"], dtype=float)
        width = max(b[0] - a[0], b[1] - a[1])
        flat = (b[2] - a[2]) <= GROUND_FLATNESS * width
        covers = ((b - a)[:2] >= GROUND_COVERAGE * extent).all()
        if flat and covers and width > 0:
            result.append(layer["path"])
    return result


def build_look(
    layers_json: dict,
    views: list[tuple[list[float], list[float]]],
    *,
    look: str,
    mood: str = "day",
    overrides: dict | None = None,
) -> dict:
    """Inhalt von look.json (ohne Datei). overrides: Inhalt von look_overrides.json."""
    sun = choose_sun(views, mood)
    materials = {}
    for entry in layers_json.get("materials", []):
        category = category_for_layer(entry["name"])
        if category is not None:
            materials[entry["name"]] = category
    layers = {}
    for layer in layers_json["layers"]:
        category = category_for_layer(layer["path"])
        if category is not None:
            layers[layer["path"]] = category
    data = {
        "format": FORMAT_VERSION,
        "look": look,
        "mood": mood,
        "sun": sun,
        "exposure": EXPOSURE[mood],
        "materials": materials,
        "layers": layers,
        "ground_layers": ground_layer_paths(layers_json),
        "overrides": False,
    }
    if overrides:
        _apply_overrides(data, overrides)
    return data


def _apply_overrides(data: dict, overrides: dict) -> None:
    if not isinstance(overrides, dict):
        raise LookError(f"{OVERRIDES_JSON} must be a JSON object.")
    unknown = set(overrides) - {"materials", "layers", "sun", "exposure", "mood"}
    if unknown:
        raise LookError(
            f"{OVERRIDES_JSON}: unknown entry {sorted(unknown)}. "
            "Allowed: materials, layers, sun, exposure, mood."
        )
    for key in ("materials", "layers"):
        given = overrides.get(key) or {}
        if not isinstance(given, dict):
            raise LookError(
                f'{OVERRIDES_JSON}: "{key}" must be an object, e.g. {{"Dach": "metall"}}.'
            )
        for name, category in given.items():
            if category is not None and category not in CATEGORY_NAMES:
                raise LookError(
                    f"{OVERRIDES_JSON}: '{name}' should become '{category}'. Allowed groups: "
                    + ", ".join(CATEGORY_NAMES)
                    + " or null (no group)."
                )
            if category is None:
                data[key].pop(name, None)
            else:
                data[key][name] = category
    if "mood" in overrides:
        mood = overrides["mood"]
        if mood not in MOODS:
            raise LookError(f"{OVERRIDES_JSON}: mood '{mood}' does not exist (day, evening).")
        data["mood"] = mood
        data["sun"]["elevation_deg"] = SUN_ELEVATION_DEG[mood]
    sun = overrides.get("sun") or {}
    if not isinstance(sun, dict):
        raise LookError(f'{OVERRIDES_JSON}: "sun" must be an object, e.g. {{"azimuth_deg": 200}}.')
    for key, low, high in (("azimuth_deg", -360.0, 720.0), ("elevation_deg", 1.0, 80.0)):
        if key in sun:
            value = sun[key]
            if not _is_number(value) or not low <= value <= high:
                raise LookError(f"{OVERRIDES_JSON}: sun.{key} must be a number {low:g}–{high:g}.")
            data["sun"][key] = float(value) % 360.0 if key == "azimuth_deg" else float(value)
            data["sun"]["reason"] = f"from {OVERRIDES_JSON}"
    if "exposure" in overrides:
        value = overrides["exposure"]
        low, high = EXPOSURE_RANGE
        if not _is_number(value) or not low <= value <= high:
            raise LookError(f"{OVERRIDES_JSON}: exposure must be a number {low:g}–{high:g}.")
        data["exposure"] = float(value)
    data["overrides"] = True


def _is_number(value: object) -> bool:
    """Zahl, aber nicht true/false (in Python ist bool eine Unterart von int)."""
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def write_look_json(
    job_dir: Path,
    views: list[tuple[list[float], list[float]]],
    *,
    look: str,
    mood: str = "day",
) -> dict:
    """Schreibt job_dir/look.json (alte Datei wird ersetzt). Gibt den Inhalt zurück."""
    job_dir = Path(job_dir)
    try:
        layers_json = json.loads((job_dir / "layers.json").read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise LookError(f"{job_dir / 'layers.json'} is missing. Prepare the model first.") from exc
    except json.JSONDecodeError as exc:
        raise LookError(f"layers.json is not valid JSON ({exc}). Prepare again.") from exc
    overrides = None
    override_file = job_dir / OVERRIDES_JSON
    if override_file.is_file():
        try:
            overrides = json.loads(override_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise LookError(f"{OVERRIDES_JSON} is not valid JSON: {exc}") from exc
    data = build_look(layers_json, views, look=look, mood=mood, overrides=overrides)
    target = job_dir / LOOK_JSON
    target.unlink(missing_ok=True)  # nie durch eine Verknüpfung hindurch schreiben
    with open(target, "x", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return data
