"""Flugarten (T-011, T-055): aus einem Ziel die Kontrollpunkte des Flugs machen.

Orbit und Annäherung fahren um das Ziel oder darauf zu. Beim Aufstieg gewinnt die Kamera Höhe.
Die seitliche Fahrt (slide) gleitet mit gleichbleibendem Blick an einer Seite vorbei. Das
Detail zeigt mit langer Brennweite (50–85 mm) einen kleinen Ausschnitt und bewegt sich kaum.

Wie weit weg? Das Ziel soll etwa 60 % der Bildbreite füllen (fill). Breite des Ziels w
(Diagonale im Grundriss, damit es aus jeder Richtung passt), halber Bildwinkel a:
    Abstand d = w / (2 * fill * tan(a))
Beispiel: Haus 10 x 8 m (w = 12,8 m), 28 mm (tan(a) = 0,643): d = 12,8 / 0,77 = 16,6 m.
Dazu muss das Ziel auch in der Höhe ins Bild passen, und die Kamera muss außerhalb des
Ziels bleiben. Die Kamera schaut schräg von oben (elevation, Standard 20°).
Die Formel ist nur der Startwert: Durch die Perspektive wirken nahe Ecken größer. Darum
wird aus 36 Richtungen nachgeprüft, ob alle Ecken der Ziel-Box mit etwas Rand ins Bild
passen, und die Kamera sonst in 5-%-Schritten zurückgenommen. Beim Haus oben (mit Dach
8 m hoch) landet sie so bei etwa 21 m.

Wie schnell? Die Kamera dreht sich mit dem Orbit mit. Im Reisetempo sind das
    sweep / Fahrzeit * peak_speed_factor  Grad pro Sekunde
Ruhig wirkt ein Film mit höchstens 5 °/s, ab 8 °/s warnt die Prüfung (VIDEO-REGELN). Ohne
Angabe wählt der Orbit darum 5 °/s; ein größerer Wunschwinkel wird auf 8 °/s begrenzt.
Beispiel: 8 s Orbit, je 1 s Rampe (Faktor 1,14): Standard 35°, höchstens 56°.
Auf Augenhöhe gilt fürs Fahren das Tempo eines langsamen Fußgängers (höchstens 1,0 m/s).

Rampen: Anfahren und Abbremsen dauern je etwa 1 s (RAMP_S). Nach einem harten Schnitt ist die
Kamera schon in Fahrt (Rampe 0), wie bei einer Aufnahme, aus der ein Stück geschnitten wurde.

Augenhöhe (VIDEO-REGELN): Die Kamera bleibt waagrecht, damit Senkrechte senkrecht bleiben.
Den Ausschnitt verschiebt shift_y nach oben, statt die Kamera zu kippen (level_camera).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Literal

import numpy as np

from flugwerk.analysis import Target
from flugwerk.camera import box_corners, half_fov_tan, project
from flugwerk.path import (
    DETAIL_FOCAL_RANGE_MM,
    FOCAL_RANGE_MM,
    RAMP_S,
    build_path,
    flight_frame_count,
    locations_and_targets,
    peak_speed_factor,
    ramp_fraction,
    sampled_path,
)

MAX_TURN_DEG_S = 20.0  # harte Qualitätsregel des Projekts
# Strengere Werte aus docs/VIDEO-REGELN.md: Ziel höchstens 5 °/s, Warnung ab 8 °/s.
CALM_TURN_DEG_S = 5.0
TURN_WARN_DEG_S = 8.0
# Die Planer bleiben von selbst unter der Warngrenze (0,2 °/s Reserve für die Rundung).
TURN_LIMIT_DEG_S = TURN_WARN_DEG_S - 0.2
# Tempo auf Augenhöhe: wie langsames Gehen, Ziel 0,6–1,0 m/s, höchstens 1,2 m/s.
EYE_SPEED_TARGET_M_S = 1.0
EYE_SPEED_MAX_M_S = 1.2
# Als "Augenhöhe" gilt eine Kamera bis 3 m über dem Fuß des Ziels: Die Planer setzen sie auf
# 1,7 m (EYE_HEIGHT_M); höher ist es kein Blick eines Fußgängers mehr.
EYE_LEVEL_MAX_M = 3.0
# Höchstens so weit verschiebt shift_y den Ausschnitt (Anteil der Bildbreite). Mehr wirkt wie
# ein Weitwinkel-Foto mit sehr viel Himmel; der Rest wird dann doch leicht gekippt.
MAX_SHIFT_Y = 0.3
CONTROL_STEP_DEG = 15.0  # ein Kontrollpunkt je 15°: Kurve bleibt fast genau ein Kreis
EYE_HEIGHT_M = 1.7  # tiefer als Augenhöhe über dem Ziel-Boden fliegt die Kamera nicht
MIN_CLEARANCE_M = 1.5  # Mindestabstand (Qualitätsregel), hier nur für die Startgröße
FRAME_MARGIN = 0.92  # Ziel-Ecken höchstens bis 92 % zum Bildrand (etwas Luft)


@dataclass
class Timing:
    """Zeit und Optik, die jede Flugart braucht (T-055).

    ramp_in_s, ramp_out_s: Anfahren und Abbremsen in Sekunden (0 = schon in Fahrt bzw.
    fährt durch, z. B. an einem harten Schnitt). hold_s: so lange steht die Kamera am Ende
    still (gehört zu seconds dazu), z. B. 2 s beim Schlussbild.
    """

    seconds: float = 10.0
    fps: int = 25
    focal_length_mm: float = 28.0
    ramp_in_s: float = RAMP_S
    ramp_out_s: float = RAMP_S
    hold_s: float = 0.0


def moving_seconds(settings: Timing) -> float:
    """Wie lange die Kamera fährt (ohne Stillstand am Ende)."""
    return settings.seconds - settings.hold_s


def ramps(settings: Timing) -> tuple[float, float]:
    """Anteile der Fahrzeit für Anfahren und Abbremsen (siehe path.ramp_fraction)."""
    moving = moving_seconds(settings)
    return ramp_fraction(moving, settings.ramp_in_s), ramp_fraction(moving, settings.ramp_out_s)


def full_speed(settings: Timing) -> float:
    """Durchschnittstempo mal diesen Faktor = Reisetempo (siehe path.peak_speed_factor)."""
    return peak_speed_factor(*ramps(settings))


def path_timing(settings: Timing) -> dict:
    """Die Zeit-Argumente für build_path."""
    if not 0 <= settings.hold_s <= settings.seconds / 2:
        raise ValueError("The hold at the end may last at most half the duration.")
    if settings.ramp_in_s < 0 or settings.ramp_out_s < 0:
        raise ValueError("Ramps must not be negative.")
    ease, ease_out = ramps(settings)
    return {
        "seconds": settings.seconds,
        "fps": settings.fps,
        "focal_length_mm": settings.focal_length_mm,
        "ease": ease,
        "ease_out": ease_out,
        "hold_frames": round(settings.hold_s * settings.fps),
    }


def _check_focal(focal_length_mm: float, allowed: tuple[float, float] = FOCAL_RANGE_MM) -> None:
    if not allowed[0] <= focal_length_mm <= allowed[1]:
        raise ValueError(f"Focal length: allowed are {allowed[0]:g} to {allowed[1]:g} mm.")


@dataclass
class OrbitSettings(Timing):
    seconds: float = 20.0
    # Wie weit herum (360 = einmal ganz). None: so viel, dass die Kamera sich mit ruhigen
    # 5 °/s dreht (CALM_TURN_DEG_S), z. B. 90° in 20 s.
    sweep_deg: float | None = None
    clockwise: bool = False  # Flugrichtung von oben gesehen; Standard gegen den Uhrzeigersinn
    start_deg: float = 225.0  # Startrichtung vom Ziel aus: 0 = Osten, 90 = Norden, 225 = Südwest
    # True, wenn der Nutzer die Richtung gewählt hat ("von Süden") oder die Szene dort weiterfliegt,
    # wo die vorige aufhörte. Sonst darf die Prüfung eine andere Seite nehmen, wenn man das Ziel
    # von Südwesten aus nicht sieht (T-055: der ruhige Bogen ist kürzer und zeigt weniger Seiten).
    start_fixed: bool = False
    elevation_deg: float = 20.0  # wie steil die Kamera auf das Ziel schaut
    eye_level: bool = False  # True: Kamera auf Augenhöhe (1,7 m), waagrecht mit shift_y
    fill: float = 0.6  # Anteil der Bildbreite, den das Ziel füllt
    radius_m: float | None = None  # fester Abstand im Grundriss (sonst automatisch)
    height_m: float | None = None  # feste Kamerahöhe (sonst automatisch)


@dataclass
class Orbit:
    """Ein fertig geplanter Orbit: Pfad und die Werte, aus denen er entstand."""

    path: dict
    center: np.ndarray  # Mittelpunkt des Kreises (Grundriss) mit Höhe des Blickpunkts
    look_at: np.ndarray
    radius_m: float
    height_m: float
    settings: OrbitSettings
    notes: list[str] = field(default_factory=list)  # was angepasst wurde, auf Deutsch


@dataclass
class ApproachSettings(Timing):
    seconds: float = 10.0
    from_side: Literal["front", "side", "auto"] = "auto"
    end_distance_m: float | None = None  # waagerechter Abstand zur nahen Seite der Ziel-Box
    # Feste Richtung (T-027), aus der die Kamera kommt: 0 = Osten, 90 = Norden (siehe
    # directions.py). Ist sie gesetzt, gilt sie statt from_side.
    from_deg: float | None = None


@dataclass
class Approach:
    path: dict
    end_distance_m: float
    notes: list[str] = field(default_factory=list)


@dataclass
class RiseSettings(Timing):
    seconds: float = 8.0
    end_height: Literal["elevated", "bird"] = "bird"
    # Feste Startrichtung (T-027): 0 = Osten, 90 = Norden. None = Südwesten, bei Hindernissen
    # eine andere Seite.
    start_deg: float | None = None


@dataclass
class Rise:
    path: dict
    notes: list[str] = field(default_factory=list)


@dataclass
class SlideSettings(Timing):
    """Seitliche Fahrt (T-055): Die Kamera gleitet quer zur Blickrichtung am Ziel vorbei."""

    seconds: float = 7.0
    from_deg: float | None = None  # wo die Kamera steht (0 = Osten); None: vor der Breitseite
    eye_level: bool = True  # False: erhöht (20° von oben)
    to_right: bool = True  # aus Sicht der Kamera nach rechts fahren


@dataclass
class Slide:
    path: dict
    distance_m: float  # waagrecht vom Blickpunkt
    notes: list[str] = field(default_factory=list)


@dataclass
class DetailSettings(Timing):
    """Detail (T-055): langer Brennweite, kleiner Ausschnitt, ganz langsame Bewegung."""

    seconds: float = 6.0
    focal_length_mm: float = 70.0  # 50–85 mm (E-023)
    from_deg: float | None = None  # wo die Kamera steht; None: vor der Breitseite
    eye_level: bool = True  # False: leicht von oben
    move: Literal["push", "slide"] = "push"  # langsam vorwärts oder seitlich
    frame_width_m: float | None = None  # wie breit der Ausschnitt am Ziel ist (sonst automatisch)


@dataclass
class Detail:
    path: dict
    focus: np.ndarray  # Punkt auf der Oberfläche, auf den das Detail schaut
    frame_width_m: float
    notes: list[str] = field(default_factory=list)


def plan_rise(
    target: Target,
    settings: RiseSettings | None = None,
    *,
    start_deg: float = 225.0,
    min_clearance: float = MIN_CLEARANCE_M,
) -> Rise:
    """Senkrecht neben dem Ziel aufsteigen, mit festem Blickpunkt und geradem Horizont."""
    settings = settings or RiseSettings()
    if settings.end_height not in ("elevated", "bird"):
        raise ValueError("For the end height, elevated or bird are allowed.")
    if not math.isfinite(min_clearance) or min_clearance <= 0:
        raise ValueError("The minimum distance must be a finite number greater than 0 m.")
    if not math.isfinite(start_deg):
        raise ValueError("The start direction must be a finite number of degrees.")
    _check_focal(settings.focal_length_mm)
    timing = path_timing(settings)

    flight_frame_count(settings.seconds, settings.fps)  # meldet eine unmögliche Dauer früh
    look = look_point(target)
    start_height = float(target.lo[2] + EYE_HEIGHT_M)
    end_pitch = 20.0 if settings.end_height == "elevated" else 50.0
    slope = math.tan(math.radians(end_pitch))

    # Eine Kugel um den Blickpunkt umschließt die ganze Zielbox. Ihr scheinbarer Winkel
    # ist am größten, wenn die Kamera auf Höhe des Blickpunkts steht. Passt sie dort in
    # den schmaleren (senkrechten) Bildwinkel, passt das Ziel während des ganzen Aufstiegs.
    corners = box_corners(target.lo, target.hi) - look
    sphere_radius = float(np.linalg.norm(corners, axis=1).max())
    _, tan_y = half_fov_tan(settings.focal_length_mm)
    radius = max(
        sphere_radius / math.sin(math.atan(FRAME_MARGIN * tan_y)),
        math.hypot(*target.size[:2]) / 2 + min_clearance,
        (start_height - look[2] + EYE_HEIGHT_M) / slope,  # auch bei flachen Zielen steigen
    )
    end_height = float(look[2] + radius * slope)

    # Bei festem Radius r ist die Änderung der Neigung pro Höhenmeter höchstens 1/r
    # (Ableitung von arctan). Die Rampen verkürzen die Zeit mit vollem Tempo.
    # Grenze: ruhiges Drehen (TURN_LIMIT_DEG_S, VIDEO-REGELN), nicht nur die harten 20 °/s.
    time_at_full_speed = moving_seconds(settings) / full_speed(settings)
    turn_limit = math.radians(TURN_LIMIT_DEG_S)
    allowed_height = start_height + radius * turn_limit * time_at_full_speed
    notes: list[str] = []
    if end_height > allowed_height:
        end_height = allowed_height
        reached_pitch = math.degrees(math.atan2(end_height - look[2], radius))
        notes.append(
            f"End pitch reduced from {end_pitch:g}° to {reached_pitch:.1f}° "
            f"so that the camera turns calmly (at most {TURN_WARN_DEG_S:g} °/s). "
            "For more height, make the shot longer."
        )

    if settings.start_deg is not None:  # feste Richtung aus dem Flugplan (T-027)
        start_deg = settings.start_deg
    angle = math.radians(start_deg)
    x = float(look[0] + radius * math.cos(angle))
    y = float(look[1] + radius * math.sin(angle))
    path = build_path([(x, y, start_height), (x, y, end_height)], look, **timing)
    return Rise(path, notes)


def plan_approach(
    target: Target,
    settings: ApproachSettings | None = None,
    *,
    opposite: bool = False,
    min_clearance: float = MIN_CLEARANCE_M,
    footprint: tuple[np.ndarray, ...] | None = None,
) -> Approach:
    """Gerade Fahrt auf den Blickpunkt zu, mit derselben Blickrichtung vom Start bis zum Ende.

    Die breite Seite der Ziel-Box ist vorne, die schmale Seite seitlich. Ohne bekannte
    Fassadenausrichtung beginnen wir auf der negativen Koordinatenseite (bei Gleichstand
    im Süden). Die geprüfte Planung kann bei `auto` auch die anderen Seiten versuchen.
    Mit settings.from_deg kommt die Kamera aus genau dieser Richtung (T-027).

    footprint: Unter- und Obergrenze des Bodens, optional dazu die Bodendreiecke von oben
    (analysis.ground_footprint). Der Start liegt dann möglichst über dem Boden, damit man im
    ersten Bild nicht über den Modellrand schaut.
    """
    settings = settings or ApproachSettings()
    if settings.from_side not in ("front", "side", "auto"):
        raise ValueError("For the approach, front, side or auto are allowed.")
    if not math.isfinite(min_clearance) or min_clearance <= 0:
        raise ValueError("The minimum distance must be a finite number greater than 0 m.")
    requested = settings.end_distance_m
    if requested is not None and (not math.isfinite(requested) or requested <= 0):
        raise ValueError("The end distance must be a finite number greater than 0 m.")
    _check_focal(settings.focal_length_mm)
    timing = path_timing(settings)

    if settings.from_deg is not None and not math.isfinite(settings.from_deg):
        raise ValueError("The direction must be a finite number of degrees.")
    angle = approach_angle(target, settings, opposite=opposite)
    toward = np.array([math.cos(math.radians(angle)), math.sin(math.radians(angle))])
    toward[np.abs(toward) < 1e-12] = 0.0  # 270° soll genau (0, -1) sein, nicht (-1e-16, -1)
    look = look_point(target)
    height = max(look[2], target.lo[2] + EYE_HEIGHT_M)
    tan_x, tan_y = half_fov_tan(settings.focal_length_mm)
    # Wie weit reicht die Ziel-Box von der Mitte aus in diese Richtung (half_depth), und wie
    # breit sieht die Kamera sie (width)? Von Süden: halbe Tiefe in y, Breite in x.
    half_depth = abs(toward[0]) * target.size[0] / 2 + abs(toward[1]) * target.size[1] / 2
    width = abs(toward[1]) * target.size[0] + abs(toward[0]) * target.size[1]
    # Wie beim Orbit soll das Ziel am Ende etwa 60 % der Bildbreite füllen.
    default_gap = width / (2 * 0.6 * tan_x)
    gap = max(min_clearance, default_gap if requested is None else requested)
    offset = np.zeros(3)
    offset[:2] = toward * (half_depth + gap)
    offset[2] = height - look[2]
    distance = math.hypot(*offset)
    away = offset / distance
    right = np.cross(-away, [0.0, 0.0, 1.0])
    right /= np.linalg.norm(right)
    up = np.cross(right, -away)

    # Kamera an derselben Blickachse zurückziehen, bis jede Ecke in den Bildrand passt.
    # Die Tiefe einer Ecke im Bild ist Abstand minus ihr Anteil entlang der Blickachse.
    corners = box_corners(target.lo, target.hi) - look
    required_depth = np.maximum(
        np.abs(corners @ right) / (FRAME_MARGIN * tan_x),
        np.abs(corners @ up) / (FRAME_MARGIN * tan_y),
    )
    fit_distance = max(distance, float(np.max(corners @ away + required_depth)))
    flat = float(np.hypot(away[0], away[1]))  # waagerechter Anteil der Blickachse
    gap += (fit_distance - distance) * flat

    # Der längere Startabstand gibt Raum für eine erkennbare Annäherung. Auf derselben
    # Blickachse bleiben Bildmitte und Horizont ruhig, und das Ende ist der engste Ausschnitt.
    # Der Start soll im Grundriss des Modells liegen (sonst sieht man im ersten Bild über den
    # Geländerand). Reicht der Platz nicht, kommt zuerst das Ende näher ans Ziel (das Ziel ist
    # dann am Ende größer als das Bild – beim Ankommen wirkt das natürlich). Erst wenn auch das
    # nicht reicht (Ziel am Modellrand) oder der Endabstand vorgegeben ist, wird die Fahrt kürzer.
    notes = []
    start_scale = START_SCALE
    if footprint is not None:
        room = _room_inside(look, away, footprint)
        closest = (half_depth + min_clearance) / flat  # näher darf das Ende nicht
        if requested is None and START_SCALE * fit_distance > room:
            # Die Hälfte gilt für den Abstand zur Zielbox (gap), wie ihn der Flugplan auch als
            # Endabstand meint, nicht für die Strecke zum Blickpunkt (Etappe-2-Review, Befund 4).
            half_gap = (MIN_END_SHARE * gap + half_depth) / flat
            pulled_in = max(closest, room / START_SCALE, half_gap)
            # Nur wenn der Start damit wirklich in den Grundriss kommt. Reicht das Ziel selbst
            # fast bis zum Rand (z. B. das ganze Modell), hilft Heranrücken nichts.
            if pulled_in < fit_distance and MIN_START_SCALE * pulled_in <= room:
                fit_distance = pulled_in
                gap = fit_distance * flat - half_depth
                notes.append(
                    f"End closer to the target ({gap:.0f} m distance), so that the move starts "
                    "over "
                    "the model and you do not look over the model edge. At the end the "
                    "target fills more than the frame."
                )
        start_scale = min(START_SCALE, max(MIN_START_SCALE, room / fit_distance))
        if start_scale * fit_distance > room + 1e-6:  # auch die kürzeste Fahrt passt nicht
            notes.append(
                "On this side the terrain does not reach far enough: the approach starts "
                "outside. In the realistic look there is meadow there; in the white model you "
                "see over the terrain edge in the first frame. Otherwise choose another direction."
            )
    # Auf Augenhöhe geht die Kamera wie ein Fußgänger (VIDEO-REGELN): höchstens 1,0 m/s im
    # Reisetempo. Die Strecke ist (start_scale - 1) * fit_distance.
    if height <= target.lo[2] + EYE_LEVEL_MAX_M:
        walk = EYE_SPEED_TARGET_M_S * moving_seconds(settings) / full_speed(settings)
        calm_scale = 1 + walk / fit_distance
        if calm_scale < start_scale:
            if calm_scale < MIN_START_SCALE:
                notes.append(
                    f"For a calm walking pace (at most {EYE_SPEED_TARGET_M_S:g} m/s) the approach "
                    f"is too short at {settings.seconds:g} s. It stays recognisably long "
                    "and is therefore a little faster. For a calm pace, make the shot longer."
                )
            start_scale = max(MIN_START_SCALE, calm_scale)
    end = look + fit_distance * away
    blender_limit = float(np.finfo(np.float32).max)
    if fit_distance > blender_limit / start_scale:
        raise ValueError("The approach starts too far away. Shorten the end distance.")
    start = look + start_scale * (end - look)
    if np.max(np.abs(start)) > blender_limit:
        raise ValueError("The approach starts too far away. Shorten the end distance.")
    path = level_camera(build_path([start, end], look, **timing), target)
    if requested is not None and gap > requested:
        notes.append(
            f"End distance increased from {requested:g} m to {gap:.2f} m "
            "so that the minimum distance and the framing fit."
        )
    return Approach(path, float(gap), notes)


START_SCALE = 1.6  # Start 60 % weiter weg als das Ende: eine deutlich spürbare Annäherung
MIN_START_SCALE = 1.25  # kürzer wirkt nicht mehr wie eine Annäherung
FOOTPRINT_INSET_M = 1.0  # so weit bleibt der Start innerhalb des Modellrands
# Höchstens auf die Hälfte des passenden Endabstands (zur Zielbox) heranrücken. Näher steht die
# Kamera dicht vor dem Ziel und stößt leicht an Dinge daneben (Seepark: Treppe von Westen, 2 m).
MIN_END_SHARE = 0.5


def approach_angle(target: Target, settings: ApproachSettings, *, opposite: bool = False) -> float:
    """Aus welcher Richtung (Grad, 0 = Osten) die Annäherung kommt.

    Ohne feste Richtung: front = vor der breiten Seite der Ziel-Box, side = vor der schmalen,
    jeweils auf der negativen Koordinatenseite (Süden bzw. Westen), opposite = Gegenseite.
    """
    if settings.from_deg is not None:
        return (settings.from_deg + (180.0 if opposite else 0.0)) % 360
    wide_in_x = target.size[0] >= target.size[1]  # breite Seite zeigt nach Süden/Norden
    from_south = wide_in_x != (settings.from_side == "side")
    angle = 270.0 if from_south else 180.0
    return (angle + (180.0 if opposite else 0.0)) % 360


def _room_inside(look: np.ndarray, away: np.ndarray, footprint: tuple[np.ndarray, ...]) -> float:
    """Wie weit die Kamera vom Blickpunkt aus entlang `away` fahren kann, bis sie den Grundriss
    des Modells (mit FOOTPRINT_INSET_M Rand) verlässt.

    Beispiel: Blickpunkt in der Mitte eines 100 m breiten Geländes, Kamera fährt nach Süden:
    Platz bis 50 m - 1 m = 49 m. Bei 30 m Endabstand passt 1,6 * 30 = 48 m: alles bleibt.
    Bei 40 m Endabstand wären es 64 m: Das Ende rückt auf 49 / 1,6 = 30,6 m heran.

    Sind die Bodendreiecke dabei (footprint[2]), zählt zusätzlich, wo der Boden wirklich
    aufhört: Bei L-förmigem Gelände liegt in einer Ecke der Box kein Boden.
    """
    lo, hi = np.asarray(footprint[0]), np.asarray(footprint[1])
    limits = []
    for axis in range(2):
        if abs(away[axis]) < 1e-9:
            continue
        edge = hi[axis] - FOOTPRINT_INSET_M if away[axis] > 0 else lo[axis] + FOOTPRINT_INSET_M
        limits.append((edge - look[axis]) / away[axis])
    room = max(0.0, min(limits)) if limits else math.inf
    flat = float(np.hypot(away[0], away[1]))
    if len(footprint) < 3 or len(footprint[2]) == 0 or flat < 1e-9 or not math.isfinite(room):
        return room
    return min(room, _room_over_ground(look, away, flat, room, np.asarray(footprint[2])))


GROUND_STEP_M = 0.5  # so fein wird der Weg auf Boden darunter abgesucht (waagrecht)


def _room_over_ground(
    look: np.ndarray, away: np.ndarray, flat: float, room: float, triangles: np.ndarray
) -> float:
    """Strecke entlang `away`, solange darunter Boden liegt (mit FOOTPRINT_INSET_M Rand).

    Der Blickpunkt selbst liegt oft über einem Loch im Gelände (das Gebäude steht darin).
    Deshalb zählt erst die Stelle, an der der Weg auf Boden trifft, und dann die erste Stelle
    danach ohne Boden. Trifft der Weg nie auf Boden, bleibt es bei der Box (wie bisher).
    """
    direction = away[:2] / flat
    reach = room * flat + FOOTPRINT_INSET_M  # waagrecht, mit Rand zum Prüfen
    steps = np.arange(0.0, reach + GROUND_STEP_M, GROUND_STEP_M)
    covered = _on_ground(look[:2] + steps[:, None] * direction, triangles)
    if not covered.any():
        return room
    first = int(np.argmax(covered))
    gaps = np.flatnonzero(~covered[first:])
    if not len(gaps):
        return room
    end = steps[first + gaps[0]] - GROUND_STEP_M  # letzte Stelle mit Boden
    return max(0.0, (end - FOOTPRINT_INSET_M) / flat)


def _on_ground(points: np.ndarray, triangles: np.ndarray) -> np.ndarray:
    """Für jeden Punkt (x, y): liegt er von oben gesehen in einem der Dreiecke?

    Ein Punkt liegt im Dreieck, wenn er von allen drei Kanten aus auf derselben Seite liegt
    (Kreuzprodukt überall ≥ 0 oder überall ≤ 0, egal in welcher Reihenfolge die Ecken stehen).
    """
    result = np.zeros(len(points), dtype=bool)
    for start in range(0, len(points), 64):  # in Stücken, damit der Speicher klein bleibt
        chunk = points[start : start + 64, None, :]
        sides = [_side(triangles[:, i], triangles[:, (i + 1) % 3], chunk) for i in range(3)]
        left = np.all([side >= -1e-9 for side in sides], axis=0)
        right = np.all([side <= 1e-9 for side in sides], axis=0)
        result[start : start + 64] = (left | right).any(axis=1)
    return result


def _side(u: np.ndarray, v: np.ndarray, p: np.ndarray) -> np.ndarray:
    """Kreuzprodukt (v - u) × (p - u): positiv links von der Kante u→v, negativ rechts."""
    return (v[..., 0] - u[..., 0]) * (p[..., 1] - u[..., 1]) - (v[..., 1] - u[..., 1]) * (
        p[..., 0] - u[..., 0]
    )


def look_point(target: Target) -> np.ndarray:
    """Etwas unter die Mitte des Ziels schauen (40 % der Höhe): wirkt natürlicher."""
    point = target.center.copy()
    point[2] = target.lo[2] + 0.4 * target.size[2]
    return point


def auto_distance(target: Target, settings: OrbitSettings) -> float:
    """Abstand Kamera–Blickpunkt, damit das Ziel ~fill der Bildbreite füllt (siehe oben)."""
    tan_x, tan_y = half_fov_tan(settings.focal_length_mm)
    width = float(np.hypot(*target.size[:2]))
    by_width = width / (2 * settings.fill * tan_x)
    by_height = target.size[2] / (2 * 0.8 * tan_y)  # Höhe füllt höchstens 80 % des Bildes
    outside = width / 2 + MIN_CLEARANCE_M
    return max(by_width, by_height, outside)


def plan_orbit(target: Target, settings: OrbitSettings | None = None) -> Orbit:
    settings = settings or OrbitSettings()
    _check_focal(settings.focal_length_mm)
    timing = path_timing(settings)
    turn_time = moving_seconds(settings) / full_speed(settings)  # Zeit in voller Fahrt
    if settings.sweep_deg is None:  # ruhiger Standard: 5 °/s im Reisetempo
        settings = replace(settings, sweep_deg=round(CALM_TURN_DEG_S * turn_time, 1))
    if not settings.sweep_deg > 0:
        raise ValueError(f"The turn angle must be greater than 0°, not {settings.sweep_deg:g}°.")
    if not 0 <= settings.elevation_deg <= 70:
        raise ValueError(f"The pitch must be between 0° and 70°, not {settings.elevation_deg:g}°.")
    if not 0.1 <= settings.fill <= 1:
        raise ValueError(f"fill must be between 0.1 and 1, not {settings.fill:g}.")
    notes: list[str] = []
    look = look_point(target)

    peak = settings.sweep_deg / turn_time
    if peak > TURN_LIMIT_DEG_S:
        sweep = math.floor(TURN_LIMIT_DEG_S * turn_time)
        notes.append(
            f"Turn angle reduced from {settings.sweep_deg:g}° to {sweep}°: in "
            f"{settings.seconds:g} s the camera would otherwise turn at {peak:.0f} °/s. "
            f"A film looks calm at {CALM_TURN_DEG_S:g} °/s or less and restless from "
            f"{TURN_WARN_DEG_S:g} °/s. For more turning, make the shot longer."
        )
        settings = replace(settings, sweep_deg=float(sweep))

    elevation = math.radians(settings.elevation_deg)
    distance = auto_distance(target, settings)
    # Die Formel oben kennt die Perspektive nicht: Nahe Ecken wirken größer. Darum aus
    # 36 Richtungen nachprüfen und die Kamera in 5-%-Schritten zurücknehmen, bis alles passt.
    # Sind Radius und Höhe fest vorgegeben (Korrektur in checks.py), sind sie das Mindeste:
    # Passt das Ziel so nicht ins Bild, rückt die Kamera entlang ihrer Blickrichtung zurück
    # (Radius und Höhe über dem Blickpunkt wachsen gleich, die Neigung bleibt).
    fixed = settings.radius_m is not None and settings.height_m is not None
    scale = 1.0
    for _ in range(60):
        if fixed:
            radius = settings.radius_m * scale
            height = look[2] + (settings.height_m - look[2]) * scale
        else:
            radius, height = _radius_and_height(target, look, distance, elevation, settings)
        if _fits_from_all_sides(target, look, radius, height, settings.focal_length_mm):
            break
        distance *= 1.05
        scale *= 1.05
    if fixed and scale > 1:
        notes.append(f"Distance increased by {scale - 1:.0%} so that the target fits in the frame.")

    sweep = -settings.sweep_deg if settings.clockwise else settings.sweep_deg
    points, closed = orbit_points(look, radius, height, settings.start_deg, sweep)
    path = level_camera(build_path(points, look, closed=closed, **timing), target)
    return Orbit(path, look.copy(), look, float(radius), float(height), settings, notes)


def _radius_and_height(
    target: Target, look: np.ndarray, distance: float, elevation: float, settings: OrbitSettings
) -> tuple[float, float]:
    if settings.eye_level:  # Fußgänger: 1,7 m über dem Fuß des Ziels, Abstand waagrecht
        height = settings.height_m if settings.height_m is not None else target.lo[2] + EYE_HEIGHT_M
        return settings.radius_m or distance, height
    radius = settings.radius_m or distance * math.cos(elevation)
    if settings.height_m is not None:
        return radius, settings.height_m
    return radius, max(look[2] + distance * math.sin(elevation), target.lo[2] + EYE_HEIGHT_M)


def _fits_from_all_sides(
    target: Target, look: np.ndarray, radius: float, height: float, focal_length_mm: float
) -> bool:
    angles = np.radians(np.arange(0, 360, 10))
    cams = np.column_stack(
        [look[0] + radius * np.cos(angles), look[1] + radius * np.sin(angles), np.full(36, height)]
    )
    looks = np.repeat(look[None, :], len(cams), axis=0)
    xy, depth = project(cams, looks, box_corners(target.lo, target.hi), focal_length_mm)
    return bool((depth > 0).all() and np.nanmax(np.abs(xy)) <= FRAME_MARGIN)


def orbit_points(
    center: np.ndarray, radius: float, height: float, start_deg: float, sweep_deg: float
) -> tuple[list[tuple[float, float, float]], bool]:
    """Kontrollpunkte auf dem Kreis, etwa alle 15°. Bei 360° ein geschlossener Ring.
    Positiver Drehwinkel: gegen den Uhrzeigersinn (von oben gesehen), negativer: mit ihm."""
    if radius <= 0 or not math.isfinite(radius):
        raise ValueError(f"The orbit radius must be greater than 0, not {radius!r}.")
    closed = abs(sweep_deg) >= 360
    if closed:  # Ring: 24 Punkte, der letzte Punkt ist NICHT der erste (build_path schließt)
        count = math.ceil(360 / CONTROL_STEP_DEG)
        step = math.copysign(360 / count, sweep_deg)
        angles = np.radians(start_deg + np.arange(count) * step)
    else:  # Bogen: Anfang und Ende sind Kontrollpunkte
        count = max(1, math.ceil(abs(sweep_deg) / CONTROL_STEP_DEG))
        angles = np.radians(start_deg + np.linspace(0, sweep_deg, count + 1))
    points = [
        (float(center[0] + radius * math.cos(a)), float(center[1] + radius * math.sin(a)), height)
        for a in angles
    ]
    return points, closed


# ---------------------------------------------------------------------------
# Augenhöhe: waagrecht bleiben, Ausschnitt verschieben (T-055)
# ---------------------------------------------------------------------------


def level_camera(path: dict, target: Target) -> dict:
    """Auf Augenhöhe die Kamera waagrecht stellen und den Ausschnitt mit shift_y verschieben.

    Warum? Kippt man die Kamera nach oben, laufen senkrechte Kanten oben zusammen (stürzende
    Linien). Architekturfotografen halten die Kamera waagrecht und verschieben das Objektiv.
    Blender kann das genauso (shift_y).

    Gilt nur, wenn die Kamera im ganzen Flug auf Augenhöhe ist (bis 3 m über dem Fuß des
    Ziels) und nach oben schaut. Schaut sie auf etwas Kleines hinunter (Brunnen, Skulptur),
    stürzen keine Linien, und ein verschobener Ausschnitt schnitte den Fuß ab.
    Die Verschiebung ist für den ganzen Flug gleich und entspricht der mittleren Neigung
    (shift_y = tan(Neigung) / (2 * tan(halber Bildwinkel)), siehe camera.py). Reicht
    MAX_SHIFT_Y nicht, bleibt der Rest als leichte Neigung.

    Beispiel: 1,7 m Augenhöhe, Blickpunkt 4,8 m hoch in 26 m Abstand, 28 mm: Neigung 6,8°,
    shift_y 0,09, danach schaut die Kamera genau waagrecht.
    """
    loc, look = locations_and_targets(path)
    if (loc[:, 2] > target.lo[2] + EYE_LEVEL_MAX_M).any():
        return path
    flat = np.hypot(*(look - loc)[:, :2].T)
    if (flat < 1e-6).any():
        return path
    slope = (look[:, 2] - loc[:, 2]) / flat  # tan der Neigung je Bild
    tan_x, _ = half_fov_tan(path["focal_length_mm"])
    shift = float(np.clip(np.mean(slope) / (2 * tan_x), 0.0, MAX_SHIFT_Y))
    if abs(shift) < 0.005:  # weniger als ein halbes Prozent: nicht der Rede wert
        return path
    level_look = look.copy()
    level_look[:, 2] = loc[:, 2] + flat * (slope - 2 * tan_x * shift)
    result = sampled_path(loc, level_look, fps=path["fps"], focal_length_mm=path["focal_length_mm"])
    return {**path, **result, "shift_y": round(shift, 4)}


# ---------------------------------------------------------------------------
# Seitliche Fahrt (slide) und Detail (T-055)
# ---------------------------------------------------------------------------

SLIDE_FILL = 0.5  # das Ziel füllt etwa die halbe Bildbreite: daneben ist Platz zum Gleiten
SLIDE_EYE_SPEED_M_S = 0.8  # mitten in 0,6–1,0 m/s (VIDEO-REGELN, Augenhöhe)
SLIDE_ELEVATION_DEG = 20.0  # erhöht wie beim Orbit (height "elevated")
# Die Zielmitte wandert höchstens 30 % der halben Bildbreite aus der Mitte: Bei SLIDE_FILL
# bleibt das Ziel so ganz im Bild (0,5 + 0,3 < 0,92 = FRAME_MARGIN).
SLIDE_MAX_OFFSET = 0.3
# Detail: Ausschnitt 35 % der Zielbreite, mindestens 3 m (sonst nur noch Textur), höchstens
# 12 m (sonst ist es kein Detail mehr). Eigene Werte, am Seepark ausprobiert.
DETAIL_WIDTH_SHARE = 0.35
DETAIL_WIDTH_RANGE_M = (3.0, 12.0)
DETAIL_ELEVATION_DEG = 12.0  # "leicht von oben": flacher als ein erhöhter Orbit (20°)
DETAIL_SPEED_M_S = 0.3  # "ganz langsam" (VIDEO-REGELN Standard-Film, Detail)
DETAIL_PUSH_SHARE = 0.1  # vorwärts höchstens 10 % des Abstands: das Bild wächst um ~11 %


def _unit(angle_deg: float) -> np.ndarray:
    if not math.isfinite(angle_deg):
        raise ValueError("The direction must be a finite number of degrees.")
    vector = np.array([math.cos(math.radians(angle_deg)), math.sin(math.radians(angle_deg))])
    vector[np.abs(vector) < 1e-12] = 0.0
    return vector


def default_side(target: Target) -> float:
    """Ohne Richtung: vor der Breitseite der Ziel-Box, im Süden bzw. Westen (wie approach)."""
    return approach_angle(target, ApproachSettings(from_side="front"))


def fit_distance(
    target: Target,
    look: np.ndarray,
    toward: np.ndarray,
    focal_length_mm: float,
    fill: float,
    *,
    height: float | None = None,
    elevation_deg: float = 0.0,
    min_clearance: float = MIN_CLEARANCE_M,
) -> float:
    """Waagerechter Abstand vom Blickpunkt, aus dem das Ziel etwa `fill` der Bildbreite füllt
    und ganz ins Bild passt (wie bei Orbit und Annäherung, siehe Kopf der Datei).

    height: feste Kamerahöhe (Augenhöhe). None: Höhe aus elevation_deg über dem Blickpunkt.
    """
    tan_x, _ = half_fov_tan(focal_length_mm)
    half_depth = abs(toward[0]) * target.size[0] / 2 + abs(toward[1]) * target.size[1] / 2
    width = abs(toward[1]) * target.size[0] + abs(toward[0]) * target.size[1]
    horizontal = half_depth + max(min_clearance, width / (2 * fill * tan_x))
    corners = box_corners(target.lo, target.hi)
    for _ in range(60):
        z = height if height is not None else look[2] + horizontal * math.tan(
            math.radians(elevation_deg))  # fmt: skip
        camera = np.array([[*(look[:2] + toward * horizontal), z]])
        xy, depth = project(camera, look[None, :], corners, focal_length_mm)
        if (depth > 0).all() and np.nanmax(np.abs(xy)) <= FRAME_MARGIN:
            break
        horizontal *= 1.05
    return float(horizontal)


def plan_slide(
    target: Target, settings: SlideSettings | None = None, *, min_clearance: float = MIN_CLEARANCE_M
) -> Slide:
    """Seitliche Fahrt: Die Kamera steht vor dem Ziel und gleitet quer zur Blickrichtung.

    Der Blick bleibt parallel (keine Drehung), das Ziel wandert langsam durchs Bild. Vordergrund
    (Bäume, Laternen) zieht schneller vorbei als das Ziel: Das gibt Tiefe ("Enthüllung").
    Tempo: auf Augenhöhe 0,8 m/s, erhöht so, dass das Ziel mit ruhigen 5 °/s wandert.
    """
    settings = settings or SlideSettings()
    _check_focal(settings.focal_length_mm)
    timing = path_timing(settings)
    angle = settings.from_deg if settings.from_deg is not None else default_side(target)
    toward = _unit(angle)
    look = look_point(target)
    eye = target.lo[2] + EYE_HEIGHT_M
    horizontal = fit_distance(
        target, look, toward, settings.focal_length_mm, SLIDE_FILL,
        height=eye if settings.eye_level else None, elevation_deg=SLIDE_ELEVATION_DEG,
        min_clearance=min_clearance,
    )  # fmt: skip
    height = eye if settings.eye_level else look[2] + horizontal * math.tan(
        math.radians(SLIDE_ELEVATION_DEG))  # fmt: skip
    tan_x, _ = half_fov_tan(settings.focal_length_mm)
    speed = (SLIDE_EYE_SPEED_M_S if settings.eye_level
             else horizontal * math.radians(CALM_TURN_DEG_S))  # fmt: skip
    length = speed * moving_seconds(settings) / full_speed(settings)
    length = min(length, 2 * SLIDE_MAX_OFFSET * horizontal * tan_x)
    middle = np.array([*(look[:2] + toward * horizontal), height])
    forward = look - middle
    right = np.array([forward[1], -forward[0], 0.0])
    right /= np.linalg.norm(right)
    if not settings.to_right:
        right = -right
    offset = right * length / 2
    path = build_path(
        [middle - offset, middle + offset], [look - offset, look + offset],
        smooth_look=False, **timing,
    )  # fmt: skip
    return Slide(level_camera(path, target), horizontal)


def detail_frame_width(target: Target, settings: DetailSettings) -> float:
    if settings.frame_width_m is not None:
        if not settings.frame_width_m > 0:
            raise ValueError("The width of the frame section must be greater than 0 m.")
        return float(settings.frame_width_m)
    lo, hi = DETAIL_WIDTH_RANGE_M
    return float(np.clip(DETAIL_WIDTH_SHARE * max(target.size[0], target.size[1]), lo, hi))


def detail_aim_height(target: Target, settings: DetailSettings) -> float:
    """Wie hoch das Detail auf das Ziel schaut.

    Erhöht: wie sonst auf 40 % der Zielhöhe. Auf Augenhöhe nicht höher als ein Viertel der
    Bildhöhe über den Augen, sonst müsste die lange Brennweite steil nach oben schauen.
    """
    look = look_point(target)
    if not settings.eye_level:
        return float(look[2])
    frame_height = detail_frame_width(target, settings) / (16 / 9)
    return float(min(look[2], target.lo[2] + EYE_HEIGHT_M + frame_height / 4))


def detail_target(target: Target, focus: np.ndarray, frame_width_m: float) -> Target:
    """Der Teil des Ziels, den das Detail zeigt: eine Box um den Blickpunkt, halb so breit wie
    der Ausschnitt. Für die Prüfungen (Sicht, Bildrand) statt des ganzen Ziels."""
    half = np.array([0.25, 0.25, 0.25 / (16 / 9)]) * frame_width_m
    lo = np.maximum(target.lo, focus - half)
    hi = np.minimum(target.hi, focus + half)
    return Target(f"{target.name} (Ausschnitt)", target.layer_indices, lo, hi)


def plan_detail(
    target: Target,
    focus: np.ndarray,
    settings: DetailSettings | None = None,
    *,
    from_deg: float | None = None,
) -> Detail:
    """Detail: lange Brennweite (50–85 mm) auf einen Punkt der Oberfläche (focus).

    Abstand: Der Ausschnitt ist am Ziel frame_width_m breit, also
        Abstand = Breite / (2 * tan(halber Bildwinkel)).
    Beispiel: 8 m Ausschnitt mit 70 mm: 8 / (2 * 0,257) = 15,6 m.
    Bewegung: "push" fährt ganz langsam darauf zu, "slide" gleitet seitlich vorbei.
    """
    settings = settings or DetailSettings()
    _check_focal(settings.focal_length_mm, DETAIL_FOCAL_RANGE_MM)
    timing = path_timing(settings)
    angle = from_deg if from_deg is not None else settings.from_deg
    toward = _unit(angle if angle is not None else default_side(target))
    focus = np.asarray(focus, dtype=float)
    width = detail_frame_width(target, settings)
    tan_x, _ = half_fov_tan(settings.focal_length_mm)
    distance = width / (2 * tan_x)
    height = (target.lo[2] + EYE_HEIGHT_M if settings.eye_level
              else focus[2] + distance * math.tan(math.radians(DETAIL_ELEVATION_DEG)))  # fmt: skip
    camera = np.array([*(focus[:2] + toward * distance), height])
    travel = DETAIL_SPEED_M_S * moving_seconds(settings) / full_speed(settings)
    if settings.move == "push":
        length = min(travel, DETAIL_PUSH_SHARE * distance)
        step = np.array([*(-toward * length), 0.0])
        path = build_path([camera, camera + step], focus, **timing)
    elif settings.move == "slide":
        right = np.array([-toward[1], toward[0], 0.0])  # rechts aus Sicht der Kamera
        # Wie bei der seitlichen Fahrt wandert der Blickpunkt höchstens 30 % der halben Breite
        # aus der Mitte; bei einem kleinen Ausschnitt (3 m) sind das nur 0,9 m Fahrt.
        travel = min(travel, 2 * SLIDE_MAX_OFFSET * width / 2)
        offset = right * travel / 2
        path = build_path(
            [camera - offset, camera + offset], [focus - offset, focus + offset],
            smooth_look=False, **timing,
        )  # fmt: skip
    else:
        raise ValueError("For the move in a detail shot, push or slide are allowed.")
    return Detail(level_camera(path, target), focus, width)
