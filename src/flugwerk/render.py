"""Kameraflug rendern: path.json -> 9 Vorschaubilder oder video.mp4.

Das Video entsteht Bild für Bild (T-053): erst alle Bilder als PNG in frames_<stufe>/, dann
die MP4. Bricht das Rendern ab (Laptop aus, Zeitlimit), geht der nächste Aufruf beim ersten
fehlenden Bild weiter. Stufen: standard (Eevee, schnell) und final (Cycles auf der Grafikkarte).

Der Kern prüft path.json gründlich (ohne Blender testbar) und startet dann den
Blender-Worker blender_worker/render.py. Dieses Modul importiert kein bpy (Lizenzgrenze E-003).

Beispiel:
    from flugwerk.render import render_job
    result = render_job(Path("jobs/20261218-101500_Haus"), "preview")
    print(result.files)   # [.../preview/frame_01.png, ..., frame_09.png]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from flugwerk import image_check
from flugwerk.ambience import AmbienceError, write_ambience
from flugwerk.blender import BlenderError, find_blender, run_worker
from flugwerk.look import LOOK_JSON, MOODS, LookError, views_from_path, write_look_json
from flugwerk.materials import MATERIALS_JSON, write_materials_json
from flugwerk.prepare import (
    JOBS_ROOT,
    PROJECT_ROOT,
    SCENE_BLEND,
    PrepareError,
    check_job_dir,
    job_lock,
)

WORKER = PROJECT_ROOT / "blender_worker" / "render.py"

PATH_JSON = "path.json"
PREVIEW_DIR = "preview"
PREVIEW_COUNT = 9  # so viele Bilder rendert der Worker im Modus preview
VIDEO_FILE = "video.mp4"
LOG_FILES = {"preview": "log_preview.txt", "video": "log_video.txt", "stills": "log_stills.txt"}
MODES = ("preview", "video", "stills")
# realistic = Rhino-Materialien, Sonne, Umgebung (Standard, E-022). white = Weißmodell (E-009).
# materials = einfache Materialien nach Ebenennamen (T-024).
LOOKS = ("realistic", "white", "materials")
DEFAULT_LOOK = "realistic"
STILLS_JSON = "stills.json"  # Standbilder mit eigenen Kameras (mode "stills")
STILLS_DIR = "stills"
# Zwischenordner des Video-Workers: Blender hängt an Videonamen den Bildbereich an
# ("video_0001-0500.mp4"), darum rendert er dort hinein und benennt dann um. Der Ordner gehört
# Flugwerk und wird vor jedem Video geleert. MP4s im Auftragsordner selbst bleiben unberührt.
VIDEO_TMP_DIR = "_video_tmp"
# Größte erlaubte Koordinate. Blender rechnet mit 32-bit-Kommazahlen (7 Stellen): Schon bei
# 10.000 km Entfernung vom Ursprung liegen die darstellbaren Werte ~1 m auseinander.
# Landeskoordinaten (z. B. 5.300.000 m) gehen gerade noch; T-026 verschiebt sie ohnehin.
MAX_COORDINATE_M = 1e7  # 10.000 km
FORMAT_VERSION = 1

# Zeitlimits: Vorschau dauert auf dem Entwicklungsrechner Sekunden, ein 20-s-Video wenige Minuten.
# Großzügig gewählt, damit langsamere Schulrechner nicht abgebrochen werden.
# Stufe final: Cycles braucht je Bild Sekunden statt Bruchteile davon (Zeiten in LOOK-PLAN.md).
# Läuft es trotzdem in das Limit, sind die fertigen Bilder nicht verloren: neu starten.
TIMEOUTS_S = {"preview": 600, "video": 3 * 3600, "stills": 1200, "final": 24 * 3600}

# Qualitätsstufen für das Video (LOOK-PLAN.md): standard = Eevee, final = Cycles mit Denoiser.
STAGES = ("draft", "standard", "final")
DEFAULT_STAGE = "standard"
FRAMES_MANIFEST = "frames.json"  # Fingerabdruck: zu welchem Flug gehören die Bilder?
# Nach einer fertigen MP4 werden die Einzelbilder gelöscht. Ein 45-s-Video in 1080p sind
# 1125 PNGs mit zusammen mehreren GB; zum Fortsetzen braucht man sie nur, solange es läuft.
KEEP_FRAMES_AFTER_VIDEO = False
# Dateien, deren Inhalt das Aussehen der Bilder bestimmt. Ändert sich eine, passen alte Bilder
# nicht mehr zu neuen und werden neu gerendert.
WORKER_FILES = (WORKER, PROJECT_ROOT / "blender_worker" / "look_real.py")
# Sekunden je Bild auf dem Entwicklungsrechner (RTX 5060, Look realistic, Seepark).
# Nur für die Zeitschätzung in Meldungen; Schulrechner ohne Grafikkarte brauchen länger.
SECONDS_PER_FRAME = {"draft": 1.2, "standard": 3.3, "final": 6.8}  # draft 1,2: gemessen T-060
STARTUP_S = 30  # Blender starten, Szene und Look laden


def estimate_text(frames: int, stage: str) -> str:
    """Geschätzte Dauer in Worten, z. B. "etwa 2 Stunden 10 Minuten" (1125 Bilder, final)."""
    minutes = round((frames * SECONDS_PER_FRAME[stage] + STARTUP_S) / 60)
    if minutes < 2:
        return "about 1 minute"
    if minutes < 60:
        return f"about {minutes} minutes"
    hours, rest = divmod(minutes, 60)
    hours_text = "1 hour" if hours == 1 else f"{hours} hours"
    return f"about {hours_text}" + (f" {rest} minutes" if rest >= 5 else "")


# Brennweite: Die Qualitätsregel (24–35 mm) prüft der Pfadplaner. Hier nur, ob die Zahl
# überhaupt eine Kamera beschreibt – 5 mm wäre ein Fischauge, 300 mm ein Teleobjektiv.
LENS_RANGE_MM = (5.0, 300.0)


class RenderError(RuntimeError):
    """Rendern ging nicht. Die Meldung ist auf Deutsch und für Nutzer gedacht."""


@dataclass
class RenderResult:
    mode: str
    files: list[Path]  # preview: 9 PNGs, video: [video.mp4]
    frames: list[int]  # welche Bilder des Flugs gerendert wurden
    seconds: float  # reine Renderzeit in Blender
    total_seconds: float  # inkl. Blender starten und Szene laden
    look: str = DEFAULT_LOOK
    materials: dict[str, int] | None = None  # Objekte bzw. Slots je Gruppe, z. B. {"glas": 6}
    mood: str = "day"
    stage: str | None = None  # nur Video: standard oder final
    device: str | None = None  # nur Video: z. B. "OPTIX: NVIDIA GeForce RTX 5060 Laptop GPU"
    rendered: int = 0  # nur Video: in diesem Lauf neu gerenderte Bilder
    skipped: int = 0  # nur Video: schon vorhanden (Fortsetzen nach Abbruch)
    seconds_per_frame: float | None = None  # nur Video: Mittel über die neu gerenderten Bilder
    sound: bool = False  # nur Video: mit Naturgeräuschen (ambience.py)
    sound_problem: str = ""  # warum der Ton fehlt (das Video ist trotzdem fertig)
    image_problems: tuple[str, ...] = ()  # Bild-TÜV (T-054): Meldungen, auch in warnings.json


def render_job(
    job_dir: Path,
    mode: str,
    *,
    blender: Path | None = None,
    timeout_s: float | None = None,
    jobs_root: Path | None = None,
    look: str = DEFAULT_LOOK,
    mood: str = "day",
    stage: str = DEFAULT_STAGE,
    frame_range: tuple[int, int] | None = None,
    sound: bool = True,
) -> RenderResult:
    """Rendert den Flug aus job_dir/path.json mit job_dir/scene.blend.

    mode "preview": 9 Bilder 640x360 nach job_dir/preview/frame_01.png ... frame_09.png
    mode "video":   alle Bilder 1920x1080 als job_dir/video.mp4. stage "standard" (Eevee) oder
                    "final" (Cycles, GPU, Denoiser). Die Bilder entstehen einzeln in
                    job_dir/frames_<stage>/; schon fertige werden beim nächsten Aufruf
                    übersprungen (Fortsetzen). frame_range=(1, 30): nur diese Bilder, als
                    Probe job_dir/probe_<stage>.mp4 (zum Prüfen auf Flimmern); die Bilder
                    bleiben liegen und zählen später für das ganze Video mit.
    sound: Naturgeräusche passend zum Flug ins Video (nur mode "video", siehe ambience.py).
    Alte Ergebnisse desselben Modus werden vorher gelöscht.
    mode "stills":  Standbilder nach job_dir/stills/<name>.png, Kameras aus job_dir/stills.json
    look "realistic" (Standard): Rhino-Materialien, Sonne passend zur Kamera, Umgebung;
    dafür wird job_dir/look.json geschrieben (flugwerk/look.py). mood: day oder evening.
    look "white": Weißmodell (Glas durchsichtig). look "materials": Materialien nach
    Ebenennamen (Tabelle in docs/MATERIALIEN.md); dafür wird job_dir/materials.json geschrieben.
    """
    if mode not in MODES:
        raise RenderError(f"Unknown mode '{mode}'. Allowed: preview, video or stills.")
    if look not in LOOKS:
        raise RenderError(f"Unknown look '{look}'. Allowed: realistic, white or materials.")
    if mood not in MOODS:
        raise RenderError(f"Unknown mood '{mood}'. Allowed: day or evening.")
    if stage not in STAGES:
        raise RenderError(f"Unknown stage '{stage}'. Allowed: draft, standard or final.")
    job_dir = Path(job_dir)
    try:
        check_job_dir(job_dir, jobs_root or JOBS_ROOT)
    except PrepareError as exc:
        raise RenderError(str(exc)) from exc
    if not (job_dir / SCENE_BLEND).is_file():
        raise RenderError(f"{job_dir / SCENE_BLEND} is missing. Prepare the model first (prepare).")
    path: dict | None = None
    if mode == "stills":
        stills = check_stills(job_dir / STILLS_JSON)
        views = [(s["location"], s["look_at"]) for s in stills["stills"]]
        frame_count = len(stills["stills"])
    else:
        path = check_path(job_dir / PATH_JSON)
        views = views_from_path(path)
        frame_count = path["frames"]
        if mode == "video" and frame_range is not None:
            first, last = frame_range
            if not (type(first) is int and type(last) is int and 1 <= first < last <= frame_count):
                raise RenderError(
                    f"Frame range {first}–{last} does not fit: the flight has frames "
                    f"1–{frame_count}."
                )
    exe = blender or find_blender()
    if exe is None:
        raise RenderError("Blender was not found. Please run 'flugwerk doctor'.")

    start = time.time()
    try:
        with job_lock(job_dir):
            # zuerst: scheitert das, bleiben die alten Bilder erhalten
            if look == "materials":
                _write_materials(job_dir)
            try:  # look.json auch für das Weißmodell: daraus weiß es, was Glas ist
                write_look_json(job_dir, views, look=look, mood=mood)
            except LookError as exc:
                raise RenderError(str(exc)) from exc
            video = None
            if mode == "video":
                video = _video_file(job_dir, stage, frame_range)
                _prepare_frames(job_dir, stage, look)
            _remove_old_results(job_dir, mode, video)
            limit = timeout_s or TIMEOUTS_S["final" if video and stage == "final" else mode]
            extra = _video_args(job_dir, stage, frame_range, video) if video else []
            has_sound, sound_problem = False, ""
            if video and sound:
                try:
                    audio = write_ambience(job_dir, mood, frame_range)
                    extra += ["--audio", str(audio)]
                    has_sound = True
                except (AmbienceError, OSError) as exc:  # ein stummes Video ist besser als keins
                    sound_problem = str(exc)
            result = _run_worker(exe, job_dir, mode, look, limit, extra)
            files = [video] if video else _expected_files(job_dir, mode)
            missing = [f for f in files if not f.is_file()]
            if missing:
                raise RenderError(f"Blender did not write all files; missing: {missing[0]}")
            # Bild-TÜV vor dem Aufräumen: Er braucht die verlustfreien Einzelbilder.
            image_problems = _image_check(job_dir, mode, stage, path, frame_range, files)
            if video and frame_range is None and not KEEP_FRAMES_AFTER_VIDEO:
                shutil.rmtree(frames_dir(job_dir, stage), ignore_errors=True)
    except PrepareError as exc:  # Sperre: läuft schon / nicht anlegbar
        raise RenderError(str(exc)) from exc
    if mode == "preview":
        frames = preview_frames(frame_count)
    elif mode == "video" and frame_range is not None:
        frames = list(range(frame_range[0], frame_range[1] + 1))
    else:
        frames = list(range(1, frame_count + 1))
    times = [float(t) for t in result.get("frame_seconds") or []]
    return RenderResult(
        mode=mode,
        files=files,
        frames=frames,
        seconds=float(result.get("seconds", 0.0)),
        total_seconds=round(time.time() - start, 1),
        look=look,
        materials=dict(result.get("materials") or {}),
        mood=mood,
        stage=stage if mode == "video" else None,
        device=result.get("device"),
        rendered=int(result.get("rendered", 0)),
        skipped=int(result.get("skipped", 0)),
        seconds_per_frame=round(sum(times) / len(times), 2) if times else None,
        sound=has_sound,
        sound_problem=sound_problem,
        image_problems=tuple(image_problems),
    )


def _image_check(
    job_dir: Path,
    mode: str,
    stage: str,
    path: dict | None,
    frame_range: tuple[int, int] | None,
    files: list[Path],
) -> list[str]:
    """Bild-TÜV (T-054) für die gerade gerenderten Bilder, Ergebnis in warnings.json.

    Video: alle Einzelbilder (Licht und Flimmern). Vorschau: die 9 Bilder (nur Licht, für
    Flimmern braucht es aufeinanderfolgende Bilder). Gibt die Meldungen zurück. Klappt das
    Prüfen selbst nicht, steht das als Meldung da: Das Video ist trotzdem fertig.
    """
    if path is None or mode == "stills":
        return []
    try:
        if mode == "video":
            first, last = frame_range or (1, path["frames"])
            folder = frames_dir(job_dir, stage)
            images = [frame_file(folder, frame) for frame in range(first, last + 1)]
            report = image_check.check_frames(images, fps=path["fps"], cuts=path.get("cuts", ()))
            source = "probe" if frame_range else "video"
        else:
            report = image_check.check_stills(files)
            source = "preview"
        image_check.add_to_warnings(job_dir, report, source=source)
    except (OSError, ValueError) as exc:  # ImageCheckError ist ein ValueError
        return [f"Image check not possible: {exc}"]
    return [problem.message for problem in report.problems]


# ---------------------------------------------------------------------------
# Einzelbilder (T-053)
# ---------------------------------------------------------------------------


def frames_dir(job_dir: Path, stage: str) -> Path:
    """Ordner mit den Einzelbildern einer Stufe, z. B. jobs/<auftrag>/frames_final."""
    return Path(job_dir) / f"frames_{stage}"


def frame_file(folder: Path, frame: int) -> Path:
    """Name eines Einzelbilds. Muss zu frame_file() im Worker passen (Test vergleicht)."""
    return Path(folder) / f"frame_{frame:04d}.png"


def frames_done(job_dir: Path, stage: str) -> int:
    """Wie viele Bilder einer Stufe schon fertig sind (für den Fortschritt in job_status)."""
    folder = frames_dir(job_dir, stage)
    if not folder.is_dir():
        return 0
    return sum(1 for f in folder.glob("frame_[0-9][0-9][0-9][0-9].png"))


def frames_fingerprint(job_dir: Path, stage: str, look: str) -> dict:
    """Alles, wovon das Aussehen der Bilder abhängt: Flug, Look, Stufe und Worker-Code."""

    def digest(file: Path) -> str:
        return hashlib.sha256(file.read_bytes()).hexdigest() if file.is_file() else "-"

    return {
        "format": 1,
        "stage": stage,
        "look": look,
        "path": digest(Path(job_dir) / PATH_JSON),
        "look_file": digest(Path(job_dir) / LOOK_JSON),
        "materials": digest(Path(job_dir) / MATERIALS_JSON) if look == "materials" else "-",
        "worker": [digest(f) for f in WORKER_FILES],
    }


def _prepare_frames(job_dir: Path, stage: str, look: str) -> None:
    """Behält passende Bilder zum Fortsetzen, löscht alle anderen.

    Passt der Fingerabdruck in frames.json nicht (neuer Flug, anderer Look, neuer Worker),
    würden alte und neue Bilder gemischt. Dann wird der Ordner geleert. Halb geschriebene
    Bilder (*.part.png) von einem Abbruch kommen immer weg.
    """
    folder = frames_dir(job_dir, stage)
    if not _is_plain_folder_or_missing(job_dir, folder):
        raise RenderError(
            f"{folder} is not a normal folder (e.g. a shortcut). Please delete it, "
            "then start again. This way Flugwerk never writes outside the job folder."
        )
    wanted = frames_fingerprint(job_dir, stage, look)
    manifest = folder / FRAMES_MANIFEST
    try:
        same = json.loads(manifest.read_text(encoding="utf-8")) == wanted
    except (OSError, ValueError):
        same = False
    folder.mkdir(exist_ok=True)
    old = list(folder.glob("*.part.png"))
    if not same:
        old += list(folder.glob("frame_*.png"))
    for file in old:
        try:
            file.unlink(missing_ok=True)
        except OSError as exc:
            raise RenderError(
                f"Deleting the old frame failed: {file} ({exc.strerror or exc}). "
                "Is it still open in an image viewer?"
            ) from exc
    manifest.write_text(json.dumps(wanted, indent=2), encoding="utf-8")


def _video_file(job_dir: Path, stage: str, frame_range: tuple[int, int] | None) -> Path:
    """video.mp4 für den ganzen Flug, probe_<stufe>.mp4 für einen Ausschnitt."""
    return Path(job_dir) / (VIDEO_FILE if frame_range is None else f"probe_{stage}.mp4")


def _video_args(
    job_dir: Path, stage: str, frame_range: tuple[int, int] | None, video: Path
) -> list[str]:
    args = ["--stage", stage, "--frames-dir", str(frames_dir(job_dir, stage)),
            "--video-file", video.name]  # fmt: skip
    if frame_range is not None:
        args += ["--first", str(frame_range[0]), "--last", str(frame_range[1])]
    return args


def preview_frames(frames: int) -> list[int]:
    """Die 9 Bilder der Vorschau: gleichmäßig verteilt, erstes und letztes immer dabei.

    Muss zu preview_frames() in blender_worker/render.py passen (Test vergleicht beide).
    """
    return [round(1 + i * (frames - 1) / (PREVIEW_COUNT - 1)) for i in range(PREVIEW_COUNT)]


def _expected_files(job_dir: Path, mode: str) -> list[Path]:
    if mode == "stills":
        names = [s["name"] for s in check_stills(job_dir / STILLS_JSON)["stills"]]
        return [job_dir / STILLS_DIR / f"{name}.png" for name in names]
    if mode == "preview":
        return [job_dir / PREVIEW_DIR / f"frame_{i:02d}.png" for i in range(1, PREVIEW_COUNT + 1)]
    return [job_dir / VIDEO_FILE]


def _remove_old_results(job_dir: Path, mode: str, video: Path | None = None) -> None:
    """Alte Bilder/Videos weg, damit nie ein altes Ergebnis wie ein neues aussieht.

    Beim Video nur die MP4, die gleich neu entsteht. Die Einzelbilder verwaltet _prepare_frames.
    """
    folder = job_dir / {"preview": PREVIEW_DIR, "video": VIDEO_TMP_DIR, "stills": STILLS_DIR}[mode]
    if not _is_plain_folder_or_missing(job_dir, folder):
        # Eine Verknüpfung würde Blender die Bilder in einen fremden Ordner schreiben lassen.
        raise RenderError(
            f"{folder} is not a normal folder (e.g. a shortcut). Please delete it, "
            "then start again. This way Flugwerk never writes outside the job folder."
        )
    old = [video] if video else _expected_files(job_dir, mode)
    old.append(job_dir / LOG_FILES[mode])
    if mode == "video" and folder.is_dir():
        old += [f for f in folder.iterdir() if f.suffix.lower() == ".mp4"]  # Reste, nur dort
    for file in old:
        try:
            file.unlink(missing_ok=True)
        except OSError as exc:
            raise RenderError(
                f"Deleting the old file failed: {file} ({exc.strerror or exc}). "
                "Is it still open in a video player or image viewer?"
            ) from exc


def _is_plain_folder_or_missing(job_dir: Path, folder: Path) -> bool:
    """True, wenn folder fehlt oder ein echter Unterordner von job_dir ist.

    Abgelehnt werden Dateien, symbolische Links und Windows-Junctions (mklink /J). Eine
    Junction sieht wie ein normaler Ordner aus, zeigt aber woandershin. Darum zusätzlich:
    Der aufgelöste Pfad muss genau job_dir/<name> sein.
    """
    if folder.is_symlink() or folder.is_junction():
        return False
    if not folder.exists():
        return True
    if not folder.is_dir():
        return False
    expected = job_dir.resolve() / folder.name
    return os.path.normcase(folder.resolve()) == os.path.normcase(expected)


def _write_materials(job_dir: Path) -> None:
    try:
        write_materials_json(job_dir)
    except FileNotFoundError as exc:
        raise RenderError(
            f"{job_dir / 'layers.json'} is missing. Prepare the model first (prepare)."
        ) from exc
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RenderError(f"materials.json could not be written: {exc}") from exc


def _run_worker(
    exe: Path, job_dir: Path, mode: str, look: str, timeout_s: float, extra: list[str] | None = None
) -> dict:
    args = [
        "--scene", str(job_dir / SCENE_BLEND),
        "--mode", mode,
        "--out-dir", str(job_dir),
        "--look", look,
        "--look-file", str(job_dir / LOOK_JSON),
    ]  # fmt: skip
    if mode == "stills":
        args += ["--stills", str(job_dir / STILLS_JSON)]
    else:
        args += ["--path", str(job_dir / PATH_JSON)]
    if look == "materials":
        args += ["--materials", str(job_dir / MATERIALS_JSON)]
    args += extra or []
    try:
        return run_worker(
            exe, WORKER, args, timeout_s=timeout_s, log_file=job_dir / LOG_FILES[mode]
        )
    except BlenderError as exc:
        raise RenderError(str(exc)) from exc
    except OSError as exc:
        where = exc.filename or exe
        raise RenderError(
            f"Starting the Blender worker failed: {where} ({exc.strerror or exc})."
        ) from exc


# ---------------------------------------------------------------------------
# path.json prüfen
# ---------------------------------------------------------------------------


def check_path(path_file: Path) -> dict:
    """Liest path.json und prüft das Format (docs/ARCHITEKTUR.md). Gibt den Inhalt zurück.

    Regeln:
    - format 1, fps und frames ganze Zahlen > 0 (frames mindestens 2)
    - genau ein Kamera-Eintrag pro Bild, Bildnummern 1, 2, 3, ... ohne Lücke
    - location und look_at: je 3 endliche Zahlen, nicht derselbe Punkt
    - nicht genau senkrecht nach oben/unten schauen (dann ist "oben im Bild" unbestimmt)
    """
    try:
        data = json.loads(path_file.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise RenderError(f"{path_file} is missing. Plan the flight first.") from exc
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RenderError(f"{path_file} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise RenderError("path.json must be a JSON object.")
    if type(data.get("format")) is not int or data.get("format") != FORMAT_VERSION:  # true != 1
        raise RenderError(
            f"path.json has format {data.get('format')!r}, expected {FORMAT_VERSION}."
        )
    _expect_int(data, "fps", minimum=1)  # den Wert selbst liest der Worker
    frames = _expect_int(data, "frames", minimum=2)
    _check_optics(data.get("focal_length_mm", 28), data.get("shift_y", 0.0), "path.json")
    cameras = data.get("camera")
    if not isinstance(cameras, list) or len(cameras) != frames:
        count = len(cameras) if isinstance(cameras, list) else "none"
        raise RenderError(
            f"path.json needs exactly {frames} camera entries (one per frame), has {count}."
        )
    for number, entry in enumerate(cameras, start=1):
        _check_camera_entry(entry, number)
        if "lens" in entry or "shift_y" in entry:  # eigene Optik je Bild (T-055)
            _check_optics(entry.get("lens", 28), entry.get("shift_y", 0.0), f"Frame {number}")
    cuts = data.get("cuts", [])
    if not (
        isinstance(cuts, list)
        and all(type(frame) is int and 2 <= frame <= frames for frame in cuts)
        and cuts == sorted(set(cuts))
    ):
        raise RenderError("cuts must contain ascending, unique frame numbers from frame 2 on.")
    return data


def check_stills(stills_file: Path) -> dict:
    """stills.json: {"stills": [{"name", "location", "look_at", "lens"?, "shift_y"?}, ...]}."""
    try:
        data = json.loads(Path(stills_file).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise RenderError(f"{stills_file} is missing (cameras for the stills).") from exc
    except json.JSONDecodeError as exc:
        raise RenderError(f"{stills_file} is not valid JSON: {exc}") from exc
    stills = data.get("stills") if isinstance(data, dict) else None
    if not isinstance(stills, list) or not stills:
        raise RenderError("stills.json needs a list 'stills' with at least one camera.")
    names = set()
    for number, still in enumerate(stills, start=1):
        if not isinstance(still, dict):
            raise RenderError(f"Still {number}: the entry must be an object.")
        name = still.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", name):
            raise RenderError(
                f"Still {number}: 'name' may only contain letters, digits, _ and - (file name)."
            )
        if name in names:
            raise RenderError(f"Still {number}: the name '{name}' occurs twice.")
        names.add(name)
        _check_camera_entry({**still, "frame": number}, number)  # Standbilder haben kein frame
        _check_optics(still.get("lens", 28), still.get("shift_y", 0.0), f"Still {number}")
    return data


def _check_optics(lens: object, shift: object, where: str) -> None:
    """Brennweite (focal_length_mm bzw. lens) beschreibt eine Kamera, shift_y ±0,5."""
    lo, hi = LENS_RANGE_MM
    if not _is_number(lens) or not lo <= lens <= hi:
        raise RenderError(
            f"{where}: The focal length (focal_length_mm or lens) must be a number from {lo:g} "
            f"to {hi:g} mm, is {lens!r}."
        )
    if not _is_number(shift) or not -0.5 <= shift <= 0.5:
        raise RenderError(f"{where}: shift_y must be between -0.5 and 0.5.")


def _check_camera_entry(entry: object, number: int) -> None:
    where = f"Camera entry {number}"
    if not isinstance(entry, dict):
        raise RenderError(f"{where} must be an object.")
    if type(entry.get("frame")) is not int or entry.get("frame") != number:  # nicht 1.0, true
        raise RenderError(f"{where} has frame={entry.get('frame')!r}, expected {number} (no gaps).")
    location = entry.get("location")
    look_at = entry.get("look_at")
    for name, point in (("location", location), ("look_at", look_at)):
        if not (isinstance(point, list) and len(point) == 3 and all(_is_number(v) for v in point)):
            raise RenderError(f"{where}: {name} must be a list of 3 numbers, is {point!r}.")
        if any(abs(v) > MAX_COORDINATE_M for v in point):
            raise RenderError(
                f"{where}: {name} {point!r} is more than 10,000 km from the origin. "
                "Blender cannot calculate that precisely. Move the model closer to the origin "
                "(0, 0, 0)."
            )
    direction = [float(b) - float(a) for a, b in zip(location, look_at, strict=True)]
    length = math.hypot(*direction)  # hypot: kein Überlauf bei großen Zahlen
    if length < 1e-6:
        raise RenderError(f"{where}: Camera position and look-at point are the same.")
    if math.hypot(direction[0], direction[1]) < 1e-6 * length:
        raise RenderError(
            f"{where}: The camera looks exactly straight up or down. "
            "Then it is unclear where 'up' is in the image. Move the look-at point slightly."
        )


def _is_number(value: object) -> bool:
    if not isinstance(value, int | float) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:  # riesige Ganzzahl (z. B. 400 Stellen) passt in keine Kommazahl
        return False


def _expect_int(data: dict, key: str, *, minimum: int) -> int:
    value = data.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise RenderError(f"path.json: {key} must be an integer from {minimum} on, is {value!r}.")
    return value


# ---------------------------------------------------------------------------
# Kleiner Befehl zum Ausprobieren, bis die richtige CLI (T-015) da ist
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:  # Sonderzeichen nicht als Absturz, sondern als '?' ausgeben
        reconfigure(errors="replace")
    parser = argparse.ArgumentParser(
        prog="python -m flugwerk.render",
        description="Render the flight from path.json (preview or video).",
    )
    parser.add_argument("job_dir", type=Path, help="job folder with scene.blend and path.json")
    # Ohne choices=: Einen Tippfehler meldet render_job auf Deutsch (argparse spräche Englisch).
    parser.add_argument(
        "--mode", default="preview", help="preview (default), video or stills (stills.json)"
    )
    parser.add_argument(
        "--look",
        default=DEFAULT_LOOK,
        help="realistic (default), white = white model, materials = by layer",
    )
    parser.add_argument("--stimmung", default="day", help="day (default) or evening")
    args = parser.parse_args(argv)
    print(f"Rendering {args.mode} in {args.job_dir} ...")
    try:
        result = render_job(args.job_dir, args.mode, look=args.look, mood=args.stimmung)
    except RenderError as exc:
        print(f"ERROR: {exc}")
        return 1
    print(f"Done in {result.total_seconds} s (of which rendering {result.seconds} s):")
    for file in result.files:
        print(f"  {file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
