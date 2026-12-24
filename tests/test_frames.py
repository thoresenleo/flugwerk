"""Tests für das Video als Einzelbilder (T-053): Fortsetzen nach Abbruch, Stufen, Probe.

Ohne Blender: Der Worker wird durch fake_worker ersetzt. Er macht, was der echte Worker tut:
Bilder in --frames-dir schreiben (vorhandene überspringen), dann die MP4. Mit stop_after bricht
er nach so vielen neuen Bildern ab, wie ein Laptop, der ausgeht.
Der echte Durchlauf mit Blender steht ganz unten (@pytest.mark.blender).
"""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

import pytest
from test_render import write_layers, write_path

from flugwerk import render
from flugwerk.blender import BlenderError
from flugwerk.cli import _frame_range
from flugwerk.cli import main as cli_main
from flugwerk.render import (
    FRAMES_MANIFEST,
    TIMEOUTS_S,
    RenderError,
    frame_file,
    frames_dir,
    frames_done,
    render_job,
)

FRAMES = 50  # so viele Bilder hat der Flug aus write_path


@pytest.fixture
def job(tmp_path):
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    (job_dir / "scene.blend").write_bytes(b"BLENDER")
    write_path(job_dir)
    write_layers(job_dir)
    return job_dir


class FakeWorker:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.timeouts: list[float] = []
        self.stop_after: int | None = None  # nach so vielen neuen Bildern "Laptop aus"

    def __call__(self, _exe, _script, args, timeout_s=600, **_kwargs):
        self.calls.append(args)
        self.timeouts.append(timeout_s)
        value = {a: args[i + 1] for i, a in enumerate(args) if a.startswith("--")}
        folder = Path(value["--frames-dir"])
        first, last = int(value.get("--first", 1)), int(value.get("--last", FRAMES))
        rendered, skipped = [], 0
        for frame in range(first, last + 1):
            target = folder / f"frame_{frame:04d}.png"
            if target.exists():
                skipped += 1
                continue
            if self.stop_after is not None and len(rendered) == self.stop_after:
                (folder / f"frame_{frame:04d}.part.png").write_bytes(b"halb")
                raise BlenderError("Blender did not answer within 10 s (render.py).")
            target.write_bytes(f"{value['--stage']} {frame}".encode())
            rendered.append(2.0)
        (Path(value["--out-dir"]) / value["--video-file"]).write_bytes(b"mp4")
        return {"ok": True, "seconds": 3.0, "rendered": len(rendered), "skipped": skipped,
                "frame_seconds": rendered, "device": "OPTIX: Testkarte"}  # fmt: skip


@pytest.fixture
def worker(monkeypatch) -> FakeWorker:
    fake = FakeWorker()
    monkeypatch.setattr(render, "run_worker", fake)
    return fake


def _video(job: Path, **kwargs) -> render.RenderResult:
    return render_job(job, "video", blender=Path("blender.exe"), jobs_root=job.parent, **kwargs)


# --- Benennung gleich in Kern und Worker ---------------------------------------------------


def test_frame_file_same_in_core_and_worker():
    """Der Worker hat eine eigene Kopie (er darf flugwerk nicht importieren). Beide gleich?"""
    tree = ast.parse(render.WORKER.read_text(encoding="utf-8"))
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "frame_file"]
    namespace: dict = {"os": __import__("os")}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "worker", "exec"), namespace)
    for frame in (1, 42, 1125, 9999):
        assert Path(namespace["frame_file"]("ordner", frame)) == frame_file(Path("ordner"), frame)


# --- Ein ganzes Video ----------------------------------------------------------------------


def test_video_renders_all_frames_then_cleans_up(job, worker):
    result = _video(job)
    assert result.files == [job / "video.mp4"]
    assert (result.stage, result.rendered, result.skipped) == ("standard", FRAMES, 0)
    assert result.seconds_per_frame == 2.0
    assert result.device == "OPTIX: Testkarte"
    args = worker.calls[0]
    assert args[args.index("--stage") + 1] == "standard"
    assert Path(args[args.index("--frames-dir") + 1]) == frames_dir(job, "standard")
    assert "--first" not in args  # ganzer Flug
    # Nach der fertigen MP4 sind die Einzelbilder weg (mehrere GB, nur zum Fortsetzen nötig).
    assert not frames_dir(job, "standard").exists()


def test_abort_and_resume(job, worker):
    """Akzeptanzkriterium: Abbruch mitten im Video, dann geht es beim nächsten Bild weiter."""
    worker.stop_after = 20
    with pytest.raises(RenderError, match="did not answer"):
        _video(job)
    folder = frames_dir(job, "standard")
    assert frames_done(job, "standard") == 20
    assert (folder / "frame_0021.part.png").exists()  # halbes Bild vom Abbruch
    assert not (job / "video.mp4").exists()

    worker.stop_after = None
    result = _video(job)
    assert (result.rendered, result.skipped) == (FRAMES - 20, 20)
    assert (job / "video.mp4").exists()


def test_half_written_frame_is_never_kept(job, worker):
    """Ein halbes Bild vom Abbruch (*.part.png) kommt vor dem nächsten Lauf weg."""
    worker.stop_after = 5
    with pytest.raises(RenderError):
        _video(job)
    folder = frames_dir(job, "standard")
    assert (folder / "frame_0006.part.png").exists()
    worker.stop_after = None
    _video(job, frame_range=(1, 10))  # Probe: Bilder bleiben liegen
    assert not list(folder.glob("*.part.png"))
    assert frames_done(job, "standard") == 10


@pytest.mark.parametrize("change", ["path", "look", "worker"])
def test_old_frames_of_another_flight_are_not_reused(job, worker, monkeypatch, tmp_path, change):
    """Neuer Flug, anderer Look oder neuer Worker-Code: alte Bilder dürfen nicht hineinrutschen."""
    worker.stop_after = 20
    with pytest.raises(RenderError):
        _video(job)
    worker.stop_after = None
    look = "realistic"
    if change == "path":
        write_path(job, focal_length_mm=30)  # neuer Plan
    elif change == "look":
        look = "white"
    else:
        changed = tmp_path / "look_real.py"
        changed.write_text("# neue Version", encoding="utf-8")
        monkeypatch.setattr(render, "WORKER_FILES", (render.WORKER, changed))
    result = _video(job, look=look)
    assert result.skipped == 0


def test_stages_keep_their_own_frames(job, worker):
    worker.stop_after = 10
    with pytest.raises(RenderError):
        _video(job, stage="final")
    with pytest.raises(RenderError):
        _video(job)  # standard
    assert frames_done(job, "final") == 10 and frames_done(job, "standard") == 10
    assert (frames_dir(job, "final") / "frame_0001.png").read_bytes() == b"final 1"
    manifest = json.loads((frames_dir(job, "final") / FRAMES_MANIFEST).read_text("utf-8"))
    assert manifest["stage"] == "final"


def test_final_stage_gets_long_time_limit(job, worker):
    _video(job, stage="final")
    _video(job)
    assert worker.timeouts == [TIMEOUTS_S["final"], TIMEOUTS_S["video"]]


# --- Probe: 30 Bilder am Stück --------------------------------------------------------------


def test_probe_renders_range_and_keeps_frames_for_later(job, worker):
    (job / "video.mp4").write_bytes(b"fertiges Video")
    result = _video(job, frame_range=(1, 30))
    assert result.files == [job / "probe_standard.mp4"]
    assert result.frames == list(range(1, 31))
    args = worker.calls[0]
    assert args[args.index("--first") + 1] == "1" and args[args.index("--last") + 1] == "30"
    assert frames_done(job, "standard") == 30  # bleiben für das ganze Video
    assert (job / "video.mp4").read_bytes() == b"fertiges Video"  # Probe ersetzt kein Video

    whole = _video(job)
    assert (whole.rendered, whole.skipped) == (FRAMES - 30, 30)


@pytest.mark.parametrize("frame_range", [(0, 30), (30, 30), (40, 20), (1, FRAMES + 1), (1.0, 30)])
def test_bad_probe_range_is_refused(job, worker, frame_range):
    with pytest.raises(RenderError, match="Frame range"):
        _video(job, frame_range=frame_range)
    assert worker.calls == []


def test_unknown_stage(job, worker):
    with pytest.raises(RenderError, match="Unknown stage 'ultra'"):
        _video(job, stage="ultra")


@pytest.mark.skipif(sys.platform != "win32", reason="Junctions gibt es nur unter Windows")
def test_frames_folder_junction_is_refused(job, worker, tmp_path):
    import _winapi

    elsewhere = tmp_path / "fremde_bilder"
    elsewhere.mkdir()
    (elsewhere / "frame_0001.png").write_bytes(b"fremdes Bild")
    _winapi.CreateJunction(str(elsewhere), str(frames_dir(job, "standard")))
    try:
        with pytest.raises(RenderError, match="not a normal folder"):
            _video(job)
    finally:
        import os

        os.rmdir(frames_dir(job, "standard"))  # entfernt nur die Junction
    assert (elsewhere / "frame_0001.png").read_bytes() == b"fremdes Bild"
    assert worker.calls == []


# --- Befehlszeile --------------------------------------------------------------------------


@pytest.mark.parametrize(("text", "expected"), [("1-30", (1, 30)), ("10–40", (10, 40))])
def test_frame_range_text(text, expected):
    assert _frame_range(text) == expected


@pytest.mark.parametrize("text", ["30", "a-b", "30-1", "0-10", "1-2-3"])
def test_frame_range_text_errors_in_german(text):
    with pytest.raises(ValueError, match="--frames"):
        _frame_range(text)


def test_cli_video_resumes_and_reports(job, worker, monkeypatch, capsys):
    monkeypatch.setattr(render, "JOBS_ROOT", job.parent)
    monkeypatch.setattr(render, "find_blender", lambda: Path("blender.exe"))
    worker.stop_after = 12
    assert cli_main(["video", str(job)]) == 1
    out = capsys.readouterr().out
    assert "resumes" in out
    worker.stop_after = None
    assert cli_main(["video", str(job), "--stage", "standard"]) == 0
    out = capsys.readouterr().out
    assert "12 frames are already done" in out
    assert f"newly rendered: {FRAMES - 12} frames, skipped: 12" in out


def test_cli_video_unknown_job(tmp_path, capsys):
    assert cli_main(["video", str(tmp_path / "gibtsnicht")]) == 1
    assert "not found" in capsys.readouterr().out


# --- Echter Durchlauf mit Blender ---------------------------------------------------------


@pytest.fixture(scope="module")
def real_job(tmp_path_factory):
    from flugwerk.blender import find_blender
    from flugwerk.prepare import prepare_model

    if find_blender() is None:
        pytest.skip("Blender nicht installiert")
    root = tmp_path_factory.mktemp("jobs")
    samples = Path(__file__).resolve().parents[1] / "samples"
    prepare_model(samples / "beispiel.3dm", root / "beispiel", jobs_root=root)
    return root / "beispiel"


@pytest.mark.blender
def test_real_abort_and_resume(real_job):
    """Blender wird mitten im Video hart beendet (Zeitlimit), dann geht es dort weiter."""
    from orbit_path import write_orbit_for_layers

    write_orbit_for_layers(real_job, seconds=4)  # 100 Bilder
    root = real_job.parent
    with pytest.raises(RenderError, match="did not answer"):
        render_job(real_job, "video", look="white", jobs_root=root, timeout_s=25)
    before = frames_done(real_job, "standard")
    assert 0 < before < 100, before
    result = render_job(real_job, "video", look="white", jobs_root=root)
    assert (result.skipped, result.rendered) == (before, 100 - before)
    with result.files[0].open("rb") as f:
        assert f.read(12)[4:8] == b"ftyp"  # MP4-Kennung
    assert not frames_dir(real_job, "standard").exists()  # aufgeräumt


@pytest.mark.blender
def test_real_final_stage_probe(real_job):
    """Stufe final: Cycles mit Denoiser, 3 Bilder als Probe in voller Größe."""
    from orbit_path import write_orbit_for_layers
    from PIL import Image

    write_orbit_for_layers(real_job, seconds=2)
    result = render_job(real_job, "video", look="white", stage="final", frame_range=(1, 3),
                        jobs_root=real_job.parent)  # fmt: skip
    assert result.files == [real_job / "probe_final.mp4"]
    assert result.rendered == 3 and result.seconds_per_frame
    assert result.device  # "OPTIX: ..." auf dem Entwicklungsrechner, "CPU" ohne Grafikkarte
    image = Image.open(frame_file(frames_dir(real_job, "final"), 2))
    assert image.size == (1920, 1080)


@pytest.mark.parametrize(
    ("frames", "stage", "expected"),
    [(25, "standard", "about 2 minutes"), (200, "standard", "about 12 minutes"),
     (1125, "standard", "about 1 hour"), (1125, "final", "about 2 hours 8 minutes")],
)  # fmt: skip
def test_time_estimate_in_words(frames, stage, expected):
    from flugwerk.render import estimate_text

    assert estimate_text(frames, stage) == expected
