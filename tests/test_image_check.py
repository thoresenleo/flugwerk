"""Tests für den Bild-TÜV (T-054) und die neuen Tempo-Regeln.

Die Bildfolgen sind künstlich: ein Streifenmuster, das sich ruhig nach rechts schiebt (wie eine
Kamerafahrt). Dazu je Test genau ein Fehler: flaues Licht, weiße Flecken, Rauschen, ein
Helligkeitssprung. So sieht man, dass jede Prüfung genau ihren Fehler findet.
"""

import json

import numpy as np
import pytest
from PIL import Image
from scenes import write_scene

from flugwerk.analysis import find_target, load_model
from flugwerk.checks import (
    EYE_SPEED_MAX_M_S,
    WARNINGS_JSON,
    Problem,
    check_flight,
    eye_level_speed_m_s,
)
from flugwerk.image_check import (
    CHECK_FRAMES_DIR,
    ImageCheckError,
    ImageReport,
    add_to_warnings,
    check_frames,
    check_stills,
    check_video,
)
from flugwerk.path import build_path

W, H = 320, 180
FRAMES = 30  # mehr als 1 s bei 25 fps: so viel braucht die Flimmer-Prüfung für ein Fenster


def scene(t: float, *, light: float = 1.0, lo: float = 10, hi: float = 235) -> np.ndarray:
    """Weiches Streifenmuster, um t Pixel nach rechts verschoben (0–255)."""
    x = np.arange(W)[None, :] + 2.0 * t
    y = np.arange(H)[:, None]
    wave = 0.5 + 0.5 * np.sin(x / 23.0) * np.cos(y / 31.0)
    return np.clip((lo + (hi - lo) * wave) * light, 0, 255)


def save(folder, images) -> list:
    folder.mkdir(parents=True, exist_ok=True)
    files = []
    for i, image in enumerate(images, start=1):
        file = folder / f"frame_{i:04d}.png"
        Image.fromarray(image.astype(np.uint8)).convert("RGB").save(file)
        files.append(file)
    return files


def codes(report: ImageReport) -> list[str]:
    return [p.code for p in report.problems]


def test_calm_sequence_passes(tmp_path):
    report = check_frames(save(tmp_path, [scene(t) for t in range(FRAMES)]), fps=25)
    assert report.ok and report.problems == []
    assert report.frames == FRAMES
    assert report.metrics["flicker_ratio_max"] < 0.5


def test_flat_light_is_found(tmp_path):
    """Kein Pixel dunkler als 150: so sieht das Weißmodell ohne Sonne aus."""
    files = save(tmp_path, [scene(t, lo=150) for t in range(FRAMES)])
    report = check_frames(files, fps=25)
    assert codes(report) == ["flau"]
    assert not report.problems[0].blocking  # Warnung, kein Verbot
    assert "'realistic' look" in report.problems[0].message


def test_burnt_spots_are_found(tmp_path):
    images = []
    for t in range(FRAMES):
        image = scene(t)
        image[:40, :40] = 255  # 1600 von 57600 Pixeln = 2,8 % ganz weiß
        images.append(image)
    assert "ausgebrannt" in codes(check_frames(save(tmp_path, images), fps=25))


def test_noise_flicker_is_found(tmp_path):
    """Neues Rauschen in jedem Bild, wie Cycles ohne Denoiser."""
    rng = np.random.default_rng(1)
    images = [scene(t) + rng.normal(0, 25, (H, W)) for t in range(FRAMES)]  # deutlich sichtbar
    report = check_frames(save(tmp_path, images), fps=25)
    assert "flimmern" in codes(report)
    assert report.metrics["flicker_ratio_max"] > 0.5


def test_brightness_jump_is_found(tmp_path):
    images = [scene(t, light=1.12 if t == 15 else 1.0) for t in range(FRAMES)]
    assert "helligkeit_springt" in codes(check_frames(save(tmp_path, images), fps=25))


def test_fade_from_black_is_not_a_jump(tmp_path):
    """Blende über 1 s aus Schwarz: Die Helligkeit steigt stetig, das ist kein Flackern."""
    images = [scene(t, light=min(1.0, 0.05 + t / 25)) for t in range(FRAMES)]
    report = check_frames(save(tmp_path, images), fps=25)
    assert "helligkeit_springt" not in codes(report)


def test_hard_cut_is_not_flicker(tmp_path):
    """Am Schnitt springt das Bild absichtlich. Mit cuts aus path.json ist das kein Fehler.

    Auch ohne Angabe nicht: Die Helligkeit springt nur in eine Richtung (T-055)."""
    images = [scene(t) if t < 15 else np.flipud(scene(t, light=0.8)) for t in range(FRAMES)]
    files = save(tmp_path, images)
    assert check_frames(files, fps=25, cuts=[16]).ok  # Bild 16 ist das erste nach dem Schnitt
    assert check_frames(files, fps=25).ok


def test_stills_check_only_light(tmp_path):
    """Die 9 Vorschaubilder: Licht ja, Flimmern nein (die Bilder liegen weit auseinander)."""
    rng = np.random.default_rng(2)
    files = save(tmp_path, [scene(t * 20) + rng.normal(0, 14, (H, W)) for t in range(9)])
    report = check_stills(files)
    assert report.ok and report.frames == 9
    assert "flicker_ratio_max" not in report.metrics
    flat = save(tmp_path / "flau", [scene(t * 20, lo=150) for t in range(9)])
    assert codes(check_stills(flat)) == ["flau"]
    assert "preview frame" in check_stills(flat).problems[0].message


def test_too_few_frames_is_a_clear_error(tmp_path):
    files = save(tmp_path, [scene(0), scene(1)])
    with pytest.raises(ImageCheckError, match="At least 3 frames"):
        check_frames(files)


def test_add_to_warnings_keeps_flight_warnings(tmp_path):
    flight = {"code": "drehen_unruhig", "message": "dreht schnell", "blocking": False}
    old_image = {"code": "flau", "message": "alt", "blocking": False}
    (tmp_path / WARNINGS_JSON).write_text(
        json.dumps({"format": 1, "ok": True, "warnings": [flight, old_image]}), encoding="utf-8"
    )
    report = ImageReport(30, {"flicker_ratio_max": 0.7}, [Problem("flimmern", "neu", False)])
    add_to_warnings(tmp_path, report, source="video")
    data = json.loads((tmp_path / WARNINGS_JSON).read_text(encoding="utf-8"))
    assert [w["code"] for w in data["warnings"]] == ["drehen_unruhig", "flimmern"]  # alt ersetzt
    assert data["image"] == {"source": "video", "frames": 30, "ok": False,
                             "flicker_ratio_max": 0.7}  # fmt: skip
    assert data["ok"] is True  # Bild-Warnungen sperren nichts


def test_add_to_warnings_creates_missing_file(tmp_path):
    add_to_warnings(tmp_path, ImageReport(9), source="preview")
    data = json.loads((tmp_path / WARNINGS_JSON).read_text(encoding="utf-8"))
    assert data["warnings"] == [] and data["image"]["source"] == "preview"


def test_check_video_without_video_is_a_clear_error(tmp_path):
    job = tmp_path / "jobs" / "auftrag"
    job.mkdir(parents=True)
    with pytest.raises(ImageCheckError, match="No video found"):
        check_video(job, jobs_root=tmp_path / "jobs")
    assert not (job / CHECK_FRAMES_DIR).exists()


def test_check_video_only_inside_jobs(tmp_path):
    outside = tmp_path / "irgendwo"
    outside.mkdir()
    (outside / "video.mp4").write_bytes(b"mp4")
    with pytest.raises(ImageCheckError, match="subfolder"):
        check_video(outside, jobs_root=tmp_path / "jobs")


@pytest.mark.blender
def test_check_video_reads_a_real_mp4(tmp_path):
    """Ganzer Weg mit Blender: MP4 bauen, Bilder herausholen, prüfen, Hilfsordner weg."""
    from flugwerk.blender import find_blender, run_worker

    job = tmp_path / "jobs" / "auftrag"
    frames = save(job / "quelle", [scene(t) for t in range(FRAMES)])
    script = tmp_path / "mp4.py"
    script.write_text(
        "import bpy, sys\n"
        "src, out = sys.argv[sys.argv.index('--') + 1:]\n"
        "s = bpy.context.scene\n"
        "s.render.resolution_x, s.render.resolution_y = 320, 180\n"
        "s.render.fps = 25\n"
        "s.sequence_editor_create()\n"
        f"strip = s.sequence_editor.strips.new_image('q', src + '/frame_0001.png', 1, 1)\n"
        f"for i in range(2, {FRAMES + 1}):\n"
        "    strip.elements.append(f'frame_{i:04d}.png')\n"
        f"s.frame_start, s.frame_end = 1, {FRAMES}\n"
        "s.render.image_settings.media_type = 'VIDEO'\n"
        "s.render.ffmpeg.format, s.render.ffmpeg.codec = 'MPEG4', 'H264'\n"
        "s.render.ffmpeg.constant_rate_factor = 'PERC_LOSSLESS'\n"
        "s.render.filepath = out\n"
        "bpy.ops.render.render(animation=True)\n"
        "print('FLUGWERK_RESULT {\"ok\": true}')\n",
        encoding="utf-8",
    )
    run_worker(find_blender(), script, [str(frames[0].parent), str(job / "video.mp4")])
    report = check_video(job, jobs_root=tmp_path / "jobs")
    assert report.frames == FRAMES and report.ok, report.problems
    assert not (job / CHECK_FRAMES_DIR).exists()
    data = json.loads((job / WARNINGS_JSON).read_text(encoding="utf-8"))
    assert data["image"]["source"] == "video"


# --- Tempo-Regeln (VIDEO-REGELN 1) ------------------------------------------------------


@pytest.fixture(scope="module")
def haus(tmp_path_factory):
    model = load_model(write_scene("haus_mit_baum", tmp_path_factory.mktemp("haus")))
    return model, find_target(model, "Haus")


def test_eye_level_walk_too_fast_is_a_warning(haus):
    """Auf Augenhöhe 24 m in 4 s = 6 m/s: viel schneller als gehen (1,2 m/s)."""
    model, target = haus
    path = build_path([(-12, -25, 1.6), (12, -25, 1.6)], (0, 0, 2), seconds=4)
    assert eye_level_speed_m_s(path, target) > EYE_SPEED_MAX_M_S
    problems = [p for p in check_flight(path, model, target).problems
                if p.code == "augenhoehe_schnell"]  # fmt: skip
    assert len(problems) == 1 and not problems[0].blocking


def test_high_flight_has_no_eye_level_speed(haus):
    """Oben (30 m) darf die Kamera schneller sein: zählt nicht als Augenhöhe."""
    _, target = haus
    path = build_path([(-12, -25, 30), (12, -25, 30)], (0, 0, 2), seconds=4)
    assert eye_level_speed_m_s(path, target) == 0.0


def test_slow_walk_is_fine(haus):
    model, target = haus
    path = build_path([(-3, -25, 1.6), (3, -25, 1.6)], (0, 0, 2), seconds=8)
    assert eye_level_speed_m_s(path, target) < EYE_SPEED_MAX_M_S
    codes_ = [p.code for p in check_flight(path, model, target).problems]
    assert "augenhoehe_schnell" not in codes_
