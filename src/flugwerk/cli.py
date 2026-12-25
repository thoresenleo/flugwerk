"""Befehlszeile: 'flugwerk <befehl>'.

flugwerk doctor
flugwerk film modell.3dm [--main EBENE] [--second EBENE] [--look ...] [--preview-only]
    Ganzer Film mit sechs Einstellungen und Schnitten (Vorlage, siehe film.py).
flugwerk orbit modell.3dm [--target EBENE] [--duration 20] [--angle GRAD] [--focal-length 28]
                          [--look realistic|white|materials] [--preview-only]
flugwerk approach modell.3dm [--target EBENE] [--duration 10] [--from front|side|auto]
                             [--end-distance METER] [--focal-length 28]
                             [--look realistic|white|materials] [--preview-only]
flugwerk rise modell.3dm [--target EBENE] [--duration 8] [--end-height elevated|bird]
                         [--focal-length 28] [--look realistic|white|materials] [--preview-only]
Alle Flüge und der Film auch mit [--stage standard|final] (final = Cycles auf der Grafikkarte).
flugwerk video AUFTRAG [--stage standard|final] [--frames 1-30]
    Video für einen schon geplanten Auftrag rendern oder nach einem Abbruch fortsetzen.
"""

from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

from flugwerk import __version__


def main(argv: list[str] | None = None) -> int:
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:  # Sonderzeichen nicht als Absturz, sondern als '?' ausgeben
        reconfigure(errors="replace")
    parser = argparse.ArgumentParser(
        prog="flugwerk",
        description="Automatic camera flights for architectural models.",
    )
    parser.add_argument("--version", action="version", version=f"flugwerk {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="<befehl>")

    sub.add_parser("doctor", help="checks Python, Git, Blender and a test render")

    orbit = sub.add_parser("orbit", help="orbit flight around a model: .3dm in, video out")
    orbit.add_argument(
        "--angle",
        help="how far around, in degrees (default: a calm 5° per second, about 90° in 20 s)",
    )
    orbit.add_argument(
        "--from", dest="from_side",
        help="start direction: n, ne, e, se, s, sw (default), w, nw or a layer, e.g. --from Pier",
    )  # fmt: skip
    approach = sub.add_parser("approach", help="straight approach to a model or a layer")
    approach.add_argument(
        "--from", dest="from_side", default="auto",
        help="front, side, auto (default), compass point (n, ne, e, se, s, sw, w, nw) "
        "or a layer, e.g. --from Pier",
    )  # fmt: skip
    approach.add_argument("--end-distance", help="desired distance to the target box in metres")
    rise = sub.add_parser("rise", help="rise from eye level to a bird's-eye view")
    rise.add_argument("--end-height", default="bird", help="elevated (20°) or bird (50°, default)")
    rise.add_argument(
        "--from", dest="from_side",
        help="side of the rise: n, ne, e, se, s, sw (default), w, nw or a layer",
    )  # fmt: skip
    for flight, duration in ((orbit, "20"), (approach, "10"), (rise, "8")):
        flight.add_argument("model", help="path to the .3dm file (it is not modified)")
        flight.add_argument("--target", help="layer as the look-at target (default: whole model)")
        # Zahlen als Text annehmen und selbst prüfen: So kommen Fehler auf Deutsch.
        flight.add_argument(
            "--duration", default=duration, help=f"length in seconds (default {duration})"
        )
        flight.add_argument("--focal-length", default="28", help="24 to 35 mm (default 28)")
        flight.add_argument(
            "--look",
            default="realistic",
            help="realistic (default), white (white model) or materials",
        )
        flight.add_argument("--preview-only", action="store_true", help="preview only, no video")
        flight.add_argument("--stage", default="standard", help=STAGE_HELP)

    film = sub.add_parser(
        "film", help="whole film: overview, approach, details, final shot, with cuts"
    )
    film.add_argument("model", help="path to the .3dm file (it is not modified)")
    film.add_argument("--main", help="layer of the main building (default: automatic)")
    film.add_argument(
        "--second", help="layer for the second target, e.g. a café (default: automatic)"
    )
    film.add_argument("--look", default="realistic", help="realistic (default), white or materials")
    film.add_argument("--preview-only", action="store_true", help="preview only, no video")
    film.add_argument("--stage", default="standard", help=STAGE_HELP)

    video = sub.add_parser(
        "video", help="render the video of a job or resume it after an interruption"
    )
    video.add_argument("job", help="job folder or its name, e.g. 20261220-123729_Seepark")
    video.add_argument("--stage", default="standard", help=STAGE_HELP)
    video.add_argument("--no-sound", action="store_true", help="silent video, no ambient sound")
    video.add_argument(
        "--frames", help="only these frames as a test, e.g. 1-30 (gives probe_<stage>.mp4)"
    )

    check = sub.add_parser(
        "check", help="image check for a finished video: shadows, burn-out, flicker"
    )
    check.add_argument("job", help="job folder or its name, e.g. 20261220-123729_Seepark")

    args = parser.parse_args(argv)

    if args.command == "doctor":
        from flugwerk.doctor import run_doctor

        return run_doctor()
    if args.command in ("orbit", "approach", "rise"):
        return _flight(args)
    if args.command == "film":
        return _film(args)
    if args.command == "video":
        return _video(args)
    if args.command == "check":
        return _check(args)

    parser.print_help()
    return 0


STAGE_HELP = (
    "draft (quick test run, 720p), standard (Eevee, minutes) "
    "or final (Cycles on the graphics card, hours)"
)
PROGRESS_EVERY_S = 30  # so oft meldet 'flugwerk video' den Stand


def _video(args: argparse.Namespace) -> int:
    """Rendert das Video eines geplanten Auftrags. Fertige Einzelbilder werden übersprungen."""
    import json
    import threading
    import time

    from flugwerk.look import LOOK_JSON
    from flugwerk.prepare import JOBS_ROOT
    from flugwerk.render import RenderError, frames_done, render_job

    job_dir = Path(args.job)
    if not job_dir.is_dir():
        job_dir = JOBS_ROOT / args.job
    if not job_dir.is_dir():
        print(f"ERROR: Job '{args.job}' not found (as a folder or in {JOBS_ROOT}).")
        return 1
    try:
        frame_range = _frame_range(args.frames) if args.frames else None
    except ValueError as exc:
        print(f"ERROR: {exc}")
        return 2
    # Look und Stimmung wie bei der Vorschau (stehen in look.json), sonst die Standardwerte.
    try:
        look_data = json.loads((job_dir / LOOK_JSON).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        look_data = {}
    look, mood = look_data.get("look", "realistic"), look_data.get("mood", "day")
    if args.stage == "final":
        print("Stage final: Cycles on the graphics card. Keep the laptop plugged in.")
    before = frames_done(job_dir, args.stage)
    if before and frame_range is None:
        print(f"{before} frames are already done; the next run continues from there.")

    finished = threading.Event()

    def progress() -> None:
        while not finished.wait(PROGRESS_EVERY_S):
            print(f"  ... {frames_done(job_dir, args.stage)} frames done", flush=True)

    threading.Thread(target=progress, daemon=True).start()
    start = time.time()
    try:
        result = render_job(job_dir, "video", look=look, mood=mood, stage=args.stage,
                            frame_range=frame_range, sound=not args.no_sound)  # fmt: skip
    except RenderError as exc:
        print(f"ERROR: {exc}")
        print("The finished frames are kept. The same command resumes.")
        return 1
    finally:
        finished.set()
    print(f"Done in {time.time() - start:.0f} s: {result.files[0]}")
    print(f"  newly rendered: {result.rendered} frames, skipped: {result.skipped}")
    if result.seconds_per_frame is not None:
        print(f"  {result.seconds_per_frame} s per frame ({result.device})")
    if result.sound_problem:
        print(f"  The video is silent: {result.sound_problem}")
    _print_image_problems(result.image_problems)
    return 0


def _print_image_problems(problems: tuple[str, ...]) -> None:
    """Meldungen des Bild-TÜV (T-054); ohne Meldung ein kurzes OK."""
    if not problems:
        print("  Image check: light and calm are fine.")
    for message in problems:
        print(f"  Image check: {message}")


def _check(args: argparse.Namespace) -> int:
    """Prüft video.mp4 eines Auftrags. 0: in Ordnung, 1: Meldungen oder Fehler."""
    from flugwerk.image_check import ImageCheckError, check_video
    from flugwerk.prepare import JOBS_ROOT

    job_dir = Path(args.job)
    if not job_dir.is_dir():
        job_dir = JOBS_ROOT / args.job
    if not job_dir.is_dir():
        print(f"ERROR: Job '{args.job}' not found (as a folder or in {JOBS_ROOT}).")
        return 1
    print(f"Checking {job_dir / 'video.mp4'} (extracting frames, about 1 minute) ...", flush=True)
    try:
        report = check_video(job_dir)
    except ImageCheckError as exc:
        print(f"ERROR: {exc}")
        return 1
    metrics = report.metrics
    print(f"  {report.frames} frames checked. Shadows {metrics.get('shadow_level_median')}, "
          f"flicker {metrics.get('flicker_ratio_max')}")  # fmt: skip
    _print_image_problems(tuple(p.message for p in report.problems))
    print(f"  Result is in {job_dir / 'warnings.json'}")
    return 0 if report.ok else 1


def _frame_range(text: str) -> tuple[int, int]:
    """'1-30' -> (1, 30); sonst eine deutsche Fehlermeldung."""
    parts = str(text).replace("–", "-").split("-")
    try:
        first, last = (int(p) for p in parts)
    except ValueError:
        raise ValueError(f"--frames needs the form FIRST-LAST, e.g. 1-30, not '{text}'.") from None
    if not 1 <= first < last:
        raise ValueError("--frames: the first frame must start at 1 and come before the last.")
    return first, last


def _flight(args: argparse.Namespace) -> int:
    from flugwerk.directions import parse_direction
    from flugwerk.jobs import JobError, run_flight_job
    from flugwerk.shots import ApproachSettings, OrbitSettings, RiseSettings

    try:
        seconds = _number(args.duration, "--duration", 1, 600)
        focal = _number(args.focal_length, "--focal-length", 24, 35)
        settings: OrbitSettings | ApproachSettings | RiseSettings
        von = None if args.from_side is None else parse_direction(args.from_side)
        if args.command == "approach":
            if args.from_side in ("front", "side", "auto"):
                von = None
            gap = None
            if args.end_distance is not None:
                gap = _number(args.end_distance, "--end-distance", 0, math.inf)
                if gap == 0:
                    raise ValueError("--end-distance must be greater than 0.")
            settings = ApproachSettings(
                seconds=seconds, focal_length_mm=focal, end_distance_m=gap,
                from_side=args.from_side if args.from_side in ("front", "side", "auto") else "auto",
            )  # fmt: skip
        elif args.command == "rise":
            if args.end_height not in ("elevated", "bird"):
                raise ValueError("--end-height must be elevated or bird.")
            settings = RiseSettings(
                seconds=seconds, focal_length_mm=focal, end_height=args.end_height
            )
        else:
            settings = OrbitSettings(
                seconds=seconds, focal_length_mm=focal,
                sweep_deg=None if args.angle is None else _number(args.angle, "--angle", 1, 360),
            )  # fmt: skip
        if args.stage not in ("draft", "standard", "final"):
            raise ValueError("--stage must be draft, standard or final.")
    except ValueError as exc:
        print(f"ERROR: {exc}")
        return 2
    try:
        job = run_flight_job(
            Path(args.model),
            ziel=args.target,
            settings=settings,
            look=args.look,
            preview_only=args.preview_only,
            stage=args.stage,
            von=von,
        )
    except JobError as exc:
        print(f"ERROR: {exc}")
        return 1
    print("Done.")
    if job.video:
        print(f"  Video:         {job.video}")
    print(f"  Contact sheet: {job.sheet}")
    if job.warnings:
        print(f"  {len(job.warnings)} note(s), see {job.job_dir / 'warnings.json'}")
    return 0


def _film(args: argparse.Namespace) -> int:
    from flugwerk.jobs import JobError, run_film_job

    if args.stage not in ("draft", "standard", "final"):
        print("ERROR: --stage must be draft, standard or final.")
        return 2
    try:
        job = run_film_job(Path(args.model), main=args.main, second=args.second, look=args.look,
                           preview_only=args.preview_only, stage=args.stage)  # fmt: skip
    except JobError as exc:
        print(f"ERROR: {exc}")
        return 1
    print("Done.")
    if job.video:
        print(f"  Video:         {job.video}")
    print(f"  Contact sheet: {job.sheet}")
    print(f"  Flight plan:   {job.job_dir / 'plan.json'}")
    return 0


def _number(text: str, name: str, lo: float, hi: float) -> float:
    """'20' oder '20,5' -> Zahl; sonst eine deutsche Fehlermeldung."""
    try:
        value = float(str(text).replace(",", "."))
    except ValueError:
        raise ValueError(f"{name} needs a number, not '{text}'.") from None
    if not math.isfinite(value) or not lo <= value <= hi:
        raise ValueError(f"{name} must be between {lo:g} and {hi:g}, not {text}.")
    return value


if __name__ == "__main__":
    sys.exit(main())
