"""'flugwerk doctor': prüft, ob alles für Flugwerk bereit ist."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

from flugwerk.blender import (
    ENV_VAR,
    MIN_VERSION,
    BlenderError,
    blender_version,
    find_blender,
    run_worker,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
WORKER_DIR = PROJECT_ROOT / "blender_worker"
CHECK_WORKER = "check_import_3dm.py"


def _line(ok: bool, name: str, detail: str) -> bool:
    status = "OK    " if ok else "ERROR "
    # Mehrzeilige Hinweise (z. B. Installationsanleitung) eingerückt unter die Zeile setzen.
    detail = detail.replace("\n", "\n             ")
    print(f"  [{status}] {name}: {detail}")
    return ok


def use_safe_console() -> None:
    """Zeichen, die die Konsole nicht kann (z. B. in alten Windows-Codepages), als '?' ausgeben.

    Sonst stürzt Python mit UnicodeEncodeError ab, wenn man die Ausgabe in eine Datei umleitet.
    """
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:
        reconfigure(errors="replace")


def check_import_3dm(blender: Path) -> bool:
    """Prüft, ob Blender die Rhino-Erweiterung import_3dm einschalten kann.

    Ohne sie scheitert später jedes 'prepare'. Darum hier schon prüfen und erklären,
    wie man sie installiert (die Anleitung kommt aus dem Worker, damit sie nur an einer
    Stelle steht: blender_worker/prepare_scene.py, IMPORT_3DM_MISSING).
    """
    name = "Rhino import (import_3dm)"
    try:
        result = run_worker(
            blender,
            WORKER_DIR / CHECK_WORKER,
            [],
            timeout_s=120,
            log_file=PROJECT_ROOT / "jobs" / "_doctor" / "log_import_3dm.txt",
        )
    except BlenderError as exc:
        return _line(False, name, str(exc).removeprefix(f"Worker {CHECK_WORKER} failed: "))
    except OSError as exc:
        return _line(False, name, f"The check could not start: {exc}")
    detail = f"Version {result.get('import_3dm', '?')} (rhino3dm {result.get('rhino3dm', '?')})"
    return _line(True, name, detail)


def run_doctor() -> int:
    use_safe_console()
    print("Flugwerk Doctor\n")
    results: list[bool] = []

    py = sys.version_info
    results.append(_line(py >= (3, 12), "Python", f"{py.major}.{py.minor}.{py.micro}"))

    git = shutil.which("git")
    results.append(_line(git is not None, "Git", git or "not found"))

    blender = find_blender()
    if blender is None:
        _line(
            False,
            "Blender",
            f"not found. Install Blender or set the environment variable {ENV_VAR} to blender.exe.",
        )
        return _summary([*results, False])
    results.append(_line(True, "Blender found", str(blender)))

    version = blender_version(blender)
    version_ok = version is not None and version >= MIN_VERSION
    min_text = f"{MIN_VERSION[0]}.{MIN_VERSION[1]}"
    version_text = f"{version[0]}.{version[1]}" if version else "unknown"
    results.append(_line(version_ok, "Blender version", f"{version_text} (at least {min_text})"))

    results.append(check_import_3dm(blender))

    out = PROJECT_ROOT / "jobs" / "_doctor" / "smoke.png"
    try:
        result = run_worker(
            blender,
            WORKER_DIR / "smoke_test.py",
            ["--out", str(out)],
            timeout_s=300,
            log_file=out.with_name("log.txt"),
        )
        rendered = out.is_file()
        detail = (
            f"{result.get('engine')} in {result.get('seconds')} s -> {out}"
            if rendered
            else "no image was created"
        )
        results.append(_line(rendered, "Render a test image", detail))
    except BlenderError as exc:
        results.append(_line(False, "Render a test image", str(exc)))

    return _summary(results)


def _summary(results: list[bool]) -> int:
    if all(results):
        print("\nALL OK")
        return 0
    print("\nThere are problems (see ERROR above). Logs: jobs/_doctor/")
    return 1
