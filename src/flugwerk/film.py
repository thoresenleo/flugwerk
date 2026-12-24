"""Vorlage „film“ (T-055): aus einem Modell einen ganzen Film nach VIDEO-REGELN planen.

Ein Film ist nicht ein langer Flug, sondern mehrere kurze Einstellungen mit je einer Aussage
und harten Schnitten (E-023). Die Vorlage folgt der Tabelle „Standard-Film“ aus
docs/VIDEO-REGELN.md, gekürzt auf sechs Einstellungen (zusammen 41 s):

    1 Überblick    Orbit von oben (bird)        7 s   Wo steht es, welche Form hat es?
    2 Annäherung   auf Augenhöhe darauf zu      8 s   So kommt man an
    3 Detail       70 mm, langsam vorwärts      5 s   Material
    4 Enthüllung   seitliche Fahrt, Augenhöhe   7 s   Tiefe, Umgebung (zweites Ziel)
    5 Detail       70 mm, seitlich              5 s   zweites Ziel von nah
    6 Schlussbild  Orbit erhöht, 2 s Stillstand 9 s   bleibt im Kopf

Nie zwei gleiche Flugarten hintereinander, weit und nah wechseln sich ab, höchstens eine
Drohnen-Einstellung am Anfang und eine am Ende.

Welche Ebenen? Rhino-Modelle haben oft Ebenen nach Material („Glas“, „Holz“, „Dach“), nicht
nach Gebäude. Die Vorlage sucht darum kompakte Bauteile (nicht flach, nicht über das halbe
Modell verteilt, keine Pflanzen, kein Wasser, kein Weg) und ordnet sie nach Größe und Nähe zur
Modellmitte. Das größte bildet das Hauptgebäude, alles, was in seiner Nähe liegt, gehört zum
Hauptgebäude. Was außerhalb liegt (z. B. ein Café am See), ist das zweite Ziel.
Für jede Einstellung probiert die Vorlage die Ebenen der Reihe nach, bis eine die Prüfungen
ohne Warnung besteht. Wer es besser weiß (Nutzer oder KI), gibt main und second selbst an.

Beispiel:
    film = plan_film(model)                     # Ebenen automatisch
    film = plan_film(model, main="Glas", second="Seecafe")
    film.plan   -> Flugplan (dict, wie plan.json), film.flight -> geprüfter Pfad

Dieses Modul importiert kein bpy (Lizenzgrenze E-003).
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field

import numpy as np

from flugwerk.analysis import Model, find_target, ground_layers
from flugwerk.directions import COMPASS_DEG
from flugwerk.flight import PlannedFlight, frame_budgets, join_cut_scenes, plan_cut_scene
from flugwerk.materials import category_for_layer
from flugwerk.schema import FlightPlan, FlightPlanError, validate_flight_plan

# Was kein Gebäudeteil ist und darum kein Filmziel wird (Gruppen aus materials.py).
NOT_A_BUILDING = {"wasser", "vegetation", "asphalt", "stein", "licht"}
MIN_HEIGHT_M = 2.5  # flacher ist es eher Boden, Weg oder Platz als ein Bauteil
# Höchstens halb so breit wie das ganze Modell: Ebenen wie „Fenster“ oder „Rahmen“, die über
# alle Häuser verteilt sind, sind kein einzelnes Ziel.
COMPACT_SHARE = 0.5
# Nähe zur Mitte zählt: Gewicht 1 / (1 + (Abstand / (CENTER_SHARE * Modellbreite))²).
# Bei einem Viertel der Modellbreite Abstand zählt eine Ebene halb so viel.
CENTER_SHARE = 0.25
MAX_TRIES = 4  # so viele Ebenen probiert die Vorlage je Einstellung höchstens
# Diese Hinweise machen eine Einstellung schlechter, sind aber kein Grund zur Ablehnung.
SOFT_PROBLEMS = {"verdeckt", "sicht_unsicher", "angeschnitten", "drehen_unruhig",
                 "augenhoehe_schnell", "zu_schnell", "zu_steil"}  # fmt: skip


@dataclass(frozen=True)
class FilmShot:
    title: str  # deutsch, für Meldungen
    shot: dict  # Flugplan-Eintrag ohne target und from
    target: str  # "main" oder "second"


FILM = (
    FilmShot("Overview", {"type": "orbit", "height": "bird", "duration_s": 7}, "main"),
    FilmShot("Approach", {"type": "approach", "duration_s": 8}, "main"),
    FilmShot("Detail", {"type": "detail", "move": "push", "duration_s": 5}, "main"),
    FilmShot("Reveal", {"type": "slide", "height": "eye", "duration_s": 7}, "second"),
    FilmShot("Detail", {"type": "detail", "move": "slide", "duration_s": 5}, "second"),
    FilmShot(
        "Schlussbild",
        {"type": "orbit", "height": "elevated", "duration_s": 9, "hold_s": 2},
        "main",
    ),
)


class FilmError(ValueError):
    """Der Film lässt sich so nicht planen. Meldung auf Deutsch."""


@dataclass
class Film:
    plan: dict  # Flugplan v1 (wie plan.json)
    flight: PlannedFlight  # geprüfter Pfad aller Einstellungen
    choices: list[str] = field(default_factory=list)  # welche Ebene je Einstellung, und warum


def building_layers(model: Model) -> list[str]:
    """Kompakte Bauteile, die als Filmziel taugen, die besten zuerst (siehe Kopf der Datei)."""
    width = float(np.hypot(*(model.hi - model.lo)[:2]))
    center = (model.lo + model.hi)[:2] / 2
    ground = set(ground_layers(model))
    scored = []
    for index, layer in enumerate(model.layers):
        lo, hi = np.array(layer["bbox"]["min"]), np.array(layer["bbox"]["max"])
        size = hi - lo
        if (
            index in ground
            or not (model.face_layer == index).any()
            or category_for_layer(layer["path"]) in NOT_A_BUILDING
            or size[2] < MIN_HEIGHT_M
            or math.hypot(*size[:2]) > COMPACT_SHARE * width
        ):
            continue
        distance = float(np.hypot(*((lo + hi)[:2] / 2 - center)))
        weight = 1 / (1 + (distance / (CENTER_SHARE * width)) ** 2)
        scored.append((float(np.prod(size)) * weight, layer["path"]))
    return [path for _, path in sorted(scored, key=lambda item: -item[0])]


def split_main_and_second(model: Model, layers: list[str]) -> tuple[list[str], list[str]]:
    """Ebenen in der Nähe des besten Bauteils gehören zum Hauptgebäude, die anderen nicht."""
    if not layers:
        return [], []
    first = find_target(model, layers[0])
    margin = 0.1 * first.size[:2]
    lo, hi = first.lo[:2] - margin, first.hi[:2] + margin
    main, second = [], []
    for path in layers:
        center = find_target(model, path).center[:2]
        (main if ((center >= lo) & (center <= hi)).all() else second).append(path)
    return main, second


def plan_film(
    model: Model,
    *,
    main: str | None = None,
    second: str | None = None,
    name: str | None = None,
    look: str = "realistic",
    log=lambda message: None,
) -> Film:
    """Plant den Standard-Film. main/second: feste Ebenen, sonst automatisch."""
    found = building_layers(model)
    auto_main, auto_second = split_main_and_second(model, found)
    mains = [main] if main else auto_main[:MAX_TRIES]
    seconds = [second] if second else (auto_second[:MAX_TRIES] or mains)
    if not mains:
        raise FilmError(
            "The model has no part that works as a main target (all layers are flat, "
            "plants, water or spread over the whole model). Give the main target yourself "
            "(--main LAYER)."
        )
    # Gerüst mit allen Einstellungen: So kennt jede Szene ihre Lage im Film (Rampen an den
    # Schnitten) und wird genau so geplant, wie sie später im Film steht.
    shots = [
        {**part.shot, "target": {"layer": (mains if part.target == "main" else seconds)[0]}}
        for part in FILM
    ]
    base = {"version": 1, "name": name or "Film", "style": {"look": look}, "transition": "cut"}
    layer_paths = [layer["path"] for layer in model.layers]
    budgets = frame_budgets(_validated({**base, "shots": shots}, layer_paths))
    scenes: list[PlannedFlight] = []
    choices: list[str] = []
    for index, part in enumerate(FILM):
        log(f"  Shot {index + 1}/{len(FILM)}: {part.title} ...")
        if part.title == "Schlussbild" and scenes:
            # Beste Ansicht: die Seite, von der man im Film ankommt (Einstellung 2).
            shots[index]["from"] = _start_side(scenes[1], model, shots[1]["target"]["layer"])
        options = mains if part.target == "main" else seconds
        best: tuple[int, str, PlannedFlight] | None = None
        errors: list[str] = []
        for layer in options:
            shots[index]["target"] = {"layer": layer}
            plan = _validated({**base, "shots": shots}, layer_paths)
            try:
                scene = plan_cut_scene(model, plan, index, budgets[index])
            except FlightPlanError as exc:
                errors.extend(exc.errors)
                continue
            if not scene.report.ok:
                continue
            score = sum(p.code in SOFT_PROBLEMS for p in scene.report.problems)
            if best is None or score < best[0]:
                best = (score, layer, scene)
            if score == 0:
                break
        if best is None:
            raise FilmError(
                f"For shot {index + 1} ({part.title}) none of the layers "
                f"{', '.join(options)} works. "
                f"{' '.join(errors[:2])} Give another layer."
            )
        score, layer, scene = best
        shots[index]["target"] = {"layer": layer}
        scenes.append(scene)
        why = " (with notes; no layer was entirely clean)" if score else ""
        choices.append(f"Shot {index + 1} {part.title}: {part.shot['type']} on "
                       f"'{layer}'{why}")  # fmt: skip

    plan = _validated({**base, "shots": shots}, layer_paths)
    return Film(plan.model_dump(mode="json", by_alias=True), join_cut_scenes(scenes), choices)


def _validated(plan: dict, layer_paths: list[str]) -> FlightPlan:
    try:
        return validate_flight_plan(json.dumps(plan), layer_paths=layer_paths)
    except FlightPlanError as exc:  # sollte nie passieren: die Vorlage baut gültige Pläne
        raise FilmError("The template built an invalid plan: " + str(exc)) from exc


def _start_side(flight: PlannedFlight, model: Model, layer: str) -> str:
    """Himmelsrichtung, in der die Kamera beim Start steht (vom Ziel aus), z. B. 's'."""
    start = np.asarray(flight.path["camera"][0]["location"])
    dx, dy = start[:2] - find_target(model, layer).center[:2]
    angle = math.degrees(math.atan2(dy, dx)) % 360
    return min(COMPASS_DEG, key=lambda key: abs((COMPASS_DEG[key] - angle + 180) % 360 - 180))
