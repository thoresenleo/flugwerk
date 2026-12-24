"""Tests für den Kamerapfad (T-010)."""

import math

import numpy as np
import pytest

from flugwerk.path import (
    PathError,
    build_path,
    catmull_rom,
    cumulative_length,
    ease_profile,
    locations_and_targets,
    pitch_deg,
    smootherstep,
    speeds_m_s,
    travel_kinks_deg,
    turn_rates_deg_s,
    view_directions,
)


def circle_points(radius=10.0, z=3.0, start_deg=0.0, sweep_deg=180.0, step_deg=30.0):
    n = round(sweep_deg / step_deg) + 1
    return [
        (radius * math.cos(a), radius * math.sin(a), z)
        for a in np.radians(np.linspace(start_deg, start_deg + sweep_deg, n))
    ]


# --- Kurve -------------------------------------------------------------------


def test_curve_passes_through_control_points():
    points = [(0, 0, 0), (4, 1, 0), (5, 6, 2), (10, 6, 2)]
    dense = catmull_rom(points, samples_per_segment=50)
    for p in points:
        assert np.linalg.norm(dense - p, axis=1).min() < 1e-9


def test_curve_has_no_kink_at_control_points():
    """C1: Richtung kurz vor und kurz nach jedem Kontrollpunkt ist (fast) gleich."""
    points = [(0, 0, 0), (1, 0, 0), (9, 1, 0), (10, 8, 0), (2, 9, 0)]  # sehr ungleiche Abstände
    dense = catmull_rom(points, samples_per_segment=400)
    steps = np.diff(dense, axis=0)
    steps /= np.linalg.norm(steps, axis=1, keepdims=True)
    angles = np.degrees(np.arccos(np.clip((steps[1:] * steps[:-1]).sum(axis=1), -1, 1)))
    assert angles.max() < 2.0  # bei 400 Abtastungen je Stück: kein Sprung


def test_centripetal_curve_makes_no_loop():
    """Bei einem kurzen und einem langen Stück macht die gleichförmige Variante (alpha 0)
    eine Schlaufe, die zentripetale nicht: Die x-Werte steigen überall."""
    points = [(0, 0, 0), (10, 0, 0), (10.5, 0.4, 0), (20, 0.5, 0)]
    centripetal = catmull_rom(points, samples_per_segment=300)
    assert (np.diff(centripetal[:, 0]) > -1e-9).all()


def test_closed_ring_ends_where_it_starts():
    points = circle_points(sweep_deg=330)
    dense = catmull_rom(points, closed=True)
    assert np.allclose(dense[0], dense[-1])
    radius = np.linalg.norm(dense[:, :2], axis=1)
    assert np.abs(radius - 10).max() < 0.05  # Kreis aus 12 Punkten: unter 0,5 % Abweichung


@pytest.mark.parametrize(
    ("points", "message"),
    [
        ([(0, 0, 0)], "at least 2"),
        ([(0, 0, 0), (0, 0, 0), (1, 0, 0)], "identical"),
        ([(0, 0, 0), (1, float("nan"), 0)], "invalid"),
        ([(0, 0), (1, 1)], "x, y, z"),
    ],
)
def test_bad_control_points(points, message):
    with pytest.raises(PathError, match=message):
        catmull_rom(points)


# --- Tempo -------------------------------------------------------------------


def test_smootherstep_ends():
    assert smootherstep(0.0) == 0.0
    assert smootherstep(1.0) == 1.0
    assert smootherstep(0.5) == 0.5


def test_ease_profile_starts_and_stops_softly():
    s = ease_profile(500, ease=0.2)
    assert s[0] == 0.0 and s[-1] == 1.0
    v = np.diff(s)
    assert (v > -1e-12).all()  # nie rückwärts
    assert v[0] < 0.01 * v.max() and v[-1] < 0.01 * v.max()  # steht fast am Anfang und Ende
    middle = v[120:380]  # 24 % … 76 % der Zeit: Reisetempo
    assert middle.std() / middle.mean() < 1e-6
    accel = np.diff(v)
    # kein Ruck: Die Beschleunigung springt nie, sie ändert sich von Bild zu Bild nur wenig.
    assert np.abs(np.diff(accel)).max() < 0.05 * np.abs(accel).max()


def test_ease_profile_rejects_nonsense():
    with pytest.raises(PathError):
        ease_profile(1)
    with pytest.raises(PathError):
        ease_profile(100, ease=0.7)


# --- ganzer Pfad -------------------------------------------------------------


def orbit(**kwargs):
    defaults = {"seconds": 20, "focal_length_mm": 28}
    return build_path(circle_points(), (0, 0, 1), **{**defaults, **kwargs})


def test_build_path_format():
    path = orbit()
    assert path["format"] == 1 and path["fps"] == 25 and path["frames"] == 500
    assert [c["frame"] for c in path["camera"]] == list(range(1, 501))
    assert path["camera"][0]["location"] == pytest.approx([10, 0, 3])
    assert path["camera"][-1]["location"] == pytest.approx([-10, 0, 3], abs=1e-4)


def test_path_has_no_kinks_and_constant_cruise_speed():
    path = orbit()
    # Halbkreis: ~0,45°/Bild Richtungswechsel. An den Kontrollpunkten springt die Krümmung
    # etwas (Catmull-Rom ist C1, nicht C2), ein Knick wären aber viele Grad auf einmal.
    assert travel_kinks_deg(path).max() < 1.5
    speed = speeds_m_s(path)
    middle = speed[150:350]
    assert middle.std() / middle.mean() < 0.01  # gleichmäßig nach Bogenlänge verteilt
    assert speed[0] < 0.02 * middle.mean()


def test_fixed_target_and_level_horizon():
    path = orbit()
    _, looks = locations_and_targets(path)
    assert np.allclose(looks, [0, 0, 1])
    assert (np.abs(pitch_deg(path)) < 80).all()


def test_turn_rate_for_half_orbit():
    """180° in 20 s mit 20 % Rampe: Reisetempo 180/20/(1-0,2) = 11,25 °/s."""
    rates = turn_rates_deg_s(orbit())
    assert rates.max() == pytest.approx(11.25, rel=0.02)


def test_look_point_jump_is_smoothed():
    """Wechselt der Blickpunkt zwischen zwei Kontrollpunkten auf ein anderes Ziel,
    dreht die Kamera trotzdem ruhig (Überblenden + Glättung)."""
    points = [(0, -20, 2), (0, -10, 2), (0, 0, 2), (0, 10, 2)]
    looks = [(0, 40, 0), (0, 40, 0), (25, 40, 0), (25, 40, 0)]  # Ziel springt 25 m zur Seite
    path = build_path(points, looks, seconds=12)
    rates = turn_rates_deg_s(path)
    assert rates.max() < 20  # Qualitätsregel: höchstens 20 °/s
    assert np.diff(rates).max() < 1.0  # Drehtempo ändert sich sanft
    assert np.isfinite(view_directions(path)).all()


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"focal_length_mm": 100}, "Focal length"),
        ({"focal_length_mm": 18}, "Focal length"),
        ({"seconds": 0}, "duration"),
        ({"seconds": 0.01}, "fewer than 2 frames"),
        ({"fps": 0}, "fps"),
    ],
)
def test_bad_path_settings(kwargs, message):
    with pytest.raises(PathError, match=message):
        orbit(**kwargs)


def test_look_points_must_match_control_points():
    with pytest.raises(PathError, match="per control point"):
        build_path(circle_points(), [(0, 0, 0), (1, 1, 1)], seconds=5)


def test_cumulative_length_of_square():
    square = np.array([(0, 0, 0), (1, 0, 0), (1, 1, 0)], dtype=float)
    assert list(cumulative_length(square)) == [0, 1, 2]


def test_path_is_written_as_json(tmp_path):
    import json

    from flugwerk.path import write_path_json
    from flugwerk.render import check_path

    target = write_path_json(tmp_path, orbit(seconds=4))
    assert json.loads(target.read_text(encoding="utf-8"))["frames"] == 100
    check_path(target)  # der Render-Worker würde ihn annehmen
