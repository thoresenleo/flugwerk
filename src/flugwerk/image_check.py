"""Bild-TÜV (T-054): fertige Bilder auf Schatten, ausgebrannte Stellen und Flimmern prüfen.

Nur Pillow und numpy, kein Blender. Die Grenzwerte stehen in docs/VIDEO-REGELN.md (Abschnitt 4)
und wurden an echten Flugwerk-Videos eingestellt.

Die drei Prüfungen, einfach erklärt:
- Schatten: Ein Bild mit echtem Sonnenlicht hat dunkle Stellen. Ist selbst das dunkelste
  Hundertstel der Pixel noch hell (Helligkeit ≥ 45 von 255), wirkt das Bild flau.
- Ausbrennen: Mehr als 1 % fast weißer Pixel (über 250) heißt, dort ist keine Zeichnung mehr.
- Flimmern: Bei ruhiger Kamerafahrt ändert sich ein Bild gleichmäßig. Bild i liegt dann fast
  genau in der Mitte zwischen Bild i-1 und Bild i+1. Springt Rauschen oder Licht von Bild zu
  Bild, weicht es davon ab. Gemessen wird diese Abweichung im Verhältnis zur Bewegung selbst:
  Eine schnelle Fahrt ändert viel, flimmert aber nicht.

Beispiel:
    from flugwerk.image_check import check_frames
    report = check_frames(sorted(Path("jobs/x/frames_final").glob("frame_*.png")), fps=25)
    print(report.ok, [p.message for p in report.problems])
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image

from flugwerk.blender import BlenderError, find_blender, run_worker
from flugwerk.checks import WARNINGS_JSON, Problem
from flugwerk.prepare import JOBS_ROOT, PrepareError, check_job_dir

# Bilder werden zum Prüfen auf diese Breite verkleinert: halbe 1080p-Größe. Das spart Zeit
# (1125 Bilder in etwa einer Minute) und reicht für alle drei Prüfungen.
CHECK_WIDTH_PX = 960

# Schatten (VIDEO-REGELN 4): dunkelstes 1 % unter Helligkeit 45. Gemessen: Look realistic
# am Seepark 20–26, Weißmodell 127–178.
SHADOW_PERCENTILE = 1.0
SHADOW_MAX_LEVEL = 45.0
# Ausbrennen (VIDEO-REGELN 4): höchstens 1 % der Pixel über 250.
BURN_LEVEL = 250
BURN_MAX_SHARE = 0.01

# Flimmern: Bild in Felder von 8 × 8 Pixeln (bei 960 px Breite) teilen; die Feld-Mittelwerte
# glätten feine Kanten, die sich nur bewegen. Je Bild: Median der Abweichung von der Mitte der
# Nachbarn, geteilt durch den Median der Bewegung. Über 1 Sekunde gemittelt (Median).
# Eingestellt an echten Renderings (T-054): gute Videos höchstens 0,40, absichtlich
# flimmernde (Cycles ohne Denoiser 0,61; Denoiser mit wechselndem Rauschen 0,71).
FLICKER_CELL_PX = 8
FLICKER_MAX_RATIO = 0.5
# Fast stehende Kamera: Die Bewegung wird nie kleiner als dieser Wert angesetzt, sonst würde
# ein Hauch Rauschen durch fast null geteilt.
FLICKER_MIN_MOTION = 0.25
# Helligkeit des ganzen Bildes springt (z. B. Licht geht an und aus): Das Bild wird heller und
# gleich wieder dunkler (oder umgekehrt), beide Schritte mehr als 1,5 von 255. Gute Videos
# höchstens 0,24. Eine Blende (Bild wird über mehrere Bilder heller, z. B. aus Schwarz) geht nur
# in eine Richtung und zählt darum nicht (T-055).
JUMP_MAX_LEVEL = 1.5

IMAGE_CODES = ("flau", "ausgebrannt", "flimmern", "helligkeit_springt")
FRAME_NAME = re.compile(r"frame_(\d+)")


class ImageCheckError(ValueError):
    """Bilder lassen sich nicht prüfen. Die Meldung ist auf Deutsch und für Nutzer gedacht."""


@dataclass
class ImageReport:
    frames: int  # so viele Bilder wurden geprüft
    metrics: dict = field(default_factory=dict)
    problems: list[Problem] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def load_gray(file: Path, width: int = CHECK_WIDTH_PX) -> np.ndarray:
    """Bild als Helligkeit 0–255 (float32), verkleinert auf width Pixel Breite."""
    try:
        with Image.open(file) as image:
            gray = image.convert("L")
            if gray.width > width:
                gray = gray.resize((width, round(width * gray.height / gray.width)), Image.BILINEAR)
            return np.asarray(gray, dtype=np.float32)
    except OSError as exc:
        raise ImageCheckError(f"Frame {file} is not readable ({exc}).") from exc


def shadow_level(gray: np.ndarray) -> float:
    """Helligkeit, unter der das dunkelste 1 % der Pixel liegt."""
    return float(np.percentile(gray, SHADOW_PERCENTILE))


def burnt_share(gray: np.ndarray) -> float:
    """Anteil fast weißer Pixel (über 250)."""
    return float((gray > BURN_LEVEL).mean())


def check_stills(files: Sequence[Path]) -> ImageReport:
    """Nur Schatten und Ausbrennen, z. B. für die 9 Vorschaubilder (Flimmern braucht Folgen)."""
    numbers = list(range(1, len(files) + 1))
    grays = [load_gray(Path(f)) for f in files]
    report = ImageReport(len(files))
    _light_checks(report, numbers, grays, "preview frames", "preview frame")
    return report


def check_frames(
    files: Sequence[Path], *, fps: float = 25, cuts: Sequence[int] = ()
) -> ImageReport:
    """Alle drei Prüfungen für eine Bildfolge (frame_0001.png, frame_0002.png, ...).

    cuts: erste Bildnummern nach einem harten Schnitt (aus path.json). Über einen Schnitt hinweg
    wird kein Flimmern gemessen, dort springt das Bild absichtlich.
    """
    if len(files) < 3:
        raise ImageCheckError("At least 3 frames are needed to check for flicker.")
    numbers = [_frame_number(Path(f), i) for i, f in enumerate(files, start=1)]
    report = ImageReport(len(files))
    grays: list[np.ndarray] = []
    cells: list[np.ndarray] = []
    for f in files:
        gray = load_gray(Path(f))
        grays.append(gray)
        cells.append(_cell_means(gray))
    _light_checks(report, numbers, grays, "frames", "frame")
    _flicker_checks(report, numbers, grays, cells, fps, set(cuts))
    return report


def _light_checks(
    report: ImageReport, numbers: list[int], grays: list[np.ndarray], plural: str, singular: str
) -> None:
    shadows = np.array([shadow_level(g) for g in grays])
    burnt = np.array([burnt_share(g) for g in grays])
    report.metrics.update(
        shadow_level_median=round(float(np.median(shadows)), 1),
        burnt_share_max=round(float(burnt.max()), 4),
    )
    flat = [n for n, s in zip(numbers, shadows, strict=True) if s >= SHADOW_MAX_LEVEL]
    if np.median(shadows) >= SHADOW_MAX_LEVEL:
        report.problems.append(
            Problem(
                "flau",
                f"The image looks flat: in {len(flat)} of {len(numbers)} {plural} there are no "
                f"really dark shadows (darkest 1 % at brightness "
                f"{np.median(shadows):.0f}, aim below {SHADOW_MAX_LEVEL:.0f} of 255). For a "
                "film use the 'realistic' look; in the white model this is normal.",
                blocking=False,
            )
        )
    hot = [n for n, b in zip(numbers, burnt, strict=True) if b > BURN_MAX_SHARE]
    if hot:
        report.problems.append(
            Problem(
                "ausgebrannt",
                f"In {len(hot)} {plural if len(hot) > 1 else singular} spots are burnt out "
                f"(up to {burnt.max():.0%} nearly white pixels, allowed {BURN_MAX_SHARE:.0%}; "
                f"{singular} {_ranges(hot)}). Reduce the exposure a little.",
                blocking=False,
            )
        )


def _flicker_checks(
    report: ImageReport,
    numbers: list[int],
    grays: list[np.ndarray],
    cells: list[np.ndarray],
    fps: float,
    cuts: set[int],
) -> None:
    ratios: list[float] = []
    middles: list[int] = []
    jumps: list[int] = []
    means = [float(g.mean()) for g in grays]
    worst_jump = 0.0
    for i in range(1, len(cells) - 1):
        a, b, c = numbers[i - 1], numbers[i], numbers[i + 1]
        if b in cuts or c in cuts or b != a + 1 or c != b + 1:
            continue  # Schnitt oder Lücke: hier springt das Bild absichtlich
        bend = np.median(np.abs(cells[i] - (cells[i - 1] + cells[i + 1]) / 2))
        motion = np.median(np.abs(cells[i + 1] - cells[i - 1]) / 2)
        ratios.append(float(bend / max(motion, FLICKER_MIN_MOTION)))
        middles.append(b)
        rise, fall = means[i] - means[i - 1], means[i + 1] - means[i]
        jump = min(abs(rise), abs(fall)) if rise * fall < 0 else 0.0  # hin und zurück
        worst_jump = max(worst_jump, jump)
        if jump > JUMP_MAX_LEVEL:
            jumps.append(b)
    window = max(3, round(fps))  # 1 Sekunde
    windows = []  # (Median über 1 s, erstes Bild, letztes Bild)
    for j in range(max(1, len(ratios) - window + 1)) if ratios else []:
        last = middles[min(j + window, len(middles)) - 1]
        windows.append((float(np.median(ratios[j : j + window])), middles[j], last))
    worst = max(windows, default=(0.0, 0, 0))
    report.metrics.update(
        flicker_ratio_max=round(worst[0], 3), brightness_jump_max=round(worst_jump, 2)
    )
    bad = [w for w in windows if w[0] > FLICKER_MAX_RATIO]
    if bad:
        frames = sorted({f for _, first, last in bad for f in range(first, last + 1)})
        report.problems.append(
            Problem(
                "flimmern",
                f"The video flickers (value {worst[0]:.2f}, good is below {FLICKER_MAX_RATIO:g}; "
                f"frames {_ranges(frames)}): noise or light jumps from frame to frame. In the "
                "final stage the denoiser helps; otherwise use more samples.",
                blocking=False,
            )
        )
    if jumps:
        report.problems.append(
            Problem(
                "helligkeit_springt",
                f"The brightness of the whole image jumps (up to {worst_jump:.1f} of 255, "
                f"frames {_ranges(jumps)}). That looks like flicker.",
                blocking=False,
            )
        )


def _cell_means(gray: np.ndarray, k: int = FLICKER_CELL_PX) -> np.ndarray:
    h, w = gray.shape[0] // k * k, gray.shape[1] // k * k
    return gray[:h, :w].reshape(h // k, k, w // k, k).mean(axis=(1, 3))


def _frame_number(file: Path, default: int) -> int:
    match = FRAME_NAME.search(file.stem)
    return int(match.group(1)) if match else default


def _ranges(frames: list[int]) -> str:
    """[3, 4, 5, 9] -> '3–5, 9' (höchstens 5 Bereiche, dann '…')."""
    parts: list[str] = []
    start = prev = frames[0]
    for f in [*frames[1:], None]:
        if f is not None and f == prev + 1:
            prev = f
            continue
        parts.append(f"{start}–{prev}" if prev > start else f"{start}")
        if f is not None:
            start = prev = f
    return ", ".join(parts[:5]) + (", …" if len(parts) > 5 else "")


def add_to_warnings(job_dir: Path, report: ImageReport, *, source: str) -> Path:
    """Schreibt das Ergebnis in job_dir/warnings.json (Abschnitt "image" + Warnungen).

    Ältere Bild-Warnungen werden ersetzt, die Warnungen der Flugprüfung bleiben. Fehlt
    warnings.json (z. B. altes Video), wird eine neue angelegt. source: "video", "probe" oder
    "preview", damit man sieht, welche Bilder geprüft wurden.
    """
    target = Path(job_dir) / WARNINGS_JSON
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {"format": 1, "ok": True, "rounds": 0, "corrections": [], "notes": [],
                "metrics": {}, "warnings": []}  # fmt: skip
    data["warnings"] = [w for w in data.get("warnings", []) if w.get("code") not in IMAGE_CODES] + [
        asdict(p) for p in report.problems
    ]
    data["image"] = {"source": source, "frames": report.frames, "ok": report.ok,
                     **report.metrics}  # fmt: skip
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


# ---------------------------------------------------------------------------
# Fertiges Video prüfen ('flugwerk check', auch für alte Videos ohne Einzelbilder)
# ---------------------------------------------------------------------------

EXTRACT_WORKER = Path(__file__).resolve().parents[2] / "blender_worker" / "extract_frames.py"
CHECK_FRAMES_DIR = "_check_frames"  # vorübergehend im Auftragsordner, danach gelöscht
EXTRACT_TIMEOUT_S = 1800  # 1125 Bilder (45 s) brauchen etwa 1 Minute; großzügig


def check_video(
    job_dir: Path,
    *,
    video: Path | None = None,
    blender: Path | None = None,
    jobs_root: Path | None = None,
) -> ImageReport:
    """Prüft ein fertiges Video und schreibt das Ergebnis in job_dir/warnings.json.

    Beim Rendern prüft Flugwerk die Einzelbilder selbst. Ältere Videos haben nur noch die MP4:
    Dann holt Blender die Bilder heraus (verkleinert, in _check_frames), danach wird der Ordner
    wieder gelöscht. Harte Schnitte liest die Prüfung aus path.json, falls vorhanden.
    """
    job_dir = Path(job_dir)
    try:
        check_job_dir(job_dir, jobs_root or JOBS_ROOT)  # nur in jobs/ schreiben
    except PrepareError as exc:
        raise ImageCheckError(str(exc)) from exc
    video = Path(video) if video else job_dir / "video.mp4"
    if not video.is_file():
        raise ImageCheckError(f"No video found: {video}. Render the video first.")
    exe = blender or find_blender()
    if exe is None:
        raise ImageCheckError("Blender was not found. Please run 'flugwerk doctor'.")
    folder = job_dir / CHECK_FRAMES_DIR
    shutil.rmtree(folder, ignore_errors=True)
    try:
        args = ["--video", str(video), "--out-dir", str(folder), "--width", str(CHECK_WIDTH_PX)]
        try:
            result = run_worker(exe, EXTRACT_WORKER, args, timeout_s=EXTRACT_TIMEOUT_S)
        except (BlenderError, OSError) as exc:
            message = f"The frames could not be extracted from the video: {exc}"
            raise ImageCheckError(message) from exc
        files = sorted(folder.glob("frame_*.png"))
        report = check_frames(files, fps=float(result.get("fps") or 25), cuts=_cuts(job_dir))
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    add_to_warnings(job_dir, report, source="video")
    return report


def _cuts(job_dir: Path) -> list[int]:
    """Harte Schnitte aus path.json; ohne path.json (oder kaputt) keine."""
    try:
        data = json.loads((job_dir / "path.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    cuts = data.get("cuts", []) if isinstance(data, dict) else []
    return [c for c in cuts if type(c) is int] if isinstance(cuts, list) else []
