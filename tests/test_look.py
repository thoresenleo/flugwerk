"""Tests für den realistischen Look im Kern (T-050 bis T-052): Sonne, look.json, Overrides."""

from __future__ import annotations

import json

import pytest

from flugwerk import look
from flugwerk.render import RenderError, check_stills


def view(direction: tuple[float, float]) -> tuple[list[float], list[float]]:
    """Kamera im Ursprung, die in die Richtung (x, y) schaut."""
    return ([0.0, 0.0, 2.0], [direction[0] * 10, direction[1] * 10, 2.0])


def layers_json() -> dict:
    box = {"min": [-50.0, -40.0, 0.0], "max": [50.0, 40.0, 12.0]}
    return {
        "format": 1,
        "bbox": box,
        "layers": [
            {"path": "Gelände", "bbox": {"min": [-50.0, -40.0, 0.0], "max": [50.0, 40.0, 0.5]}},
            {"path": "Dach", "bbox": {"min": [-10.0, -10.0, 10.0], "max": [10.0, 10.0, 12.0]}},
            {"path": "Glas", "bbox": {"min": [-10.0, -10.0, 0.0], "max": [10.0, 10.0, 10.0]}},
            {"path": "Kiste", "bbox": {"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 1.0]}},
        ],
        "materials": [{"name": "Seepark Wasser"}, {"name": "Irgendwas"}],
    }


# --- Sonne (T-051) ----------------------------------------------------------


def test_sun_is_behind_camera_on_the_southern_side():
    # Blick nach Norden: hinter der Kamera ist Süden (270°), ±45° -> 225° oder 315°.
    sun = look.choose_sun([view((0, 1))])
    assert sun["azimuth_deg"] in (225.0, 315.0)
    assert sun["elevation_deg"] == look.SUN_ELEVATION_DEG["day"]


def test_sun_looking_south_picks_side_closer_to_south():
    # Blick nach Süden: hinter der Kamera ist Norden (90°). 45° und 135° sind gleich weit
    # von Süden entfernt; es zählt, dass das Ergebnis 45° neben "hinter der Kamera" liegt.
    sun = look.choose_sun([view((0, -1))])
    assert sun["azimuth_deg"] in (45.0, 135.0)


def test_sun_looking_east_comes_from_southwest():
    # Blick nach Osten: hinter der Kamera ist Westen (180°); 225° (Südwest) liegt näher an Süden.
    assert look.choose_sun([view((1, 0))])["azimuth_deg"] == 225.0


def test_sun_is_never_in_front_of_camera():
    for angle in range(0, 360, 15):
        import math

        d = (math.cos(math.radians(angle)), math.sin(math.radians(angle)))
        sun = look.choose_sun([view(d)])
        sun_dir = math.radians(sun["azimuth_deg"])
        # Skalarprodukt Blick·Sonne < 0: Sonne steht hinter der Kamera
        assert d[0] * math.cos(sun_dir) + d[1] * math.sin(sun_dir) < -0.6


def test_orbit_views_average_out_then_middle_view_counts():
    # Ganze Runde: alle Richtungen heben sich auf, dann zählt der Blick in der Mitte des Flugs.
    views = [view(d) for d in ((1, 0), (0, 1), (-1, 0), (0, -1))]
    assert list(look.mean_view_direction(views)) == pytest.approx([-1.0, 0.0])


def test_evening_sun_is_low():
    assert look.choose_sun([view((0, 1))], "evening")["elevation_deg"] == 7.0


def test_unknown_mood_and_no_views():
    with pytest.raises(look.LookError, match="mood"):
        look.choose_sun([view((0, 1))], "nacht")
    with pytest.raises(look.LookError, match="No camera"):
        look.choose_sun([])


def test_vertical_view_falls_back_to_north():
    assert list(look.mean_view_direction([([0, 0, 50], [0, 0, 0])])) == [0.0, 1.0]


# --- look.json (T-050, T-052) ------------------------------------------------


def test_build_look_groups_materials_layers_and_ground():
    data = look.build_look(layers_json(), [view((0, 1))], look="realistic")
    assert data["materials"] == {"Seepark Wasser": "wasser"}
    assert "Dach" not in data["layers"]  # Dächer haben keine eigene Gruppe (materials.py)
    assert data["layers"]["Glas"] == "glas"
    assert "Kiste" not in data["layers"]
    assert data["ground_layers"] == ["Gelände"]
    assert data["overrides"] is False


def test_model_without_ground_has_no_ground_layers():
    data = layers_json()
    data["layers"] = [entry for entry in data["layers"] if entry["path"] != "Gelände"]
    assert look.build_look(data, [view((0, 1))], look="realistic")["ground_layers"] == []


def test_layers_json_without_sizes_has_no_ground():
    data = {"format": 1, "layers": [{"path": "Glas"}]}
    assert look.ground_layer_paths(data) == []


def test_overrides_change_groups_sun_and_exposure():
    overrides = {
        "materials": {"Irgendwas": "holz", "Seepark Wasser": None},
        "layers": {"Kiste": "metall"},
        "sun": {"azimuth_deg": -90, "elevation_deg": 30},
        "exposure": 0.5,
        "mood": "evening",
    }
    data = look.build_look(layers_json(), [view((0, 1))], look="realistic", overrides=overrides)
    assert data["materials"] == {"Irgendwas": "holz"}
    assert data["layers"]["Kiste"] == "metall"
    assert data["sun"]["azimuth_deg"] == 270.0
    assert data["sun"]["elevation_deg"] == 30.0  # sun gewinnt gegen die Höhe der Stimmung
    assert data["exposure"] == 0.5
    assert data["mood"] == "evening"
    assert data["overrides"] is True


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"farbe": 1}, "unknown entry"),
        ({"layers": {"Dach": "gold"}}, "Allowed groups"),
        ({"layers": ["Dach"]}, "must be an object"),
        ({"sun": {"elevation_deg": 0}}, "sun.elevation_deg"),
        ({"sun": {"azimuth_deg": True}}, "sun.azimuth_deg"),
        ({"sun": 200}, "must be an object"),
        ({"exposure": 9}, "exposure"),
        ({"exposure": "hell"}, "exposure"),
        ({"mood": "nacht"}, "mood"),
    ],
)
def test_bad_overrides_give_german_errors(overrides, message):
    with pytest.raises(look.LookError, match=message):
        look.build_look(layers_json(), [view((0, 1))], look="realistic", overrides=overrides)


def test_write_look_json_reads_overrides_file(tmp_path):
    (tmp_path / "layers.json").write_text(json.dumps(layers_json()), encoding="utf-8")
    (tmp_path / look.OVERRIDES_JSON).write_text('{"exposure": -1}', encoding="utf-8")
    (tmp_path / look.LOOK_JSON).write_text("alt", encoding="utf-8")
    data = look.write_look_json(tmp_path, [view((0, 1))], look="realistic")
    assert data["exposure"] == -1.0
    assert json.loads((tmp_path / look.LOOK_JSON).read_text(encoding="utf-8")) == data
    assert (tmp_path / look.OVERRIDES_JSON).read_text(encoding="utf-8") == '{"exposure": -1}'


def test_write_look_json_errors(tmp_path):
    with pytest.raises(look.LookError, match="Prepare the model first"):
        look.write_look_json(tmp_path, [view((0, 1))], look="realistic")
    (tmp_path / "layers.json").write_text(json.dumps(layers_json()), encoding="utf-8")
    (tmp_path / look.OVERRIDES_JSON).write_text("{kaputt", encoding="utf-8")
    with pytest.raises(look.LookError, match="not valid JSON"):
        look.write_look_json(tmp_path, [view((0, 1))], look="realistic")


# --- stills.json --------------------------------------------------------------


def write_stills(tmp_path, stills) -> object:
    path = tmp_path / "stills.json"
    path.write_text(json.dumps({"stills": stills}), encoding="utf-8")
    return path


def test_check_stills_accepts_good_cameras(tmp_path):
    stills = [
        {"name": "luft", "location": [0, -80, 40], "look_at": [0, 0, 5]},
        {"name": "detail", "location": [0, -20, 2], "look_at": [0, 0, 4], "lens": 60,
         "shift_y": 0.1},
    ]  # fmt: skip
    assert check_stills(write_stills(tmp_path, stills))["stills"] == stills


@pytest.mark.parametrize(
    ("stills", "message"),
    [
        ([], "at least one camera"),
        ([{"name": "a b", "location": [0, 0, 0], "look_at": [1, 0, 0]}], "file name"),
        ([{"name": "a", "location": [0, 0, 0], "look_at": [1, 0, 0]}] * 2, "twice"),
        ([{"name": "a", "location": [0, 0], "look_at": [1, 0, 0]}], "3 numbers"),
        ([{"name": "a", "location": [0, 0, 0], "look_at": [0, 0, 0]}], "same"),
        ([{"name": "a", "location": [0, 0, 0], "look_at": [1, 0, 0], "lens": 1}], "focal length"),
        ([{"name": "a", "location": [0, 0, 0], "look_at": [1, 0, 0], "shift_y": 2}], "shift_y"),
    ],
)
def test_check_stills_rejects_bad_cameras(tmp_path, stills, message):
    with pytest.raises(RenderError, match=message):
        check_stills(write_stills(tmp_path, stills))


def test_check_stills_missing_file(tmp_path):
    with pytest.raises(RenderError, match="is missing"):
        check_stills(tmp_path / "stills.json")
