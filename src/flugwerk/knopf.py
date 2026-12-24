"""Der Ablauf hinter dem Rhino-Knopf (T-040), in einem eigenen Konsolenfenster.

rhino/flugwerk_knopf.py (läuft in Rhino) schreibt eine Kopie des Modells mit Render-Meshes nach
jobs/_rhino/ und startet dann:

    uv run --directory <Flugwerk> python -m flugwerk.knopf <kopie.3dm> [--target EBENE]

Hier läuft derselbe Auftrag wie bei `flugwerk orbit` (20-s-Orbit, Weißmodell). Das Fenster zeigt
den Fortschritt auf Deutsch, öffnet am Ende das Video und wartet auf eine Taste, damit man
Meldungen lesen kann, bevor es zugeht.

    python -m flugwerk.knopf --macro    gibt das Makro für den Rhino-Knopf aus (mit Pfad)
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from flugwerk.jobs import JobError, run_flight_job
from flugwerk.prepare import PROJECT_ROOT
from flugwerk.shots import OrbitSettings

KNOPF_SCRIPT = PROJECT_ROOT / "rhino" / "flugwerk_knopf.py"
# Wie `flugwerk orbit`: 20 s, ruhige 5° je Sekunde (etwa 90°, VIDEO-REGELN). Für einen Klick
# ohne Fragen die Standardwerte.
KNOPF_SETTINGS = OrbitSettings(seconds=20.0)


def macro(script: Path = KNOPF_SCRIPT) -> str:
    """Rhino-Makro für Knopf oder Alias. ! bricht einen laufenden Befehl ab, _- = ohne Dialog."""
    return f'! _-RunPythonScript "{script}"'


def run(
    model: Path,
    ziel: str | None,
    *,
    look: str = "realistic",
    open_file: Callable[[Path], None] | None = None,
    log: Callable[[str], None] = print,
) -> int:
    log("=" * 60)
    log("  Flugwerk – video from Rhino")
    log("=" * 60)
    log(f"Target: {ziel or 'whole model'} · orbit 20 s · keep the laptop plugged in.")
    try:
        job = run_flight_job(model, ziel=ziel, settings=KNOPF_SETTINGS, look=look, log=log)
    except JobError as exc:
        log("")
        log(f"ERROR: {exc}")
        log("Tip: In Rhino, select an object on another layer and press the button again. "
            "Or start without a selection (whole model).")  # fmt: skip
        return 1
    log("")
    log("Done.")
    for warning in job.warnings:
        log(f"  Note: {warning}")
    log(f"  Contact sheet: {job.sheet}")
    if job.video:
        log(f"  Video:         {job.video}")
        (open_file or _open)(job.video)
    return 0


def _open(path: Path) -> None:
    """Datei mit dem Standardprogramm öffnen (Video-Player)."""
    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606 - eigene Ausgabedatei im Auftragsordner


def copy_to_clipboard(text: str) -> bool:
    if sys.platform != "win32":
        return False
    result = subprocess.run(["clip"], input=text.encode("utf-16"), check=False)
    return result.returncode == 0


def main(argv: list[str] | None = None, *, wait: Callable[[], object] = input) -> int:
    parser = argparse.ArgumentParser(prog="flugwerk.knopf", description=__doc__)
    parser.add_argument("model", nargs="?", help="copy of the Rhino model (.3dm)")
    parser.add_argument("--target", help="layer to fly around (default: whole model)")
    parser.add_argument(
        "--look",
        default="realistic",
        help="realistic (default), white (white model) or materials",
    )
    parser.add_argument("--macro", action="store_true", help="show the macro for the Rhino button")
    args = parser.parse_args(argv)

    if args.macro:
        text = macro()
        print("Macro for the Rhino button (command of a new button or alias):")
        print()
        print(f"  {text}")
        print()
        if copy_to_clipboard(text):
            print("It is already on the clipboard: paste it in Rhino with Ctrl+V.")
        return 0
    if not args.model:
        parser.error("Model missing. Normally the Rhino button starts this program.")
    code = run(Path(args.model), args.target, look=args.look)
    wait_message = "Press Enter to close this window."
    print()
    print(wait_message)
    try:
        wait()
    except EOFError:  # ohne Tastatur (z. B. in Tests): nicht warten
        pass
    return code


if __name__ == "__main__":
    sys.exit(main())
