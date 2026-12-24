"""Tests für die Annäherung (T-021) auf kleinen, selbst gebauten Modellen."""

import numpy as np
import pytest
from scenes import box, write_parts

from flugwerk.analysis import Target, find_target, load_model
from flugwerk.camera import box_corners, project
from flugwerk.checks import plan_checked_approach
from flugwerk.path import locations_and_targets, speeds_m_s, turn_rates_deg_s
from flugwerk.shots import ApproachSettings, plan_approach


@pytest.mark.parametrize(("side", "axis", "other"), [("front", 1, 0), ("side", 0, 1)])
def test_straight_approach_on_requested_side(side, axis, other):
    target = Target("Haus", [], np.array([4.0, 0, 0]), np.array([14.0, 4, 3]))
    shot = plan_approach(
        target, ApproachSettings(seconds=8, fps=30, from_side=side, end_distance_m=12)
    )
    loc, look = locations_and_targets(shot.path)
    assert shot.path["frames"] == 240
    assert target.lo[axis] - loc[-1, axis] == pytest.approx(12)
    assert (np.diff(loc[:, axis]) >= 0).all() and loc[0, axis] < loc[-1, axis]
    np.testing.assert_allclose(loc[:, other], target.center[other])
    assert turn_rates_deg_s(shot.path).max() < 0.1
    speed = speeds_m_s(shot.path)
    np.testing.assert_allclose(speed[70:170], speed[120], atol=0.001)
    assert max(speed[0], speed[-1]) < speed[120] / 10
    xy, depth = project(loc, look, box_corners(target.lo, target.hi), 28.0)
    assert (depth > 0).all() and (np.abs(xy) < 1).all()


def test_small_end_distance_is_increased_to_fit_tall_target():
    target = Target("Turm", [], np.zeros(3), np.array([3.0, 4, 180]))
    shot = plan_approach(target, ApproachSettings(end_distance_m=0.5))
    loc, look = locations_and_targets(shot.path)
    assert shot.end_distance_m >= 1.5 and "End distance" in shot.notes[0]
    xy, depth = project(loc, look, box_corners(target.lo, target.hi), 28.0)
    assert (depth > 0).all() and (np.abs(xy) < 1).all()


def test_flat_small_target_still_keeps_eye_height():
    target = Target("Platte", [], np.zeros(3), np.array([0.3, 0.2, 0.0]))
    shot = plan_approach(target, ApproachSettings(end_distance_m=0.3))
    loc, _ = locations_and_targets(shot.path)
    assert loc[:, 2].min() >= 1.7
    assert shot.end_distance_m >= 1.5


@pytest.mark.parametrize("distance", [0.0, -2.0, float("nan"), float("inf")])
def test_invalid_end_distance_is_reported(distance):
    target = Target("Punkt", [], np.zeros(3), np.zeros(3))
    with pytest.raises(ValueError, match="end distance"):
        plan_approach(target, ApproachSettings(end_distance_m=distance))


def test_end_distance_too_large_for_blender_is_reported():
    target = Target("Punkt", [], np.zeros(3), np.zeros(3))
    with pytest.raises(ValueError, match="too far away"):
        plan_approach(target, ApproachSettings(end_distance_m=1e308))


# Wand bei y = -17: Der Start bleibt seit T-027 im Grundriss des Modells (1 m innerhalb des
# Rands, also bei y = -16, direkt an der Wand). Darum „zu nah“ statt „im Körper“.
@pytest.mark.parametrize(("wall_y", "problem"), [(-5, "unsichtbar"), (-17, "zu_nah")])
def test_auto_tries_opposite_side_when_front_is_blocked(tmp_path, wall_y, problem):
    model = load_model(write_parts([
        ("Ziel", box((-4, -2, 0), (4, 2, 3))),
        ("Wand", box((-10, wall_y, 0), (10, wall_y + 1, 6))),
    ], tmp_path / "wand"))  # fmt: skip
    target = find_target(model, "Ziel")
    front = plan_checked_approach(model, target, ApproachSettings(from_side="front"))
    assert not front.report.ok
    assert any(p.code == problem for p in front.report.problems)

    auto = plan_checked_approach(model, target)
    loc, _ = locations_and_targets(auto.approach.path)
    assert (loc[:, 1] > target.hi[1]).all()
    assert auto.report.ok and auto.report.visible_fraction == 1
    assert auto.report.min_distance_m >= 1.5
    assert any("opposite side" in note for note in auto.approach.notes)
