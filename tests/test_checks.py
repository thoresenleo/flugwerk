"""Tests für Prüfungen und Auto-Korrektur (T-012)."""

import json

import numpy as np
import pytest
from scenes import box, cube_sides, quad, write_parts, write_scene

from flugwerk.analysis import find_target, load_model
from flugwerk.checks import (
    MIN_DISTANCE_M,
    CheckReport,
    _better,
    camera_distances,
    check_flight,
    exposed_share,
    frames_cut_off,
    inside_closed_body,
    plan_checked_orbit,
    point_triangle_distance,
    segment_hits,
    target_samples,
    visibility,
    visible_fraction,
    weld_points,
    write_warnings_json,
)
from flugwerk.path import build_path, locations_and_targets
from flugwerk.shots import OrbitSettings, plan_orbit

TRI = np.array([[[0, 0, 0], [4, 0, 0], [0, 4, 0]]], dtype=float)


@pytest.fixture(scope="module")
def models(tmp_path_factory):
    root = tmp_path_factory.mktemp("szenen")
    return {name: load_model(write_scene(name, root / name)) for name in
            ("haus_mit_baum", "enge_gasse", "offenes_feld", "skulptur_im_block",
             "skulptur_im_wuerfel")}  # fmt: skip


# --- Geometrie ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("point", "expected"),
    [
        ((1, 1, 3), 3.0),  # über der Fläche: Abstand zur Ebene
        ((1, 1, -2), 2.0),  # darunter
        ((-3, 0, 0), 3.0),  # neben der Ecke
        ((2, -1, 0), 1.0),  # neben einer Kante
        ((3, 3, 0), np.sqrt(2)),  # neben der schrägen Kante
    ],
)
def test_point_triangle_distance(point, expected):
    assert point_triangle_distance(np.array(point, float), TRI)[0] == pytest.approx(expected)


def test_segment_hits():
    assert segment_hits(np.array([1.0, 1, 5]), np.array([1.0, 1, -5]), TRI)  # mitten durch
    assert not segment_hits(np.array([5.0, 5, 5]), np.array([5.0, 5, -5]), TRI)  # daneben
    assert not segment_hits(np.array([1.0, 1, 5]), np.array([1.0, 1, 1]), TRI)  # endet davor
    assert not segment_hits(np.array([1.0, 1, 5]), np.array([1.0, 1, 1]), TRI[:0])  # nichts da


# --- Prüfungen ---------------------------------------------------------------


def test_normal_orbit_passes_without_correction(models):
    model = models["haus_mit_baum"]
    checked = plan_checked_orbit(model, find_target(model, "Haus"))
    # Der Standard-Orbit dreht ruhig (5 °/s, T-055): keine Warnung mehr.
    assert checked.report.ok
    assert checked.report.problems == []
    assert checked.report.max_turn_deg_s < 5.3
    assert checked.rounds == 0 and checked.corrections == []
    assert checked.report.min_distance_m >= MIN_DISTANCE_M


def test_flight_through_wall_is_detected(models):
    """Ein Flug quer durch das Haus: zu nah, mit Bildnummern in der Meldung."""
    model = models["haus_mit_baum"]
    path = build_path([(-15, 0, 3), (15, 0, 3)], (0, 20, 3), seconds=4)
    report = check_flight(path, model, find_target(model, "Baum"))
    assert not report.ok
    problems = {p.code: p for p in report.problems}
    assert problems["zu_nah"].blocking and problems["im_koerper"].blocking
    assert "frames 33–37, 64–68" in problems["zu_nah"].message  # an den Wänden
    assert "'Haus::Wand'" in problems["im_koerper"].message  # mitten im Haus, weit von Wänden
    assert report.min_distance_m == 0.0


def test_close_pass_between_frames_is_found(models):
    """Codex-Fund: Schnell über den Dachfirst, der First liegt genau zwischen zwei Bildern.
    An den Bildern selbst ist die Kamera 1,57 m weg (erlaubt), dazwischen nur 1,40 m."""
    model = models["haus_mit_baum"]
    height = 8 + 1.40  # 1,40 m über dem First
    ys = np.arange(-7.7, 7.71, 1.4)  # Schritt 1,4 m, ein Bild bei -0,7 und eines bei +0,7
    path = {"format": 1, "fps": 25, "frames": len(ys), "focal_length_mm": 28, "camera": [
        {"frame": i + 1, "location": [0, float(y), height], "look_at": [30, float(y), 0]}
        for i, y in enumerate(ys)]}  # fmt: skip
    d = camera_distances(path, model, MIN_DISTANCE_M)
    assert d.min() == pytest.approx(1.40, abs=0.03)
    assert d[np.argmin(np.abs(ys - 0.7))] < MIN_DISTANCE_M  # gehört zu einem der Nachbarbilder


def test_distances_between_limit_and_double_are_real(models):
    """Zwischen 1,5 und 3 m wird echt gemessen, nicht pauschal 3 m gemeldet."""
    model = models["offenes_feld"]
    path = build_path([(10, 0, 2.2), (10, 5, 2.2)], (0, 0, 2), seconds=2)
    assert np.allclose(camera_distances(path, model, limit=1.5), 2.2, atol=1e-4)


def test_inside_closed_body(models):
    model = models["skulptur_im_block"]
    points = np.array([[10.0, 10, 5], [50, 50, 5], [0, 0, 2], [10, 10, 25]])
    assert inside_closed_body(points, model) == ["Beton", None, "Beton", None]
    # Unter einer offenen Fläche (Dachfläche, Bodenplatte) ist man nicht "innen":
    house = models["haus_mit_baum"]
    assert inside_closed_body(np.array([[0.0, 0, 7], [0, 0, -1], [0, 0, 3]]), house) == [
        None, None, "Haus::Wand"]  # fmt: skip


def test_orbit_inside_block_is_refused(models):
    """Codex-Fund: Skulptur im geschlossenen Betonblock. Früher ok=True (jede Wand weit weg)."""
    model = models["skulptur_im_block"]
    target = find_target(model, "Skulptur")
    first = check_flight(plan_orbit(target).path, model, target)
    assert "im_koerper" in [p.code for p in first.problems]
    checked = plan_checked_orbit(model, target)
    assert not checked.report.ok  # außerhalb des Blocks sieht man die Skulptur nie
    codes = [p.code for p in checked.report.problems]
    assert "unsichtbar" in codes and "im_koerper" not in codes
    assert any("raised" in c for c in checked.corrections)


def test_cut_off_target_is_reported(models):
    model = models["haus_mit_baum"]
    target = find_target(model, "Haus")
    close = build_path([(-9, -9, 3), (9, -9, 3)], target.center, seconds=4)  # zu nah dran
    assert len(frames_cut_off(close, target)) > 50
    report = check_flight(close, model, target)
    assert "angeschnitten" in [p.code for p in report.problems]
    assert frames_cut_off(plan_orbit(target).path, target) == []


def test_fast_flight_cannot_jump_through_thin_wall(models):
    """Zwei Bilder 30 m auseinander, dazwischen die 0 m dicke Bodenplatte: Ein Punkt pro Bild
    würde nichts merken (beide 5 m weg), die Zwischenpunkte schon."""
    model = models["offenes_feld"]
    path = {
        "format": 1, "fps": 25, "frames": 2, "focal_length_mm": 28,
        "camera": [
            {"frame": 1, "location": [50, 0, 5], "look_at": [0, 0, 0]},
            {"frame": 2, "location": [50, 30, -5], "look_at": [0, 0, 0]},
        ],
    }  # fmt: skip
    d = camera_distances(path, model, limit=MIN_DISTANCE_M)
    assert d.min() < MIN_DISTANCE_M


def test_each_frame_distance_is_correct(models):
    model = models["offenes_feld"]
    path = build_path([(10, 0, 0.5), (10, 5, 0.5)], (0, 0, 2), seconds=2)
    d = camera_distances(path, model, limit=1.5)
    assert np.allclose(d, 0.5, atol=1e-4)  # 0,5 m über dem Boden


def test_enge_gasse_is_corrected_or_refused_never_silent(models):
    """Akzeptanz T-012: Der Orbit um den Brunnen würde durch die Häuser fliegen."""
    model = models["enge_gasse"]
    target = find_target(model, "Brunnen")
    first = check_flight(plan_orbit(target).path, model, target)
    assert not first.ok  # ohne Korrektur: Durchdringung erkannt
    checked = plan_checked_orbit(model, target)
    loc, _ = locations_and_targets(checked.orbit.path)
    distances = camera_distances(checked.orbit.path, model, MIN_DISTANCE_M)
    if checked.report.ok:
        assert distances.min() >= MIN_DISTANCE_M  # wirklich frei
        assert checked.corrections and "raised" in checked.corrections[0]
    else:
        assert any(p.code == "zu_nah" for p in checked.report.problems)
    assert 1 <= checked.rounds <= 3


def test_enge_gasse_warns_about_hidden_target(models):
    """Mit fester Startrichtung (Südwesten): Über den Dächern sieht man nur selten hinein."""
    model = models["enge_gasse"]
    fixed = OrbitSettings(start_fixed=True)
    checked = plan_checked_orbit(model, find_target(model, "Brunnen"), fixed)
    codes = [p.code for p in checked.report.problems]
    assert "verdeckt" in codes
    hidden = next(p for p in checked.report.problems if p.code == "verdeckt")
    assert not hidden.blocking and "Brunnen" in hidden.message


def test_free_orbit_takes_the_side_along_the_alley(models):
    """Ohne feste Richtung probiert die Prüfung die anderen Seiten (T-055): Von Nordwesten
    schaut die Kamera die Gasse entlang und sieht den Brunnen fast immer."""
    model = models["enge_gasse"]
    checked = plan_checked_orbit(model, find_target(model, "Brunnen"))
    assert checked.report.visible_fraction >= 0.7
    assert any("Start in the" in line for line in checked.corrections)


def test_visibility_with_wall_in_front(models):
    """Kamera fest südlich der Zeile_Sued, Blick zum Brunnen: immer verdeckt."""
    model = models["enge_gasse"]
    path = build_path([(-3, -20, 3), (3, -20, 3)], (0, 0, 0.6), seconds=2)
    assert visible_fraction(path, model, find_target(model, "Brunnen")) == 0.0
    free = build_path([(-3, -20, 200), (3, -20, 200)], (0, 0, 0.6), seconds=2)  # hoch darüber
    assert visible_fraction(free, model, find_target(model, "Brunnen")) == 1.0


def test_tree_target_correction(models):
    """Orbit um den Baum streift das Haus: wird korrigiert."""
    model = models["haus_mit_baum"]
    checked = plan_checked_orbit(model, find_target(model, "Baum"))
    assert checked.report.ok
    assert camera_distances(checked.orbit.path, model, MIN_DISTANCE_M).min() >= MIN_DISTANCE_M


def test_warnings_json(models, tmp_path):
    model = models["enge_gasse"]
    settings = OrbitSettings(seconds=20, sweep_deg=128)  # ein weiter Bogen durch die Gasse
    checked = plan_checked_orbit(model, find_target(model, "Brunnen"), settings)
    data = json.loads(write_warnings_json(tmp_path, checked).read_text(encoding="utf-8"))
    assert data["format"] == 1
    assert data["ok"] == checked.report.ok
    assert data["rounds"] == checked.rounds
    assert {w["code"] for w in data["warnings"]} >= {"verdeckt"}
    assert set(data["metrics"]) >= {"min_distance_m", "visible_fraction", "max_turn_deg_s"}
    assert data["metrics"]["min_distance_capped"] is (data["metrics"]["min_distance_m"] >= 3)
    assert "ä" in json.dumps(data, ensure_ascii=False) or data["corrections"]


def test_ranges_text():
    from flugwerk.checks import _ranges

    assert _ranges([3, 4, 5, 9]) == "3–5, 9"
    assert _ranges(list(range(1, 30, 2))).endswith(", …")


def test_corrected_orbits_keep_target_in_frame(models):
    """Codex-Frage: Bleibt das Ziel nach der Korrektur im Bild?"""
    for scene, ziel in (("enge_gasse", "Brunnen"), ("haus_mit_baum", "Baum")):
        model = models[scene]
        checked = plan_checked_orbit(model, find_target(model, ziel))
        assert checked.corrections
        assert "angeschnitten" not in [p.code for p in checked.report.problems]
        assert checked.report.max_turn_deg_s <= 20.1


def test_capped_flag_follows_own_limit(models, tmp_path):
    model = models["offenes_feld"]
    checked = plan_checked_orbit(model, find_target(model, "Skulptur"), min_distance=0.5)
    data = json.loads(write_warnings_json(tmp_path, checked).read_text(encoding="utf-8"))
    assert data["metrics"]["min_distance_m"] == 1.0  # gemessen bis 2 * 0,5 m
    assert data["metrics"]["min_distance_capped"] is True


# --- Codex-Nachprüfung M1 -------------------


def test_closed_body_over_several_layers(models):
    """Befund 1: Jede Seite des Würfels liegt auf einer eigenen Ebene. Zusammen dicht."""
    model = models["skulptur_im_wuerfel"]
    inside = inside_closed_body(np.array([[10.0, 10, 10], [30, 30, 10], [0, 0, 2]]), model)
    assert inside[0] is not None and "Seite_" in inside[0]
    assert inside[1] is None  # außerhalb
    assert inside[2] == "Skulptur"  # in der Skulptur selbst
    target = find_target(model, "Skulptur")
    report = check_flight(plan_orbit(target).path, model, target)
    assert "im_koerper" in [p.code for p in report.problems] and not report.ok


def test_open_box_on_several_layers_is_not_a_body(tmp_path):
    """Fehlt eine Seite (offener Hof), ist man darin nicht "im Körper"."""
    from scenes import cube_sides

    parts = [part for part in cube_sides((-20, -20, 0), (20, 20, 20)) if part[0] != "Seite_oben"]
    model = load_model(write_parts(parts, tmp_path / "hof"))
    assert inside_closed_body(np.array([[0.0, 0, 10]]), model) == [None]


def test_short_close_pass_below_refine_step_is_not_released(tmp_path):
    """Befund 2: Eine senkrechte Wand mit Oberkante bei z = 0 und x = 0. Die Kamera fliegt
    4 cm über die Kante hinweg, 1,4999 m darüber. An beiden Enden 1,500033 m, in der Mitte
    1,4999 m: Das darf nicht als "weit genug" durchgehen."""
    wall = quad((0, -5, -5), (0, 5, -5), (0, 5, 0), (0, -5, 0))
    model = load_model(write_parts([("Wand", wall)], tmp_path / "kante"))
    path = {"format": 1, "fps": 25, "frames": 2, "focal_length_mm": 28, "camera": [
        {"frame": 1, "location": [-0.02, 0, 1.4999], "look_at": [0, 10, 0]},
        {"frame": 2, "location": [0.02, 0, 1.4999], "look_at": [0, 10, 0]}]}  # fmt: skip
    d = camera_distances(path, model, MIN_DISTANCE_M)
    assert d.min() < MIN_DISTANCE_M
    assert d.min() == pytest.approx(1.4999, abs=0.025)  # höchstens 2,5 cm zu streng


def _wall_scene(tmp_path, cover):
    """Zielwand bei x = 0 (10 m breit, 6 m hoch, in 1-m-Feldern wie ein echtes Netz), davor
    bei x = -0,2 die Platte cover."""
    wall = [("Ziel", quad((0, y, z), (0, y + 1, z), (0, y + 1, z + 1), (0, y, z + 1)))
            for y in range(-5, 5) for z in range(6)]  # fmt: skip
    return load_model(write_parts([*wall, ("Davor", cover)], tmp_path / "wand"))


def _look_at_wall():
    return build_path([(-10, -1, 3), (-10, 1, 3)], (0, 0, 3), seconds=2)


def test_large_plate_close_in_front_hides_target(tmp_path):
    """Befund 3: Eine Mauer 20 cm vor dem Ziel, aber größer als das Ziel: verdeckt."""
    model = _wall_scene(tmp_path, box((-0.22, -8, 0), (-0.2, 8, 8)))
    assert visible_fraction(_look_at_wall(), model, find_target(model, "Ziel")) == 0.0


def test_window_on_facade_does_not_hide_target(tmp_path):
    """Ein Fenster auf eigener Ebene, 10 cm vor der Fassade und ganz innerhalb: kein Hindernis."""
    model = _wall_scene(tmp_path, box((-0.12, -2, 1), (-0.1, 2, 5)))
    assert visible_fraction(_look_at_wall(), model, find_target(model, "Ziel")) == 1.0


def test_fewer_bad_frames_is_better():
    """Befund 4: Beide stecken im Körper (Abstand gilt als 0 m), aber in 1 statt 100 Bildern."""

    def report(frames):
        blocking = [_problem_im_koerper()]
        return CheckReport(0.0, frames, 1.0, 5.0, 10.0, problems=blocking)

    one, many = report([5]), report(list(range(1, 101)))
    assert _better(one, many) and not _better(many, one)


def _problem_im_koerper():
    from flugwerk.checks import Problem

    return Problem("im_koerper", "Test", blocking=True)


# --- Codex-Nachprüfung T-026 --------


def test_open_slat_touching_a_corner_keeps_the_body_closed(tmp_path):
    """M1.1: Eine offene Lamelle berührt den Würfel nur an der Ecke (10, 10, 10). Früher hing
    sie über den gemeinsamen Eckpunkt am Würfel, und ihre offenen Kanten machten ihn "offen"."""
    from scenes import cube_sides

    slat = ((10, 10, 10), (20, 10, 10), (20, 20, 10)), [(0, 1, 2)]
    parts = [*cube_sides((-10, -10, -10), (10, 10, 10)), ("Lamelle", slat)]
    model = load_model(write_parts(parts, tmp_path / "lamelle"))
    inside = inside_closed_body(np.array([[0.0, 0, 0], [15, 12, 5]]), model)
    assert inside[0] is not None and "Seite_" in inside[0]
    assert inside[1] is None


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ((0.49e-3, 0, 0), (0.51e-3, 0, 0)),  # Codex-Beispiel
        ((0.99e-3, 0, 0), (1.01e-3, 0, 0)),  # über eine Rastergrenze
        ((0.99e-3, 0.99e-3, 0.99e-3), (1.01e-3, 1.01e-3, 1.01e-3)),  # auf allen Achsen zugleich
    ],
)
def test_weld_points_across_grid_boundaries(a, b):
    """M1.3: Punkte 0,02 mm auseinander werden immer zusammengelegt, auch an einer Zellgrenze.
    5 mm entfernt bleibt getrennt."""
    ids = weld_points(np.array([a, b, (5e-3, 0, 0)]))
    assert ids[0] == ids[1] and ids[2] != ids[0]


def test_same_size_plate_in_front_is_reported_as_uncertain(tmp_path):
    """M1.2: Gleich große, fremde Platte 20 cm vor der Zielwand. Geometrisch nicht von einer
    Fassadenplatte zu unterscheiden: zählt als sichtbar, aber mit Warnung sicht_unsicher."""
    model = _wall_scene(tmp_path, box((-0.22, -5, 0), (-0.2, 5, 6)))
    target = find_target(model, "Ziel")
    assert visibility(_look_at_wall(), model, target) == (1.0, 0.0)
    report = check_flight(_look_at_wall(), model, target)
    unsure = [p for p in report.problems if p.code == "sicht_unsicher"]
    assert len(unsure) == 1 and not unsure[0].blocking and "0%" in unsure[0].message
    assert report.ok  # nur eine Warnung


def test_window_on_facade_is_not_uncertain(tmp_path):
    """Ein Fenster deckt nur einen Teil der Fassade: auch streng gezählt sichtbar, keine Warnung."""
    model = _wall_scene(tmp_path, box((-0.12, -2, 1), (-0.1, 2, 5)))
    report = check_flight(_look_at_wall(), model, find_target(model, "Ziel"))
    assert report.strict_visible_fraction == 1.0
    assert "sicht_unsicher" not in [p.code for p in report.problems]


def _buried_scene(tmp_path, with_fin: bool):
    """T-025 (Seepark „Wände“): Das Ziel ist vor allem eine große Platte, die ganz in einem
    geschlossenen Haus steckt. Mit with_fin ragt ein kleines Stück (eine Finne) aus dem Haus."""
    parts = [
        ("Haus", box((-5, -5, 0), (5, 5, 6))),
        ("Ziel", box((-4.9, -4.9, 2.9), (4.9, 4.9, 3.1))),
    ]
    if with_fin:
        parts.append(("Ziel", box((6, -1, 0), (6.2, 1, 2))))
    return load_model(write_parts(parts, tmp_path / f"platte_{with_fin}"))


def _look_from_east():
    return build_path([(20, -1, 3), (20, 1, 3)], (6, 0, 1), seconds=2)


def test_samples_inside_other_bodies_are_skipped(tmp_path):
    """Punkte in einem anderen Körper kann niemand sehen: Sie zählen nicht mit. Die Finne
    ist frei zu sehen, also ist das Ziel sichtbar (vorher: 0 %, weil fast alle Punkte innen
    lagen)."""
    model = _buried_scene(tmp_path, with_fin=True)
    target = find_target(model, "Ziel")
    samples = target_samples(model, target)
    assert len(samples) == 16
    assert (samples[:, 0] >= 6 - 1e-9).all()  # alle auf der Finne
    assert visibility(_look_from_east(), model, target) == (1.0, 1.0)


def test_tiny_exposed_rest_is_reported(tmp_path):
    """Etappe-1-Review: Fast das ganze Ziel steckt im Haus, nur die Finne ist frei. Die
    Sichtprüfung sieht nur die Finne und meldet 100 %. Das stimmt für die Finne, sagt aber
    wenig über das Ziel: Darum der Hinweis "kaum_frei" (blockiert nicht)."""
    model = _buried_scene(tmp_path, with_fin=True)
    target = find_target(model, "Ziel")
    assert exposed_share(model, target) < 0.1
    report = check_flight(_look_from_east(), model, target)
    assert report.visible_fraction == 1.0
    hint = [p for p in report.problems if p.code == "kaum_frei"]
    assert len(hint) == 1 and not hint[0].blocking
    assert "Ziel" in hint[0].message and "exposed" in hint[0].message


def _open_cube_scene(tmp_path):
    """Etappe-1-Review, Befund 1: Würfel (-2 bis 2 m) ohne Westwand, darin Zielplatte A, von
    Westen frei zu sehen. Gleich große Zielplatte B liegt seitlich daneben hinter einem Schirm."""
    sides = [("Huelle", part) for name, part in cube_sides((-2, -2, -2), (2, 2, 2))
             if name != "Seite_xmin"]  # fmt: skip
    parts = [
        *sides,
        ("Ziel", box((-0.2, -0.5, -0.5), (0, 0.5, 0.5))),  # A, im offenen Würfel
        ("Ziel", box((-0.2, 5.5, -0.5), (0, 6.5, 0.5))),  # B
        ("Schirm", box((-3, 5, -1.5), (-2.8, 7, 1.5))),  # verdeckt B von Westen
    ]
    return load_model(write_parts(parts, tmp_path / "offen"))


def test_open_shell_does_not_hide_target_samples(tmp_path):
    """Die offene Hülle umschließt nichts: Die Punkte auf A bleiben. A ist von Westen frei zu
    sehen, also ist das Ziel sichtbar (vorher: A gestrichen, nur B übrig, 0 % -> abgelehnt)."""
    model = _open_cube_scene(tmp_path)
    target = find_target(model, "Ziel")
    samples = target_samples(model, target)
    in_cube = (np.abs(samples) < 2).all(axis=1)
    assert 4 <= in_cube.sum() <= 12  # A und B gleich groß: etwa halbe-halbe
    assert exposed_share(model, target) == 1.0
    # Die Näherung je Ebene hält A für eingeschlossen; für die Messpunkte zählt sie nicht.
    loose = inside_closed_body(samples[in_cube], model, skip_layers=frozenset(target.layer_indices))
    assert any(name == "Huelle" for name in loose)
    path = build_path([(-20, -0.5, 0.3), (-20, 0.5, 0.3)], (0, 3, 0), seconds=2)
    report = check_flight(path, model, target)
    assert report.visible_fraction == 1.0
    assert not {p.code for p in report.problems} & {"unsichtbar", "verdeckt", "kaum_frei"}


def test_target_completely_inside_other_body_stays_invisible(tmp_path):
    """Steckt das ganze Ziel im Haus, bleiben die Punkte: Das Ziel gilt als unsichtbar."""
    model = _buried_scene(tmp_path, with_fin=False)
    target = find_target(model, "Ziel")
    report = check_flight(_look_from_east(), model, target)
    assert report.visible_fraction == 0.0
    assert any(p.code == "unsichtbar" and p.blocking for p in report.problems)
