"""Tests für die Flugart Orbit (T-011) auf den drei Testszenen."""

import numpy as np
import pytest
from scenes import write_scene

from flugwerk.analysis import AnalysisError, find_target, ground_layers, load_model
from flugwerk.camera import box_corners, fov_deg, path_optics, project
from flugwerk.checks import frames_cut_off
from flugwerk.path import locations_and_targets, pitch_deg, travel_kinks_deg, turn_rates_deg_s
from flugwerk.shots import (
    MAX_TURN_DEG_S,
    TURN_WARN_DEG_S,
    OrbitSettings,
    look_point,
    plan_orbit,
)

SCENE_TARGETS = [
    ("haus_mit_baum", "Haus"),
    ("haus_mit_baum", None),
    ("enge_gasse", "Brunnen"),
    ("enge_gasse", None),
    ("offenes_feld", "Skulptur"),
    ("offenes_feld", None),
]


@pytest.fixture(scope="module")
def models(tmp_path_factory):
    root = tmp_path_factory.mktemp("szenen")
    return {name: load_model(write_scene(name, root / name)) for name in
            ("haus_mit_baum", "enge_gasse", "offenes_feld")}  # fmt: skip


def frame_coords(orbit, target):
    loc, look = locations_and_targets(orbit.path)
    focal, shift = path_optics(orbit.path)  # auf Augenhöhe mit shift_y (T-055)
    return project(loc, look, box_corners(target.lo, target.hi), focal, shift)


@pytest.mark.parametrize(("scene", "ziel"), SCENE_TARGETS)
def test_target_always_fully_in_frame(models, scene, ziel):
    target = find_target(models[scene], ziel)
    orbit = plan_orbit(target)
    xy, depth = frame_coords(orbit, target)
    assert (depth > 0).all()  # Ziel immer vor der Kamera
    assert np.nanmax(np.abs(xy)) <= 1.0  # alle 8 Ecken der Ziel-Box in jedem Bild


@pytest.mark.parametrize(("scene", "ziel"), SCENE_TARGETS)
def test_orbit_follows_quality_rules(models, scene, ziel):
    orbit = plan_orbit(find_target(models[scene], ziel))
    assert turn_rates_deg_s(orbit.path).max() <= MAX_TURN_DEG_S + 0.1
    assert travel_kinks_deg(orbit.path).max() < 1.5
    assert (np.abs(pitch_deg(orbit.path)) < 80).all()


def test_target_fills_about_60_percent(models):
    target = find_target(models["haus_mit_baum"], "Haus")
    orbit = plan_orbit(target)
    xy, _ = frame_coords(orbit, target)
    width = xy[:, :, 0].max(axis=1) - xy[:, :, 0].min(axis=1)  # Anteil an 2 (= ganze Breite)
    assert 0.35 <= (width / 2).min() and (width / 2).max() <= 0.75


def test_distance_example_from_docstring(models):
    """Haus 10 x 8 m bei 28 mm: Formel 16,6 m, nach der Perspektiv-Prüfung ~21 m (shots.py)."""
    from flugwerk.shots import auto_distance

    target = find_target(models["haus_mit_baum"], "Haus")
    assert auto_distance(target, OrbitSettings()) == pytest.approx(16.6, abs=0.1)
    orbit = plan_orbit(target)
    loc, look = locations_and_targets(orbit.path)
    distance = np.linalg.norm(loc[0] - look[0])
    assert distance == pytest.approx(16.6 * 1.05**5, abs=0.1)  # fünfmal 5 % zurück
    assert np.degrees(np.arcsin((loc[0, 2] - look[0, 2]) / distance)) == pytest.approx(20)


def test_sweep_is_reduced_when_too_fast(models):
    target = find_target(models["offenes_feld"], "Skulptur")
    orbit = plan_orbit(target, OrbitSettings(seconds=10, sweep_deg=360))
    # Ruhige Grenze 7,8 °/s (T-055) in 10 s mit je 1 s Rampe (9,1 s volle Fahrt): 70°
    assert orbit.settings.sweep_deg == 70
    assert "reduced" in orbit.notes[0]
    assert turn_rates_deg_s(orbit.path).max() <= TURN_WARN_DEG_S


def test_full_circle_returns_to_start(models):
    target = find_target(models["offenes_feld"], "Skulptur")
    orbit = plan_orbit(target, OrbitSettings(seconds=60, sweep_deg=360))  # 6 °/s: ruhig genug
    loc, _ = locations_and_targets(orbit.path)
    assert np.allclose(loc[0], loc[-1], atol=1e-3)
    radius = np.linalg.norm(loc[:, :2] - orbit.center[:2], axis=1)
    assert np.abs(radius - orbit.radius_m).max() < 0.005 * orbit.radius_m


def test_camera_never_below_eye_height(models):
    target = find_target(models["enge_gasse"], "Brunnen")
    orbit = plan_orbit(target)
    loc, _ = locations_and_targets(orbit.path)
    assert loc[:, 2].min() >= 1.7 - 1e-6


def test_ground_is_left_out_of_default_target(models):
    model = models["haus_mit_baum"]
    assert [model.layers[i]["path"] for i in ground_layers(model)] == ["Boden"]
    target = find_target(model, None)
    assert list(target.lo) == [-5, -4, 0] and list(target.hi) == [11.5, 7.5, 8]


def test_target_by_parent_layer_and_case(models):
    target = find_target(models["haus_mit_baum"], "haus")  # Groß/klein egal, mit Unterebenen
    assert list(target.hi) == [5, 4, 8]
    assert find_target(models["haus_mit_baum"], "Haus::Dach").lo[2] == 6


def test_unknown_target_lists_layers(models):
    with pytest.raises(AnalysisError, match="'Kirche' not found.*Haus::Wand"):
        find_target(models["haus_mit_baum"], "Kirche")


def test_load_model_without_prepare(tmp_path):
    with pytest.raises(AnalysisError, match="[Pp]repar"):
        load_model(tmp_path)


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        (OrbitSettings(sweep_deg=0), "turn angle"),
        (OrbitSettings(elevation_deg=80), "pitch"),
        (OrbitSettings(fill=0), "fill"),
    ],
)
def test_bad_orbit_settings(models, settings, message):
    with pytest.raises(ValueError, match=message):
        plan_orbit(find_target(models["offenes_feld"], None), settings)


def test_fov_at_28mm():
    horizontal, vertical = fov_deg(28)
    assert horizontal == pytest.approx(65.5, abs=0.1)
    assert vertical == pytest.approx(39.7, abs=0.1)


def test_target_name_includes_sublayers_of_named_layer():
    """Ziel 'Fenster' findet 'Haus::Fenster' samt 'Haus::Fenster::Rahmen'."""
    import numpy as np

    from flugwerk.analysis import Model, find_target

    v = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1], [2, 0, 0], [0, 2, 0]], float)
    layers = [
        {"name": "Fenster", "path": "Haus::Fenster"},
        {"name": "Rahmen", "path": "Haus::Fenster::Rahmen"},
        {"name": "Fensterbank", "path": "Haus::Fensterbank"},
    ]
    model = Model(v, np.array([[0, 1, 2], [3, 4, 5], [0, 1, 3]]), np.array([0, 1, 2]), layers,
                  v.min(0), v.max(0))  # fmt: skip
    assert find_target(model, "Fenster").layer_indices == [0, 1]
    assert find_target(model, "haus::fenster").layer_indices == [0, 1]
    assert find_target(model, "Haus").layer_indices == [0, 1, 2]


def test_fixed_values_move_back_until_target_fits(tmp_path):
    """Korrekturen geben Radius und Höhe fest vor. Sind sie zu knapp, rückt die Kamera zurück."""
    import math

    model = load_model(write_scene("haus_mit_baum", tmp_path))
    target = find_target(model, "Haus")
    orbit = plan_orbit(target, OrbitSettings(radius_m=6.0, height_m=12.0))
    assert orbit.radius_m > 6.0 and "increased" in orbit.notes[-1]
    look = look_point(target)
    before = math.atan2(12.0 - look[2], 6.0)
    assert math.atan2(orbit.height_m - look[2], orbit.radius_m) == pytest.approx(before)
    assert frames_cut_off(orbit.path, target) == []


def test_clockwise_orbit_turns_the_other_way():
    """T-030: Flugplan-Feld direction = "cw". Von oben gesehen dreht sich die Kamera im
    Uhrzeigersinn, also wird der Winkel um das Ziel kleiner. Auch beim ganzen Ring."""
    from flugwerk.analysis import Target

    target = Target("Haus", [0], np.array([-5.0, -4, 0]), np.array([5.0, 4, 8]))
    for sweep in (90.0, 360.0):
        turns = []
        for clockwise in (False, True):
            orbit = plan_orbit(target, OrbitSettings(sweep_deg=sweep, clockwise=clockwise))
            loc = np.array([c["location"] for c in orbit.path["camera"]])
            angle = np.unwrap(np.arctan2(loc[:, 1], loc[:, 0]))
            turns.append(np.degrees(angle[len(angle) // 4] - angle[0]))
        assert turns[0] > 5 and turns[1] < -5
