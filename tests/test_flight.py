"""Flugpläne und Übergänge (T-023) mit kleinen Modellen, ohne Blender."""

import json

import numpy as np
import pytest
from scenes import box, write_parts

from flugwerk.analysis import find_target, load_model
from flugwerk.checks import camera_distances, plan_checked_orbit
from flugwerk.flight import _bridge_speed_limit, plan_flight
from flugwerk.path import build_path, locations_and_targets, speeds_m_s, turn_rates_deg_s
from flugwerk.render import check_path
from flugwerk.schema import FlightPlanError, validate_flight_plan
from flugwerk.shots import OrbitSettings
from flugwerk.transitions import MAX_BLEND_ACCEL_M_S2, Transition


def _scene(layer, seconds=8, **options):
    return {
        "type": "orbit",
        "target": {"layer": layer},
        "duration_s": seconds,
        "from": "s",
        "turn_deg": 10,
        **options,
    }


def _plan(*shots, transition="smooth"):
    return validate_flight_plan(
        json.dumps({"version": 1, "transition": transition, "shots": shots}),
        layer_paths=["Haus", "Halle"],
    )


@pytest.fixture
def model(tmp_path):
    return _model(tmp_path)


def _model(tmp_path, *, wall=False):
    parts = [("Haus", box((-2, -2, 0), (2, 2, 3))), ("Halle", box((8, -2, 0), (12, 2, 3)))]
    if wall:
        parts.append(("Wand", box((4, -30, -1), (6, -3, 10))))
    return load_model(write_parts(parts, tmp_path / "szene"))


def test_one_scene_is_unchanged(model):
    target = find_target(model, "Haus")
    original = plan_checked_orbit(
        model, target, OrbitSettings(sweep_deg=10, seconds=8, start_deg=270)
    )
    for transition in ("smooth", "cut"):
        joined = plan_flight(model, _plan(_scene("Haus"), transition=transition))
        assert joined.path == original.orbit.path
        assert joined.report == original.report


def test_cut_keeps_each_pose_and_rounds_total_duration(model, tmp_path):
    plan = _plan(_scene("Haus", 3.02), _scene("Halle", 3.02), transition="cut")
    result = plan_flight(model, plan)
    assert result.report.ok
    assert result.path["frames"] == 151  # beide einzeln gerundet wären 76 + 76
    assert result.path["cuts"] == [77]
    assert [entry["frame"] for entry in result.path["camera"]] == list(range(1, 152))
    first = plan_flight(model, _plan(_scene("Haus", 76 / 25))).path["camera"]
    second = plan_flight(model, _plan(_scene("Halle", 75 / 25))).path["camera"]
    camera = result.path["camera"]
    # Gleiche Start- und Endposen wie einzeln geplant; nur das Tempo an den Schnitten ändert
    # sich: Dort fährt die Kamera durch, statt anzuhalten (T-055).
    assert camera[0] == first[0] and camera[75]["location"] == first[-1]["location"]
    assert camera[76]["location"] == second[0]["location"]
    assert camera[-1]["location"] == second[-1]["location"]
    speeds = speeds_m_s(result.path)
    assert turn_rates_deg_s(result.path)[75] == speeds[75] == 0  # der Sprung zählt nicht
    assert speeds[74] > 0.5 * speeds[40] and speeds[76] > 0.5 * speeds[110]  # in Fahrt
    assert speeds[0] < 0.1 * speeds[40] and speeds[-1] < 0.1 * speeds[110]  # Anfang, Ende
    file = tmp_path / "path.json"
    file.write_text(json.dumps(result.path), encoding="utf-8")
    assert check_path(file) == result.path


def test_smooth_joins_stopped_scenes_without_speed_or_direction_jump(model):
    plan = _plan(_scene("Haus"), _scene("Haus"))
    result = plan_flight(model, plan)
    assert result.report.ok
    path = result.path
    assert path["frames"] == 400
    assert not path.get("cuts")
    assert [entry["frame"] for entry in path["camera"]] == list(range(1, 401))
    assert turn_rates_deg_s(path).max() <= 20
    assert result.report.min_distance_m >= 1.5

    start = plan_flight(model, _plan(_scene("Haus"))).path["camera"][-1]
    end = plan_flight(model, _plan(_scene("Haus"))).path["camera"][0]
    middle = path["camera"][100:300]
    left = next(i for i, entry in enumerate(middle, 101) if entry["location"] == start["location"])
    right = max(i for i, entry in enumerate(middle, 100) if entry["location"] == end["location"])
    assert path["camera"][left - 1]["location"] == start["location"]
    assert path["camera"][right]["location"] == end["location"]

    speeds = speeds_m_s(path)
    rates = turn_rates_deg_s(path)
    for boundary in (left - 1, right):
        np.testing.assert_array_less(speeds[boundary - 1 : boundary + 1], 0.02)
        np.testing.assert_array_less(rates[boundary - 1 : boundary + 1], 0.2)
    assert np.abs(np.diff(speeds[left - 2 : right + 1])).max() <= MAX_BLEND_ACCEL_M_S2 / 25 + 0.01
    assert any("Scene 1 lasts" in note and "instead of 8 s" in note for note in result.notes)
    assert any("Scene 2 lasts" in note and "instead of 8 s" in note for note in result.notes)


def test_implicit_direction_continues_at_same_target_and_explicit_from_wins(model):
    first = _scene("Haus", turn_deg=30)
    implicit = _scene("Haus", **{"from": None})
    continued = plan_flight(model, _plan(first, implicit))
    assert continued.report.ok and "cuts" not in continued.path
    loc, _ = locations_and_targets(continued.path)
    np.testing.assert_allclose(loc[199], loc[200], atol=0.00002)
    assert not any("instead of" in note for note in continued.notes)
    assert loc[-1, 0] > loc[199, 0] > loc[0, 0]

    explicit = _scene("Haus", **{"from": "n"})
    interrupted = plan_flight(model, _plan(first, explicit))
    assert interrupted.report.ok and interrupted.path["cuts"] == [201]
    loc, _ = locations_and_targets(interrupted.path)
    assert loc[199, 1] < 0 < loc[200, 1]


def test_backtracking_bridge_limited_to_slower_neighbour():
    left = build_path([(0, 0, 3), (3, 0, 3)], (4, 1, 3), seconds=4)
    right = build_path([(1, 0, 3), (7, 0, 3)], (8, 1, 3), seconds=4)
    transition = Transition.between(left["camera"][-1], right["camera"][0])
    limit = _bridge_speed_limit(left, right)
    assert limit == pytest.approx(speeds_m_s(left).max())
    path = transition.path(transition.required_frames(25, speed_limit=limit), 25, 28)
    assert speeds_m_s(path).max() <= limit + 0.001


def test_transition_turns_the_short_way_and_stays_away_from_vertical():
    def pose(yaw):
        x, y = np.cos(np.radians(yaw)), np.sin(np.radians(yaw))
        return {"location": [0.0, 0.0, 0.0], "look_at": [x, y, -1.0]}

    transition = Transition.between(pose(175), pose(-175))
    path = transition.path(transition.required_frames(25), 25, 28)
    loc, look = locations_and_targets(path)
    assert (look[:, 0] < -0.99).all()
    assert (look[:, 2] - loc[:, 2] < -0.99).all()
    assert turn_rates_deg_s(path).max() <= 20


def test_identical_pose_needs_no_bridge():
    pose = {"location": [0.0, 0.0, 0.0], "look_at": [1.0, 0.0, 0.0]}
    bridge = Transition.between(pose, pose)
    assert bridge.required_frames(25) == 0
    assert bridge.path(0, 25, 28)["frames"] == 2


def test_blocked_connection_falls_back_to_cut_and_restores_scene_time(tmp_path, monkeypatch):
    monkeypatch.setattr("flugwerk.flight._bridge_speed_limit", lambda left, right: 5.0)
    model = _model(tmp_path, wall=True)
    shots = _scene("Haus"), _scene("Halle")
    smooth = plan_flight(model, _plan(*shots))
    assert smooth.report.ok and smooth.path["cuts"] == [201]
    assert any(
        "Transition 1 → 2 became a cut" in note and "clearance" in note for note in smooth.notes
    )
    assert not any("instead of" in note for note in smooth.notes)
    cut = plan_flight(model, _plan(*shots, transition="cut"))
    assert cut.path["cuts"] == smooth.path["cuts"] and cut.path["frames"] == smooth.path["frames"]
    assert camera_distances(cut.path, model, 1.5).min() >= 1.5


def test_only_infeasible_seam_becomes_a_cut(model):
    plan = _plan(_scene("Haus"), _scene("Haus", **{"from": None}), _scene("Halle", 1))
    result = plan_flight(model, plan)
    assert result.report.ok and result.path["frames"] == 425
    assert result.path["cuts"] == [401]
    assert any(
        "Transition 2 → 3 became a cut" in note and "enough time" in note for note in result.notes
    )
    assert not any("Transition 1 → 2 became a cut" in note for note in result.notes)


def test_too_short_scene_gets_german_error(model):
    with pytest.raises(FlightPlanError, match="Scene 2: .*at least 2 frames"):
        plan_flight(model, _plan(_scene("Haus"), _scene("Halle", 0.02)))


def test_invalid_transition_has_german_message():
    with pytest.raises(FlightPlanError, match="transition: Allowed values: 'smooth' or 'cut'"):
        _plan(_scene("Haus"), transition="fade")
