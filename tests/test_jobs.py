"""Tests für den ganzen Auftrag 'flugwerk orbit' (T-015), ohne Blender (Fake-Worker)."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image
from scenes import write_scene

from flugwerk import jobs
from flugwerk.jobs import JobError, run_flight_job, run_orbit_job
from flugwerk.shots import ApproachSettings, OrbitSettings, RiseSettings


@pytest.fixture
def model_file(tmp_path):
    model = tmp_path / "haus.3dm"
    model.write_bytes(b"3D Geometry File Format")  # Inhalt egal, prepare ist gefälscht
    return model


@pytest.fixture
def fake_blender(monkeypatch):
    """prepare schreibt eine Testszene, render legt Platzhalter-Bilder bzw. ein Video an."""
    state = SimpleNamespace(calls=[], scene="haus_mit_baum")
    calls = state.calls

    def prepare(model, job_dir, **_kwargs):
        calls.append("prepare")
        write_scene(state.scene, Path(job_dir))
        (Path(job_dir) / "scene.blend").write_bytes(b"BLENDER")
        return SimpleNamespace(warnings=[])

    def render(job_dir, mode, **kwargs):
        calls.append((mode, kwargs.get("look")))
        if mode == "preview":
            (job_dir / "preview").mkdir(exist_ok=True)
            for i in range(1, 10):
                Image.new("RGB", (640, 360), (200, 200, 200)).save(
                    job_dir / "preview" / f"frame_{i:02d}.png"
                )
            return SimpleNamespace(files=[], seconds=1.0, image_problems=())
        (job_dir / "video.mp4").write_bytes(b"mp4")
        return SimpleNamespace(
            files=[job_dir / "video.mp4"],
            seconds=12.0,
            seconds_per_frame=0.5,
            image_problems=("image check test message",),
        )

    monkeypatch.setattr(jobs, "prepare_model", prepare)
    monkeypatch.setattr(jobs, "render_job", render)
    return state


def test_one_command_makes_video(model_file, fake_blender, tmp_path):
    lines = []
    job = run_orbit_job(model_file, ziel="Haus", jobs_root=tmp_path / "jobs", log=lines.append)
    assert fake_blender.calls == ["prepare", ("preview", "realistic"), ("video", "realistic")]
    assert job.job_dir.parent == tmp_path / "jobs" and job.job_dir.name.endswith("_haus")
    assert job.video == job.job_dir / "video.mp4"
    assert job.sheet == job.job_dir / "preview_sheet.png" and job.sheet.is_file()
    path = json.loads((job.job_dir / "path.json").read_text(encoding="utf-8"))
    assert path["frames"] == 500
    warnings = json.loads((job.job_dir / "warnings.json").read_text(encoding="utf-8"))
    assert warnings["ok"] is True
    assert warnings["warnings"] == []  # ruhiger Standard-Orbit (T-055)
    assert any(line.startswith("4/4") for line in lines)
    assert "  Image check: image check test message" in lines  # Meldungen kommen beim Nutzer an


def test_preview_only_and_materials(model_file, fake_blender, tmp_path):
    job = run_orbit_job(
        model_file, look="materials", preview_only=True, jobs_root=tmp_path, log=lambda _: None
    )
    assert fake_blender.calls == ["prepare", ("preview", "materials")]
    assert job.video is None and job.target == "whole model"


def test_approach_writes_checked_preview(model_file, fake_blender, tmp_path):
    job = run_flight_job(
        model_file, ziel="Haus", settings=ApproachSettings(seconds=6),
        preview_only=True, jobs_root=tmp_path, log=lambda _: None,
    )  # fmt: skip
    assert fake_blender.calls == ["prepare", ("preview", "realistic")]
    assert job.sheet.is_file() and job.video is None
    path = json.loads((job.job_dir / "path.json").read_text(encoding="utf-8"))
    assert path["frames"] == 150
    assert path["camera"][0]["look_at"] == path["camera"][-1]["look_at"]
    warnings = json.loads((job.job_dir / "warnings.json").read_text(encoding="utf-8"))
    assert warnings["ok"] and warnings["metrics"]["min_distance_m"] >= 1.5


def test_rise_writes_checked_preview_with_short_duration_note(model_file, fake_blender, tmp_path):
    job = run_flight_job(
        model_file, ziel="Haus", settings=RiseSettings(seconds=2),
        preview_only=True, jobs_root=tmp_path, log=lambda _: None,
    )  # fmt: skip
    assert fake_blender.calls == ["prepare", ("preview", "realistic")]
    assert job.sheet.is_file() and job.video is None
    path = json.loads((job.job_dir / "path.json").read_text(encoding="utf-8"))
    assert path["frames"] == 50
    assert path["camera"][0]["location"][2] < path["camera"][-1]["location"][2]
    warnings = json.loads((job.job_dir / "warnings.json").read_text(encoding="utf-8"))
    assert warnings["ok"] and warnings["metrics"]["max_turn_deg_s"] <= 20
    assert any("End pitch" in note for note in warnings["notes"])


def test_enge_gasse_renders_with_warning(model_file, fake_blender, tmp_path):
    fake_blender.scene = "enge_gasse"
    job = run_orbit_job(model_file, ziel="Brunnen", jobs_root=tmp_path, log=lambda _: None)
    assert any("raised" in w for w in job.warnings)
    assert any("Start in the" in w for w in job.warnings)  # andere Seite, Gasse entlang
    assert job.video is not None


def test_refused_flight_is_not_rendered(model_file, fake_blender, tmp_path, monkeypatch):
    from flugwerk import checks

    real = checks.check_flight

    def always_too_close(*args, **kwargs):
        report = real(*args, **kwargs)
        report.problems.append(checks.Problem("zu_nah", "Kamera in der Wand", blocking=True))
        return report

    monkeypatch.setattr(checks, "check_flight", always_too_close)
    with pytest.raises(JobError, match="rejected.*warnings.json"):
        run_orbit_job(model_file, jobs_root=tmp_path, log=lambda _: None)
    assert fake_blender.calls == ["prepare"]  # nichts gerendert
    job_dir = next((tmp_path).glob("*_haus"))
    assert json.loads((job_dir / "warnings.json").read_text(encoding="utf-8"))["ok"] is False


def test_unknown_target(model_file, fake_blender, tmp_path):
    with pytest.raises(JobError, match="'Kirche' not found"):
        run_orbit_job(model_file, ziel="Kirche", jobs_root=tmp_path, log=lambda _: None)


def test_bad_look_before_anything_happens(model_file, fake_blender, tmp_path):
    with pytest.raises(JobError, match="Unknown look"):
        run_orbit_job(model_file, look="bunt", jobs_root=tmp_path, log=lambda _: None)
    assert fake_blender.calls == [] and list(tmp_path.glob("*_haus")) == []


def test_short_flight_reduces_sweep(model_file, fake_blender, tmp_path):
    job = run_orbit_job(
        model_file, settings=OrbitSettings(seconds=5, sweep_deg=360), jobs_root=tmp_path,
        log=lambda _: None,
    )  # fmt: skip
    assert any("reduced" in w for w in job.warnings)


@pytest.mark.blender
def test_real_orbit_end_to_end(tmp_path):
    """M1: ein Befehl, kein Klick, fertiges Video (kurz: 2 s, Testmodell)."""
    model = Path(__file__).resolve().parents[1] / "samples" / "test_mm.3dm"
    job = run_orbit_job(
        model, ziel="Gebaeude", settings=OrbitSettings(seconds=2, sweep_deg=40),
        jobs_root=tmp_path, log=lambda _: None,
    )  # fmt: skip
    assert job.video is not None and job.video.stat().st_size > 10_000
    with Image.open(job.sheet) as sheet:
        assert sheet.size[0] > 1900


@pytest.mark.blender
def test_seepark_in_state_coordinates_looks_the_same(tmp_path):
    """T-026-Abnahme: der Seepark, einmal am Ursprung und einmal 5.400.000 m weiter nördlich
    (wie in Landeskoordinaten). Gleicher Flug, gleiche Prüfung, gleiche Vorschau."""
    import numpy as np
    from shifted import shifted_copy

    original = Path(__file__).resolve().parents[1] / "samples" / "seepark.3dm"
    far = shifted_copy(original, tmp_path / "kopie", dy=5_400_000)
    runs = [
        run_orbit_job(model, ziel="Kunst", settings=OrbitSettings(seconds=4), preview_only=True,
                      jobs_root=tmp_path / name, log=lambda _: None)
        for name, model in (("nah", original), ("weit", far))
    ]  # fmt: skip
    near, moved = (json.loads((r.job_dir / "warnings.json").read_text("utf-8")) for r in runs)
    assert moved["ok"] == near["ok"] and moved["corrections"] == near["corrections"]
    assert [w["code"] for w in moved["warnings"]] == [w["code"] for w in near["warnings"]]
    for key, value in near["metrics"].items():
        assert moved["metrics"][key] == pytest.approx(value, abs=0.01), key
    paths = [json.loads((r.job_dir / "path.json").read_text("utf-8")) for r in runs]
    cams = [np.array([c["location"] + c["look_at"] for c in p["camera"]]) for p in paths]
    assert np.abs(cams[0] - cams[1]).max() < 1e-3  # lokal derselbe Flug
    for number in range(1, 10):  # Bildvergleich der 9 Vorschaubilder
        frames = [Image.open(r.job_dir / "preview" / f"frame_{number:02d}.png") for r in runs]
        a, b = (np.asarray(f.convert("RGB"), dtype=float) for f in frames)
        assert np.abs(a - b).mean() < 1.0, f"Vorschaubild {number} weicht ab"
