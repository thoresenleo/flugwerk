"""Tests für flugwerk.render (path.json prüfen, Worker starten) und den Render-Worker."""

import ast
import json
import os
import struct
import sys
from pathlib import Path

import pytest
from orbit_path import orbit_path, write_orbit_for_layers

from flugwerk import render
from flugwerk.blender import BlenderError, find_blender
from flugwerk.prepare import prepare_model
from flugwerk.render import RenderError, check_path, preview_frames, render_job

SAMPLES = Path(__file__).resolve().parents[1] / "samples"


def write_path(folder: Path, **overrides) -> Path:
    data = orbit_path((0, 0, 1), radius=10, height=3, seconds=2)  # 50 Bilder
    data.update(overrides)
    target = folder / "path.json"
    target.write_text(json.dumps(data), encoding="utf-8")
    return target


# ---------------------------------------------------------------------------
# path.json prüfen
# ---------------------------------------------------------------------------


def test_valid_path_is_accepted(tmp_path):
    data = check_path(write_path(tmp_path))
    assert data["frames"] == 50
    assert len(data["camera"]) == 50


def _camera(frames: int = 50) -> list:
    return orbit_path((0, 0, 1), radius=10, height=3, seconds=frames / 25)["camera"]


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"format": 2}, "format 2"),
        ({"format": True}, "format True"),  # True == 1 in Python, trotzdem kein Format
        ({"format": 1.0}, "format 1.0"),
        ({"fps": 0}, "fps must be an integer from 1"),
        ({"fps": 25.0}, "fps must be an integer"),
        ({"frames": 1}, "frames must be an integer from 2"),
        ({"frames": True}, "frames must be an integer"),
        ({"focal_length_mm": 2}, "focal_length_mm"),
        ({"focal_length_mm": "28"}, "focal_length_mm"),
        ({"frames": 51}, "exactly 51 camera entries"),
        ({"camera": "keine"}, "has none"),
    ],
)
def test_bad_path_header_is_rejected(tmp_path, override, message):
    with pytest.raises(RenderError, match=message):
        check_path(write_path(tmp_path, **override))


def _with_entry(index: int, **changes) -> list:
    cameras = _camera()
    cameras[index] = {**cameras[index], **changes}
    return cameras


@pytest.mark.parametrize(
    ("cameras", "message"),
    [
        (_with_entry(3, frame=5), "Camera entry 4 has frame=5"),
        (_with_entry(0, frame=True), "frame=True"),
        (_with_entry(0, frame=1.0), "frame=1.0"),
        (_with_entry(2, location=[10**400, 0, 0]), "location must be a list of 3 numbers"),
        (_with_entry(2, location=[0, 0]), "location must be a list of 3 numbers"),
        (
            _with_entry(2, location=[0, 0, 0], look_at=[10**200, 0, 0]),
            "more than 10,000 km from the origin",
        ),
        (_with_entry(2, location=[2e7, 0, 0]), "location .* more than 10,000 km from the origin"),
        (_with_entry(2, look_at=[0, 0, float("nan")]), "look_at must"),
        (_with_entry(2, location=[1, 2, 3], look_at=[1, 2, 3]), "look-at point are the same"),
        (_with_entry(2, location=[1, 2, 30], look_at=[1, 2, 0]), "straight up or down"),
        ([*_camera()[:49], "kaputt"], "Camera entry 50 must be an object"),
    ],
)
def test_bad_camera_entries_are_rejected(tmp_path, cameras, message):
    with pytest.raises(RenderError, match=message):
        check_path(write_path(tmp_path, camera=cameras))


def test_land_coordinates_are_still_allowed(tmp_path):
    """Österreichische Landeskoordinaten (~5.300.000 m) sind noch erlaubt (T-026 verschiebt sie)."""
    cameras = _camera()
    for entry in cameras:
        entry["location"] = [entry["location"][0] - 50_000, entry["location"][1] + 5_300_000, 20]
        entry["look_at"] = [-50_000, 5_300_000, 0]
    check_path(write_path(tmp_path, camera=cameras))


def test_missing_or_broken_path_file(tmp_path):
    with pytest.raises(RenderError, match="is missing. Plan the flight first"):
        check_path(tmp_path / "path.json")
    (tmp_path / "path.json").write_text("{kaputt", encoding="utf-8")
    with pytest.raises(RenderError, match="not valid JSON"):
        check_path(tmp_path / "path.json")


def test_preview_frames_spread_evenly():
    assert preview_frames(500) == [1, 63, 126, 188, 250, 313, 375, 438, 500]
    assert preview_frames(9) == list(range(1, 10))
    assert preview_frames(2)[0] == 1 and preview_frames(2)[-1] == 2


def test_preview_frames_same_in_core_and_worker():
    """Der Worker hat eine eigene Kopie (er darf flugwerk nicht importieren). Beide gleich?"""
    source = (render.WORKER).read_text(encoding="utf-8")
    tree = ast.parse(source)
    wanted = {"PREVIEW_COUNT", "preview_frames"}
    nodes = [
        n
        for n in tree.body
        if (isinstance(n, ast.FunctionDef) and n.name in wanted)
        or (isinstance(n, ast.Assign) and getattr(n.targets[0], "id", None) in wanted)
    ]
    namespace: dict = {}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "worker", "exec"), namespace)
    for frames in (2, 9, 50, 500, 1237):
        assert namespace["preview_frames"](frames) == preview_frames(frames)


# ---------------------------------------------------------------------------
# render_job ohne Blender (Worker wird ersetzt)
# ---------------------------------------------------------------------------


@pytest.fixture
def job(tmp_path):
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    (job_dir / "scene.blend").write_bytes(b"BLENDER")
    write_path(job_dir)
    write_layers(job_dir)
    return job_dir


def write_layers(job_dir: Path) -> None:
    """Kleinste layers.json, wie prepare sie schreibt: der Standard-Look 'realistic' braucht sie."""
    box = {"min": [-10.0, -10.0, 0.0], "max": [10.0, 10.0, 5.0]}
    layers = {
        "format": 1,
        "bbox": box,
        "layers": [
            {"name": "Haus", "path": "Haus", "triangles": 12, "bbox": box},
            {"name": "Boden", "path": "Boden", "triangles": 2,
             "bbox": {"min": [-10.0, -10.0, 0.0], "max": [10.0, 10.0, 0.0]}},
        ],
        "materials": [],
    }  # fmt: skip
    (job_dir / "layers.json").write_text(json.dumps(layers), encoding="utf-8")


@pytest.fixture
def fake_worker(monkeypatch):
    calls = []

    def fake(_exe, _script, args, **_kwargs):
        calls.append(args)
        out = Path(args[args.index("--out-dir") + 1])
        if args[args.index("--mode") + 1] == "preview":
            (out / "preview").mkdir(exist_ok=True)
            for i in range(1, 10):
                (out / "preview" / f"frame_{i:02d}.png").write_bytes(b"png")
        else:
            (out / "video.mp4").write_bytes(b"mp4")
        return {"ok": True, "seconds": 1.5}

    monkeypatch.setattr(render, "run_worker", fake)
    return calls


def test_preview_with_fake_worker(job, fake_worker, tmp_path):
    result = render_job(job, "preview", blender=Path("blender.exe"), jobs_root=tmp_path)
    assert [f.name for f in result.files] == [f"frame_{i:02d}.png" for i in range(1, 10)]
    assert result.frames == preview_frames(50)
    assert result.seconds == 1.5
    assert not (job / ".flugwerk.lock").exists()


def test_video_removes_old_results_first(job, fake_worker, tmp_path, monkeypatch):
    (job / "video.mp4").write_bytes(b"altes Video")
    (job / "_video_tmp").mkdir()
    (job / "_video_tmp" / "video_0001-0050.mp4").write_bytes(b"Rest")

    def worker_that_writes_nothing(*_args, **_kwargs):
        return {"ok": True}

    monkeypatch.setattr(render, "run_worker", worker_that_writes_nothing)
    with pytest.raises(RenderError, match=r"did not write all files.*video\.mp4"):
        render_job(job, "video", blender=Path("blender.exe"), jobs_root=tmp_path)
    assert not (job / "video.mp4").exists()  # altes Video sieht nie wie ein neues aus
    assert not (job / "_video_tmp" / "video_0001-0050.mp4").exists()


def test_preview_folder_must_be_real_folder(job, fake_worker, tmp_path):
    (job / "preview").write_text("keine Mappe", encoding="utf-8")
    with pytest.raises(RenderError, match="not a normal folder"):
        render_job(job, "preview", blender=Path("blender.exe"), jobs_root=tmp_path)
    assert fake_worker == []


@pytest.mark.parametrize(
    "name", ["_video_render_Vergleich.mp4", "_video_render_2025-2026.mp4", "video_0001-0050.mp4"]
)
def test_video_keeps_users_own_mp4(job, fake_worker, tmp_path, name):
    """Aufgeräumt wird nur im eigenen Zwischenordner _video_tmp, nie im Auftragsordner."""
    own = job / name
    own.write_bytes(b"mein Video")
    render_job(job, "video", blender=Path("blender.exe"), jobs_root=tmp_path)
    assert own.read_bytes() == b"mein Video"


@pytest.mark.skipif(sys.platform != "win32", reason="Junctions gibt es nur unter Windows")
def test_video_temp_folder_junction_is_refused(job, fake_worker, tmp_path):
    import _winapi

    elsewhere = tmp_path / "fremde_videos"
    elsewhere.mkdir()
    (elsewhere / "urlaub.mp4").write_bytes(b"fremdes Video")
    _winapi.CreateJunction(str(elsewhere), str(job / "_video_tmp"))
    try:
        with pytest.raises(RenderError, match="not a normal folder"):
            render_job(job, "video", blender=Path("blender.exe"), jobs_root=tmp_path)
    finally:
        os.rmdir(job / "_video_tmp")  # entfernt nur die Junction, nicht das Ziel
    assert (elsewhere / "urlaub.mp4").read_bytes() == b"fremdes Video"
    assert fake_worker == []


@pytest.mark.skipif(sys.platform != "win32", reason="Junctions gibt es nur unter Windows")
def test_preview_folder_junction_is_refused(job, fake_worker, tmp_path):
    """Eine Junction (mklink /J) sieht wie ein Ordner aus, zeigt aber woandershin."""
    import _winapi

    elsewhere = tmp_path / "fremde_bilder"
    elsewhere.mkdir()
    (elsewhere / "frame_01.png").write_bytes(b"fremdes Bild")
    _winapi.CreateJunction(str(elsewhere), str(job / "preview"))
    try:
        with pytest.raises(RenderError, match="not a normal folder"):
            render_job(job, "preview", blender=Path("blender.exe"), jobs_root=tmp_path)
        assert (elsewhere / "frame_01.png").read_bytes() == b"fremdes Bild"
        assert fake_worker == []
    finally:
        os.rmdir(job / "preview")  # entfernt nur die Junction, nicht das Ziel


def test_cli_mode_typo_gives_german_message(job, capsys):
    from flugwerk.render import main

    assert main([str(job), "--mode", "vido"]) == 1
    assert "Unknown mode 'vido'" in capsys.readouterr().out


def test_preview_folder_symlink_is_refused(job, fake_worker, tmp_path):
    elsewhere = tmp_path / "anderswo"
    elsewhere.mkdir()
    try:
        (job / "preview").symlink_to(elsewhere, target_is_directory=True)
    except OSError:
        pytest.skip("Symbolische Verknüpfungen brauchen hier Admin-Rechte oder Entwicklermodus")
    with pytest.raises(RenderError, match="not a normal folder"):
        render_job(job, "preview", blender=Path("blender.exe"), jobs_root=tmp_path)
    assert list(elsewhere.iterdir()) == []


def test_unknown_mode(job, tmp_path):
    with pytest.raises(RenderError, match="Unknown mode"):
        render_job(job, "kino", blender=Path("blender.exe"), jobs_root=tmp_path)


def test_job_dir_outside_jobs_root(job, tmp_path):
    with pytest.raises(RenderError, match="subfolder"):
        render_job(job, "preview", blender=Path("blender.exe"), jobs_root=tmp_path / "anderswo")


def test_missing_scene_blend(job, fake_worker, tmp_path):
    (job / "scene.blend").unlink()
    with pytest.raises(RenderError, match="prepare"):
        render_job(job, "preview", blender=Path("blender.exe"), jobs_root=tmp_path)
    assert fake_worker == []


def test_locked_job_dir(job, fake_worker, tmp_path):
    (job / ".flugwerk.lock").write_text("1", encoding="utf-8")
    with pytest.raises(
        RenderError, match="step \\(prepare, preview or video\\) is already running"
    ):
        render_job(job, "preview", blender=Path("blender.exe"), jobs_root=tmp_path)
    assert fake_worker == []


def test_worker_errors_become_render_errors(job, tmp_path, monkeypatch):
    def failing(*_args, **_kwargs):
        raise BlenderError("Worker render.py fehlgeschlagen: kaputt")

    monkeypatch.setattr(render, "run_worker", failing)
    with pytest.raises(RenderError, match="kaputt"):
        render_job(job, "preview", blender=Path("blender.exe"), jobs_root=tmp_path)
    assert not (job / ".flugwerk.lock").exists()


# ---------------------------------------------------------------------------
# Mit echtem Blender
# ---------------------------------------------------------------------------


def png_size(path: Path) -> tuple[int, int]:
    with path.open("rb") as f:
        header = f.read(24)
    assert header[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", header[16:24])


@pytest.fixture(scope="module")
def prepared_example(tmp_path_factory):
    root = tmp_path_factory.mktemp("jobs")
    if find_blender() is None:
        pytest.skip("Blender nicht installiert")
    prepare_model(SAMPLES / "beispiel.3dm", root / "beispiel", jobs_root=root)
    return root


@pytest.mark.blender
def test_real_preview(prepared_example):
    job_dir = prepared_example / "beispiel"
    write_orbit_for_layers(job_dir, seconds=4)
    result = render_job(job_dir, "preview", jobs_root=prepared_example)
    assert len(result.files) == 9
    assert all(png_size(f) == (640, 360) for f in result.files)
    assert result.frames == preview_frames(100)


@pytest.mark.blender
def test_real_short_video(prepared_example):
    job_dir = prepared_example / "beispiel"
    write_orbit_for_layers(job_dir, seconds=2)
    result = render_job(job_dir, "video", jobs_root=prepared_example)
    video = result.files[0]
    assert video.name == "video.mp4"
    with video.open("rb") as f:
        assert f.read(12)[4:8] == b"ftyp"  # MP4-Kennung
    assert video.stat().st_size > 10_000
    assert not (job_dir / "_video_tmp").exists()  # Zwischenordner wieder weg


@pytest.mark.blender
def test_real_worker_rejects_empty_scene(tmp_path):
    """Eine scene.blend ohne Modell gibt eine klare Meldung statt eines leeren Videos."""
    exe = find_blender()
    assert exe is not None
    job_dir = tmp_path / "leer"
    job_dir.mkdir()
    empty_blend = job_dir / "scene.blend"
    script = tmp_path / "leer.py"
    script.write_text(
        "import bpy, sys\nbpy.ops.wm.read_factory_settings(use_empty=True)\n"
        f"bpy.ops.wm.save_as_mainfile(filepath=r'{empty_blend}')\n"
        "print('FLUGWERK_RESULT {\"ok\": true}')\n",
        encoding="utf-8",
    )
    from flugwerk.blender import run_worker

    run_worker(exe, script, [], timeout_s=120)
    write_path(job_dir)
    write_layers(job_dir)
    with pytest.raises(RenderError, match="no visible model"):
        render_job(job_dir, "preview", jobs_root=tmp_path)


@pytest.mark.blender
def test_real_camera_has_level_horizon(tmp_path):
    """Roll = 0: Die x-Achse der Kamera (im Bild waagrecht) liegt immer waagrecht in der Welt."""
    exe = find_blender()
    assert exe is not None
    script = tmp_path / "horizont.py"
    script.write_text(
        f"""import json, math, sys
sys.path.insert(0, r"{render.WORKER.parent}")
from mathutils import Vector
import render
worst = 0.0
previous = None
for i in range(360):
    a = math.radians(i * 7)
    location = Vector((20 * math.cos(a), 20 * math.sin(a), 2 + 30 * (i % 5)))
    target = Vector((math.sin(i), math.cos(i), 1.0))
    euler = render.look_rotation(location, target, previous)
    previous = euler
    m = euler.to_matrix()
    worst = max(worst, abs(m.col[0].z))                       # Bild-x waagrecht?
    forward = -m.col[2]
    worst = max(worst, (forward - (target - location).normalized()).length)  # zielt richtig?
print("FLUGWERK_RESULT " + json.dumps({{"ok": True, "worst": worst}}))
""",
        encoding="utf-8",
    )
    from flugwerk.blender import run_worker

    result = run_worker(exe, script, [], timeout_s=120)
    assert result["worst"] < 1e-5


@pytest.mark.blender
def test_real_worker_big_coordinates_and_far_camera(tmp_path):
    """Landeskoordinaten: 10 cm seitlicher Abstand bei y = 5 400 000 ist kein senkrechter Blick.
    Sichtweite: Eine Kamera 2 km vor einem 10-m-Haus muss das Haus noch sehen."""
    exe = find_blender()
    assert exe is not None
    script = tmp_path / "weit.py"
    script.write_text(
        f"""import json, sys
sys.path.insert(0, r"{render.WORKER.parent}")
from mathutils import Vector
import render
euler = render.look_rotation([0, 5400000, 10], [0, 5400000.1, 0], None)
forward = -euler.to_matrix().col[2]
path = {{"camera": [{{"location": [2000, 0, 5]}}, {{"location": [1500, 0, 5]}}]}}
clip = render.clip_end_for(path, Vector((-5, -5, 0)), Vector((5, 5, 10)), minimum=1500)
print("FLUGWERK_RESULT " + json.dumps({{"ok": True, "forward": list(forward), "clip": clip}}))
""",
        encoding="utf-8",
    )
    from flugwerk.blender import run_worker

    result = run_worker(exe, script, [], timeout_s=120)
    assert result["forward"][1] > 0.005  # schaut leicht nach +y, nicht genau senkrecht
    assert result["forward"][2] < -0.99
    assert result["clip"] >= 2005  # fernste Hausecke ist ~2005 m entfernt
