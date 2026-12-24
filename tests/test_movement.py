"""Ruhigere Bewegung (T-055): Rampen, Stillstand, Augenhöhe mit shift_y, slide, detail, Film."""

import json

import numpy as np
import pytest
from scenes import box, plate, write_parts

from flugwerk.analysis import Target, find_target, load_model
from flugwerk.camera import half_fov_tan, path_optics, project
from flugwerk.cli import main
from flugwerk.film import FILM, building_layers, plan_film
from flugwerk.flight import plan_flight
from flugwerk.path import (
    EASE_FRACTION,
    build_path,
    locations_and_targets,
    pitch_deg,
    ramp_fraction,
    speeds_m_s,
    turn_rates_deg_s,
    write_path_json,
)
from flugwerk.render import check_path
from flugwerk.schema import FlightPlanError, validate_flight_plan
from flugwerk.shots import (
    CALM_TURN_DEG_S,
    DETAIL_PUSH_SHARE,
    DETAIL_SPEED_M_S,
    EYE_SPEED_MAX_M_S,
    DetailSettings,
    OrbitSettings,
    SlideSettings,
    level_camera,
    plan_detail,
    plan_orbit,
    plan_slide,
)


def _target(lo=(-10, -5, 0), hi=(10, 5, 8)) -> Target:
    return Target("Haus", [0], np.array(lo, float), np.array(hi, float))


@pytest.fixture(scope="module")
def model(tmp_path_factory):
    folder = tmp_path_factory.mktemp("bewegung")
    parts = [
        ("Gelaende", plate(-80, -80, 80, 80, 0)),
        ("Haus", box((-10, -5, 0), (10, 5, 8))),
        ("Cafe", box((40, -3, 0), (46, 3, 4))),
        ("Weg", box((-30, -30, 0), (30, -28, 0.1))),  # flach: kein Filmziel
    ]
    return load_model(write_parts(parts, folder / "szene"))


# --- Rampen und Stillstand --------------------------------------------------------------


def test_ramp_is_about_one_second():
    assert ramp_fraction(10, 1.0) == pytest.approx(0.1)  # 1 s von 10 s
    assert ramp_fraction(2, 1.0) == pytest.approx(EASE_FRACTION)  # nie mehr als 20 %
    assert ramp_fraction(10, 0) == 0  # am Schnitt im Film: ohne Rampe


def test_hold_frames_stand_still_at_the_end():
    path = build_path([(0, -20, 2), (10, -20, 2)], (5, 0, 2), seconds=4, fps=25, hold_frames=25)
    loc, _ = locations_and_targets(path)
    assert path["frames"] == 100
    assert np.allclose(loc[-25:], loc[-1])  # die letzte Sekunde steht still
    assert not np.allclose(loc[-27], loc[-1])  # davor fährt sie noch


# --- Augenhöhe: waagrecht mit shift_y ---------------------------------------------------


def test_eye_level_camera_looking_up_is_levelled():
    target = _target()
    path = build_path([(-5, -30, 1.7), (5, -30, 1.7)], (0, 0, 4), seconds=8)
    level = level_camera(path, target)
    assert 0 < level["shift_y"] <= 0.3
    assert np.abs(pitch_deg(level)).max() < 0.5  # waagrecht: keine stürzenden Linien
    # Der Blickpunkt erscheint auf derselben Bildhöhe wie vorher (Ausschnitt verschoben).
    loc, look = locations_and_targets(path)
    before, _ = project(loc, look, np.array([[0, 0, 4.0]]), path["focal_length_mm"])
    lev_loc, lev_look = locations_and_targets(level)
    after, _ = project(lev_loc, lev_look, np.array([[0, 0, 4.0]]), level["focal_length_mm"],
                    shift_y=level["shift_y"])  # fmt: skip
    assert np.allclose(before[..., 1], after[..., 1], atol=0.02)


def test_camera_looking_down_or_high_up_is_unchanged():
    target = _target()
    down = build_path([(-5, -30, 1.7), (5, -30, 1.7)], (0, 0, 0.5), seconds=8)
    high = build_path([(-5, -30, 20), (5, -30, 20)], (0, 0, 4), seconds=8)
    assert level_camera(down, target) is down
    assert level_camera(high, target) is high


# --- Orbit: ruhiger Standard ------------------------------------------------------------


def test_orbit_default_turns_calmly():
    orbit = plan_orbit(_target(), OrbitSettings(seconds=20))
    assert np.abs(turn_rates_deg_s(orbit.path)).max() <= CALM_TURN_DEG_S + 0.3


def test_fast_orbit_wish_is_reduced_with_note():
    orbit = plan_orbit(_target(), OrbitSettings(seconds=10, sweep_deg=180))
    assert np.abs(turn_rates_deg_s(orbit.path)).max() < 8
    assert orbit.notes


# --- slide und detail -------------------------------------------------------------------


def test_slide_keeps_the_view_direction_and_walks_slowly():
    slide = plan_slide(_target(), SlideSettings(seconds=7))
    assert np.abs(turn_rates_deg_s(slide.path)).max() < 0.1  # Blick parallel, keine Drehung
    assert speeds_m_s(slide.path).max() <= EYE_SPEED_MAX_M_S
    loc, look = locations_and_targets(slide.path)
    assert np.allclose(loc[:, 2], 1.7)  # Augenhöhe über dem Fuß des Ziels
    # Die Zielmitte bleibt im Bild (mit Rand).
    focal, shift = path_optics(slide.path)
    xy, depth = project(loc, look, np.array([[0, 0, 4.0]]), focal, shift_y=shift)
    assert (np.abs(xy) < 0.92).all() and (depth > 0).all()


def test_slide_direction_left_is_mirrored():
    right = plan_slide(_target(), SlideSettings(seconds=7, from_deg=270))
    left = plan_slide(_target(), SlideSettings(seconds=7, from_deg=270, to_right=False))
    r, _ = locations_and_targets(right.path)
    lft, _ = locations_and_targets(left.path)
    assert r[-1, 0] > r[0, 0] and lft[-1, 0] < lft[0, 0]  # von Süden: rechts = Osten (+X)


def test_detail_push_is_slow_and_short():
    focus = np.array([0.0, -5.0, 2.5])
    detail = plan_detail(_target(), focus, DetailSettings(seconds=6, from_deg=270))
    tan_x, _ = half_fov_tan(70)
    distance = detail.frame_width_m / (2 * tan_x)
    loc, _ = locations_and_targets(detail.path)
    assert detail.path["focal_length_mm"] == 70
    assert np.linalg.norm(loc[-1] - loc[0]) <= DETAIL_PUSH_SHARE * distance + 1e-6
    assert speeds_m_s(detail.path).max() <= DETAIL_SPEED_M_S * 1.5  # Spitze mit Rampen


def test_detail_lens_must_be_long():
    with pytest.raises(ValueError, match="Focal length"):
        plan_detail(_target(), np.zeros(3), DetailSettings(focal_length_mm=28))


# --- Schema und Film-Plan ---------------------------------------------------------------


def _plan(*shots, transition="cut"):
    return validate_flight_plan(
        json.dumps({"version": 1, "transition": transition, "shots": list(shots)}),
        layer_paths=["Gelaende", "Haus", "Cafe", "Weg"],
    )


def test_hold_longer_than_half_the_shot_is_rejected():
    with pytest.raises(FlightPlanError, match="hold_s"):
        _plan({"type": "orbit", "target": {"layer": "Haus"}, "duration_s": 6, "hold_s": 4})


def test_detail_in_a_cut_film_keeps_its_own_lens(model, tmp_path):
    flight = plan_flight(
        model,
        _plan(
            {"type": "orbit", "target": {"layer": "Haus"}, "duration_s": 6, "height": "bird"},
            {"type": "detail", "target": {"layer": "Haus"}, "duration_s": 5},
            {"type": "slide", "target": {"layer": "Cafe"}, "duration_s": 6},
        ),
    )
    assert flight.report.ok
    focal, _ = path_optics(flight.path)
    first, second = flight.path["cuts"]
    assert set(focal[: first - 1]) == {28} and set(focal[first - 1 : second - 1]) == {70}
    check_path(write_path_json(tmp_path, flight.path))  # Blender nimmt lens je Bild an


def test_building_layers_skip_ground_and_flat_layers(model):
    layers = building_layers(model)
    assert layers[0] == "Haus" and "Cafe" in layers
    assert "Gelaende" not in layers and "Weg" not in layers


def test_film_template_alternates_shots_and_cuts(model):
    film = plan_film(model)
    types = [shot["type"] for shot in film.plan["shots"]]
    assert types == [part.shot["type"] for part in FILM]
    assert all(a != b for a, b in zip(types, types[1:], strict=False))  # nie zweimal dieselbe
    assert film.plan["transition"] == "cut" and len(film.flight.path["cuts"]) == len(FILM) - 1
    assert film.plan["shots"][-1]["hold_s"] == 2
    assert film.flight.report.ok
    second = {s["target"]["layer"] for s, p in zip(film.plan["shots"], FILM, strict=True)
              if p.target == "second"}  # fmt: skip
    assert second == {"Cafe"}  # das Café liegt außerhalb des Hauses: zweites Ziel


def test_film_without_buildings_explains_what_to_do(tmp_path):
    flat = load_model(write_parts([("Gelaende", plate(-50, -50, 50, 50, 0))], tmp_path / "f"))
    with pytest.raises(ValueError, match="--main"):
        plan_film(flat)


def test_cli_film_checks_stage_before_work():
    assert main(["film", "gibt-es-nicht.3dm", "--stage", "schnell"]) == 2


def test_find_target_still_works_for_film_layers(model):
    assert find_target(model, "Cafe").size[2] == pytest.approx(4)


def test_chosen_direction_stays_fixed(model):
    """'von Süden' gilt: Die Prüfung dreht dann nicht auf eine andere Seite."""
    from flugwerk.directions import with_direction

    target = find_target(model, "Haus")
    chosen = with_direction(OrbitSettings(), "s", model, target)
    assert chosen.start_fixed and chosen.start_deg == 270
    assert not OrbitSettings().start_fixed


def test_draft_stage_is_known_and_estimated_fast():
    from flugwerk.render import SECONDS_PER_FRAME, STAGES, estimate_text

    assert "draft" in STAGES
    assert SECONDS_PER_FRAME["draft"] < SECONDS_PER_FRAME["standard"] / 2
    assert estimate_text(1025, "draft") == "about 21 minutes"  # 41-s-Film


def test_draft_quality_is_a_valid_plan_value():
    plan = validate_flight_plan(
        json.dumps(
            {
                "version": 1,
                "output": {"quality": "draft"},
                "shots": [{"type": "orbit", "target": {"model": True}, "duration_s": 6}],
            }
        ),
        layer_paths=[],
    )
    assert plan.output.quality == "draft"
