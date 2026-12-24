# SPDX-License-Identifier: GPL-3.0-or-later
"""Flugwerk-Worker: Bilder aus einer fertigen MP4 holen (für den Bild-TÜV, T-054).

Läuft nur in Blender:
    blender -b --factory-startup --python extract_frames.py -- \\
        --video jobs/<auftrag>/video.mp4 --out-dir jobs/<auftrag>/_check_frames --width 960

Der Bild-TÜV im Kern (flugwerk/image_check.py) prüft Einzelbilder mit Pillow/numpy. Beim
Rendern liegen sie ohnehin vor. Für ein älteres Video gibt es nur noch die MP4: Dann holt dieser
Worker jedes Bild heraus, verkleinert auf --width Pixel Breite (spart Zeit, reicht zum Prüfen).
Blender bringt dafür sein eigenes FFmpeg mit, der Kern braucht so keinen Video-Decoder.
Am Ende genau eine Zeile FLUGWERK_RESULT {json}.
"""

import argparse
import json
import os
import sys
import time
import traceback

import bpy

RESULT_PREFIX = "FLUGWERK_RESULT "


class ExtractFailed(Exception):
    """Fehler mit einer deutschen Meldung für den Nutzer."""


def report(data: dict) -> None:
    print(RESULT_PREFIX + json.dumps(data), flush=True)


def parse_args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--video", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--width", type=int, default=960)
    return parser.parse_args(argv)


def run(args: argparse.Namespace) -> dict:
    if not os.path.isfile(args.video):
        raise ExtractFailed(f"Video not found: {args.video}")
    clip = bpy.data.movieclips.load(os.path.abspath(args.video))
    frames, (width, height) = clip.frame_duration, tuple(clip.size)
    fps = float(clip.fps)
    if frames < 1 or width < 1:
        raise ExtractFailed(f"The video {args.video} contains no readable frames.")
    scene = bpy.data.scenes.new("Flugwerk Pruefen")
    scene.render.resolution_x = args.width
    scene.render.resolution_y = round(args.width * height / width)
    scene.render.resolution_percentage = 100
    # Farben unverändert übernehmen: Das Video hat seinen Look schon.
    scene.view_settings.view_transform = "Standard"
    scene.view_settings.look = "None"
    editor = scene.sequence_editor_create()
    editor.strips.new_movie(
        name="Video", filepath=os.path.abspath(args.video), channel=1, frame_start=1,
        fit_method="FIT",
    )  # fmt: skip
    scene.frame_start, scene.frame_end = 1, frames
    settings = scene.render.image_settings
    settings.media_type = "IMAGE"
    settings.file_format = "PNG"
    settings.color_mode = "RGB"
    os.makedirs(args.out_dir, exist_ok=True)
    scene.render.filepath = os.path.join(os.path.abspath(args.out_dir), "frame_####")
    scene.render.use_file_extension = True
    start = time.time()
    bpy.ops.render.render(animation=True, scene=scene.name)
    written = sorted(n for n in os.listdir(args.out_dir) if n.endswith(".png"))
    if len(written) != frames:
        raise ExtractFailed(f"Only {len(written)} of {frames} frames taken from the video.")
    return {"ok": True, "frames": frames, "fps": fps, "size": [width, height],
            "seconds": round(time.time() - start, 1)}  # fmt: skip


def main() -> None:
    try:
        report(run(parse_args()))
    except ExtractFailed as exc:
        report({"ok": False, "error": str(exc)})
        sys.exit(1)
    except Exception as exc:  # noqa: BLE001 - jeder Fehler soll als klare Meldung zurückkommen
        traceback.print_exc()
        report({"ok": False, "error": f"Extracting frames aborted: {exc}"})
        sys.exit(1)


if __name__ == "__main__":
    main()
