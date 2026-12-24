"""Seepark-Test (T-025, E-020): der Seepark als feste Prüfung an einem echten Modell.

Der Seepark (samples/seepark.3dm, 158.174 Dreiecke, 27 Ebenen) ist ein Härtetest: Gelände,
Glas unter einem Dachüberstand, Fenster auf eigenen Ebenen, Bäume, drei Nachbarhäuser.
Dieser Test läuft nach jeder größeren Änderung an Planung oder Prüfungen wieder:

    uv run pytest -m blender tests/test_seepark.py

Schlägt er fehl, weil sich eine Warnung geändert hat: Vorschau des Ziels ansehen
(uv run flugwerk orbit samples/seepark.3dm --target Glas --preview-only) und entscheiden,
ob die neue Warnung besser passt. Erst dann die Erwartung unten anpassen.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from PIL import Image

from flugwerk.analysis import find_target, load_model
from flugwerk.blender import find_blender
from flugwerk.checks import plan_checked_orbit
from flugwerk.contact_sheet import make_contact_sheet_for_job
from flugwerk.path import write_path_json
from flugwerk.prepare import prepare_model
from flugwerk.render import render_job

SEEPARK = Path(__file__).resolve().parents[1] / "samples" / "seepark.3dm"
MAX_PLANNING_S = 20.0  # Akzeptanzkriterium T-025: Planung je Ziel unter 20 s

# Ziel -> erwartete Warnungen (nach Ansehen der Vorschau, 19.12.2026):
# - ganzes Modell, Kunst, Nachbargebäude: frei zu sehen, keine Warnung.
# - Glas: Der Glasring liegt unter dem Dachüberstand und hinter Bäumen. Von außen sieht man ihn
#   nur in rund einem Viertel bis Drittel der Bilder: Warnung "verdeckt" ist richtig.
MAIN_TARGETS = {None: [], "Glas": ["verdeckt"], "Kunst": [], "Nachbargebäude": []}
# Die Stützen stehen unter dem Dach und hinter Baumkronen. Von Südwesten aus sieht man sie
# kaum. Seit T-055 nimmt der Orbit bei freier Richtung eine andere Seite: flach aus Nordosten
# sind sie in knapp der Hälfte der Bilder frei (Warnung "verdeckt"). Abgelehnt wird keine Ebene.
PARTLY_HIDDEN = {"Stützen": 0.3}  # Ebene -> mindestens so viel sichtbar


@pytest.fixture(scope="module")
def seepark_job(tmp_path_factory) -> Path:
    if find_blender() is None:
        pytest.skip("Blender nicht installiert")
    root = tmp_path_factory.mktemp("seepark")
    prepare_model(SEEPARK, root / "vorbereitet", jobs_root=root)
    return root / "vorbereitet"


def _plan(job_dir: Path, ziel: str | None):
    """Wie flugwerk orbit: Modell frisch laden (ohne gemerkte Zwischenergebnisse) und planen.
    Gibt das Ergebnis und die Zeit in Sekunden zurück."""
    start = time.perf_counter()
    model = load_model(job_dir)
    checked = plan_checked_orbit(model, find_target(model, ziel))
    return checked, time.perf_counter() - start


@pytest.mark.blender
@pytest.mark.parametrize("ziel", list(MAIN_TARGETS), ids=lambda z: z or "ganzes_Modell")
def test_seepark_main_targets(seepark_job, tmp_path, ziel):
    """Ganzes Modell, Glas, Kunst, Nachbargebäude: schnell geplant, erwartete Warnungen,
    Vorschau (9 Bilder) ohne Fehler gerendert."""
    checked, seconds = _plan(seepark_job, ziel)
    assert seconds < MAX_PLANNING_S, f"Planung dauerte {seconds:.1f} s"
    report = checked.report
    assert report.ok
    assert [p.code for p in report.problems] == MAIN_TARGETS[ziel]
    assert report.min_distance_m >= 1.5

    job = tmp_path / "job"
    job.mkdir()
    for name in ("scene.blend", "mesh.npz", "layers.json"):
        (job / name).write_bytes((seepark_job / name).read_bytes())
    write_path_json(job, checked.orbit.path)
    result = render_job(job, "preview", jobs_root=tmp_path)
    assert len(result.files) == 9
    sheet = make_contact_sheet_for_job(job, title=f"seepark – {ziel or 'ganzes Modell'}")
    with Image.open(sheet) as image:
        assert image.size[0] > 1900


@pytest.mark.blender
def test_seepark_every_layer_plans_in_time(seepark_job):
    """Jede der 27 Ebenen als Ziel: Planung unter 20 s, nie ein Absturz, keine Ablehnung."""
    model = load_model(seepark_job)
    layers = [layer["path"] for layer in model.layers]
    assert len(layers) == 27
    slow, refused, seen = {}, {}, {}
    for layer in layers:
        checked, seconds = _plan(seepark_job, layer)
        report = checked.report
        if seconds >= MAX_PLANNING_S:
            slow[layer] = round(seconds, 1)
        if not report.ok:
            refused[layer] = [p.code for p in report.problems if p.blocking]
        if layer in PARTLY_HIDDEN:
            seen[layer] = report.visible_fraction >= PARTLY_HIDDEN[layer]
    assert slow == {}
    assert refused == {}
    assert all(seen.values()), seen


@pytest.mark.blender
def test_seepark_elevated_view_has_no_hard_horizon_strip(seepark_job):
    """T-060: In einer erhöhten Ansicht steht oben kein harter Streifen (Wiese -> Himmel).
    Gemessen: größter Helligkeitssprung zwischen zwei Bildzeilen in den obersten 60 Zeilen.
    Vorher 13 von 255, jetzt etwa 1; die Grenze 4 liegt weit dazwischen."""
    import json

    import numpy as np

    model = load_model(seepark_job)
    path = plan_checked_orbit(model, find_target(model, None)).orbit.path
    camera = path["camera"][len(path["camera"]) // 2]
    still = {"name": "horizont", "location": camera["location"], "look_at": camera["look_at"]}
    (seepark_job / "stills.json").write_text(json.dumps({"stills": [still]}), encoding="utf-8")
    result = render_job(seepark_job, "stills", jobs_root=seepark_job.parent, look="realistic")
    gray = np.asarray(Image.open(result.files[0]).convert("L"), dtype=float)
    top = gray[:60].mean(axis=1)
    assert np.abs(np.diff(top)).max() < 4.0
