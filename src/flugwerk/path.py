"""Kamerapfad (T-010): aus wenigen Kontrollpunkten einen ruhigen Flug machen.

So entsteht ein Flug, Schritt für Schritt:
1. Kurve: Eine zentripetale Catmull-Rom-Kurve läuft genau durch alle Kontrollpunkte und hat
   keine Knicke (C1-stetig). "Zentripetal" heißt: Sie macht auch bei ungleichen Abständen
   keine Schlaufen oder Spitzen.
2. Bogenlänge: Die Kurve wird fein abgetastet und ihre Länge gemessen. So können wir die
   Kamera nach zurückgelegten Metern verteilen statt nach Kurvenparameter; sonst wäre sie
   dort schneller, wo Kontrollpunkte weit auseinanderliegen.
3. Tempo: Am Anfang sanft anfahren, in der Mitte konstant, am Ende sanft abbremsen
   (smootherstep-Rampen, ease_profile). Kein Ruck: Tempo und Beschleunigung sind stetig.
4. Blick: Der Blickpunkt wird mit einem Gauß-Filter geglättet, damit sich die Kamera nicht
   ruckartig dreht. Roll ist immer 0 (Horizont gerade): path.json speichert darum nur
   Position und Blickpunkt, "oben" ist immer Welt-Z.

Beispiel (Viertelkreis um den Ursprung, 10 s):
    path = build_path([(10, 0, 3), (7.07, 7.07, 3), (0, 10, 3)], (0, 0, 1), seconds=10)
    path["frames"] == 250

Dieses Modul importiert kein bpy (Lizenzgrenze E-003).
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from pathlib import Path

import numpy as np

FORMAT_VERSION = 1
DEFAULT_FPS = 25
DEFAULT_FOCAL_MM = 28
FOCAL_RANGE_MM = (24.0, 35.0)  # Qualitätsregel des Projekts (Überblick)
DETAIL_FOCAL_RANGE_MM = (50.0, 85.0)  # Detail-Einstellungen (E-023)
LENS_RANGE_MM = (FOCAL_RANGE_MM[0], DETAIL_FOCAL_RANGE_MM[1])  # was in path.json stehen darf
EASE_FRACTION = 0.2  # höchstens 20 % der Zeit je Rampe (Anfahren, Abbremsen)
# Rampe in Sekunden (VIDEO-REGELN: "je ca. 0,5 s statt 20 % der Dauer", T-055). 1 s wirkt bei
# langsamen Flügen noch weich; bei kurzen Flügen gilt höchstens EASE_FRACTION.
RAMP_S = 1.0
LOOK_SMOOTH_S = 0.5  # Glättung des Blickpunkts: Gauß mit 0,5 s Standardabweichung
SAMPLES_PER_SEGMENT = 200  # Feinheit der Abtastung je Kurvenstück (für die Bogenlänge)

Point = Sequence[float]


class PathError(ValueError):
    """Der Pfad lässt sich so nicht bauen. Die Meldung ist auf Deutsch."""


# ---------------------------------------------------------------------------
# 1. Kurve
# ---------------------------------------------------------------------------


def catmull_rom(
    points: Sequence[Point],
    *,
    closed: bool = False,
    samples_per_segment: int = SAMPLES_PER_SEGMENT,
    alpha: float = 0.5,
) -> np.ndarray:
    """Fein abgetastete Catmull-Rom-Kurve durch alle Punkte, Form (K, 3).

    alpha 0,5 = zentripetal. closed=True: Die Kurve schließt sich zum Ring (Ende = Anfang).
    Bei einer offenen Kurve fehlt am Anfang und Ende je ein Nachbarpunkt; den denken wir uns
    in gerader Verlängerung dazu (2*P0 - P1), so startet die Kurve in Richtung P1.
    """
    p = np.asarray(points, dtype=float)
    if p.ndim != 2 or p.shape[1] != 3 or len(p) < 2:
        raise PathError("A curve needs at least 2 points with x, y, z each.")
    if not np.isfinite(p).all():
        raise PathError("The control points contain invalid numbers (infinity or NaN).")
    neighbours = np.vstack([p[1:], p[:1]]) if closed else p[1:]
    if (np.linalg.norm(neighbours - (p if closed else p[:-1]), axis=1) < 1e-9).any():
        raise PathError("Two control points in a row are identical. Leave one out.")
    if closed:
        if len(p) < 3:
            raise PathError("A closed ring needs at least 3 points.")
        ext = np.vstack([p[-1:], p, p[:2]])
        segments = len(p)
    else:
        ext = np.vstack([2 * p[0] - p[1], p, 2 * p[-1] - p[-2]])
        segments = len(p) - 1

    pieces = []
    for i in range(segments):
        last = i == segments - 1
        pieces.append(_segment(*ext[i : i + 4], samples_per_segment, alpha, endpoint=last))
    return np.vstack(pieces)


def _segment(p0, p1, p2, p3, samples: int, alpha: float, *, endpoint: bool) -> np.ndarray:
    """Ein Kurvenstück von p1 nach p2 (Barry-Goldman-Pyramide)."""
    t0 = 0.0
    t1 = t0 + np.linalg.norm(p1 - p0) ** alpha
    t2 = t1 + np.linalg.norm(p2 - p1) ** alpha
    t3 = t2 + np.linalg.norm(p3 - p2) ** alpha
    t = np.linspace(t1, t2, samples + 1 if endpoint else samples, endpoint=endpoint)[:, None]

    def lerp(a, b, ta, tb):
        return (tb - t) / (tb - ta) * a + (t - ta) / (tb - ta) * b

    a1, a2, a3 = lerp(p0, p1, t0, t1), lerp(p1, p2, t1, t2), lerp(p2, p3, t2, t3)
    b1, b2 = lerp(a1, a2, t0, t2), lerp(a2, a3, t1, t3)
    return lerp(b1, b2, t1, t2)


# ---------------------------------------------------------------------------
# 2. Bogenlänge
# ---------------------------------------------------------------------------


def cumulative_length(polyline: np.ndarray) -> np.ndarray:
    """Zurückgelegte Meter an jedem Punkt der Polylinie (erster Wert 0)."""
    steps = np.linalg.norm(np.diff(polyline, axis=0), axis=1)
    return np.concatenate([[0.0], np.cumsum(steps)])


def at_lengths(polyline: np.ndarray, lengths: np.ndarray, distances: np.ndarray) -> np.ndarray:
    """Punkte auf der Polylinie nach zurückgelegten Metern (linear zwischen den Abtastpunkten)."""
    return np.column_stack([np.interp(distances, lengths, polyline[:, k]) for k in range(3)])


# ---------------------------------------------------------------------------
# 3. Tempo
# ---------------------------------------------------------------------------


def smootherstep(x: np.ndarray | float) -> np.ndarray | float:
    """0 -> 0, 1 -> 1; 1. und 2. Ableitung an beiden Enden 0 (Ken Perlin)."""
    return x * x * x * (x * (6 * x - 15) + 10)


def _smootherstep_integral(x: np.ndarray) -> np.ndarray:
    """Fläche unter smootherstep von 0 bis x. Bei x = 1 ist sie 0,5."""
    return x**4 * (x * (x - 3) + 2.5)


def ramp_fraction(seconds: float, ramp_s: float = RAMP_S) -> float:
    """Anteil der Flugzeit für eine Rampe: ramp_s Sekunden, höchstens EASE_FRACTION.

    Beispiel: 8 s Flug, 1 s Rampe -> 0,125. 3 s Flug -> 0,2 (nicht 0,33). ramp_s 0 -> 0:
    Die Kamera ist schon in Fahrt (Einstellung nach einem harten Schnitt, T-055).
    """
    if ramp_s <= 0:
        return 0.0
    return min(EASE_FRACTION, ramp_s / seconds)


def peak_speed_factor(ease: float = EASE_FRACTION, ease_out: float | None = None) -> float:
    """Reisetempo im Verhältnis zum Durchschnittstempo (Weg / Zeit).

    Jede Rampe legt nur halb so viel Weg zurück wie in voller Fahrt. Ohne Rampen ist das
    Tempo überall gleich (1,0), mit je 20 % sind es 1,25.
    """
    out = ease if ease_out is None else ease_out
    return 1.0 / (1.0 - (ease + out) / 2)


def ease_profile(
    frames: int, ease: float = EASE_FRACTION, ease_out: float | None = None
) -> np.ndarray:
    """Anteil des Wegs (0 … 1) für jedes Bild.

    Das Tempo steigt in den ersten ease·100 % der Zeit mit smootherstep von 0 auf das
    Reisetempo, bleibt dann konstant und fällt in den letzten ease_out·100 % genauso wieder
    auf 0 (ease_out None: wie ease). Der Weg ist die Fläche unter dem Tempo; das Reisetempo
    v ist so gewählt, dass genau der ganze Weg (1) bei t = 1 erreicht ist:
    Fläche = v * (1 - ease/2 - ease_out/2) (siehe peak_speed_factor).
    Eine Rampe 0 heißt: Die Kamera fährt dort schon mit vollem Tempo (nach einem Schnitt).
    """
    if frames < 2:
        raise PathError("A flight needs at least 2 frames.")
    out = ease if ease_out is None else ease_out
    if not (0 <= ease <= 0.5 and 0 <= out <= 0.5):
        raise PathError("The share for ease-in/ease-out must be between 0 and 0.5.")
    t = np.linspace(0.0, 1.0, frames)
    v = peak_speed_factor(ease, out)
    with np.errstate(divide="ignore", invalid="ignore"):
        start = v * ease * _smootherstep_integral(np.clip(t / ease, 0, 1)) if ease else t
        end = 1 - v * out * _smootherstep_integral(np.clip((1 - t) / out, 0, 1)) if out else t
    s = np.where(t < ease, start, np.where(t <= 1 - out, v * (ease / 2 + (t - ease)), end))
    s[0], s[-1] = 0.0, 1.0
    return s


# ---------------------------------------------------------------------------
# 4. Blick
# ---------------------------------------------------------------------------


def smooth_points(points: np.ndarray, sigma_frames: float) -> np.ndarray:
    """Gauß-Glättung einer Punktfolge; an den Rändern wird der Endpunkt wiederholt."""
    if sigma_frames <= 0 or len(points) < 3:
        return points.copy()
    radius = max(1, int(math.ceil(3 * sigma_frames)))
    x = np.arange(-radius, radius + 1)
    kernel = np.exp(-0.5 * (x / sigma_frames) ** 2)
    kernel /= kernel.sum()
    padded = np.vstack(
        [np.repeat(points[:1], radius, 0), points, np.repeat(points[-1:], radius, 0)]
    )
    return np.column_stack([np.convolve(padded[:, k], kernel, mode="valid") for k in range(3)])


# ---------------------------------------------------------------------------
# Alles zusammen
# ---------------------------------------------------------------------------


def flight_frame_count(seconds: float, fps: int) -> int:
    """Einzelbilder für die Dauer, einschließlich Start und Ende."""
    if not (isinstance(fps, int) and fps >= 1):
        raise PathError(f"fps must be an integer from 1 on, not {fps!r}.")
    if not (math.isfinite(seconds) and seconds > 0):
        raise PathError(f"The duration must be greater than 0 seconds, not {seconds!r}.")
    frames = round(seconds * fps)
    if frames < 2:
        raise PathError(f"{seconds:g} s is fewer than 2 frames at {fps} frames/s.")
    return frames


def build_path(
    control_points: Sequence[Point],
    look_at: Point | Sequence[Point],
    *,
    seconds: float,
    fps: int = DEFAULT_FPS,
    focal_length_mm: float = DEFAULT_FOCAL_MM,
    closed: bool = False,
    ease: float = EASE_FRACTION,
    ease_out: float | None = None,
    hold_frames: int = 0,
    smooth_look: bool = True,
) -> dict:
    """Baut path.json (Format 1) aus Kontrollpunkten.

    look_at: ein fester Blickpunkt (x, y, z) oder je Kontrollpunkt einer (gleich viele).
    Bei einem geschlossenen Ring fliegt die Kamera einmal ganz herum (Ende = Anfang).
    ease, ease_out: Anteil der Fahrzeit für Anfahren und Abbremsen (siehe ease_profile).
    hold_frames: so viele Bilder am Ende steht die Kamera still (Schlussbild, T-055); sie
    zählen zu seconds dazu.
    smooth_look: Blickpunkt glätten. Aus bei parallel mitfahrendem Blick (seitliche Fahrt):
    Dort ist der Blick schon ruhig, und die Glättung würde ihn an den Enden verbiegen.
    """
    if not LENS_RANGE_MM[0] <= focal_length_mm <= LENS_RANGE_MM[1]:
        lo, hi = LENS_RANGE_MM
        raise PathError(f"Focal length {focal_length_mm:g} mm: allowed are {lo:g} to {hi:g} mm.")
    frames = flight_frame_count(seconds, fps)
    if not 0 <= hold_frames <= frames - 2:
        raise PathError("The hold at the end must be shorter than the flight.")

    dense = catmull_rom(control_points, closed=closed)
    look_dense = _look_dense(control_points, look_at, closed=closed, count=len(dense))
    lengths = cumulative_length(dense)
    if lengths[-1] < 1e-6:
        raise PathError("The path has length 0: the camera would not move.")
    progress = ease_profile(frames - hold_frames, ease, ease_out)
    progress = np.concatenate([progress, np.ones(hold_frames)])
    distances = progress * lengths[-1]
    locations = at_lengths(dense, lengths, distances)
    looks = at_lengths(look_dense, lengths, distances)
    if smooth_look:
        looks = smooth_points(looks, LOOK_SMOOTH_S * fps)

    return sampled_path(locations, looks, fps=fps, focal_length_mm=focal_length_mm)


def sampled_path(
    locations: np.ndarray, looks: np.ndarray, *, fps: int, focal_length_mm: float
) -> dict:
    """Kamerapositionen und Blickpunkte als path.json-Daten mit einheitlicher Rundung."""
    return {
        "format": FORMAT_VERSION,
        "fps": fps,
        "frames": len(locations),
        "focal_length_mm": focal_length_mm,
        "camera": [
            {"frame": i + 1, "location": _rounded(loc), "look_at": _rounded(look)}
            for i, (loc, look) in enumerate(zip(locations, looks, strict=True))
        ],
    }


def _look_dense(
    control_points: Sequence[Point], look_at, *, closed: bool, count: int
) -> np.ndarray:
    """Blickpunkt zu jedem fein abgetasteten Kurvenpunkt.

    Ein fester Blickpunkt bleibt fest. Mehrere Blickpunkte werden je Kurvenstück linear
    überblendet (die Glättung danach nimmt die Ecken heraus).
    """
    look = np.asarray(look_at, dtype=float)
    if look.shape == (3,):
        if not np.isfinite(look).all():
            raise PathError("The look-at point contains invalid numbers.")
        return np.repeat(look[None, :], count, axis=0)
    if look.shape != (len(control_points), 3) or not np.isfinite(look).all():
        raise PathError("look_at: one point (x, y, z) or exactly one per control point.")
    targets = np.vstack([look, look[:1]]) if closed else look
    segments = len(targets) - 1
    pieces = []
    for i in range(segments):
        last = i == segments - 1
        n = SAMPLES_PER_SEGMENT + 1 if last else SAMPLES_PER_SEGMENT
        t = np.linspace(0, 1, n, endpoint=last)[:, None]
        pieces.append((1 - t) * targets[i] + t * targets[i + 1])
    return np.vstack(pieces)


def _rounded(point: np.ndarray) -> list[float]:
    # 0,01 mm: klein genug, dass das Runden die Richtung kurzer Schritte nicht verfälscht
    return [round(float(v), 5) for v in point]


def write_path_json(job_dir: Path, path: dict) -> Path:
    target = Path(job_dir) / "path.json"
    target.write_text(json.dumps(path, indent=1), encoding="utf-8")
    return target


# ---------------------------------------------------------------------------
# Messgrößen (für Tests und flugwerk.checks)
# ---------------------------------------------------------------------------


def locations_and_targets(path: dict) -> tuple[np.ndarray, np.ndarray]:
    cams = path["camera"]
    return (
        np.array([c["location"] for c in cams], dtype=float),
        np.array([c["look_at"] for c in cams], dtype=float),
    )


def view_directions(path: dict) -> np.ndarray:
    """Einheitsvektoren der Blickrichtung je Bild."""
    loc, look = locations_and_targets(path)
    d = look - loc
    return d / np.linalg.norm(d, axis=1, keepdims=True)


def turn_rates_deg_s(path: dict) -> np.ndarray:
    """Drehtempo je Bildübergang. Schnitte zählen nicht als Drehung."""
    d = view_directions(path)
    cos = np.clip((d[1:] * d[:-1]).sum(axis=1), -1.0, 1.0)
    for frame in path.get("cuts", ()):
        cos[frame - 2] = 1.0
    return np.degrees(np.arccos(cos)) * path["fps"]


def pitch_deg(path: dict) -> np.ndarray:
    """Neigung des Blicks: 0 = waagrecht, -90 = senkrecht nach unten."""
    d = view_directions(path)
    return np.degrees(np.arcsin(np.clip(d[:, 2], -1, 1)))


def travel_kinks_deg(path: dict, min_step_m: float = 0.005) -> np.ndarray:
    """Richtungswechsel der Flugbahn zwischen zwei Bildschritten, in Grad.

    Ein Knick in der Bahn zeigt sich als großer Wert. Schritte kürzer als min_step_m (5 mm,
    ganz am Anfang und Ende, wenn die Kamera fast steht) werden übersprungen: Dort ist die
    Richtung wegen des Rundens in path.json unbestimmt.
    """
    loc, _ = locations_and_targets(path)
    steps = np.diff(loc, axis=0)
    lengths = np.linalg.norm(steps, axis=1)
    moving = lengths > min_step_m
    for frame in path.get("cuts", ()):
        moving[frame - 2] = False
    # Nur direkt aufeinanderfolgende Schritte vergleichen. Im Stillstand ist keine
    # Bewegungsrichtung definiert, auch wenn die Kamera danach anderswohin fährt.
    adjacent = moving[:-1] & moving[1:]
    first = steps[:-1][adjacent] / lengths[:-1][adjacent, None]
    second = steps[1:][adjacent] / lengths[1:][adjacent, None]
    cos = np.clip((first * second).sum(axis=1), -1.0, 1.0)
    return np.degrees(np.arccos(cos))


def speeds_m_s(path: dict) -> np.ndarray:
    loc, _ = locations_and_targets(path)
    steps = np.linalg.norm(np.diff(loc, axis=0), axis=1)
    for frame in path.get("cuts", ()):
        steps[frame - 2] = 0.0
    return steps * path["fps"]
