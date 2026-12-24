"""Ein ganzer Auftrag in einem Schritt (T-015): .3dm hinein, Video heraus.

    flugwerk orbit modell.3dm --target Haus --duration 20
    flugwerk approach modell.3dm --target Haus --duration 8
    flugwerk rise modell.3dm --target Haus --duration 8

Ablauf (jeder Schritt schreibt nur in den Auftragsordner jobs/<JJJJMMTT-HHMMSS>_<name>/):
1. prepare   Modell laden, auf Meter umrechnen: scene.blend, mesh.npz, layers.json
2. plan      Ziel finden, Flug planen und prüfen: path.json, warnings.json
3. preview   9 Vorschaubilder und der Kontaktbogen preview_sheet.png
4. video     alle Bilder als video.mp4 (fällt mit --preview-only weg)

Ist die Kamera auch nach der Korrektur zu nah an der Geometrie, wird abgebrochen,
bevor etwas gerendert wird. Die Gründe stehen dann in warnings.json.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from flugwerk.analysis import AnalysisError, find_target, load_model
from flugwerk.checks import (
    CheckError,
    plan_checked_approach,
    plan_checked_orbit,
    plan_checked_rise,
    write_check_report,
    write_warnings_json,
)
from flugwerk.contact_sheet import ContactSheetError, make_contact_sheet_for_job
from flugwerk.directions import with_direction
from flugwerk.film import FilmError, plan_film
from flugwerk.path import PathError, write_path_json
from flugwerk.prepare import PrepareError, check_input, create_job_dir, prepare_model
from flugwerk.render import LOOKS, RenderError, estimate_text, render_job
from flugwerk.schema import FlightPlanError
from flugwerk.shots import ApproachSettings, OrbitSettings, RiseSettings

PLAN_JSON = "plan.json"  # Flugplan des Auftrags, wie ihn auch der MCP-Server ablegt


class JobError(RuntimeError):
    """Der Auftrag ist gescheitert. Die Meldung ist auf Deutsch und sagt, was zu tun ist."""


@dataclass
class FlightJob:
    job_dir: Path
    target: str
    sheet: Path | None = None
    video: Path | None = None
    warnings: list[str] = field(default_factory=list)  # Warnungen und Korrekturen, deutsch


OrbitJob = FlightJob


def run_orbit_job(
    model: Path,
    *,
    ziel: str | None = None,
    settings: OrbitSettings | None = None,
    look: str = "realistic",
    preview_only: bool = False,
    jobs_root: Path | None = None,
    log: Callable[[str], None] = print,
) -> OrbitJob:
    return run_flight_job(
        model, ziel=ziel, settings=settings or OrbitSettings(), look=look,
        preview_only=preview_only, jobs_root=jobs_root, log=log,
    )  # fmt: skip


def run_flight_job(
    model: Path,
    *,
    ziel: str | None = None,
    settings: OrbitSettings | ApproachSettings | RiseSettings,
    look: str = "realistic",
    preview_only: bool = False,
    stage: str = "standard",
    von: str | dict | None = None,
    jobs_root: Path | None = None,
    log: Callable[[str], None] = print,
) -> FlightJob:
    model = Path(model)
    if look not in LOOKS:
        raise JobError(f"Unknown look '{look}'. Allowed: realistic, white or materials.")
    try:
        check_input(model)  # vor dem Anlegen des Ordners: kein leerer Auftrag bei Tippfehler
        job_dir = create_job_dir(model, jobs_root=jobs_root)
        log(f"Job folder: {job_dir}")

        log("1/4 Preparing the model (Blender in the background) ...")
        prepared = prepare_model(model, job_dir, jobs_root=jobs_root)
        for warning in prepared.warnings:
            log(f"  Note: {warning}")

        log("2/4 Planning and checking the flight ...")
        loaded = load_model(job_dir)
        target = find_target(loaded, ziel)
        settings = with_direction(settings, von, loaded, target)  # „von Süden“, „vom Steg“
        refusal = "The flight was rejected."
        if isinstance(settings, ApproachSettings):
            checked = plan_checked_approach(loaded, target, settings)
            path, notes = checked.approach.path, checked.approach.notes
        elif isinstance(settings, RiseSettings):
            checked = plan_checked_rise(loaded, target, settings)
            path, notes = checked.rise.path, checked.rise.notes
        else:
            checked = plan_checked_orbit(loaded, target, settings)
            path, notes = checked.orbit.path, checked.orbit.notes + checked.corrections
            refusal = f"The flight was rejected, even after {checked.rounds} correction round(s):"
        write_path_json(job_dir, path)
        write_warnings_json(job_dir, checked)
        result = FlightJob(job_dir, target.name)
        result.warnings += notes
        result.warnings += [p.message for p in checked.report.problems]
        for line in result.warnings:
            log(f"  {line}")
        if not checked.report.ok:
            reasons = " ".join(p.message for p in checked.report.problems if p.blocking)
            raise CheckError(
                f"{refusal} {reasons} Choose another target (--target). "
                f"Details: {job_dir / 'warnings.json'}"
            )

        _render(result, f"{model.stem} – {target.name}", path["frames"], look=look,
                preview_only=preview_only, stage=stage, jobs_root=jobs_root, log=log)  # fmt: skip
        return result
    except (
        AnalysisError, CheckError, ContactSheetError, PathError, PrepareError, RenderError,
        ValueError,
    ) as exc:  # fmt: skip
        raise JobError(str(exc)) from exc


def _render(
    result: FlightJob,
    title: str,
    frames: int,
    *,
    look: str,
    preview_only: bool,
    stage: str,
    jobs_root: Path | None,
    log: Callable[[str], None],
) -> None:
    """Schritte 3 und 4: Vorschau mit Kontaktbogen, dann (ohne --preview-only) das Video."""
    job_dir = result.job_dir
    log("3/4 Rendering the preview ...")
    preview = render_job(job_dir, "preview", jobs_root=jobs_root, look=look)
    for message in preview.image_problems:
        log(f"  Image check: {message}")
    result.sheet = make_contact_sheet_for_job(job_dir, title=title)
    log(f"  Contact sheet: {result.sheet}")
    if preview_only:
        log("4/4 Video skipped (--preview-only).")
        return
    log(f"4/4 Rendering the video, stage {stage} ({frames} frames, {estimate_text(frames, stage)}"
        " on a laptop with an RTX graphics card; keep the laptop plugged in) ...")  # fmt: skip
    rendered = render_job(job_dir, "video", jobs_root=jobs_root, look=look, stage=stage)
    result.video = rendered.files[0]
    log(f"  Video: {result.video} (rendering {math.ceil(rendered.seconds)} s, "
        f"{rendered.seconds_per_frame} s per frame)")  # fmt: skip
    for message in rendered.image_problems:
        log(f"  Image check: {message}")


def run_film_job(
    model: Path,
    *,
    main: str | None = None,
    second: str | None = None,
    look: str = "realistic",
    preview_only: bool = False,
    stage: str = "standard",
    jobs_root: Path | None = None,
    log: Callable[[str], None] = print,
) -> FlightJob:
    """Ganzer Film nach der Vorlage in film.py (T-055): sechs Einstellungen mit Schnitten.

    Wie run_flight_job, nur plant Schritt 2 den Film. Den Flugplan legt er als plan.json ab:
    Eine KI kann ihn über MCP lesen, ändern und mit plan_flight neu planen.
    """
    model = Path(model)
    if look not in LOOKS:
        raise JobError(f"Unknown look '{look}'. Allowed: realistic, white or materials.")
    try:
        check_input(model)
        job_dir = create_job_dir(model, jobs_root=jobs_root)
        log(f"Job folder: {job_dir}")

        log("1/4 Preparing the model (Blender in the background) ...")
        prepared = prepare_model(model, job_dir, jobs_root=jobs_root)
        for warning in prepared.warnings:
            log(f"  Note: {warning}")

        log("2/4 Planning and checking the film (takes one to two minutes) ...")
        film = plan_film(load_model(job_dir), main=main, second=second, name=model.stem,
                         look=look, log=log)  # fmt: skip
        flight = film.flight
        (job_dir / PLAN_JSON).write_text(
            json.dumps(film.plan, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        notes = film.choices + flight.notes
        write_check_report(job_dir, flight.report, rounds=flight.rounds,
                           corrections=flight.corrections, notes=notes)  # fmt: skip
        result = FlightJob(job_dir, flight.target)
        result.warnings += notes + [p.message for p in flight.report.problems]
        for line in result.warnings:
            log(f"  {line}")
        if not flight.report.ok:
            reasons = " ".join(p.message for p in flight.report.problems if p.blocking)
            raise CheckError(f"The film was rejected. {reasons} Details: "
                             f"{job_dir / 'warnings.json'}")  # fmt: skip
        write_path_json(job_dir, flight.path)
        _render(result, f"{model.stem} – Film", flight.path["frames"], look=look,
                preview_only=preview_only, stage=stage, jobs_root=jobs_root, log=log)  # fmt: skip
        return result
    except (
        AnalysisError, CheckError, ContactSheetError, FilmError, FlightPlanError, PathError,
        PrepareError, RenderError, ValueError,
    ) as exc:  # fmt: skip
        raise JobError(str(exc)) from exc
