"""Schritt 'prepare': Rhino-Modell in den Auftragsordner holen und für Blender vorbereiten.

Der Kern startet dafür den Worker blender_worker/prepare_scene.py (E-002) und prüft danach,
ob scene.blend, mesh.npz und layers.json vollständig und im richtigen Format sind
(Format: docs/ARCHITEKTUR.md). Dieses Modul importiert kein bpy (E-003).

Ausprobieren:
    uv run python -m flugwerk.prepare samples/beispiel.3dm
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sys
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import numpy as np

from flugwerk.blender import BlenderError, find_blender, run_worker

PROJECT_ROOT = Path(__file__).resolve().parents[2]
WORKER = PROJECT_ROOT / "blender_worker" / "prepare_scene.py"
# Ausgaben nur in jobs/ (feste Regel). prepare_model() löscht dort alte Ergebnisse,
# darum darf der Auftragsordner nirgendwo anders liegen.
JOBS_ROOT = PROJECT_ROOT / "jobs"
FORMAT_VERSION = 1

# Dateinamen im Auftragsordner (docs/ARCHITEKTUR.md)
INPUT_COPY = "input.3dm"
SCENE_BLEND = "scene.blend"
MESH_NPZ = "mesh.npz"
LAYERS_JSON = "layers.json"
# Eigenes Protokoll für diesen Schritt: run_worker überschreibt die Log-Datei bei jedem Aufruf.
LOG_FILE = "log_prepare.txt"
# Liegt diese Datei im Auftragsordner, läuft dort gerade ein prepare (zwei gleichzeitig würden
# sich gegenseitig die Dateien überschreiben).
LOCK_FILE = ".flugwerk.lock"
# Toleranz beim Nachrechnen der Bounding Boxes: Rundung auf 0,1 mm plus float32-Genauigkeit.
BBOX_TOLERANCE_M = 0.002

# Große Modelle brauchen beim Import etwas Zeit; 15 min ist großzügig für einen Laptop.
DEFAULT_TIMEOUT_S = 900


class PrepareError(RuntimeError):
    """Das Modell konnte nicht vorbereitet werden. Die Meldung ist für Nutzer gedacht."""


@dataclass(frozen=True)
class PreparedModel:
    """Ergebnis von prepare_model(): wo die Dateien liegen und was drinsteht."""

    job_dir: Path
    scene_blend: Path
    mesh_npz: Path
    layers_json: Path
    source_unit: str
    scale_to_m: float
    layer_names: list[str]
    triangle_count: int
    bbox_min: tuple[float, float, float]
    bbox_max: tuple[float, float, float]
    warnings: list[str] = field(default_factory=list)
    # Wo der Nullpunkt von Flugwerk in Rhino-Koordinaten liegt (Meter). Alles in mesh.npz,
    # scene.blend und path.json ist lokal: Rhino-Punkt = lokaler Punkt + local_origin_m.
    local_origin_m: tuple[float, float, float] = (0.0, 0.0, 0.0)


def prepare_model(
    model: Path | str,
    job_dir: Path | str,
    *,
    blender: Path | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    jobs_root: Path | None = None,
) -> PreparedModel:
    """Bereitet eine .3dm-Datei vor und gibt zurück, was dabei entstanden ist.

    job_dir muss in jobs_root liegen (Standard: jobs/ im Projekt). Tests geben einen
    eigenen jobs_root an.

    1. Eingabe prüfen und als input.3dm in den Auftragsordner kopieren (Original bleibt unberührt).
    2. Alte Ergebnisse löschen, damit nach einem Fehler nichts Veraltetes liegen bleibt.
    3. Blender-Worker starten: scene.blend, mesh.npz, layers.json.
    4. Ergebnisdateien prüfen.

    Wirft PrepareError mit einer deutschen Meldung, wenn etwas nicht klappt.
    """
    model = Path(model)
    job_dir = Path(job_dir)
    check_input(model)
    check_job_dir(job_dir, jobs_root or JOBS_ROOT)

    # Blender zuerst suchen: ohne Blender soll im Auftragsordner nichts verändert werden.
    exe = blender or find_blender()
    if exe is None:
        raise PrepareError("Blender was not found. Please run 'flugwerk doctor'.")

    _file_step("create job folder", job_dir, lambda: job_dir.mkdir(parents=True, exist_ok=True))
    with job_lock(job_dir):
        result = _run_in_job_dir(model, job_dir, exe, timeout_s)
        layers = check_prepared_files(job_dir)

    bbox = layers["bbox"]
    return PreparedModel(
        job_dir=job_dir,
        scene_blend=job_dir / SCENE_BLEND,
        mesh_npz=job_dir / MESH_NPZ,
        layers_json=job_dir / LAYERS_JSON,
        source_unit=layers["source_unit"],
        scale_to_m=float(layers["scale_to_m"]),
        layer_names=[layer["path"] for layer in layers["layers"]],
        triangle_count=sum(layer["triangles"] for layer in layers["layers"]),
        bbox_min=tuple(bbox["min"]),
        bbox_max=tuple(bbox["max"]),
        warnings=[str(w) for w in result.get("warnings", [])],
        local_origin_m=tuple(float(v) for v in local_origin(layers)),
    )


def local_origin(layers: dict) -> list[float]:
    """Lokaler Nullpunkt aus layers.json (Meter). Ältere Dateien ohne Eintrag: [0, 0, 0]."""
    return list(layers.get("local_origin_m", [0.0, 0.0, 0.0]))


def check_input(model: Path) -> None:
    """Prüft die Eingabedatei, bevor Blender gestartet wird (schneller, klarere Meldung)."""
    if not model.exists():
        raise PrepareError(f"File not found: {model}")
    if not model.is_file():
        raise PrepareError(f"That is a folder, not a file: {model}")
    if model.suffix.lower() != ".3dm":
        raise PrepareError(f"Flugwerk needs a Rhino file (.3dm), not '{model.suffix}'.")
    if model.stat().st_size == 0:
        raise PrepareError(f"The file is empty (0 bytes): {model}")


def _run_in_job_dir(model: Path, job_dir: Path, exe: Path, timeout_s: float) -> dict:
    """Kopiert die Eingabe, räumt alte Ergebnisse weg und startet den Worker."""
    input_copy = job_dir / INPUT_COPY
    if not _is_input_copy_itself(model, input_copy):
        # Erst den alten Eintrag entfernen, dann neu kopieren: Wäre input.3dm eine Verknüpfung
        # auf eine andere Datei, würde copyfile sonst durch die Verknüpfung hindurch schreiben.
        _file_step("delete old input.3dm", input_copy, lambda: input_copy.unlink(missing_ok=True))
        _file_step("copy model", input_copy, lambda: shutil.copyfile(model, input_copy))
    for name in (SCENE_BLEND, MESH_NPZ, LAYERS_JSON, LOG_FILE):
        old = job_dir / name
        _file_step("delete old file", old, lambda old=old: old.unlink(missing_ok=True))

    try:
        return run_worker(
            exe,
            WORKER,
            ["--input", str(input_copy), "--out-dir", str(job_dir)],
            timeout_s=timeout_s,
            log_file=job_dir / LOG_FILE,
        )
    except BlenderError as exc:
        raise PrepareError(str(exc)) from exc
    except OSError as exc:  # z. B. Blender nicht startbar oder Protokoll nicht schreibbar
        where = exc.filename or exe
        raise PrepareError(
            f"Starting the Blender worker failed: {where} ({exc.strerror or exc})."
        ) from exc


def _is_input_copy_itself(model: Path, input_copy: Path) -> bool:
    """True, wenn die Eingabe schon input.3dm ist: dann nichts löschen und nichts kopieren.

    Zwei Fälle:
    - Der Nutzer gibt genau den Pfad jobs/x/input.3dm an (auch wenn das eine Verknüpfung ist):
      die Datei darf nie gelöscht werden, sie ist ja die Eingabe.
    - input.3dm ist eine normale Datei und dieselbe wie die Eingabe (z. B. ein Hardlink).
    Ist input.3dm dagegen eine Verknüpfung auf etwas anderes, wird sie ersetzt.
    """
    if os.path.normcase(os.path.abspath(model)) == os.path.normcase(os.path.abspath(input_copy)):
        return True
    if input_copy.is_symlink() or not input_copy.is_file():
        return False
    return os.path.samefile(model, input_copy)


class job_lock:  # noqa: N801 - wird wie eine Funktion benutzt: with job_lock(ordner):
    """Sperrt den Auftragsordner, solange ein Flugwerk-Schritt (prepare, preview, video) darin
    arbeitet. Auch flugwerk.render benutzt diese Sperre."""

    def __init__(self, job_dir: Path) -> None:
        self.path = job_dir / LOCK_FILE

    def __enter__(self) -> None:
        try:
            with open(
                self.path, "x", encoding="utf-8"
            ) as f:  # "x": nur wenn es sie noch nicht gibt
                f.write(str(os.getpid()))
        except FileExistsError as exc:
            raise PrepareError(
                f"A Flugwerk step (prepare, preview or video) is already running in the job folder "
                f"{self.path.parent}. If not (e.g. after a crash): delete the file "
                f"{self.path.name} there."
            ) from exc
        except OSError as exc:
            raise PrepareError(f"Locking the job folder failed: {self.path} ({exc}).") from exc

    def __exit__(self, *_exc: object) -> None:
        self.path.unlink(missing_ok=True)


def check_job_dir(job_dir: Path, jobs_root: Path) -> None:
    """Der Auftragsordner muss ein Unterordner von jobs_root sein (nicht jobs_root selbst)."""
    resolved = job_dir.resolve()
    root = jobs_root.resolve()
    if resolved == root or not resolved.is_relative_to(root):
        raise PrepareError(
            f"The job folder must be a subfolder of {root}, not {resolved}. "
            "This way files outside jobs/ are never overwritten or deleted."
        )


def _file_step(action: str, path: Path, step: Callable[[], object]) -> None:
    """Führt einen Dateizugriff aus und übersetzt Fehler in eine deutsche Meldung."""
    try:
        step()
    except OSError as exc:
        reason = exc.strerror or str(exc)
        raise PrepareError(f"{action} failed: {path} ({reason}).") from exc


def check_prepared_files(job_dir: Path) -> dict:
    """Prüft scene.blend, mesh.npz und layers.json und gibt den Inhalt von layers.json zurück.

    Hier steht das Dateiformat als ausführbare Regel. Auch die Testszenen aus T-002
    können damit geprüft werden (dort ohne scene.blend: check_mesh_and_layers()).
    """
    if not (job_dir / SCENE_BLEND).is_file():
        raise PrepareError(f"{SCENE_BLEND} is missing in the job folder {job_dir}.")
    return check_mesh_and_layers(job_dir / MESH_NPZ, job_dir / LAYERS_JSON)


def check_mesh_and_layers(mesh_path: Path, layers_path: Path) -> dict:
    """Prüft, ob mesh.npz und layers.json zusammenpassen und dem Format 1 entsprechen."""
    for path in (mesh_path, layers_path):
        if not path.is_file():
            raise PrepareError(f"{path.name} is missing: {path}")

    try:
        layers = json.loads(layers_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise PrepareError(f"{layers_path.name} is not valid JSON: {exc}") from exc
    except OSError as exc:
        raise PrepareError(f"{layers_path.name} cannot be read: {exc}") from exc
    if not isinstance(layers, dict):
        raise PrepareError(f"{layers_path.name} must be a JSON object.")
    if layers.get("format") != FORMAT_VERSION:
        raise PrepareError(
            f"{layers_path.name} has format {layers.get('format')!r}, expected {FORMAT_VERSION}."
        )
    for key in ("source_unit", "scale_to_m", "bbox", "layers"):
        if key not in layers:
            raise PrepareError(f"{layers_path.name} is missing the entry '{key}'.")
    if not isinstance(layers["source_unit"], str) or not layers["source_unit"]:
        raise PrepareError(f"In {layers_path.name}, 'source_unit' is not valid text.")
    scale = layers["scale_to_m"]
    if isinstance(scale, bool) or not isinstance(scale, int | float) or not math.isfinite(scale):
        raise PrepareError(f"In {layers_path.name}, 'scale_to_m' is not a number: {scale!r}.")
    if scale <= 0:
        raise PrepareError(
            f"In {layers_path.name}, 'scale_to_m' must be greater than 0, not {scale}."
        )
    if "local_origin_m" in layers and not _is_point(layers["local_origin_m"]):
        raise PrepareError(
            f"In {layers_path.name}, 'local_origin_m' is not a list of 3 numbers: "
            f"{layers['local_origin_m']!r}."
        )

    try:
        with np.load(mesh_path, allow_pickle=False) as data:
            missing = {"vertices", "faces", "face_layer"} - set(data.files)
            if missing:
                raise PrepareError(f"{mesh_path.name} is missing: {', '.join(sorted(missing))}.")
            vertices, faces, face_layer = data["vertices"], data["faces"], data["face_layer"]
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        raise PrepareError(f"{mesh_path.name} is damaged or not an NPZ: {exc}") from exc

    _expect_array(vertices, np.float32, 2, "vertices")
    _expect_array(faces, np.int32, 2, "faces")
    _expect_array(face_layer, np.int32, 1, "face_layer")
    if vertices.shape[1] != 3 or faces.shape[1] != 3:
        raise PrepareError("vertices and faces must each have 3 columns (x, y, z or 3 corners).")
    if len(faces) == 0:
        raise PrepareError("The triangle mesh is empty: no render meshes.")
    if len(face_layer) != len(faces):
        raise PrepareError("face_layer must have exactly one entry per triangle.")
    if faces.min() < 0 or faces.max() >= len(vertices):
        raise PrepareError("faces points to vertices that do not exist.")
    if not np.isfinite(vertices).all():
        raise PrepareError("vertices contains invalid numbers (infinity or NaN).")

    entries = layers["layers"]
    if not isinstance(entries, list):
        raise PrepareError(f"In {layers_path.name}, 'layers' must be a list.")
    for i, entry in enumerate(entries):
        _expect_layer_entry(entry, i)
    if face_layer.min() < 0 or face_layer.max() >= len(entries):
        raise PrepareError("face_layer points to layers that are missing in layers.json.")
    counts = np.bincount(face_layer, minlength=len(entries))
    for i, entry in enumerate(entries):
        if entry.get("triangles") != int(counts[i]):
            raise PrepareError(
                f"Layer '{entry.get('path')}': layers.json says {entry.get('triangles')} "
                f"triangles, mesh.npz has {int(counts[i])}."
            )
    # Bounding Boxes aus den Dreiecken nachrechnen: So fällt z. B. eine Box in Millimetern
    # bei einem Netz in Metern auf.
    _expect_bbox(layers["bbox"], "the whole model", vertices[faces.ravel()])
    for i, entry in enumerate(entries):
        corners = vertices[faces[face_layer == i].ravel()]
        _expect_bbox(entry.get("bbox"), f"layer '{entry['path']}'", corners)
    return layers


def _expect_layer_entry(entry: object, index: int) -> None:
    """Jede Ebene braucht Name, Pfad und mindestens ein Dreieck (docs/ARCHITEKTUR.md)."""
    if not isinstance(entry, dict):
        raise PrepareError(f"Layer no. {index} in layers.json is not a JSON object.")
    for key in ("name", "path"):
        if not isinstance(entry.get(key), str) or not entry[key]:
            raise PrepareError(f"Layer no. {index} in layers.json: '{key}' is missing or empty.")
    triangles = entry.get("triangles")
    if isinstance(triangles, bool) or not isinstance(triangles, int) or triangles <= 0:
        raise PrepareError(
            f"Layer '{entry['path']}': 'triangles' must be an integer greater than 0, "
            f"not {triangles!r}. Layers without triangles do not belong in layers.json."
        )


def _expect_array(array: np.ndarray, dtype: type, ndim: int, name: str) -> None:
    if array.dtype != dtype or array.ndim != ndim:
        raise PrepareError(
            f"{name} has type {array.dtype} with {array.ndim} dimension(s), "
            f"expected {np.dtype(dtype)} with {ndim}."
        )


def _is_point(value: object) -> bool:
    """Liste mit genau drei endlichen Zahlen (keine Wahrheitswerte, kein Text)."""
    return (
        isinstance(value, list)
        and len(value) == 3
        and all(
            isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v)
            for v in value
        )
    )


def _expect_bbox(bbox: object, what: str, points: np.ndarray) -> None:
    ok = (
        isinstance(bbox, dict)
        and _is_point(bbox.get("min"))
        and _is_point(bbox.get("max"))
        and all(lo <= hi for lo, hi in zip(bbox["min"], bbox["max"], strict=True))
    )
    if not ok:
        raise PrepareError(f"The bounding box of {what} is invalid: {bbox!r}")
    expected_min = points.min(axis=0).astype(np.float64)
    expected_max = points.max(axis=0).astype(np.float64)
    if not (
        np.allclose(bbox["min"], expected_min, rtol=0, atol=BBOX_TOLERANCE_M)
        and np.allclose(bbox["max"], expected_max, rtol=0, atol=BBOX_TOLERANCE_M)
    ):
        raise PrepareError(
            f"The bounding box of {what} does not match the triangles: layers.json says "
            f"{bbox['min']}..{bbox['max']}, computed "
            f"{expected_min.round(4).tolist()}..{expected_max.round(4).tolist()}."
        )


def create_job_dir(
    model: Path, *, jobs_root: Path | None = None, now: datetime | None = None
) -> Path:
    """Legt jobs/<JJJJMMTT-HHMMSS>_<name>/ neu an (docs/ARCHITEKTUR.md).

    Gibt es den Ordner schon (zwei Aufträge in derselben Sekunde), kommt _2, _3 ... dazu.
    Der Ordner wird exklusiv angelegt, also bekommt jeder Aufruf garantiert einen eigenen.
    """
    root = jobs_root or JOBS_ROOT
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    base = f"{stamp}_{model.stem}"
    for number in range(1, 1000):
        path = root / (base if number == 1 else f"{base}_{number}")
        try:
            path.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            continue
        except OSError as exc:
            raise PrepareError(f"Creating the job folder failed: {path} ({exc}).") from exc
        return path
    raise PrepareError(f"No free job folder for {base} in {root}.")


def main(argv: list[str] | None = None) -> int:
    """Kleiner Befehl zum Ausprobieren, bis die richtige CLI (T-015) da ist."""
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:  # Sonderzeichen nicht als Absturz, sondern als '?' ausgeben
        reconfigure(errors="replace")
    parser = argparse.ArgumentParser(
        prog="python -m flugwerk.prepare",
        description="Prepare a Rhino model for Flugwerk (scene.blend, mesh.npz, layers.json).",
    )
    parser.add_argument("model", type=Path, help="path to the .3dm file")
    parser.add_argument(
        "--job-dir", type=Path, help="subfolder of jobs/ (default: jobs/<time>_<name>)"
    )
    args = parser.parse_args(argv)

    print(f"Preparing {args.model} ...")
    try:
        check_input(args.model)  # erst prüfen, dann Ordner anlegen: keine leeren Auftragsordner
        job_dir = args.job_dir or create_job_dir(args.model)
        prepared = prepare_model(args.model, job_dir)
    except PrepareError as exc:
        print(f"ERROR: {exc}")
        return 1

    lo, hi = prepared.bbox_min, prepared.bbox_max
    size = [round(h - lo_, 2) for lo_, h in zip(lo, hi, strict=True)]
    print(f"Done: {prepared.job_dir}")
    print(f"  Unit in Rhino: {prepared.source_unit} (factor {prepared.scale_to_m} to metres)")
    print(f"  Size: {size[0]} x {size[1]} x {size[2]} m, {prepared.triangle_count} triangles")
    print(f"  Layers: {', '.join(prepared.layer_names)}")
    for warning in prepared.warnings:
        print(f"  WARNING: {warning}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
