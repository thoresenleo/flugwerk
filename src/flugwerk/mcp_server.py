"""MCP-Server (T-030): Claude und ChatGPT bedienen Flugwerk über Werkzeuge.

MCP (Model Context Protocol) ist eine gemeinsame Sprache zwischen einer KI-App und einem
Programm. Die App startet diesen Server im Hintergrund und spricht über stdin/stdout mit ihm
(E-007). Die KI sieht eine Liste von Werkzeugen mit Beschreibung und ruft sie auf, etwa so:

    find_models("seepark")                          -> Pfade passender .3dm-Dateien
    analyze_model("C:/Projekte/seepark.3dm")         -> job_id, Ebenen, Größen, Lage
    plan_flight(job_id, {"version": 1, "shots": [...]})  -> ok, Warnungen
    render_preview(job_id)                          -> Kontaktbogen als Bild
    render_video(job_id)                            -> startet das Video im Hintergrund
    job_status(job_id)                              -> läuft noch / fertig / Fehler

Wichtig: Über stdout läuft das Gespräch mit der KI. Nichts in diesem Server darf deshalb mit
print() auf stdout schreiben, sonst versteht die App die Antworten nicht mehr. Blender läuft in
eigenen Prozessen, deren Ausgabe Flugwerk selbst auffängt.

Starten macht normalerweise die KI-App (Einrichtung: docs/KI-ANSCHLUSS.md):  uv run flugwerk-mcp

Nutzer schreiben selten "mach ein Video". Sie beschreiben, was sie sehen wollen ("erst der
Glasring von oben, dann wie man vom Steg darauf zugeht"), oft schon von ihrer KI ausformuliert.
Damit die KI das übersetzen kann, liefert der Server Bedeutung statt nur Zahlen: wo eine Ebene
liegt (im Norden, in der Mitte), welche Flugart wofür gut ist, und nach dem Planen in Worten,
von wo nach wo die Kamera fliegt. So kann die KI ihren Plan mit dem Wunsch vergleichen.
"""

from __future__ import annotations

import io
import json
import math
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
from mcp.server.fastmcp import FastMCP, Image
from PIL import Image as PILImage

from flugwerk.analysis import AnalysisError, find_target, ground_layers, load_model
from flugwerk.checks import WARNINGS_JSON, CheckError, write_check_report
from flugwerk.contact_sheet import ContactSheetError, make_contact_sheet_for_job
from flugwerk.flight import plan_flight
from flugwerk.path import PathError, locations_and_targets, write_path_json
from flugwerk.prepare import (
    JOBS_ROOT,
    LAYERS_JSON,
    LOCK_FILE,
    MESH_NPZ,
    SCENE_BLEND,
    PrepareError,
    check_input,
    create_job_dir,
    prepare_model,
)
from flugwerk.render import RenderError, estimate_text, frames_done, render_job
from flugwerk.schema import FlightPlan, FlightPlanError, LayerTarget, validate_flight_plan

PLAN_JSON = "plan.json"
VIDEO_STATUS_JSON = "video_status.json"
PREVIEW_SHEET = "preview_sheet.png"
VIDEO_MP4 = "video.mp4"
SHEET_WIDTH_FOR_AI = 1280  # Kontaktbogen für die KI verkleinern: reicht zum Ansehen, spart Daten
VIDEO_START_GRACE_S = 120  # so lange darf das Video-Programm brauchen, bis es den Ordner sperrt

FROM_HELP = (
    "Direction (T-027): compass point n, ne, e, se, s, sw, w, nw (+Y = north) or a "
    'layer as {"layer": "Pier"} ("from the pier").'
)
LOOK_NAMES = {
    "realistic": "realistic",
    "white_model": "white",
    "materials": "materials",
}  # Flugplan -> Renderer
DEFAULT_RESOLUTION = (1920, 1080)

# Himmelsrichtungen: Wie in Rhino üblich zeigt +Y nach Norden und +X nach Osten.
COMPASS = ["east", "northeast", "north", "northwest", "west", "southwest", "south", "southeast"]
CENTER_SHARE = 0.15  # näher als 15 % der Modellbreite an der Mitte: "center"
# Reicht eine Ebene in beiden Richtungen über die Hälfte des Modells (Bäume, Fenster, Wege),
# sagt ihre Mitte nichts über die Lage: "spread". Seepark: 10 von 27 Ebenen.
SPREAD_SHARE = 0.5

# find_models sucht hier (unter dem Benutzerordner), höchstens so tief und so lange:
MODEL_FOLDERS = ["Desktop", "Documents", "Dokumente", "Downloads", "OneDrive"]
MODEL_SEARCH_DEPTH = 5
MODEL_SEARCH_MAX_DIRS = 20_000  # ein voller OneDrive-Ordner soll die KI nicht minutenlang aufhalten
SKIP_FOLDERS = {"jobs", "node_modules", ".git", ".venv", "AppData", "__pycache__"}

INSTRUCTIONS = """Flugwerk turns a Rhino model (.3dm) into a camera flight as a video.
You only describe WHAT is shown (the flight plan). Flugwerk works out HOW the camera flies.

Workflow: 0. find_models, if the user does not give a full path -> 1. analyze_model
(prepare the file, look at the layers with their position) -> 2. list_shot_types (what is
possible, and for what) -> 3. plan_flight -> 4. render_preview (look at the 9 frames and show
them to the user) -> only when the user agrees: 5. render_video (takes long, runs in the
background) -> 6. job_status.

Users describe what they want to see, rarely shot types. This is how you translate:
- Match things from the description ("the glass ring", "the café by the lake") to layers: by
  name, position and size from analyze_model. If no layer fits with certainty, ask briefly
  or say which layer you take and why.
- Effect -> shot type: all the way around, shape, overview -> orbit (overview: height "bird",
  like a pedestrian: "eye"); arriving, walking towards, entrance -> approach; from the ground
  up, "from bottom to top", gaining an overview -> rise; gliding past, revealing,
  depth -> slide; material, "close up", a building part -> detail.
- "A video of the project" without details: a film of 5-7 short shots with
  transition "cut" (example in list_shot_types, rules), not one long flight.
- Several scenes in the description ("first ..., then ..."): as several shots in one plan,
  in that order. transition "cut" for hard cuts, "smooth" (default) joins them
  softly. If Flugwerk shortens or cuts something, the reason is in notes: tell the user.
- Direction: "from the south" -> "from": "s"; "from the pier", "from the entrance" -> "from":
  {"layer": "Pier"} (the layer the camera comes from). +Y counts as north. If it does not work
  from that direction, plan_flight lists in notes from which directions the target is well
  visible: suggest that to the user.
- What does not exist yet (e.g. single objects as a target): say so honestly and suggest the
  next best solution. Invent nothing: plan_flight rejects unknown fields.
- After plan_flight, read the field "camera" (from where to where the camera flies) and compare
  it with the request. Pass warnings on to the user, do not hide them."""


class ToolError(RuntimeError):
    """Ein Werkzeug kann nicht arbeiten. Die Meldung ist deutsch und sagt, was zu tun ist."""


class FlugwerkTools:
    """Die Werkzeuge als normale Methoden (so lassen sie sich ohne MCP testen)."""

    def __init__(
        self, jobs_root: Path | None = None, model_roots: list[Path] | None = None
    ) -> None:
        self.jobs_root = Path(jobs_root or JOBS_ROOT)
        home = Path.home()
        self.model_roots = model_roots or [home / name for name in MODEL_FOLDERS]

    # --- 0. find_models -----------------------------------------------------------------

    def find_models(self, name_hint: str = "") -> dict:
        models = find_model_files(self.model_roots, name_hint)
        if not models:
            where = ", ".join(str(r) for r in self.model_roots)
            return {
                "models": [],
                "message": f"No matching .3dm file found (searched in: {where}). Ask the user "
                "for the full path.",
            }
        return {
            "models": models,
            "next": "If a file clearly matches the description, call analyze_model with it. "
            "Otherwise ask the user which one is meant.",
        }

    # --- 1. analyze_model ---------------------------------------------------------------

    def analyze_model(self, model_path: str) -> dict:
        model = Path(model_path).expanduser()
        try:
            check_input(model)
            job_dir = create_job_dir(model, jobs_root=self.jobs_root)
            prepared = prepare_model(model, job_dir, jobs_root=self.jobs_root)
            loaded = load_model(job_dir)
        except (PrepareError, AnalysisError) as exc:
            raise ToolError(str(exc)) from exc
        layers = layer_overview(loaded)
        size = [round(b - a, 1) for a, b in zip(prepared.bbox_min, prepared.bbox_max, strict=True)]
        return {
            "job_id": job_dir.name,
            "model": model.name,
            "unit_in_rhino": prepared.source_unit,
            "size_m": size,
            "triangles": prepared.triangle_count,
            "layers": layers,
            "directions": "position: location of the layer seen from the model centre (spread: "
            "across "
            "large parts of the model). Assumption as usual in Rhino: +Y = north, +X = east.",
            "warnings": prepared.warnings,
            "next": "list_shot_types, then plan_flight with this job_id",
        }

    # --- 2. list_shot_types -------------------------------------------------------------

    def list_shot_types(self) -> dict:
        return {
            "shot_types": [
                {
                    "type": "orbit",
                    "available": True,
                    "what": "Circles around the target, the camera always looks at the centre.",
                    "good_for": "show shape and whole, overview (bird), walk-around (eye)",
                    "fields": {
                        "turn_deg": "how far around, 1–360. Default: a calm 5° per second "
                        "(about 90° in 20 s). Flugwerk limits more than 8°/s.",
                        "direction": "ccw (counter-clockwise, default) or cw",
                        "height": "eye (eye level, 5°), elevated (20°, default) or "
                        "bird (bird's-eye view, 50°)",
                        "from": FROM_HELP + " Start point of the arc, default sw.",
                    },
                },
                {
                    "type": "approach",
                    "available": True,
                    "what": "Moves straight towards the target at eye level without turning.",
                    "good_for": "arriving, walking towards an entrance, the effect of coming "
                    "closer",
                    "fields": {
                        "from": "front (broad side of the target), side (narrow side), "
                        "auto (default: Flugwerk looks for a free side) or " + FROM_HELP,
                        "end_distance_m": "distance to the target at the end in metres "
                        "(otherwise so that "
                        "the target fits the frame well)",
                    },
                    "note": "Starts over the terrain of the model if possible (no view over "
                    "the terrain edge). If there is too little room, it ends closer to the target.",
                },
                {
                    "type": "rise",
                    "available": True,
                    "what": "Starts at eye level next to the target and rises vertically. The "
                    "camera always looks at the target and tilts downwards.",
                    "good_for": "From a pedestrian's view to an overview, show the roof, "
                    "explain size and surroundings",
                    "fields": {
                        "end_height": "elevated (ends 20° downwards) or bird (50°, default)",
                        "from": FROM_HELP + " Side of the rise, default sw.",
                    },
                    "note": "With a short duration the rise ends lower; for bird rather 12–16 s.",
                },
                {
                    "type": "slide",
                    "available": True,
                    "what": "Sideways move across the viewing direction, the camera does not turn. "
                    "Foreground and background shift against each other (depth).",
                    "good_for": "revealing, along a facade, showing depth and surroundings",
                    "fields": {
                        "from": FROM_HELP + " Where the camera stands, default: free side.",
                        "height": "eye (eye level, default) or elevated",
                        "direction": "right (default) or left, from the camera's point of view",
                    },
                },
                {
                    "type": "detail",
                    "available": True,
                    "what": "Close-up with a long focal length (70 mm), very slow.",
                    "good_for": "material, joint, entrance, a building part up close",
                    "fields": {
                        "from": FROM_HELP + " Default: a free side.",
                        "height": "eye (default) or elevated",
                        "move": "push (slowly forward, default) or slide (sideways)",
                        "focal_length_mm": "50–85, default 70",
                    },
                    "note": "Shows a section of the layer (the side facing the camera), "
                    "not the whole layer. Keep it short: 4–6 s.",
                },
            ],
            "shot_fields": {
                "duration_s": "duration in seconds; 5–8 s per shot is good",
                "hold_s": "how long the camera stands still at the end (included in duration_s), "
                "e.g. 2 for the final shot; at most half the duration",
            },
            "targets": {
                "layer": 'layer from analyze_model, e.g. {"layer": "Glass"} (with sublayers)',
                "model": 'whole model: {"model": true}',
                "object, point": "not available yet",
            },
            "style": {
                "focal_length_mm": "24–35, default 28",
                "look": "realistic (Rhino colours, sun, meadow; default), white_model "
                "(white model)"
                " or materials (colours by layer name)",
            },
            "rules": [
                "1–10 scenes per flight plan (T-023). transition: smooth (joined softly, default) "
                "or cut (hard cut). If smooth does not work at a point, Flugwerk cuts "
                "there and says why in notes.",
                "Direction (from): where the camera stands as seen from the target. +Y = north. "
                "With a fixed "
                "direction, approach and rise deviate by at most 30° if something is in the way. "
                "Without from, a scene with smooth starts where the previous one ended.",
                "Scene duration in seconds (duration_s), total duration 3–120 s including "
                "transitions.",
                "Unknown fields are an error.",
                "Calm is up to 5 °/s of turning; from 8 °/s Flugwerk makes the arc smaller. For "
                "a full circle (360°) plan about 60 s.",
                "A good film: 5–7 shots with transition cut, alternating wide and close, "
                "never the same shot type twice in a row. For example orbit bird, approach, "
                "detail, slide, detail, orbit elevated with hold_s 2 at the end.",
            ],
            "example_plan": {
                "version": 1,
                "name": "Museum from the southwest",
                "style": {"focal_length_mm": 28, "look": "realistic"},
                "shots": [
                    {
                        "type": "orbit",
                        "target": {"layer": "Dach"},
                        "duration_s": 20,
                        "height": "elevated",
                    }
                ],
            },
        }

    # --- 3. plan_flight -----------------------------------------------------------------

    def plan_flight(self, job_id: str, plan: dict) -> dict:
        job_dir = self._job_dir(job_id)
        self._require_prepared(job_dir)
        self._require_idle(job_dir)
        layer_paths = [layer["path"] for layer in _read_json(job_dir / LAYERS_JSON)["layers"]]
        try:
            flight = validate_flight_plan(json.dumps(plan), layer_paths=layer_paths)
            model = load_model(job_dir)
            checked = plan_flight(model, flight)
        except FlightPlanError as exc:
            return _reject_plan(job_dir, job_id, plan, exc.errors)
        except (AnalysisError, CheckError, PathError, ValueError) as exc:
            return _reject_plan(job_dir, job_id, plan, [str(exc)])

        (job_dir / PLAN_JSON).write_text(
            json.dumps(flight.model_dump(mode="json", by_alias=True), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        report = checked.report
        # Hinweise einmal zusammenstellen: dieselben in der Antwort und in warnings.json,
        # damit job_status sie später auch noch kennt (Etappe-2-Review, Befund 5).
        notes = _ignored_options(flight) + checked.notes
        write_check_report(job_dir, report, rounds=checked.rounds, corrections=checked.corrections,
                           notes=notes)  # fmt: skip
        if report.ok:
            write_path_json(job_dir, checked.path)
        else:  # abgelehnt: kein path.json, damit nichts Altes gerendert wird
            (job_dir / "path.json").unlink(missing_ok=True)
        return {
            "ok": report.ok,
            "job_id": job_id,
            "target": checked.target,
            "errors": [p.message for p in report.problems if p.blocking],
            "warnings": [p.message for p in report.problems if not p.blocking],
            "corrections": checked.corrections,
            "notes": notes,
            "camera": describe_camera(checked.path, *_scene_centers(model, flight)),
            "frames": checked.path["frames"],
            "seconds": round(checked.path["frames"] / checked.path["fps"], 2),
            "metrics": {
                "min_distance_m": round(report.min_distance_m, 2),
                "visible_fraction": round(report.visible_fraction, 2),
                "max_turn_deg_s": round(report.max_turn_deg_s, 1),
            },
            "next": "render_preview" if report.ok else "choose another target or height",
        }

    # --- 4. render_preview --------------------------------------------------------------

    def render_preview(self, job_id: str) -> tuple[dict, bytes]:
        """Gibt die Zusammenfassung und den Kontaktbogen (JPEG, verkleinert) zurück."""
        job_dir = self._job_dir(job_id)
        plan = self._require_plan(job_dir)
        try:
            rendered = render_job(job_dir, "preview", jobs_root=self.jobs_root, look=_look(plan))
            title = f"{job_dir.name} – {plan.get('name') or 'Vorschau'}"
            sheet = make_contact_sheet_for_job(job_dir, title=title)
        except (RenderError, ContactSheetError) as exc:
            raise ToolError(str(exc)) from exc
        with PILImage.open(sheet) as image:
            image = image.convert("RGB")
            if image.width > SHEET_WIDTH_FOR_AI:
                height = round(image.height * SHEET_WIDTH_FOR_AI / image.width)
                image = image.resize((SHEET_WIDTH_FOR_AI, height))
            buffer = io.BytesIO()
            image.save(buffer, "JPEG", quality=85)
        summary = {
            "job_id": job_id,
            "preview_sheet": str(sheet),
            "frames": "9 frames evenly across the flight, with a timestamp",
            "image_warnings": list(rendered.image_problems),  # Bild-TÜV: Licht (T-054)
            "next": "Look at the image. If it fits: render_video. Otherwise plan_flight with "
            "changes.",
        }
        return summary, buffer.getvalue()

    # --- 5. render_video ----------------------------------------------------------------

    def render_video(self, job_id: str) -> dict:
        job_dir = self._job_dir(job_id)
        plan = self._require_plan(job_dir)
        self._require_idle(job_dir)
        path = _read_json(job_dir / "path.json")
        stage = _stage(plan)
        done = frames_done(job_dir, stage)  # ob sie zum Plan passen, prüft render_job
        _write_json(
            job_dir / VIDEO_STATUS_JSON,
            {"state": "running", "started": time.time(), "frames": path["frames"],
             "stage": stage},
        )  # fmt: skip
        # Eigener Prozess, damit das Video weiterläuft, auch wenn die KI-App die Antwort nicht
        # abwartet. Ausgaben nicht in unser stdout (das gehört dem Gespräch mit der KI).
        flags = 0
        if sys.platform == "win32":
            flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        subprocess.Popen(
            [sys.executable, "-m", "flugwerk.mcp_server", "video", str(job_dir), _look(plan),
             str(self.jobs_root), stage],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=flags,
        )  # fmt: skip
        message = (
            f"Video with {path['frames']} frames started, stage {stage}. This takes "
            f"{estimate_text(path['frames'] - done, stage)} (keep the laptop plugged in). "
            "Ask with job_status whether it is finished."
        )
        if done:
            message += (
                f" {done} frames are already done; if they match the plan, it continues there."
            )
        return {
            "job_id": job_id,
            "state": "running",
            "stage": stage,
            "frames": path["frames"],
            "message": message,
        }

    # --- 6. job_status ------------------------------------------------------------------

    def job_status(self, job_id: str | None = None) -> dict:
        if not job_id:
            return {"jobs": self._recent_jobs()}
        job_dir = self._job_dir(job_id)
        status: dict = {"job_id": job_id, "prepared": _is_prepared(job_dir)}
        status["busy"] = (job_dir / LOCK_FILE).exists()
        plan_file, path_file = job_dir / PLAN_JSON, job_dir / "path.json"
        warnings_file = job_dir / "warnings.json"
        if plan_file.is_file() and warnings_file.is_file():
            warnings = _read_json(warnings_file)
            status["plan"] = {
                "ok": warnings["ok"],
                "warnings": [w["message"] for w in warnings["warnings"]],
                "corrections": warnings.get("corrections", []),
                "notes": warnings.get("notes", []),
            }
        sheet = job_dir / PREVIEW_SHEET
        if sheet.is_file():
            status["preview"] = {"sheet": str(sheet), "outdated": _older(sheet, path_file)}
        status["video"] = self._video_state(job_dir)
        status["next"] = _next_step(status)
        return status

    # --- Hilfen -------------------------------------------------------------------------

    def _job_dir(self, job_id: str) -> Path:
        """job_id -> Ordner in jobs/. Nur ein Ordnername, nie ein Pfad (nichts außerhalb)."""
        if not job_id or job_id != Path(job_id).name or job_id in (".", ".."):
            raise ToolError(f"Invalid job_id '{job_id}'. It comes from analyze_model.")
        job_dir = self.jobs_root / job_id
        if not job_dir.is_dir():
            raise ToolError(
                f"Job '{job_id}' not found. Call analyze_model first "
                "(or job_status without job_id for the latest jobs)."
            )
        return job_dir

    def _require_prepared(self, job_dir: Path) -> None:
        if not _is_prepared(job_dir):
            raise ToolError(
                f"Job '{job_dir.name}' is not fully prepared. Call analyze_model again."
            )

    def _require_idle(self, job_dir: Path) -> None:
        if (job_dir / LOCK_FILE).exists() or self._video_state(job_dir)["state"] == "running":
            raise ToolError(
                f"A step is currently running in job '{job_dir.name}' (e.g. the video). "
                "Ask with job_status and continue afterwards."
            )

    def _require_plan(self, job_dir: Path) -> dict:
        self._require_prepared(job_dir)
        if not (job_dir / PLAN_JSON).is_file():
            raise ToolError("No flight plan yet. Call plan_flight first.")
        if not (job_dir / "path.json").is_file():
            raise ToolError(
                "The last flight plan was rejected (see job_status). Make a new plan with "
                "plan_flight."
            )
        return _read_json(job_dir / PLAN_JSON)

    def _video_state(self, job_dir: Path) -> dict:
        """Stand des Videos aus video_status.json (schreibt der Video-Prozess)."""
        video, path_file = job_dir / VIDEO_MP4, job_dir / "path.json"
        status_file = job_dir / VIDEO_STATUS_JSON
        info = _read_json(status_file) if status_file.is_file() else {}
        state = info.get("state", "none")
        if state == "running":
            elapsed = time.time() - float(info.get("started", 0))
            # Läuft das Video wirklich, sperrt render_job den Ordner. Fehlt die Sperre nach der
            # Startzeit, ist der Prozess weg, ohne "fertig" zu melden (z. B. Laptop aus).
            if (job_dir / LOCK_FILE).exists() or elapsed <= VIDEO_START_GRACE_S:
                stage = info.get("stage", "standard")
                return {
                    "state": "running",
                    "stage": stage,
                    "elapsed_s": round(elapsed),
                    "frames": info.get("frames"),
                    "frames_done": frames_done(job_dir, stage),
                }
            state = "error"
            info["error"] = (
                "The video was interrupted. Check the log log_video.txt. "
                "render_video continues at the first missing frame."
            )
        if state == "done" and video.is_file():
            return {
                "state": "done",
                "file": str(video),
                "outdated": _older(video, path_file),
                "render_seconds": info.get("seconds"),
            }
        if state == "error":
            stage = info.get("stage", "standard")
            error = {"state": "error", "error": info.get("error", "unknown error")}
            if frames_done(job_dir, stage):
                error["frames_done"] = frames_done(job_dir, stage)
            return error
        return {"state": "none"}

    def _recent_jobs(self, count: int = 10) -> list[dict]:
        if not self.jobs_root.is_dir():
            return []
        dirs = [d for d in self.jobs_root.iterdir() if d.is_dir() and _is_prepared(d)]
        dirs.sort(key=lambda d: d.stat().st_mtime, reverse=True)
        return [
            {
                "job_id": d.name,
                "changed": f"{datetime.fromtimestamp(d.stat().st_mtime):%d.%m.%Y %H:%M}",
            }
            for d in dirs[:count]
        ]


def layer_overview(loaded) -> list[dict]:
    """Jede Ebene mit Größe, Lage im Modell (Himmelsrichtung) und Oberkante, für die KI.

    Beispiel: {"layer": "Steg", "size_m": [4, 30, 1], "position": "east", "top_m": 1.2}.
    """
    ground = set(ground_layers(loaded))
    middle = (loaded.lo + loaded.hi) / 2
    extent = loaded.hi[:2] - loaded.lo[:2]
    near = CENTER_SHARE * float(max(extent))
    layers = []
    for index, layer in enumerate(loaded.layers):
        lo, hi = np.array(layer["bbox"]["min"]), np.array(layer["bbox"]["max"])
        center = (lo + hi) / 2
        layers.append(
            {
                "layer": layer["path"],
                "triangles": layer["triangles"],
                "size_m": [round(float(b - a), 1) for a, b in zip(lo, hi, strict=True)],
                "position": "spread"
                if ((hi - lo)[:2] >= SPREAD_SHARE * extent).all()
                else compass(center - middle, near),  # Lage im Modell
                "top_m": round(float(hi[2] - loaded.lo[2]), 1),  # Oberkante über Modellboden
                "ground": index in ground,  # großer flacher Boden: als Ziel wenig sinnvoll
            }
        )
    return layers


def compass(offset: np.ndarray, near: float) -> str:
    """Richtung eines Versatzes im Grundriss als Wort: [10, 0, 5] -> "east"."""
    dx, dy = float(offset[0]), float(offset[1])
    if math.hypot(dx, dy) <= near:
        return "center"
    return COMPASS[round(math.degrees(math.atan2(dy, dx)) / 45) % 8]


def _scene_centers(model, flight: FlightPlan) -> tuple[np.ndarray, np.ndarray]:
    """Mitte des Ziels der ersten und der letzten Szene (für describe_camera)."""

    def center(shot) -> np.ndarray:
        layer = shot.target.layer if isinstance(shot.target, LayerTarget) else None
        return find_target(model, layer).center

    return center(flight.shots[0]), center(flight.shots[-1])


def describe_camera(path: dict, center: np.ndarray, end_center: np.ndarray | None = None) -> dict:
    """Wo die Kamera am Anfang und am Ende ist, in Worten (vom Ziel aus gesehen).

    Bei mehreren Szenen zählt für den Anfang das Ziel der ersten, für das Ende das Ziel der
    letzten Szene (end_center).

    Beispiel: {"start": "im Südwesten, 62 m entfernt, 21 m hoch", "end": "..."}. Damit kann die
    KI prüfen, ob der Flug zur Beschreibung des Nutzers passt.
    """
    loc, _ = locations_and_targets(path)

    def where(point: np.ndarray, center: np.ndarray) -> str:
        offset = point - center
        distance = float(np.hypot(offset[0], offset[1]))
        side = compass(offset, near=0.5)
        place = "above the target" if side == "center" else f"in the {side}"
        return f"{place}, {distance:.0f} m away, {point[2] - center[2]:+.0f} m to the target centre"

    return {
        "start": where(loc[0], center),
        "end": where(loc[-1], center if end_center is None else end_center),
    }


def find_model_files(roots: list[Path], hint: str = "", limit: int = 20) -> list[dict]:
    """.3dm-Dateien unter roots, die neuesten zuerst; hint filtert nach dem Dateinamen.

    Sucht höchstens MODEL_SEARCH_DEPTH Ordner tief und in höchstens MODEL_SEARCH_MAX_DIRS
    Ordnern, ohne versteckte und Programmordner (jobs, .git, AppData, ...). Liest nur Namen.
    Git-Arbeitskopien (ein Ordner mit einer *Datei* .git, z. B. die Worktrees von Codex) werden
    übersprungen: Dort liegen nur Kopien, und die KI soll nicht zwischen Kopien raten müssen.
    """
    found: list[Path] = []
    visited = 0
    hint = hint.strip().lower()
    for root in roots:
        if not root.is_dir():
            continue
        base_depth = len(root.parts)
        for folder, dirs, files in os.walk(root):
            visited += 1
            if visited > MODEL_SEARCH_MAX_DIRS:
                break
            if ".git" in files:  # Git-Arbeitskopie: nur Kopien, nicht hineinschauen
                dirs[:] = []
                continue
            depth = len(Path(folder).parts) - base_depth
            dirs[:] = [] if depth >= MODEL_SEARCH_DEPTH else [
                d for d in dirs if d not in SKIP_FOLDERS and not d.startswith(".")
            ]  # fmt: skip
            for name in files:
                if name.lower().endswith(".3dm") and hint in name.lower():
                    found.append(Path(folder) / name)
    unique = {f.resolve(): f for f in found}.values()
    newest = sorted(unique, key=lambda f: f.stat().st_mtime, reverse=True)[:limit]
    return [
        {
            "path": str(f),
            "name": f.name,
            "size_mb": round(f.stat().st_size / 1e6, 1),
            "changed": f"{datetime.fromtimestamp(f.stat().st_mtime):%d.%m.%Y %H:%M}",
        }
        for f in newest
    ]


def _is_prepared(job_dir: Path) -> bool:
    return all((job_dir / name).is_file() for name in (SCENE_BLEND, MESH_NPZ, LAYERS_JSON))


def _older(result: Path, path_file: Path) -> bool:
    """Ist das Ergebnis älter als der aktuelle Flug (also von einem früheren Plan)?"""
    return not path_file.is_file() or result.stat().st_mtime < path_file.stat().st_mtime


def _next_step(status: dict) -> str:
    if not status["prepared"]:
        return "analyze_model"
    if "plan" not in status:
        return "plan_flight"
    if not status["plan"]["ok"]:
        return "plan_flight with another target or height"
    video = status["video"]["state"]
    if video == "running":
        return "wait, then ask job_status again"
    if video == "done" and not status["video"]["outdated"]:
        return "done: look at the video"
    if "preview" not in status or status["preview"]["outdated"]:
        return "render_preview"
    return "render_video"


def _reject_plan(job_dir: Path, job_id: str, plan: object, errors: list[str]) -> dict:
    """Plan abgelehnt, bevor geprüft werden konnte (ungültig, Ziel oder Richtung fehlt …).

    Auch dann darf der vorige, gute Flug nicht mehr gerendert werden: Die KI glaubt sonst, ihr
    neuer Plan sei in der Vorschau zu sehen (Etappe-2-Review, Befund 1). Deshalb path.json
    löschen und den abgelehnten Versuch so ablegen, wie es eine abgelehnte Prüfung auch tut.
    """
    (job_dir / "path.json").unlink(missing_ok=True)
    _write_json(job_dir / PLAN_JSON, plan if isinstance(plan, dict) else {"plan": plan})
    _write_json(
        job_dir / WARNINGS_JSON,
        {
            "format": 1,
            "ok": False,
            "rounds": 0,
            "corrections": [],
            "notes": [],
            "metrics": {},
            "warnings": [{"code": "abgelehnt", "message": e, "blocking": True} for e in errors],
        },
    )
    return _rejected(job_id, errors)


def _rejected(job_id: str, errors: list[str]) -> dict:
    return {
        "ok": False,
        "job_id": job_id,
        "errors": errors,
        "warnings": [],
        "next": "change the flight plan according to the error messages and call plan_flight again",
    }


def _ignored_options(flight: FlightPlan) -> list[str]:
    """Angaben, die gültig sind, aber noch nichts bewirken: als Hinweis zurückgeben."""
    notes = []
    if flight.style.preset != "calm":
        notes.append("style.preset 'dynamic' does not exist yet; the flight is calm (calm).")
    if tuple(flight.output.resolution) != DEFAULT_RESOLUTION:
        notes.append("output.resolution is not evaluated yet; the video is 1920 × 1080.")
    if flight.output.quality == "final":
        notes.append(
            "output.quality 'final': the video renders with Cycles on the graphics card "
            "and takes hours instead of minutes. The preview stays fast (Eevee)."
        )
    return notes


def _look(plan: dict) -> str:
    return LOOK_NAMES[plan.get("style", {}).get("look", "realistic")]


def _stage(plan: dict) -> str:
    """Video-Stufe aus output.quality: draft, final oder standard ("preview" = alter Name)."""
    quality = plan.get("output", {}).get("quality")
    return quality if quality in ("draft", "final") else "standard"


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ToolError(f"{path.name} in the job is not readable ({exc}).") from exc


def _write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------------------------------
# Der MCP-Server: die Methoden oben als Werkzeuge, mit Beschreibung und Beispiel für die KI
# ---------------------------------------------------------------------------------------


def create_server(jobs_root: Path | None = None) -> FastMCP:
    tools = FlugwerkTools(jobs_root)
    server = FastMCP("flugwerk", instructions=INSTRUCTIONS)

    def call(function, *args):  # ToolError -> Fehlermeldung für die KI (deutsch)
        try:
            return function(*args)
        except ToolError as exc:
            raise ValueError(str(exc)) from exc

    @server.tool(
        description="Searches for Rhino models (.3dm) on the desktop, in Documents, Downloads and "
        "OneDrive, newest first. Use when the user does not give a full model path "
        '("my park model"). Example: find_models(name_hint="seepark") -> '
        '{"models": [{"path": "C:/Users/Me/Desktop/seepark.3dm", "changed": "18.12.2026 '
        '10:12", ...}]}'
    )
    def find_models(name_hint: str = "") -> dict:
        return call(tools.find_models, name_hint)

    @server.tool(
        description="Prepares a Rhino model (.3dm) (Blender in the background, 10–60 s) "
        "and returns job_id, size and all layers with size in metres and position (position: "
        "north, centre, ...). Always call before plan_flight. "
        'Example: analyze_model(model_path="C:/Users/Me/Projects/seepark.3dm") -> '
        '{"job_id": "20261219-170000_seepark", "size_m": [152, 120, 22], "layers": '
        '[{"layer": "Glass", "size_m": [40.6, 30.2, 12.4], "position": "center", "top_m": 12.9, '
        '"ground": false}, ...]}'
    )
    def analyze_model(model_path: str) -> dict:
        return call(tools.analyze_model, model_path)

    @server.tool(
        description="Shows which shot types, targets and style options exist, the rules and "
        "an example flight plan. Call before the first plan_flight. "
        'Example: list_shot_types() -> {"shot_types": [{"type": "orbit", "available": true, '
        '...}], "example_plan": {...}}'
    )
    def list_shot_types() -> dict:
        return tools.list_shot_types()

    @server.tool(
        description="Checks a flight plan and plans the camera flight (distance, visibility, "
        "turn rate; corrects itself). Answer: ok, errors, warnings (pass them on to the "
        "user), camera (from where to where, in words: compare with the request). If "
        "ok=false, render nothing but change the plan. "
        'Example: plan_flight(job_id="20261219-170000_seepark", plan={"version": 1, '
        '"shots": [{"type": "orbit", "target": {"layer": "Glass"}, "duration_s": 20, '
        '"height": "elevated"}]}) -> {"ok": true, "warnings": ["The target '
        '\'Glass\' is clearly visible in only 34% of the frames ..."], "camera": {"start": '
        '"in the southwest, 62 m away, +21 m to the target centre", ...}, ...}'
    )
    def plan_flight(job_id: str, plan: dict) -> dict:
        return call(tools.plan_flight, job_id, plan)

    @server.tool(
        description="Renders 9 preview frames of the planned flight (10–60 s) and returns the "
        "contact sheet as an image. Look at it and discuss it with the user before the video "
        'is rendered. Example: render_preview(job_id="20261219-170000_seepark") -> '
        '{"preview_sheet": "C:/.../preview_sheet.png"} + image'
    )
    def render_preview(job_id: str) -> list:
        summary, jpeg = call(tools.render_preview, job_id)
        return [json.dumps(summary, ensure_ascii=False), Image(data=jpeg, format="jpeg")]

    @server.tool(
        description="Starts the finished video (1920 × 1080, MP4) in the background and answers "
        "immediately. Takes about 1.5 minutes per second of film, with output.quality 'final' "
        "(Cycles) about 3 minutes; the answer gives the estimate. Then ask "
        "with job_status (shows frames_done). If it aborts, a new call continues at the "
        "first missing frame. Only after "
        'render_preview. Example: render_video(job_id="20261219-170000_seepark") -> '
        '{"state": "running", "frames": 500}'
    )
    def render_video(job_id: str) -> dict:
        return call(tools.render_video, job_id)

    @server.tool(
        description="State of a job: prepared, plan ok, preview, video (running, "
        "done with file path, error with reason) and the next sensible step. Without job_id: "
        'the latest 10 jobs. Example: job_status(job_id="20261219-170000_seepark") -> '
        '{"video": {"state": "done", "file": "C:/.../video.mp4"}, "next": "done: look at the '
        'video"}'
    )
    def job_status(job_id: str | None = None) -> dict:
        return call(tools.job_status, job_id)

    return server


def _render_video_in_background(
    job_dir: Path, look: str, jobs_root: Path, stage: str = "standard"
) -> int:
    """Läuft im eigenen Prozess (siehe render_video) und schreibt video_status.json."""
    status_file = job_dir / VIDEO_STATUS_JSON
    status = _read_json(status_file) if status_file.is_file() else {"started": time.time()}
    try:
        result = render_job(job_dir, "video", jobs_root=jobs_root, look=look, stage=stage)
        status.update(state="done", seconds=round(result.total_seconds),
                      seconds_per_frame=result.seconds_per_frame,
                      image_warnings=list(result.image_problems))  # fmt: skip
        code = 0
    except Exception as exc:  # jede Ursache melden, sonst steht für immer "running" da
        status.update(state="error", error=str(exc))
        code = 1
    _write_json(status_file, status)
    return code


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args[:1] == ["video"] and len(args) in (4, 5):  # intern: von render_video gestartet
        return _render_video_in_background(Path(args[1]), args[2], Path(args[3]), *args[4:])
    create_server().run()  # stdio, bis die KI-App die Verbindung schließt
    return 0


if __name__ == "__main__":
    sys.exit(main())
