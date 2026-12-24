"""Was die Kamera sieht: Bildwinkel und Projektion ins Bild (ohne Blender).

Die Kamera entspricht der im Render-Worker: Kleinbild-Sensor 36 mm breit, Bild 16:9,
Roll = 0 (oben im Bild ist immer Welt-Z).

Bildkoordinaten: x und y von -1 (linker/unterer Rand) bis +1 (rechter/oberer Rand),
0 ist die Bildmitte. Ein Punkt ist im Bild, wenn |x| <= 1 und |y| <= 1 und er vor der
Kamera liegt.

shift_y (wie in Blender): verschiebt den Bildausschnitt nach oben, ohne die Kamera zu kippen.
Einheit ist die Bildbreite: 0,1 schiebt das Bild um 10 % der Breite nach oben. So bleiben auf
Augenhöhe senkrechte Kanten senkrecht (VIDEO-REGELN, T-055). Ein Punkt, der ohne Verschiebung
bei y liegt, liegt mit Verschiebung bei y - 2 * ASPECT * shift_y.
"""

from __future__ import annotations

import math

import numpy as np

SENSOR_WIDTH_MM = 36.0
ASPECT = 16 / 9


def half_fov_tan(focal_length_mm: float) -> tuple[float, float]:
    """tan des halben Bildwinkels (waagrecht, senkrecht). 28 mm: ca. 65° x 40° Bildwinkel."""
    tan_x = SENSOR_WIDTH_MM / 2 / focal_length_mm
    return tan_x, tan_x / ASPECT


def fov_deg(focal_length_mm: float) -> tuple[float, float]:
    tan_x, tan_y = half_fov_tan(focal_length_mm)
    return 2 * math.degrees(math.atan(tan_x)), 2 * math.degrees(math.atan(tan_y))


def project(
    locations: np.ndarray,
    look_ats: np.ndarray,
    points: np.ndarray,
    focal_length_mm: float | np.ndarray,
    shift_y: float | np.ndarray = 0.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Bildkoordinaten von Punkten für jedes Bild des Flugs.

    locations, look_ats: Form (F, 3); points: Form (P, 3). focal_length_mm und shift_y: eine
    Zahl für alle Bilder oder je Bild eine (Form (F,)).
    Gibt (xy, depth) zurück: xy Form (F, P, 2), depth Form (F, P) in Metern entlang der
    Blickrichtung (negativ = hinter der Kamera).
    """
    forward = look_ats - locations
    forward /= np.linalg.norm(forward, axis=1, keepdims=True)
    right = np.cross(forward, [0.0, 0.0, 1.0])
    right /= np.linalg.norm(right, axis=1, keepdims=True)
    up = np.cross(right, forward)
    rel = points[None, :, :] - locations[:, None, :]
    depth = np.einsum("fpk,fk->fp", rel, forward)
    x = np.einsum("fpk,fk->fp", rel, right)
    y = np.einsum("fpk,fk->fp", rel, up)
    focal = np.broadcast_to(np.asarray(focal_length_mm, dtype=float), (len(locations),))
    shift = np.broadcast_to(np.asarray(shift_y, dtype=float), (len(locations),))
    tan_x = (SENSOR_WIDTH_MM / 2 / focal)[:, None]
    tan_y = tan_x / ASPECT
    safe = np.where(depth > 1e-9, depth, np.nan)
    image_y = y / (safe * tan_y) - 2 * ASPECT * shift[:, None]
    xy = np.stack([x / (safe * tan_x), image_y], axis=-1)
    return xy, depth


def path_optics(path: dict) -> tuple[np.ndarray, np.ndarray]:
    """Brennweite und shift_y je Bild aus path.json.

    Ein Kamera-Eintrag kann eigene Werte haben ("lens", "shift_y"), sonst gelten die des
    ganzen Pfads ("focal_length_mm", "shift_y"; ohne Angabe 28 mm und 0).
    """
    focal = float(path.get("focal_length_mm", 28))
    shift = float(path.get("shift_y", 0.0))
    entries = path["camera"]
    return (
        np.array([float(e.get("lens", focal)) for e in entries]),
        np.array([float(e.get("shift_y", shift)) for e in entries]),
    )


def box_corners(lo: np.ndarray, hi: np.ndarray) -> np.ndarray:
    return np.array(
        [[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]
    )
