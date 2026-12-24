"""Flugplan v1 ausführen und die Szenen als einen geprüften Kamerapfad ausgeben."""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

import numpy as np

from flugwerk.analysis import AnalysisError, Model, find_target
from flugwerk.camera import path_optics
from flugwerk.checks import (
    MIN_DISTANCE_M,
    CheckReport,
    Problem,
    camera_distances,
    inside_closed_body,
    plan_checked_approach,
    plan_checked_detail,
    plan_checked_orbit,
    plan_checked_rise,
    plan_checked_slide,
)
from flugwerk.directions import with_direction
from flugwerk.path import locations_and_targets, pitch_deg, speeds_m_s, turn_rates_deg_s
from flugwerk.schema import (
    ApproachShot,
    DetailShot,
    FlightPlan,
    FlightPlanError,
    LayerDirection,
    LayerTarget,
    ModelTarget,
    OrbitShot,
    RiseShot,
    SlideShot,
)
from flugwerk.shots import (
    MAX_TURN_DEG_S,
    RAMP_S,
    ApproachSettings,
    DetailSettings,
    OrbitSettings,
    RiseSettings,
    SlideSettings,
)
from flugwerk.transitions import Transition

# Neigung je Höhe beim Orbit. "eye" heißt seit T-055 wirklich Augenhöhe (1,7 m, waagrecht mit
# shift_y), der Wert gilt nur noch für die Korrektur, falls die Kamera angehoben werden muss.
HEIGHT_ELEVATION_DEG = {"eye": 5.0, "elevated": 20.0, "bird": 50.0}
# Beim Kürzen können sich Orbit-Ende und Aufstiegshöhe ändern. Wenige Neuplanungen
# reichen dafür normalerweise. Die Grenze schützt vor langen Schleifen bei großen Modellen.
MAX_BLEND_PLANS = 4


@dataclass
class PlannedFlight:
    path: dict
    report: CheckReport
    target: str
    notes: list[str] = field(default_factory=list)
    corrections: list[str] = field(default_factory=list)
    rounds: int = 0


@dataclass(frozen=True)
class CheckedBridge:
    path: dict
    min_distance_m: float


def plan_flight(
    model: Model, plan: FlightPlan, *, min_distance: float = MIN_DISTANCE_M
) -> PlannedFlight:
    """Validierten Plan ausführen. Die Gesamtdauer enthält auch alle weichen Übergänge."""
    budgets = frame_budgets(plan)
    if len(budgets) == 1:
        return _plan_scene(model, plan, 0, budgets[0], min_distance, smooth=False)
    if plan.transition == "cut":
        scenes = [
            plan_cut_scene(model, plan, index, count, min_distance)
            for index, count in enumerate(budgets)
        ]
        return join_cut_scenes(scenes, min_distance)
    return _plan_smooth(model, plan, budgets, min_distance)


def frame_budgets(plan: FlightPlan) -> list[int]:
    """Bilder je Szene. Kumuliert gerundet: Auch Bruchteile pro Szene ergeben zusammen die
    richtige Bildzahl."""
    fps = plan.output.fps
    durations = [shot.duration_s for shot in plan.shots]
    stops = [0, *(round(math.fsum(durations[:i]) * fps) for i in range(1, len(durations) + 1))]
    budgets = [end - start for start, end in zip(stops[:-1], stops[1:], strict=True)]
    for index, count in enumerate(budgets, start=1):
        if count < 2:
            raise FlightPlanError(
                [f"Scene {index}: At {fps} frames/s a scene needs at least 2 frames."]
            )
    return budgets


def plan_cut_scene(
    model: Model, plan: FlightPlan, index: int, frames: int, min_distance: float = MIN_DISTANCE_M
) -> PlannedFlight:
    """Eine Szene eines Plans mit harten Schnitten, so wie sie im ganzen Film geflogen wird
    (Rampen je nach Lage im Film). Die Film-Vorlage probiert damit Ziele aus (film.py)."""
    return _plan_scene(model, plan, index, frames, min_distance, smooth=False)


def join_cut_scenes(
    scenes: list[PlannedFlight], min_distance: float = MIN_DISTANCE_M
) -> PlannedFlight:
    """Szenen mit harten Schnitten zu einem Pfad zusammensetzen."""
    return _join(scenes, [None] * (len(scenes) - 1), min_distance, {})


def _plan_smooth(
    model: Model, plan: FlightPlan, budgets: list[int], min_distance: float
) -> PlannedFlight:
    fps = plan.output.fps
    reserved = [0] * (len(budgets) - 1)
    cuts: dict[int, str] = {}
    lenses = [_lens(plan, shot) for shot in plan.shots]
    for index in range(len(reserved)):  # Brennweite springt: weich geht nicht (Detail, T-055)
        if lenses[index] != lenses[index + 1]:
            cuts[index] = "the focal length changes there (detail with a long lens)"
    cache: dict[tuple[int, int, tuple[float, ...] | None], PlannedFlight] = {}
    replans = 0
    while True:
        previous_cuts = len(cuts)
        counts, capacities = _scene_budgets(budgets, reserved, cuts)
        scenes: list[PlannedFlight] = []
        for index, count in enumerate(counts):
            previous = None
            if index > 0 and index - 1 not in cuts and plan.shots[index].from_side is None:
                previous = tuple(scenes[-1].path["camera"][-1]["location"])
            key = index, count, previous
            if key not in cache:
                cache[key] = _plan_scene(
                    model, plan, index, count, min_distance, smooth=True, previous=previous
                )
            scene = cache[key]
            if previous is not None and not scene.report.ok:
                cuts[index - 1] = "the inherited start side does not allow a free flight"
                break
            scenes.append(scene)

        if len(cuts) != previous_cuts:
            replans = 0
            continue
        bridges: list[CheckedBridge | None] = [None] * len(reserved)
        growing = False
        for index, (left, right) in enumerate(zip(scenes[:-1], scenes[1:], strict=True)):
            if index in cuts:
                continue
            transition = Transition.between(left.path["camera"][-1], right.path["camera"][0])
            speed_limit = _bridge_speed_limit(left.path, right.path)
            needed = transition.required_frames(fps, speed_limit=speed_limit)
            if needed > reserved[index]:
                capacity = capacities[index]
                if reserved[index] == capacity or replans >= MAX_BLEND_PLANS:
                    cuts[index] = "there is not enough time for a calm transition"
                else:
                    reserved[index] = int(min(needed, capacity))
                    growing = True
                continue

            path = transition.path(reserved[index], fps, plan.style.focal_length_mm)
            loc, _ = locations_and_targets(path)
            closest = float(camera_distances(path, model, min_distance).min())
            if closest < min_distance or any(p is not None for p in inside_closed_body(loc, model)):
                cuts[index] = f"the straight connection would not keep {min_distance:g} m clearance"
            elif turn_rates_deg_s(path).max() > MAX_TURN_DEG_S:
                cuts[index] = "the camera would have to turn too fast"
            elif speeds_m_s(path).max() > speed_limit + 0.001:  # Rundung auf 0,01 mm
                cuts[index] = "the connection would be faster than the neighbouring scenes"
            else:
                bridges[index] = CheckedBridge(path, closest)

        if len(cuts) != previous_cuts:
            replans = 0
        elif not growing:
            break
        else:
            replans += 1

    joined = _join(scenes, bridges, min_distance, cuts)
    for index, count in enumerate(counts):
        if count < budgets[index]:
            actual = f"{count / fps:g}"
            requested = f"{plan.shots[index].duration_s:g}"
            joined.notes.append(
                f"Scene {index + 1} lasts {actual} s instead of {requested} s. "
                "The rest is transition."
            )
    return joined


def _scene_budgets(
    budgets: list[int], reserved: list[int], cuts: dict[int, str]
) -> tuple[list[int], list[int]]:
    available = []
    for index, count in enumerate(budgets):
        # Mindestens die halbe Szene und zwei Bilder bleiben für die Fahrt selbst.
        reserve = min(count // 2, count - 2)
        before = index > 0 and index - 1 not in cuts
        after = index < len(reserved) and index not in cuts
        incoming = (reserve // 2 if after else reserve) if before else 0
        available.append((incoming, reserve - incoming if after else 0))

    counts = budgets.copy()
    capacities = []
    for index, reserve in enumerate(reserved):
        left, right = available[index][1], available[index + 1][0]
        capacities.append(left + right)
        if index not in cuts:
            from_left = max(reserve - right, min(left, (reserve + 1) // 2))
            counts[index] -= from_left
            counts[index + 1] -= reserve - from_left
    return counts, capacities


def _bridge_speed_limit(left: dict, right: dict) -> float:
    left_speed, right_speed = speeds_m_s(left).max(), speeds_m_s(right).max()
    loc, _ = locations_and_targets(left)
    outgoing = loc[-1] - loc[-max(2, len(loc) // 5)]  # letzter Abschnitt beim Abbremsen
    connector = right["camera"][0]["location"] - loc[-1]
    # Seitlich oder vorwärts höchstens so schnell wie die schnellere Nachbarszene.
    # Beim Richtungswechsel nach hinten gilt das niedrigere Tempo beider Szenen.
    return float(
        min(left_speed, right_speed) if outgoing @ connector < 0 else max(left_speed, right_speed)
    )


def _plan_scene(
    model: Model,
    plan: FlightPlan,
    index: int,
    frames: int,
    min_distance: float,
    *,
    smooth: bool,
    previous: tuple[float, ...] | None = None,
) -> PlannedFlight:
    shot = plan.shots[index]
    if not isinstance(shot.target, LayerTarget | ModelTarget):
        raise FlightPlanError(
            [
                f"Scene {index + 1}: Targets with object or point are not supported yet. "
                'Use a layer ({"layer": "..."}) or the whole model ({"model": true}).'
            ]
        )
    ziel = shot.target.layer if isinstance(shot.target, LayerTarget) else None
    view = (
        {"layer": shot.from_side.layer}
        if isinstance(shot.from_side, LayerDirection)
        else (shot.from_side)
    )
    fps = plan.output.fps
    common = {
        "seconds": frames / fps,
        "fps": fps,
        "focal_length_mm": plan.style.focal_length_mm,
        "hold_s": shot.hold_s,
        **_ramps(plan, index),
    }
    try:
        target = find_target(model, ziel)
        bearing = None
        if view is None and previous is not None:
            dx, dy = np.asarray(previous[:2]) - target.center[:2]
            if math.hypot(dx, dy) > 1e-6:
                bearing = math.degrees(math.atan2(dy, dx)) % 360
        if isinstance(shot, ApproachShot):
            side = view if view in ("front", "side", "auto") else "auto"
            settings = ApproachSettings(
                **common, from_side=side, end_distance_m=shot.end_distance_m, from_deg=bearing
            )
            settings = with_direction(settings, view if side != view else None, model, target)
            result = plan_checked_approach(model, target, settings, min_distance=min_distance)
            return PlannedFlight(
                result.approach.path, result.report, target.name, result.approach.notes
            )
        if isinstance(shot, RiseShot):
            settings = with_direction(
                RiseSettings(**common, end_height=shot.end_height or "bird", start_deg=bearing),
                view,
                model,
                target,
            )
            result = plan_checked_rise(model, target, settings, min_distance=min_distance)
            return PlannedFlight(result.rise.path, result.report, target.name, result.rise.notes)
        if isinstance(shot, SlideShot):
            settings = with_direction(
                SlideSettings(
                    **common,
                    from_deg=bearing,
                    eye_level=(shot.height or "eye") == "eye",
                    to_right=(shot.direction or "right") == "right",
                ),
                view,
                model,
                target,
            )
            result = plan_checked_slide(model, target, settings, min_distance=min_distance)
            return PlannedFlight(result.slide.path, result.report, target.name, result.slide.notes)
        if isinstance(shot, DetailShot):
            settings = with_direction(
                DetailSettings(
                    **{**common, "focal_length_mm": shot.focal_length_mm},
                    from_deg=bearing,
                    eye_level=(shot.height or "eye") == "eye",
                    move=shot.move or "push",
                ),
                view,
                model,
                target,
            )
            result = plan_checked_detail(model, target, settings, min_distance=min_distance)
            return PlannedFlight(
                result.detail.path, result.report, result.part.name, result.detail.notes
            )
        assert isinstance(shot, OrbitShot)
        settings = with_direction(
            OrbitSettings(
                **common,
                sweep_deg=shot.turn_deg,
                clockwise=shot.direction == "cw",
                elevation_deg=HEIGHT_ELEVATION_DEG[shot.height or "elevated"],
                eye_level=shot.height == "eye",
            ),
            view,
            model,
            target,
        )
        if bearing is not None:
            settings = replace(settings, start_deg=bearing, start_fixed=True)
        result = plan_checked_orbit(model, target, settings, min_distance=min_distance)
        if smooth and result.report.max_turn_deg_s > MAX_TURN_DEG_S:
            # Der Orbit schätzt das Tempo anhand der Nenndauer. Auf dem kürzeren Zeitraster
            # sind es manchmal etwas mehr als 20 °/s. Dann mit Reserve neu planen.
            sweep = result.orbit.settings.sweep_deg
            reduced = sweep * (MAX_TURN_DEG_S - 0.1) / result.report.max_turn_deg_s
            result = plan_checked_orbit(
                model, target, replace(settings, sweep_deg=reduced), min_distance=min_distance
            )
            result.orbit.notes.append(
                f"Turn angle reduced to {reduced:.1f}° so that the camera turns at most "
                f"{MAX_TURN_DEG_S:g} °/s within the time budget."
            )
        return PlannedFlight(
            result.orbit.path,
            result.report,
            target.name,
            result.orbit.notes,
            result.corrections,
            result.rounds,
        )
    except (AnalysisError, ValueError) as exc:
        raise FlightPlanError([f"Scene {index + 1}: {exc}"]) from exc


def _lens(plan: FlightPlan, shot) -> float:
    return shot.focal_length_mm if isinstance(shot, DetailShot) else plan.style.focal_length_mm


def _ramps(plan: FlightPlan, index: int) -> dict:
    """Anfahren und Abbremsen je Szene (T-055).

    An einem harten Schnitt ist die Kamera schon in Fahrt bzw. fährt weiter (Rampe 0): Wie bei
    einer echten Aufnahme, aus der ein Stück herausgeschnitten wurde. So steht sie nicht nach
    jedem Schnitt kurz still. Am Anfang und Ende des Films und bei weichen Übergängen fährt
    sie sanft an und hält an (RAMP_S).
    """
    cut = plan.transition == "cut"
    first, last = index == 0, index == len(plan.shots) - 1
    return {
        "ramp_in_s": 0.0 if cut and not first else RAMP_S,
        "ramp_out_s": 0.0 if cut and not last and not plan.shots[index].hold_s else RAMP_S,
    }


def _join(
    scenes: list[PlannedFlight],
    bridges: list[CheckedBridge | None],
    min_distance: float,
    fallback_reasons: dict[int, str],
) -> PlannedFlight:
    camera: list[dict] = []
    cuts: list[int] = []
    problems: list[Problem] = []
    close_frames: set[int] = set()
    notes: list[str] = []
    corrections: list[str] = []
    minimum = min(
        min(scene.report.min_distance_m for scene in scenes),
        min((bridge.min_distance_m for bridge in bridges if bridge is not None), default=math.inf),
    )

    optics = [path_optics(scene.path) for scene in scenes]
    lenses: list[float] = []
    shifts: list[float] = []
    for index, scene in enumerate(scenes):
        prefix = f"Scene {index + 1}: "
        close_frames.update(len(camera) + f for f in scene.report.too_close_frames)
        problems.extend(replace(p, message=prefix + p.message) for p in scene.report.problems)
        attached = (index > 0 and bridges[index - 1] is not None) or (
            index < len(bridges) and bridges[index] is not None
        )
        if attached and scene.report.max_turn_deg_s > MAX_TURN_DEG_S:
            problems.append(
                Problem("zu_schnell", prefix + "For calm turning, make the shot longer.", True)
            )
        notes.extend(prefix + note for note in scene.notes)
        corrections.extend(prefix + note for note in scene.corrections)
        camera.extend(scene.path["camera"])
        lenses.extend(optics[index][0])
        shifts.extend(optics[index][1])
        if index < len(bridges):
            bridge = bridges[index]
            if bridge is None:
                cuts.append(len(camera) + 1)
            else:
                middle = bridge.path["camera"][1:-1]
                camera.extend(middle)
                # Gleiche Brennweite (sonst Schnitt), shift_y gleitet von Szene zu Szene.
                lenses.extend([optics[index][0][-1]] * len(middle))
                ramp = np.linspace(optics[index][1][-1], optics[index + 1][1][0], len(middle) + 2)
                shifts.extend(ramp[1:-1])
            if index in fallback_reasons:
                notes.append(
                    f"Transition {index + 1} → {index + 2} became a cut because "
                    f"{fallback_reasons[index]}. For a smooth transition, make the scenes "
                    "longer or change the start side."
                )

    path = {
        **{key: value for key, value in scenes[0].path.items() if key != "shift_y"},
        "frames": len(camera),
        "camera": [{**entry, "frame": frame} for frame, entry in enumerate(camera, start=1)],
    }
    if len(set(lenses)) > 1 or len(set(shifts)) > 1:  # eigene Optik je Bild (T-055)
        for entry, lens, shift in zip(path["camera"], lenses, shifts, strict=True):
            entry["lens"] = round(float(lens), 3)
            entry["shift_y"] = round(float(shift), 4)
    elif shifts[0]:
        path["shift_y"] = round(float(shifts[0]), 4)
    if cuts:
        path["cuts"] = cuts
    scene_frames = sum(scene.path["frames"] for scene in scenes)
    visible = sum(s.report.visible_fraction * s.path["frames"] for s in scenes) / scene_frames
    strict_values = [s.report.strict_visible_fraction for s in scenes]
    strict = None
    if None not in strict_values:
        strict = sum(v * s.path["frames"] for v, s in zip(strict_values, scenes, strict=True))
        strict /= scene_frames
    report = CheckReport(
        minimum,
        sorted(close_frames),
        visible,
        float(turn_rates_deg_s(path).max()),
        float(abs(pitch_deg(path)).max()),
        problems,
        distance_limit_m=min_distance,
        strict_visible_fraction=strict,
    )
    return PlannedFlight(
        path,
        report,
        ", ".join(dict.fromkeys(s.target for s in scenes)),
        notes,
        corrections,
        sum(s.rounds for s in scenes),
    )
