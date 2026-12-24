"""Einfacher Testflug für den Render-Worker (T-013), solange path.py (T-010/T-011) fehlt.

Kein Ersatz für den echten Pfadplaner: kein Kollisionstest, keine Sichtprüfung.
Nur ein ruhiger Kreis um einen Punkt mit sanftem Anfahren und Abbremsen.
"""

from __future__ import annotations

import json
import math
from pathlib import Path


def smootherstep(t: float) -> float:
    """0 -> 0, 1 -> 1, am Anfang und Ende ohne Ruck (1. und 2. Ableitung 0)."""
    return t * t * t * (t * (6 * t - 15) + 10)


def orbit_path(
    center: tuple[float, float, float],
    radius: float,
    height: float,
    *,
    seconds: float = 20,
    fps: int = 25,
    sweep_deg: float = 120,
    focal_length_mm: float = 28,
) -> dict:
    frames = round(seconds * fps)
    cx, cy, cz = center
    cameras = []
    for i in range(frames):
        t = i / (frames - 1)
        angle = math.radians(-90 + sweep_deg * (smootherstep(t) - 0.5))  # mittig vor Süden
        cameras.append(
            {
                "frame": i + 1,
                "location": [cx + radius * math.cos(angle), cy + radius * math.sin(angle), height],
                "look_at": [cx, cy, cz],
            }
        )
    return {
        "format": 1,
        "fps": fps,
        "frames": frames,
        "focal_length_mm": focal_length_mm,
        "camera": cameras,
    }


def write_orbit_for_layers(job_dir: Path, *, seconds: float = 20) -> Path:
    """path.json für ein vorbereitetes Modell: Kreis, der das ganze Modell im Bild behält."""
    layers = json.loads((job_dir / "layers.json").read_text(encoding="utf-8"))
    lo, hi = layers["bbox"]["min"], layers["bbox"]["max"]
    center = [(a + b) / 2 for a, b in zip(lo, hi, strict=True)]
    size = max(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2])
    center[2] = lo[2] + (hi[2] - lo[2]) * 0.3  # etwas unter die Mitte schauen
    path = orbit_path(tuple(center), radius=size * 1.1, height=lo[2] + size * 0.45, seconds=seconds)
    out = job_dir / "path.json"
    out.write_text(json.dumps(path), encoding="utf-8")
    return out
