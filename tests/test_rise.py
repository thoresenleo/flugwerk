"""Tests für den Aufstieg (T-022), ohne Blender."""

import numpy as np
import pytest
from scenes import box, write_parts

from flugwerk.analysis import Target, find_target, load_model
from flugwerk.camera import box_corners, project
from flugwerk.checks import plan_checked_rise
from flugwerk.path import locations_and_targets, pitch_deg, speeds_m_s, turn_rates_deg_s
from flugwerk.shots import MAX_TURN_DEG_S, RiseSettings, plan_rise


@pytest.mark.parametrize(("preset", "angle"), [("elevated", 20), ("bird", 50)])
def test_rise_moves_from_eye_level_to_requested_view(preset, angle):
    target = Target("Haus", [], np.array([4.0, 0, 2]), np.array([14.0, 4, 8]))
    # 16 s: Für 50° von oben braucht ein ruhiger Aufstieg (höchstens 8 °/s, T-055) Zeit.
    shot = plan_rise(target, RiseSettings(end_height=preset, seconds=16))
    loc, look = locations_and_targets(shot.path)
    assert loc[0, 2] == pytest.approx(3.7)
    np.testing.assert_array_equal(loc[:, :2], np.repeat(loc[:1, :2], len(loc), axis=0))
    np.testing.assert_array_equal(look, np.repeat(look[:1], len(look), axis=0))
    assert (np.diff(loc[:, 2]) >= 0).all() and loc[-1, 2] > target.hi[2]
    assert pitch_deg(shot.path)[-1] == pytest.approx(-angle, abs=1e-3)
    assert turn_rates_deg_s(shot.path).max() < MAX_TURN_DEG_S
    speed = speeds_m_s(shot.path)
    np.testing.assert_allclose(speed[30:370], speed[200], atol=0.001)  # Rampen je 1 s
    assert max(speed[0], speed[-1]) < speed[200] / 10
    xy, depth = project(loc, look, box_corners(target.lo, target.hi), 28.0)
    assert (depth > 0).all() and (np.abs(xy) < 1).all()


def test_short_rise_reduces_height_and_keeps_duration():
    target = Target("Turm", [], np.zeros(3), np.array([2.0, 3, 60]))
    shot = plan_rise(target, RiseSettings(seconds=1, fps=30, focal_length_mm=35))
    loc, look = locations_and_targets(shot.path)
    assert shot.path["frames"] == 30
    assert loc[-1, 2] > loc[0, 2]
    assert -50 < pitch_deg(shot.path)[-1]
    assert len(shot.notes) == 1 and "End pitch" in shot.notes[0]
    assert turn_rates_deg_s(shot.path).max() <= MAX_TURN_DEG_S
    xy, depth = project(loc, look, box_corners(target.lo, target.hi), 35.0)
    assert (depth > 0).all() and (np.abs(xy) < 1).all()


def test_flat_target_still_gets_an_ascending_path():
    target = Target("Platte", [], np.zeros(3), np.array([0.3, 0.2, 0.0]))
    shot = plan_rise(target, RiseSettings(end_height="elevated"))
    loc, _ = locations_and_targets(shot.path)
    assert loc[0, 2] == pytest.approx(1.7)
    assert loc[-1, 2] > loc[0, 2]
    assert pitch_deg(shot.path)[-1] == pytest.approx(-20, abs=1e-3)


def test_invalid_end_height_is_reported():
    target = Target("Haus", [], np.zeros(3), np.ones(3))
    with pytest.raises(ValueError, match="end height"):
        plan_rise(target, RiseSettings(end_height="eye"))


def test_checked_rise_changes_side_when_start_is_inside_wall(tmp_path):
    house = box((-4, -2, 0), (4, 2, 5))
    start_model = load_model(write_parts([("Haus", house)], tmp_path / "frei"))
    start_target = find_target(start_model, "Haus")
    start, _ = locations_and_targets(plan_rise(start_target).path)
    x, y = start[0, :2]
    wall = box((x - 1, y - 1, 0), (x + 1, y + 1, 5))
    model = load_model(write_parts([("Haus", house), ("Wand", wall)], tmp_path / "mit_wand"))
    target = find_target(model, "Haus")
    checked = plan_checked_rise(model, target)
    loc, _ = locations_and_targets(checked.rise.path)
    assert (loc[:, :2] > target.center[:2]).all()
    assert checked.report.ok and checked.report.min_distance_m >= 1.5
    assert any("northeast" in note for note in checked.rise.notes)
