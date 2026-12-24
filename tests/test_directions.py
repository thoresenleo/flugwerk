"""Tests für Richtungen im Flugplan (T-027): „von Süden“, „vom Steg aus“."""

import json

import numpy as np
import pytest
from scenes import box, write_parts

from flugwerk.analysis import find_target, load_model
from flugwerk.checks import plan_checked_approach, plan_checked_orbit, plan_checked_rise
from flugwerk.directions import (
    DirectionError,
    compass_word,
    direction_deg,
    parse_direction,
    with_direction,
)
from flugwerk.path import locations_and_targets
from flugwerk.schema import FlightPlanError, validate_flight_plan
from flugwerk.shots import (
    FOOTPRINT_INSET_M,
    ApproachSettings,
    OrbitSettings,
    RiseSettings,
    plan_approach,
)


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    """Haus in der Mitte eines 120 × 120 m großen Platzes, Steg im Osten, Turm im Norden."""
    folder = tmp_path_factory.mktemp("platz")
    model = load_model(write_parts([
        ("Boden", box((-60, -60, -0.2), (60, 60, 0))),
        ("Haus", box((-6, -4, 0), (6, 4, 7))),
        ("Steg", box((30, -2, 0), (50, 2, 0.5))),
        ("Turm", box((-2, 35, 0), (2, 39, 12))),
    ], folder))  # fmt: skip
    return model, find_target(model, "Haus")


def _bearing(point, center):
    """Richtung von center zu point im Grundriss, 0 = Osten, 90 = Norden."""
    return np.degrees(np.arctan2(point[1] - center[1], point[0] - center[0])) % 360


def _angle_gap(a, b):
    return abs((a - b + 180) % 360 - 180)


# --- Richtung bestimmen -----------------------------------------------------------------


@pytest.mark.parametrize(("key", "angle"), [("e", 0), ("n", 90), ("sw", 225), ("S", 270)])
def test_compass_directions(site, key, angle):
    model, target = site
    assert direction_deg(key, model, target) == angle
    assert compass_word(angle) in ("east", "north", "southwest", "south")


def test_layer_direction_points_from_target_to_layer(site):
    model, target = site
    assert direction_deg({"layer": "Steg"}, model, target) == pytest.approx(0, abs=0.1)
    assert direction_deg({"layer": "Turm"}, model, target) == pytest.approx(90, abs=0.1)


@pytest.mark.parametrize(
    ("direction", "message"),
    [
        ({"layer": "Haus"}, "lies in the middle of the target"),  # die Ebene ist das Ziel selbst
        (
            {"layer": "Boden"},
            "lies in the middle of the target",
        ),  # Platz unter dem Haus: keine Richtung
        ({"layer": "Garage"}, "Layer 'Garage' not found"),
        ("oben", "Unknown compass point 'oben'"),
        ({"layer": ""}, "compass point"),
    ],
)
def test_unclear_direction_is_reported_in_german(site, direction, message):
    model, target = site
    with pytest.raises(DirectionError, match=message):
        direction_deg(direction, model, target)


def test_parse_direction_for_command_line():
    assert parse_direction(" NW ") == "nw"
    assert parse_direction("Steg") == {"layer": "Steg"}


# --- Flugarten ---------------------------------------------------------------------------


@pytest.mark.parametrize(("key", "angle"), [("n", 90), ("e", 0), ("se", 315)])
def test_orbit_starts_in_requested_direction(site, key, angle):
    model, target = site
    settings = with_direction(OrbitSettings(seconds=10, sweep_deg=90), key, model, target)
    checked = plan_checked_orbit(model, target, settings)
    loc, _ = locations_and_targets(checked.orbit.path)
    assert _angle_gap(_bearing(loc[0], target.center), angle) < 1


def test_approach_comes_from_named_layer(site):
    """„Vom Steg aus auf das Haus zugehen“: Die Kamera kommt von Osten, wo der Steg liegt."""
    model, target = site
    settings = with_direction(ApproachSettings(seconds=8), {"layer": "Steg"}, model, target)
    checked = plan_checked_approach(model, target, settings)
    loc, _ = locations_and_targets(checked.approach.path)
    assert checked.report.ok
    assert (loc[:, 0] > target.hi[0]).all()  # die ganze Fahrt östlich vom Haus
    assert _angle_gap(_bearing(loc[0], target.center), 0) < 1
    assert np.linalg.norm(loc[0] - target.center) > np.linalg.norm(loc[-1] - target.center)


@pytest.mark.parametrize("key", ["n", "ne", "e", "se", "s", "sw", "w", "nw"])
def test_approach_starts_inside_the_model_footprint(site, key):
    """Kein Blick über den Modellrand im ersten Bild: Der Start liegt im Grundriss."""
    model, target = site
    settings = with_direction(ApproachSettings(seconds=8), key, model, target)
    approach = plan_approach(target, settings, footprint=(model.lo, model.hi))
    start = locations_and_targets(approach.path)[0][0]
    assert (start[:2] >= model.lo[:2] + FOOTPRINT_INSET_M - 1e-6).all()
    assert (start[:2] <= model.hi[:2] - FOOTPRINT_INSET_M + 1e-6).all()


def test_small_footprint_keeps_a_noticeable_approach(site):
    """Steht das Ziel am Rand, wird die Fahrt kürzer, aber nicht kürzer als 25 % des Endabstands."""
    _, target = site
    tight = (target.lo - 1, target.hi + 1)
    approach = plan_approach(target, ApproachSettings(from_deg=270), footprint=tight)
    loc, look = locations_and_targets(approach.path)
    ratio = np.linalg.norm(loc[0] - look[0]) / np.linalg.norm(loc[-1] - look[-1])
    assert ratio == pytest.approx(1.25, abs=0.01)


def test_wall_in_requested_direction_turns_approach_slightly(tmp_path):
    """Steht im Süden eine Wand, weicht die Annäherung um 30° aus und sagt es."""
    model = load_model(write_parts([
        ("Boden", box((-60, -60, -0.2), (60, 60, 0))),
        ("Haus", box((-6, -4, 0), (6, 4, 7))),
        ("Wand", box((-8, -12, 0), (8, -11, 9))),
    ], tmp_path / "wand"))  # fmt: skip
    target = find_target(model, "Haus")
    settings = with_direction(ApproachSettings(seconds=8), "s", model, target)
    checked = plan_checked_approach(model, target, settings)
    loc, _ = locations_and_targets(checked.approach.path)
    assert _angle_gap(_bearing(loc[0], target.center), 270) == pytest.approx(30, abs=1)
    assert any("instead of the south" in note for note in checked.approach.notes)


def test_rise_on_requested_side(site):
    model, target = site
    settings = with_direction(RiseSettings(seconds=16), "e", model, target)
    checked = plan_checked_rise(model, target, settings)
    loc, _ = locations_and_targets(checked.rise.path)
    assert checked.report.ok
    assert _angle_gap(_bearing(loc[0], target.center), 0) < 1
    assert checked.rise.notes == []


# --- Flugplan ----------------------------------------------------------------------------


def _plan(shot):
    return json.dumps({"version": 1, "shots": [{"target": {"layer": "Haus"}, "duration_s": 8,
                                                 **shot}]})  # fmt: skip


@pytest.mark.parametrize("kind", ["orbit", "approach", "rise"])
def test_flight_plan_accepts_compass_and_layer(kind):
    for direction in ("nw", {"layer": "Steg"}):
        plan = validate_flight_plan(_plan({"type": kind, "from": direction}),
                                    layer_paths=["Haus", "Steg"])  # fmt: skip
        shot = plan.shots[0]
        value = shot.from_side if isinstance(shot.from_side, str) else {"layer": "Steg"}
        assert value == direction


def test_flight_plan_checks_direction_layer():
    with pytest.raises(FlightPlanError) as error:
        validate_flight_plan(_plan({"type": "approach", "from": {"layer": "Garage"}}),
                             layer_paths=["Haus", "Steg"])  # fmt: skip
    assert error.value.errors == ['Scene 1: from: layer "Garage" not found. Available: Haus, Steg.']


def test_front_is_only_for_approach():
    with pytest.raises(FlightPlanError, match="compass point"):
        validate_flight_plan(_plan({"type": "orbit", "from": "front"}), layer_paths=["Haus"])


def test_blocked_direction_suggests_free_ones(tmp_path):
    """Eine lange, hohe Mauer im Süden: auch ±30° gehen nicht. Die Meldung nennt freie
    Richtungen, damit die KI gleich eine Lösung vorschlagen kann."""
    model = load_model(write_parts([
        ("Boden", box((-60, -60, -0.2), (60, 60, 0))),
        ("Haus", box((-6, -4, 0), (6, 4, 7))),
        ("Mauer", box((-55, -14, 0), (55, -13, 20))),
    ], tmp_path / "mauer"))  # fmt: skip
    target = find_target(model, "Haus")
    settings = with_direction(ApproachSettings(seconds=8), "s", model, target)
    checked = plan_checked_approach(model, target, settings)
    hint = checked.approach.notes[-1]
    assert hint.startswith("From the south there is too much in front at eye level.")
    assert "north" in hint and "south," not in hint.split(":")[-1]


# --- Etappe-2-Review (Codex): Befunde 2, 3, 4 ---------------------------------------------


def test_hint_checks_compass_directions_next_to_an_odd_wish(site, monkeypatch):
    """Befund 2: Wunschrichtung 20° (Steg zwischen Osten und Nordosten). Geprüft sind 20°, 50°
    und 350°. Osten (0°) und Nordosten (45°) sind damit noch nicht geprüft und müssen in den
    Hinweis kommen, wenn sie gehen."""
    from flugwerk import checks

    model, target = site
    tried = []
    real = checks.plan_approach

    def recording(target, settings, **kwargs):
        tried.append(settings.from_deg)
        return real(target, settings, **kwargs)

    monkeypatch.setattr(checks, "plan_approach", recording)
    monkeypatch.setattr(checks, "_good_view", lambda report: tried[-1] in (0.0, 45.0))
    notes = checks._better_directions(model, target, ApproachSettings(from_deg=20), 1.5)
    assert 0.0 in tried and 45.0 in tried
    assert not {20.0, 50.0, 350.0} & set(tried)  # schon geprüft, nicht doppelt
    assert "east, northeast" in notes[0]


@pytest.fixture(scope="module")
def l_site(tmp_path_factory):
    """L-förmiges Gelände: Weststreifen x −20…−2, Nordstreifen x −2…20 nur für y ≥ 0.
    Haus mit Mitte (5, 5). Südlich vom Haus liegt bei y < 0 kein Boden mehr."""
    folder = tmp_path_factory.mktemp("l_platz")
    model = load_model(write_parts([
        ("Boden", box((-20, -20, -0.2), (-2, 20, 0))),
        ("Boden", box((-2, 0, -0.2), (20, 20, 0))),
        ("Haus", box((2, 2, 0), (8, 8, 6))),
    ], folder))  # fmt: skip
    return model, find_target(model, "Haus")


def test_l_shaped_ground_south_start_is_reported(l_site):
    """Befund 3: Von Süden gibt es keinen Start über dem Boden. Früher galt die umschließende
    Box (bis y = −20), und der Start bei (5, −14,8) wurde ohne Hinweis freigegeben."""
    from flugwerk.analysis import ground_footprint
    from flugwerk.shots import _on_ground

    model, target = l_site
    footprint = ground_footprint(model)
    approach = plan_approach(target, ApproachSettings(from_deg=270), footprint=footprint)
    start = locations_and_targets(approach.path)[0][0]
    assert not _on_ground(start[None, :2], footprint[2])[0]
    assert any("terrain edge" in note for note in approach.notes)


def test_l_shaped_ground_west_start_stays_on_ground(l_site):
    """Von Westen liegt der ganze Weg über Boden (erst Nord-, dann Weststreifen)."""
    from flugwerk.analysis import ground_footprint
    from flugwerk.shots import _on_ground

    model, target = l_site
    footprint = ground_footprint(model)
    approach = plan_approach(target, ApproachSettings(from_deg=180), footprint=footprint)
    start = locations_and_targets(approach.path)[0][0]
    assert _on_ground(start[None, :2], footprint[2])[0]
    assert not any("terrain edge" in note for note in approach.notes)


@pytest.mark.parametrize("depth", [15, 20])
def test_pulled_in_end_keeps_half_the_box_distance(tmp_path, depth):
    """Befund 4: Rückt das Ende heran, bleibt mindestens die Hälfte des passenden Abstands zur
    Zielbox. Haus 12 × 8 × 7 m, von Süden. Platz bis y = −15 (Codex' Fall): Heranrücken reicht
    nicht, es kommt der Hinweis zum Geländerand. Platz bis y = −20: Es wird herangerückt."""
    from flugwerk.analysis import ground_footprint
    from flugwerk.shots import MIN_END_SHARE

    model = load_model(write_parts([
        ("Boden", box((-25, -depth, -0.2), (25, depth, 0))),
        ("Haus", box((-6, -4, 0), (6, 4, 7))),
    ], tmp_path))  # fmt: skip
    target = find_target(model, "Haus")
    free = plan_approach(target, ApproachSettings(from_deg=270))
    tight = plan_approach(target, ApproachSettings(from_deg=270), footprint=ground_footprint(model))
    assert tight.end_distance_m >= MIN_END_SHARE * free.end_distance_m - 1e-6
    if depth == 15:
        assert any("terrain edge" in note for note in tight.notes)
    else:
        assert tight.end_distance_m < free.end_distance_m  # herangerückt
        assert not any("terrain edge" in note for note in tight.notes)
