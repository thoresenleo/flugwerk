"""Richtungen im Flugplan (T-027): „von Süden“ oder „vom Steg aus“ als Winkel.

Annahme wie überall in Flugwerk: +Y zeigt nach Norden, +X nach Osten (so zeichnet man in
Rhino üblicherweise). Winkel zählen wie in der Mathematik: 0° = Osten, 90° = Norden,
180° = Westen, 270° = Süden. Eine Richtung sagt, WO die Kamera vom Ziel aus steht:
"s" heißt, die Kamera steht im Süden und schaut nach Norden auf das Ziel.

Beispiele:
    "sw"              -> 225°  (Kamera im Südwesten des Ziels)
    {"layer": "Steg"} -> Richtung von der Zielmitte zur Mitte des Stegs (im Grundriss)
"""

from __future__ import annotations

import math
from dataclasses import replace

import numpy as np

from flugwerk.analysis import AnalysisError, Model, Target, find_target

COMPASS_DEG = {"e": 0.0, "ne": 45.0, "n": 90.0, "nw": 135.0,
               "w": 180.0, "sw": 225.0, "s": 270.0, "se": 315.0}  # fmt: skip
COMPASS_WORDS = {"e": "east", "ne": "northeast", "n": "north", "nw": "northwest",
                 "w": "west", "sw": "southwest", "s": "south", "se": "southeast"}  # fmt: skip

# Liegt die Mitte der genannten Ebene näher als dieser Anteil der Zielgröße an der Zielmitte,
# lässt sich keine Richtung ablesen (z. B. „vom Dach aus“ auf das Museum, das Dach ist Teil
# davon). Dann lieber eine klare Meldung als eine zufällige Richtung.
MIN_OFFSET_SHARE = 0.1


class DirectionError(ValueError):
    """Die Richtung lässt sich nicht bestimmen. Meldung auf Deutsch."""


def direction_deg(direction: str | dict, model: Model, target: Target) -> float:
    """Himmelsrichtung ("n" … "nw") oder {"layer": "..."} -> Winkel in Grad (0 = Osten)."""
    if isinstance(direction, str):
        key = direction.strip().casefold()
        if key not in COMPASS_DEG:
            allowed = ", ".join(COMPASS_DEG)
            raise DirectionError(f"Unknown compass point '{direction}'. Allowed: {allowed}.")
        return COMPASS_DEG[key]
    layer = direction.get("layer") if isinstance(direction, dict) else None
    if not isinstance(layer, str) or not layer.strip():
        raise DirectionError('Give the direction as a compass point ("s") or {"layer": "name"}.')
    try:
        source = find_target(model, layer)
    except AnalysisError as exc:
        raise DirectionError(str(exc)) from None
    offset = (source.center - target.center)[:2]
    size = float(np.hypot(*target.size[:2]))
    if float(np.hypot(*offset)) <= max(MIN_OFFSET_SHARE * size, 0.5):
        raise DirectionError(
            f"Layer '{layer}' lies in the middle of the target '{target.name}'. No direction "
            "can be read from it. Use a neighbouring layer or a compass point."
        )
    return math.degrees(math.atan2(offset[1], offset[0])) % 360


def compass_word(angle_deg: float) -> str:
    """225 -> 'Südwesten' (nächste der acht Himmelsrichtungen)."""
    keys = list(COMPASS_DEG)
    index = round((angle_deg % 360) / 45) % 8
    return COMPASS_WORDS[keys[index]]


def with_direction(settings, direction: str | dict | None, model: Model, target: Target):
    """Die Richtung in die Einstellungen der Flugart eintragen (Kopie, Original bleibt).

    Orbit: Startpunkt des Bogens. Annäherung: Richtung, aus der die Kamera kommt.
    Aufstieg: Seite, auf der die Kamera aufsteigt. None: unverändert (Standard der Flugart).
    """
    from flugwerk.shots import ApproachSettings, OrbitSettings, RiseSettings

    if direction is None:
        return settings
    angle = direction_deg(direction, model, target)
    if isinstance(settings, ApproachSettings):
        return replace(settings, from_deg=angle)
    if isinstance(settings, OrbitSettings):
        return replace(settings, start_deg=angle, start_fixed=True)
    if isinstance(settings, RiseSettings):
        return replace(settings, start_deg=angle)
    raise TypeError(f"Unknown shot type: {type(settings).__name__}")


def parse_direction(text: str) -> str | dict:
    """Für die Befehlszeile: 's' -> 's', 'Steg' -> {'layer': 'Steg'}."""
    key = text.strip().casefold()
    return key if key in COMPASS_DEG else {"layer": text.strip()}
