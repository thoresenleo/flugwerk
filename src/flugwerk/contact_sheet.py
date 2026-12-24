"""Kontaktbogen (T-014): die 9 Vorschaubilder als ein Bild, 3 x 3, mit Zeitstempel.

So sieht man den ganzen Flug auf einen Blick, z. B. ob das Ziel immer im Bild ist.
Beispiel:  make_contact_sheet_for_job(Path("jobs/20261218-201500_haus"))
           -> jobs/20261218-201500_haus/preview_sheet.png

Reihenfolge: links oben Bild 1, rechts unten Bild 9 (wie man liest).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, UnidentifiedImageError

TILE = (640, 360)  # Vorschaugröße
COLUMNS = 3
GAP = 8  # Abstand zwischen den Bildern in Pixel
HEADER = 44  # Platz oben für den Titel
BACKGROUND = (32, 32, 34)
TEXT = (235, 235, 235)
SHEET_FILE = "preview_sheet.png"


class ContactSheetError(RuntimeError):
    """Der Kontaktbogen lässt sich nicht bauen. Die Meldung ist auf Deutsch."""


def timestamp(frame: int, fps: int) -> str:
    """Zeit im Video, zu der ein Bild gezeigt wird: Bild 1 = 0:00,0.

    Beispiel: timestamp(113, 25) == "0:04,5"
    """
    seconds = (frame - 1) / fps
    minutes, rest = divmod(seconds, 60)
    return f"{int(minutes)}:{rest:04.1f}"


def make_contact_sheet(
    images: Sequence[Path],
    frames: Sequence[int],
    fps: int,
    out: Path,
    *,
    title: str | None = None,
) -> Path:
    """Setzt die Bilder 3 x 3 zusammen und schreibt out (PNG)."""
    if len(images) != len(frames):
        raise ContactSheetError("Every image needs exactly one frame number.")
    if not 1 <= len(images) <= COLUMNS * COLUMNS:
        raise ContactSheetError(f"A contact sheet has 1 to 9 images, not {len(images)}.")
    rows = (len(images) + COLUMNS - 1) // COLUMNS
    width = COLUMNS * TILE[0] + (COLUMNS + 1) * GAP
    height = HEADER + rows * TILE[1] + (rows + 1) * GAP
    sheet = Image.new("RGB", (width, height), BACKGROUND)
    draw = ImageDraw.Draw(sheet)
    font = _font(22)
    small = _font(18)
    if title:
        draw.text((GAP, 10), title, fill=TEXT, font=font)

    for index, (image_path, frame) in enumerate(zip(images, frames, strict=True)):
        tile = _load_tile(Path(image_path))
        x = GAP + (index % COLUMNS) * (TILE[0] + GAP)
        y = HEADER + GAP + (index // COLUMNS) * (TILE[1] + GAP)
        sheet.paste(tile, (x, y))
        label = f"{timestamp(frame, fps)}  (frame {frame})"
        box = draw.textbbox((0, 0), label, font=small)
        draw.rectangle(
            (x + 6, y + TILE[1] - (box[3] - box[1]) - 18, x + 18 + box[2], y + TILE[1] - 6),
            fill=(0, 0, 0),
        )
        draw.text((x + 12, y + TILE[1] - (box[3] - box[1]) - 14), label, fill=TEXT, font=small)

    out = Path(out)
    try:
        sheet.save(out)
    except OSError as exc:
        raise ContactSheetError(f"Saving the contact sheet failed: {out} ({exc}).") from exc
    return out


def make_contact_sheet_for_job(job_dir: Path, *, title: str | None = None) -> Path:
    """Kontaktbogen aus job_dir/preview/frame_01..09.png und den Bildnummern aus path.json."""
    from flugwerk.render import PREVIEW_COUNT, preview_frames

    job_dir = Path(job_dir)
    try:
        path = json.loads((job_dir / "path.json").read_text(encoding="utf-8"))
        frames = preview_frames(int(path["frames"]))
        fps = int(path["fps"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ContactSheetError(f"path.json in {job_dir} is missing or broken ({exc}).") from exc
    images = [job_dir / "preview" / f"frame_{i:02d}.png" for i in range(1, PREVIEW_COUNT + 1)]
    return make_contact_sheet(
        images, frames, fps, job_dir / SHEET_FILE, title=title or job_dir.name
    )


def _load_tile(path: Path) -> Image.Image:
    try:
        with Image.open(path) as image:
            tile = image.convert("RGB")
    except FileNotFoundError as exc:
        raise ContactSheetError(
            f"Preview image missing: {path}. Render the preview first."
        ) from exc
    except (OSError, UnidentifiedImageError) as exc:
        raise ContactSheetError(f"Preview image is broken: {path} ({exc}).") from exc
    if tile.size != TILE:
        tile = tile.resize(TILE, Image.Resampling.LANCZOS)
    return tile


def _font(size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    """Eine gut lesbare Schrift: Arial (Windows), sonst DejaVu, sonst Pillows eigene."""
    for name in ("arial.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)
