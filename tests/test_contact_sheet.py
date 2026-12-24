"""Tests für den Kontaktbogen (T-014)."""

import json

import pytest
from PIL import Image

from flugwerk.contact_sheet import (
    GAP,
    HEADER,
    TILE,
    ContactSheetError,
    make_contact_sheet,
    make_contact_sheet_for_job,
    timestamp,
)

COLORS = [(200, 30, 30), (30, 200, 30), (30, 30, 200), (200, 200, 30), (30, 200, 200),
          (200, 30, 200), (120, 120, 120), (250, 140, 0), (90, 40, 10)]  # fmt: skip


def placeholders(folder, size=TILE):
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for i, color in enumerate(COLORS, start=1):
        path = folder / f"frame_{i:02d}.png"
        Image.new("RGB", size, color).save(path)
        paths.append(path)
    return paths


@pytest.mark.parametrize(
    ("frame", "expected"), [(1, "0:00.0"), (26, "0:01.0"), (113, "0:04.5"), (1501, "1:00.0")]
)
def test_timestamp(frame, expected):
    assert timestamp(frame, 25) == expected


def test_sheet_from_nine_placeholders(tmp_path):
    images = placeholders(tmp_path / "preview")
    frames = [1, 63, 126, 188, 250, 313, 375, 438, 500]
    out = make_contact_sheet(images, frames, 25, tmp_path / "sheet.png", title="Testflug")
    with Image.open(out) as sheet:
        assert sheet.size == (3 * TILE[0] + 4 * GAP, HEADER + 3 * TILE[1] + 4 * GAP)
        for i, color in enumerate(COLORS):  # Mitte jeder Kachel hat die Farbe ihres Bildes
            x = GAP + (i % 3) * (TILE[0] + GAP) + TILE[0] // 2
            y = HEADER + GAP + (i // 3) * (TILE[1] + GAP) + TILE[1] // 2
            assert sheet.getpixel((x, y)) == color
        # Zeitstempel unten links: dort ist ein schwarzes Schild mit heller Schrift
        corner = sheet.crop(
            (GAP + 6, HEADER + GAP + TILE[1] - 30, GAP + 200, HEADER + GAP + TILE[1] - 8)
        )
        assert corner.convert("L").getextrema()[1] > 200


def test_bigger_images_are_scaled(tmp_path):
    images = placeholders(tmp_path / "gross", size=(1920, 1080))
    out = make_contact_sheet(images, list(range(1, 10)), 25, tmp_path / "s.png")
    with Image.open(out) as sheet:
        assert sheet.getpixel((GAP + 320, HEADER + GAP + 180)) == COLORS[0]


def test_missing_image_gives_german_message(tmp_path):
    images = placeholders(tmp_path / "preview")
    images[4].unlink()
    with pytest.raises(ContactSheetError, match="Preview image missing.*frame_05"):
        make_contact_sheet(images, list(range(1, 10)), 25, tmp_path / "s.png")


def test_wrong_counts(tmp_path):
    images = placeholders(tmp_path / "preview")
    with pytest.raises(ContactSheetError, match="exactly one frame number"):
        make_contact_sheet(images, [1, 2], 25, tmp_path / "s.png")
    with pytest.raises(ContactSheetError, match="1 to 9"):
        make_contact_sheet(images + images[:1], list(range(10)), 25, tmp_path / "s.png")


def test_sheet_for_job(tmp_path):
    placeholders(tmp_path / "preview")
    (tmp_path / "path.json").write_text(json.dumps({"fps": 25, "frames": 500}), encoding="utf-8")
    out = make_contact_sheet_for_job(tmp_path)
    assert out == tmp_path / "preview_sheet.png" and out.is_file()
