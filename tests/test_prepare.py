"""Tests für flugwerk.prepare.

Die meisten Tests brauchen kein Blender: Ein falscher Worker schreibt kleine Beispieldateien.
Die Tests mit @pytest.mark.blender laufen den echten Worker auf den Modellen in samples/
(starten mit:  uv run pytest -m blender).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
import pytest

from flugwerk import prepare
from flugwerk.blender import BlenderError, find_blender
from flugwerk.prepare import (
    PrepareError,
    check_mesh_and_layers,
    check_prepared_files,
    create_job_dir,
    prepare_model,
)

SAMPLES = Path(__file__).resolve().parents[1] / "samples"


# ---------------------------------------------------------------------------
# Hilfen: gültige Ausgabedateien schreiben, wie sie der Worker erzeugt
# ---------------------------------------------------------------------------


def write_outputs(job_dir: Path, **overrides) -> None:
    """Zwei Dreiecke auf Ebene 'Boden', eines auf 'Haus::Dach'."""
    vertices = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 2]], dtype=np.float32)
    faces = np.array([[0, 1, 2], [0, 2, 3], [0, 1, 4]], dtype=np.int32)
    face_layer = np.array([0, 0, 1], dtype=np.int32)
    layers = {
        "format": 1,
        "source_unit": "Millimeters",
        "scale_to_m": 0.001,
        "bbox": {"min": [0, 0, 0], "max": [1, 1, 2]},
        "layers": [
            {
                "name": "Boden",
                "path": "Boden",
                "triangles": 2,
                "bbox": {"min": [0, 0, 0], "max": [1, 1, 0]},
            },
            {
                "name": "Dach",
                "path": "Haus::Dach",
                "triangles": 1,
                "bbox": {"min": [0, 0, 0], "max": [1, 0, 2]},
            },
        ],
    }
    arrays = {"vertices": vertices, "faces": faces, "face_layer": face_layer}
    for key, value in overrides.items():
        if key in arrays:
            arrays[key] = value
        else:
            layers[key] = value
    job_dir.mkdir(parents=True, exist_ok=True)
    (job_dir / "scene.blend").write_bytes(b"BLENDER")
    np.savez_compressed(job_dir / "mesh.npz", **arrays)
    (job_dir / "layers.json").write_text(json.dumps(layers), encoding="utf-8")


@pytest.fixture
def model_file(tmp_path: Path) -> Path:
    path = tmp_path / "eingabe" / "Haus.3dm"
    path.parent.mkdir()
    path.write_bytes(b"kein echtes 3dm, reicht fuer den falschen Worker")
    return path


@pytest.fixture
def fake_worker(monkeypatch):
    """Ersetzt Blender durch eine Funktion, die die Ausgabedateien schreibt."""
    calls = []

    def run(blender, script, args, **kwargs):
        calls.append({"blender": blender, "script": script, "args": args, **kwargs})
        out_dir = Path(args[args.index("--out-dir") + 1])
        write_outputs(out_dir)
        return {"ok": True, "warnings": ["1 object(s) without a render mesh skipped"]}

    monkeypatch.setattr(prepare, "run_worker", run)
    return calls


# ---------------------------------------------------------------------------
# prepare_model ohne Blender
# ---------------------------------------------------------------------------


def test_prepare_model_with_fake_worker(tmp_path, model_file, fake_worker):
    job = tmp_path / "job"
    result = prepare_model(model_file, job, blender=Path("blender.exe"), jobs_root=tmp_path)

    assert result.source_unit == "Millimeters"
    assert result.scale_to_m == 0.001
    assert result.layer_names == ["Boden", "Haus::Dach"]
    assert result.triangle_count == 3
    assert result.bbox_min == (0, 0, 0) and result.bbox_max == (1, 1, 2)
    assert result.warnings == ["1 object(s) without a render mesh skipped"]
    assert result.scene_blend == job / "scene.blend"

    # Die Eingabe wurde kopiert, und der Worker arbeitet nur mit der Kopie.
    assert (job / "input.3dm").read_bytes() == model_file.read_bytes()
    args = fake_worker[0]["args"]
    assert args == ["--input", str(job / "input.3dm"), "--out-dir", str(job)]
    assert fake_worker[0]["script"].name == "prepare_scene.py"
    assert fake_worker[0]["log_file"] == job / "log_prepare.txt"


def test_original_file_stays_untouched(tmp_path, model_file, fake_worker):
    before = model_file.read_bytes()
    prepare_model(model_file, tmp_path / "job", blender=Path("blender.exe"), jobs_root=tmp_path)
    assert model_file.read_bytes() == before
    assert sorted(p.name for p in model_file.parent.iterdir()) == ["Haus.3dm"]


def test_input_already_in_job_dir_is_not_copied_onto_itself(tmp_path, fake_worker):
    job = tmp_path / "job"
    job.mkdir()
    (job / "input.3dm").write_bytes(b"x")
    prepare_model(job / "input.3dm", job, blender=Path("blender.exe"), jobs_root=tmp_path)
    assert (job / "input.3dm").read_bytes() == b"x"


@pytest.mark.parametrize(
    ("name", "content", "message"),
    [
        ("fehlt.3dm", None, "not found"),
        ("modell.obj", b"x", r"\.3dm"),
        ("leer.3dm", b"", "leer"),
    ],
)
def test_bad_input_gives_german_message(tmp_path, name, content, message):
    path = tmp_path / name
    if content is not None:
        path.write_bytes(content)
    with pytest.raises(PrepareError, match=message):
        prepare_model(path, tmp_path / "job", blender=Path("blender.exe"), jobs_root=tmp_path)


def test_folder_instead_of_file(tmp_path):
    folder = tmp_path / "ordner.3dm"
    folder.mkdir()
    with pytest.raises(PrepareError, match="folder"):
        prepare_model(folder, tmp_path / "job", blender=Path("blender.exe"), jobs_root=tmp_path)


def test_no_blender(tmp_path, model_file, monkeypatch):
    monkeypatch.setattr(prepare, "find_blender", lambda: None)
    with pytest.raises(PrepareError, match="Blender was not found"):
        prepare_model(model_file, tmp_path / "job", jobs_root=tmp_path)


def test_worker_error_is_passed_on_and_old_results_are_removed(tmp_path, model_file, monkeypatch):
    job = tmp_path / "job"
    write_outputs(job)  # Ergebnisse eines früheren Laufs

    def failing(*_args, **_kwargs):
        raise BlenderError("Worker prepare_scene.py failed: no render meshes")

    monkeypatch.setattr(prepare, "run_worker", failing)
    with pytest.raises(PrepareError, match="no render meshes"):
        prepare_model(model_file, job, blender=Path("blender.exe"), jobs_root=tmp_path)
    for name in ("scene.blend", "mesh.npz", "layers.json"):
        assert not (job / name).exists(), f"veraltete Datei {name} liegt noch da"


def test_create_job_dir_name_and_collision(tmp_path):
    from datetime import datetime

    when = datetime(2026, 12, 18, 9, 5, 7)
    first = create_job_dir(Path("C:/x/Haus.3dm"), jobs_root=tmp_path, now=when)
    second = create_job_dir(Path("D:/anderes/Haus.3dm"), jobs_root=tmp_path, now=when)
    assert first.name == "20261218-090507_Haus"
    assert second.name == "20261218-090507_Haus_2"  # gleiche Sekunde, gleicher Name: eigener Ordner
    assert first.is_dir() and second.is_dir()


def test_hardlinked_input_copy_does_not_overwrite_other_file(tmp_path, model_file, fake_worker):
    """Ist jobs/x/input.3dm ein Hardlink auf eine andere Datei, bleibt diese unverändert."""
    job = tmp_path / "job"
    job.mkdir()
    other = tmp_path / "anderes_original.3dm"
    other.write_bytes(b"Ein anderes Modell")
    os.link(other, job / "input.3dm")
    log_target = tmp_path / "anderes_log.txt"
    log_target.write_text("nicht anfassen", encoding="utf-8")
    os.link(log_target, job / "log_prepare.txt")

    prepare_model(model_file, job, blender=Path("blender.exe"), jobs_root=tmp_path)
    assert other.read_bytes() == b"Ein anderes Modell"
    assert log_target.read_text(encoding="utf-8") == "nicht anfassen"
    assert (job / "input.3dm").read_bytes() == model_file.read_bytes()


def test_symlinked_input_copy_does_not_overwrite_target(tmp_path, model_file, fake_worker):
    job = tmp_path / "job"
    job.mkdir()
    other = tmp_path / "anderes_original.3dm"
    other.write_bytes(b"Ein anderes Modell")
    try:
        (job / "input.3dm").symlink_to(other)
    except OSError:
        pytest.skip("Symbolische Verknüpfungen brauchen hier Admin-Rechte oder Entwicklermodus")
    prepare_model(model_file, job, blender=Path("blender.exe"), jobs_root=tmp_path)
    assert other.read_bytes() == b"Ein anderes Modell"
    assert not (job / "input.3dm").is_symlink()


def test_input_given_as_symlinked_input_copy_is_kept(tmp_path, fake_worker):
    """Eingabe ist job/input.3dm und eine Verknüpfung: sie darf nicht verschwinden."""
    job = tmp_path / "job"
    job.mkdir()
    original = tmp_path / "Mein_Modell.3dm"
    original.write_bytes(b"Original")
    try:
        (job / "input.3dm").symlink_to(original)
    except OSError:
        pytest.skip("Symbolische Verknüpfungen brauchen hier Admin-Rechte oder Entwicklermodus")
    prepare_model(job / "input.3dm", job, blender=Path("blender.exe"), jobs_root=tmp_path)
    assert (job / "input.3dm").is_symlink()
    assert original.read_bytes() == b"Original"


def test_worker_os_error_gives_german_message(tmp_path, model_file, monkeypatch):
    def not_startable(*_args, **_kwargs):
        raise PermissionError(13, "Zugriff verweigert", "C:/kaputt/blender.exe")

    monkeypatch.setattr(prepare, "run_worker", not_startable)
    with pytest.raises(PrepareError, match=r"Starting the Blender worker failed: .*kaputt"):
        prepare_model(model_file, tmp_path / "job", blender=Path("blender.exe"), jobs_root=tmp_path)
    assert not (tmp_path / "job" / ".flugwerk.lock").exists()


def test_running_prepare_locks_job_dir(tmp_path, model_file, fake_worker):
    job = tmp_path / "job"
    job.mkdir()
    (job / ".flugwerk.lock").write_text("123", encoding="utf-8")
    with pytest.raises(PrepareError, match="already running"):
        prepare_model(model_file, job, blender=Path("blender.exe"), jobs_root=tmp_path)
    assert fake_worker == []
    assert (job / ".flugwerk.lock").exists()  # fremde Sperre bleibt liegen


def test_lock_is_removed_after_success_and_failure(tmp_path, model_file, fake_worker, monkeypatch):
    job = tmp_path / "job"
    prepare_model(model_file, job, blender=Path("blender.exe"), jobs_root=tmp_path)
    assert not (job / ".flugwerk.lock").exists()

    def failing(*_args, **_kwargs):
        raise BlenderError("kaputt")

    monkeypatch.setattr(prepare, "run_worker", failing)
    with pytest.raises(PrepareError):
        prepare_model(model_file, job, blender=Path("blender.exe"), jobs_root=tmp_path)
    assert not (job / ".flugwerk.lock").exists()


@pytest.mark.parametrize("where", ["outside", "root_itself"])
def test_job_dir_must_be_inside_jobs_root(tmp_path, model_file, fake_worker, where):
    jobs_root = tmp_path / "jobs"
    jobs_root.mkdir()
    job = tmp_path / "anderswo" if where == "outside" else jobs_root
    job.mkdir(exist_ok=True)
    (job / "scene.blend").write_bytes(b"wichtig")
    with pytest.raises(PrepareError, match="subfolder"):
        prepare_model(model_file, job, blender=Path("blender.exe"), jobs_root=jobs_root)
    assert (job / "scene.blend").read_bytes() == b"wichtig"
    assert not (job / "input.3dm").exists()
    assert fake_worker == []


def test_job_dir_escape_with_dotdot_is_rejected(tmp_path, model_file):
    jobs_root = tmp_path / "jobs"
    with pytest.raises(PrepareError, match="subfolder"):
        prepare_model(
            model_file, jobs_root / ".." / "x", blender=Path("blender.exe"), jobs_root=jobs_root
        )


def test_default_jobs_root_is_project_jobs_folder(tmp_path, model_file):
    with pytest.raises(PrepareError, match="subfolder"):
        prepare_model(model_file, tmp_path / "job", blender=Path("blender.exe"))


def test_without_blender_nothing_in_job_dir_changes(tmp_path, model_file, monkeypatch):
    job = tmp_path / "job"
    write_outputs(job)
    monkeypatch.setattr(prepare, "find_blender", lambda: None)
    with pytest.raises(PrepareError, match="Blender was not found"):
        prepare_model(model_file, job, jobs_root=tmp_path)
    assert (job / "scene.blend").exists() and (job / "mesh.npz").exists()
    assert not (job / "input.3dm").exists()


def test_file_system_error_gives_german_message(tmp_path, model_file, fake_worker, monkeypatch):
    def locked(*_args, **_kwargs):
        raise PermissionError(13, "Zugriff verweigert")

    monkeypatch.setattr(prepare.shutil, "copyfile", locked)
    with pytest.raises(PrepareError, match=r"copy model failed: .*Zugriff verweigert"):
        prepare_model(model_file, tmp_path / "job", blender=Path("blender.exe"), jobs_root=tmp_path)


# ---------------------------------------------------------------------------
# Formatprüfung
# ---------------------------------------------------------------------------


def test_valid_outputs_pass(tmp_path):
    write_outputs(tmp_path)
    layers = check_prepared_files(tmp_path)
    assert [entry["path"] for entry in layers["layers"]] == ["Boden", "Haus::Dach"]


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"vertices": np.zeros((5, 3), dtype=np.float64)}, "vertices has type float64"),
        (
            {"faces": np.array([[0, 1, 9], [0, 2, 3], [0, 1, 4]], dtype=np.int32)},
            "vertices that do not exist",
        ),
        (
            {"faces": np.zeros((0, 3), dtype=np.int32), "face_layer": np.zeros(0, dtype=np.int32)},
            "no render meshes",
        ),
        ({"face_layer": np.array([0, 0, 2], dtype=np.int32)}, "missing in layers.json"),
        ({"face_layer": np.array([0, 0], dtype=np.int32)}, "one entry per triangle"),
        ({"face_layer": np.array([0, 1, 1], dtype=np.int32)}, "says 2 triangles"),
        ({"format": 2}, "format 2"),
        ({"bbox": {"min": [0, 0, 5], "max": [1, 1, 2]}}, "bounding box"),
    ],
)
def test_broken_outputs_are_rejected(tmp_path, override, message):
    write_outputs(tmp_path, **override)
    with pytest.raises(PrepareError, match=message):
        check_prepared_files(tmp_path)


def _layers_with(first_layer: object) -> list:
    second = {
        "name": "Dach",
        "path": "Haus::Dach",
        "triangles": 1,
        "bbox": {"min": [0, 0, 0], "max": [1, 0, 2]},
    }
    return [first_layer, second]


GOOD_BBOX = {"min": [0, 0, 0], "max": [1, 1, 0]}


@pytest.mark.parametrize(
    ("first_layer", "message"),
    [
        ({"name": "Boden", "triangles": 2, "bbox": GOOD_BBOX}, "'path' is missing"),
        ({"path": "Boden", "triangles": 2, "bbox": GOOD_BBOX}, "'name' is missing"),
        ({"name": "Boden", "path": "", "triangles": 2, "bbox": GOOD_BBOX}, "'path' is missing"),
        (
            {"name": "Boden", "path": "Boden", "triangles": "2", "bbox": GOOD_BBOX},
            "must be an integer",
        ),
        ("keine Ebene", "not a JSON object"),
    ],
)
def test_layer_entries_need_required_fields(tmp_path, first_layer, message):
    write_outputs(tmp_path, layers=_layers_with(first_layer))
    with pytest.raises(PrepareError, match=message):
        check_prepared_files(tmp_path)


def test_layer_without_triangles_is_rejected(tmp_path):
    empty = {"name": "Leer", "path": "Leer", "triangles": 0, "bbox": GOOD_BBOX}
    first = {"name": "Boden", "path": "Boden", "triangles": 2, "bbox": GOOD_BBOX}
    write_outputs(tmp_path, layers=_layers_with(first) + [empty])
    with pytest.raises(PrepareError, match="greater than 0"):
        check_prepared_files(tmp_path)


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"scale_to_m": 0}, "greater than 0"),
        ({"scale_to_m": -0.001}, "greater than 0"),
        ({"scale_to_m": float("nan")}, "not a number"),
        ({"scale_to_m": "0.001"}, "not a number"),
        ({"scale_to_m": True}, "not a number"),
        ({"source_unit": ""}, "source_unit"),
        ({"local_origin_m": [0, 5_400_000]}, "local_origin_m"),
        ({"local_origin_m": [0, "5400000", 0]}, "local_origin_m"),
        ({"local_origin_m": [0, float("inf"), 0]}, "local_origin_m"),
    ],
)
def test_bad_unit_info_is_rejected(tmp_path, override, message):
    write_outputs(tmp_path, **override)
    with pytest.raises(PrepareError, match=message):
        check_prepared_files(tmp_path)


@pytest.mark.parametrize(
    "bbox",
    [
        {"min": None, "max": [1, 1, 2]},
        {"min": ["0", "0", "0"], "max": [1, 1, 2]},
        {"min": [0, 0, True], "max": [1, 1, 2]},
        {"min": [0, 0, float("nan")], "max": [1, 1, 2]},
        {"min": [0, 0], "max": [1, 1, 2]},
        "keine Box",
    ],
)
def test_bbox_with_wrong_types_gives_german_message(tmp_path, bbox):
    write_outputs(tmp_path, bbox=bbox)
    with pytest.raises(PrepareError, match="The bounding box of the whole model is invalid"):
        check_prepared_files(tmp_path)


def test_bbox_in_wrong_unit_is_rejected(tmp_path):
    """Netz in Metern, Box aber in Millimetern (Faktor 1000): muss auffallen."""
    write_outputs(tmp_path, bbox={"min": [0, 0, 0], "max": [1000, 1000, 2000]})
    with pytest.raises(PrepareError, match="does not match the triangles"):
        check_prepared_files(tmp_path)


def test_layer_bbox_must_match_its_triangles(tmp_path):
    layers = _layers_with(
        {
            "name": "Boden",
            "path": "Boden",
            "triangles": 2,
            "bbox": {"min": [0, 0, 0], "max": [1, 1, 2]},
        }
    )  # z max falsch
    write_outputs(tmp_path, layers=layers)
    with pytest.raises(PrepareError, match="layer 'Boden' does not match"):
        check_prepared_files(tmp_path)


def test_bbox_rounding_is_tolerated(tmp_path):
    write_outputs(tmp_path, bbox={"min": [0.00004, 0, 0], "max": [1.0001, 1, 2]})
    check_prepared_files(tmp_path)


def test_damaged_npz_is_rejected(tmp_path):
    write_outputs(tmp_path)
    (tmp_path / "mesh.npz").write_bytes(b"kaputt")
    with pytest.raises(PrepareError, match="damaged"):
        check_prepared_files(tmp_path)


def test_nan_coordinates_are_rejected(tmp_path):
    vertices = np.zeros((5, 3), dtype=np.float32)
    vertices[2, 1] = np.nan
    write_outputs(tmp_path, vertices=vertices)
    with pytest.raises(PrepareError, match="NaN"):
        check_mesh_and_layers(tmp_path / "mesh.npz", tmp_path / "layers.json")


def test_missing_files(tmp_path):
    write_outputs(tmp_path)
    (tmp_path / "scene.blend").unlink()
    with pytest.raises(PrepareError, match="scene.blend is missing"):
        check_prepared_files(tmp_path)
    (tmp_path / "mesh.npz").unlink()
    with pytest.raises(PrepareError, match="mesh.npz is missing"):
        check_mesh_and_layers(tmp_path / "mesh.npz", tmp_path / "layers.json")


def test_local_origin_is_read_and_defaults_to_zero(tmp_path):
    """T-026: layers.json sagt, wo der lokale Nullpunkt liegt. Ältere Dateien ohne Eintrag: 0."""
    from flugwerk.analysis import load_model

    write_outputs(tmp_path / "alt")
    assert load_model(tmp_path / "alt").local_origin_m.tolist() == [0, 0, 0]
    write_outputs(tmp_path / "neu", local_origin_m=[0, 5_400_000, 0])
    assert load_model(tmp_path / "neu").local_origin_m.tolist() == [0, 5_400_000, 0]


# ---------------------------------------------------------------------------
# Mit echtem Blender (uv run pytest -m blender)
# ---------------------------------------------------------------------------


@pytest.fixture
def blender_exe() -> Path:
    exe = find_blender()
    if exe is None:
        pytest.skip("Blender nicht installiert")
    return exe


@pytest.mark.blender
def test_real_example_model(tmp_path, blender_exe):
    """samples/beispiel.3dm: Kopie aus grasshopper-minecraft, in Metern."""
    result = prepare_model(
        SAMPLES / "beispiel.3dm", tmp_path / "job", blender=blender_exe, jobs_root=tmp_path
    )
    assert result.source_unit == "Meters"
    assert result.scale_to_m == 1.0
    assert result.layer_names == [
        "Beispiel::Haus::Wand",
        "Beispiel::Haus::mc:oak_planks",
        "Beispiel::Kugel",
    ]
    assert result.triangle_count > 1000
    assert result.bbox_min == pytest.approx((0, -1, 0))
    assert result.bbox_max == pytest.approx((25, 9, 10))
    assert result.warnings == []
    assert result.scene_blend.stat().st_size > 0


@pytest.mark.blender
def test_real_mm_model_is_scaled_to_meters(tmp_path, blender_exe):
    """samples/test_mm.3dm: Aufbau und erwartete Werte in blender_worker/make_test_models.py."""
    result = prepare_model(
        SAMPLES / "test_mm.3dm", tmp_path / "job", blender=blender_exe, jobs_root=tmp_path
    )
    assert result.source_unit == "Millimeters"
    assert result.scale_to_m == pytest.approx(0.001)
    # Versteckte Ebene und ausgeblendetes Objekt liegen bei x = ±90 m: dürfen nicht drin sein.
    assert result.bbox_min == pytest.approx((-5, -5, 0))
    assert result.bbox_max == pytest.approx((17.5, 11, 5))
    assert result.layer_names == ["Boden", "Gebaeude", "Gebaeude::Dach", "Baeume"]
    assert result.triangle_count == 42

    layers = json.loads(result.layers_json.read_text(encoding="utf-8"))
    by_path = {entry["path"]: entry for entry in layers["layers"]}
    # Block "Baum" zweimal eingesetzt: 2 x 12 Dreiecke, Definition selbst nicht doppelt.
    assert by_path["Baeume"]["triangles"] == 24
    assert by_path["Baeume"]["bbox"] == {"min": [16.5, 1.5, 0.0], "max": [17.5, 8.5, 5.0]}
    assert by_path["Gebaeude::Dach"]["bbox"]["max"][2] == pytest.approx(4.5)

    with np.load(result.mesh_npz) as data:
        assert data["vertices"].dtype == np.float32
        assert np.abs(data["vertices"]).max() <= 17.5 + 1e-4

    assert len(result.warnings) == 1
    assert "without a render mesh" in result.warnings[0] and "OhneMesh" in result.warnings[0]


@pytest.mark.blender
@pytest.mark.parametrize(
    ("name", "hint"),
    [
        ("test_leer.3dm", "Is the file empty"),
        ("test_ohne_rendermesh.3dm", "switch on a shaded view"),
        ("test_nur_versteckt.3dm", "hidden or on layers that are switched off"),
        ("test_block_ohne_rendermesh.3dm", "switch on a shaded view"),
    ],
)
def test_real_model_without_render_meshes(tmp_path, blender_exe, name, hint):
    with pytest.raises(PrepareError, match="no render meshes") as info:
        prepare_model(SAMPLES / name, tmp_path / "job", blender=blender_exe, jobs_root=tmp_path)
    assert hint in str(info.value)
    if name == "test_nur_versteckt.3dm":
        # Die versteckten Netze haben Dreiecke: kein Rat zum erneuten Speichern.
        assert "shaded view" not in str(info.value)
    assert not (tmp_path / "job" / "mesh.npz").exists()


@pytest.mark.blender
@pytest.mark.parametrize("name", ["beispiel.3dm", "test_mm.3dm"])
def test_real_model_in_state_coordinates(tmp_path, blender_exe, name):
    """T-026: Dasselbe Modell 5.400.000 m weiter nördlich (wie Landeskoordinaten) ergibt
    dieselben lokalen Daten, nur mit gespeichertem Nullpunkt. Ohne Verschiebung wäre es in
    float32 nur auf 0,5 m genau. test_mm.3dm prüft dazu Millimeter und Blöcke."""
    from shifted import shifted_copy

    far = shifted_copy(SAMPLES / name, tmp_path / "kopie", dy=5_400_000)
    notes = tmp_path / "weit" / "_lokal" / "Notizen.txt"  # Codex-Fund: darf nicht verschwinden
    notes.parent.mkdir(parents=True)
    notes.write_text("bleibt")
    near = prepare_model(SAMPLES / name, tmp_path / "nah", blender=blender_exe, jobs_root=tmp_path)
    moved = prepare_model(far, tmp_path / "weit", blender=blender_exe, jobs_root=tmp_path)

    assert near.local_origin_m == (0, 0, 0)
    assert moved.local_origin_m == (0, 5_400_000, 0)
    assert moved.layer_names == near.layer_names
    assert moved.triangle_count == near.triangle_count
    assert moved.bbox_min == pytest.approx(near.bbox_min, abs=1e-3)
    assert moved.bbox_max == pytest.approx(near.bbox_max, abs=1e-3)
    with np.load(near.mesh_npz) as a, np.load(moved.mesh_npz) as b:
        assert np.abs(a["vertices"] - b["vertices"]).max() < 1e-3  # unter 1 mm
        assert (a["faces"] == b["faces"]).all()
    layers = json.loads(moved.layers_json.read_text(encoding="utf-8"))
    assert layers["local_origin_m"] == [0, 5_400_000, 0]
    assert [w for w in moved.warnings if "shifted origin" not in w] == near.warnings
    assert any("shifted origin at (0, 5,400,000, 0)" in w for w in moved.warnings)
    assert sorted(p.name for p in (tmp_path / "weit").iterdir() if p.name.startswith("_lokal")) == [
        "_lokal"]  # fmt: skip
    assert (tmp_path / "weit" / "_lokal" / "Notizen.txt").read_text() == "bleibt"


@pytest.mark.blender
def test_real_blocks_drawn_in_state_coordinates(tmp_path, blender_exe):
    """T-026, Codex-Fund: Der Inhalt eines Blocks liegt selbst bei y = 5.400.000 m (Basispunkt
    0,0,0), einmal gedreht und einmal in einem zweiten Block. Sollwerte stehen in
    make_test_models.make_far_blocks_model. Ohne Verschiebung der Definitionen wäre alles auf
    0,5 m ungenau, mit falschem Nullpunkt sogar 5.400 km daneben."""
    result = prepare_model(
        SAMPLES / "test_bloecke_weit.3dm", tmp_path / "job", blender=blender_exe, jobs_root=tmp_path
    )
    assert result.local_origin_m == (0, 5_400_000, 0)
    layers = json.loads(result.layers_json.read_text(encoding="utf-8"))
    boxes = {entry["path"]: entry["bbox"] for entry in layers["layers"]}
    expected = {
        "Boden": ((-10, -10, 0), (40, 20, 0)),
        "Haus_einzeln": ((0, 0, 0), (10, 6, 3)),
        "Haus_gedreht": ((2, -2, 0), (8, 8, 3)),
        "Siedlung": ((20, 0, 0), (30, 6, 3)),
    }
    assert set(boxes) == set(expected)
    for name, (lo, hi) in expected.items():
        assert boxes[name]["min"] == pytest.approx(lo, abs=1e-3), name
        assert boxes[name]["max"] == pytest.approx(hi, abs=1e-3), name
    with np.load(result.mesh_npz) as data:  # alle Ecken auf ganzen Metern (auf 1 mm genau)
        v = data["vertices"].astype(np.float64)
        assert np.abs(v - v.round()).max() < 1e-3
