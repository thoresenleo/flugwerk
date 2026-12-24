"""Blender finden und Worker-Skripte im Hintergrund starten.

Der Kern spricht mit Blender nur über die Kommandozeile und Dateien (E-002, E-003).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

ENV_VAR = "FLUGWERK_BLENDER"
MIN_VERSION: tuple[int, int] = (4, 2)
RESULT_PREFIX = "FLUGWERK_RESULT "


class BlenderError(RuntimeError):
    """Blender fehlt, ist zu alt oder ein Worker ist fehlgeschlagen."""


def parse_version(text: str) -> tuple[int, int] | None:
    """Liest die erste Versionsnummer wie '4.5' aus einem Text."""
    match = re.search(r"(\d+)\.(\d+)", text)
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


def candidate_paths() -> list[Path]:
    """Mögliche Orte von blender.exe, in der Reihenfolge, in der gesucht wird.

    1. Umgebungsvariable FLUGWERK_BLENDER (gewinnt immer)
    2. 'blender' im PATH
    3. Standard-Installationen unter Program Files, neueste Version zuerst
    4. Steam-Installation
    """
    candidates: list[Path] = []

    env = os.environ.get(ENV_VAR)
    if env:
        candidates.append(Path(env))

    which = shutil.which("blender")
    if which:
        candidates.append(Path(which))

    program_dirs = [
        os.environ.get("ProgramFiles", r"C:\Program Files"),
        os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
    ]
    for base in program_dirs:
        root = Path(base) / "Blender Foundation"
        if root.is_dir():
            versions = sorted(
                (p for p in root.iterdir() if p.is_dir()),
                key=lambda p: parse_version(p.name) or (0, 0),
                reverse=True,
            )
            candidates.extend(p / "blender.exe" for p in versions)

    steam_base = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    steam = Path(steam_base) / "Steam" / "steamapps" / "common" / "Blender"
    candidates.append(steam / "blender.exe")
    return candidates


def find_blender() -> Path | None:
    """Gibt den ersten vorhandenen Blender-Pfad zurück oder None."""
    for path in candidate_paths():
        if path.is_file():
            return path
    return None


def blender_version(blender: Path, timeout_s: float = 60) -> tuple[int, int] | None:
    """Fragt Blender nach seiner Version ('Blender 4.5.3 LTS' -> (4, 5))."""
    proc = subprocess.run(
        [str(blender), "--version"],
        stdin=subprocess.DEVNULL,  # siehe run_worker
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_s,
    )
    for line in proc.stdout.splitlines():
        if line.strip().startswith("Blender"):
            return parse_version(line)
    return None


def parse_result(stdout: str) -> dict | None:
    """Sucht die letzte Zeile 'FLUGWERK_RESULT {json}' in der Blender-Ausgabe."""
    for line in reversed(stdout.splitlines()):
        if line.startswith(RESULT_PREFIX):
            try:
                return json.loads(line[len(RESULT_PREFIX) :])
            except json.JSONDecodeError:
                return None
    return None


def run_worker(
    blender: Path,
    script: Path,
    args: list[str],
    *,
    timeout_s: float = 600,
    factory_startup: bool = True,
    log_file: Path | None = None,
) -> dict:
    """Startet ein Worker-Skript in Blender ohne Fenster und gibt sein Ergebnis zurück.

    factory_startup=True ignoriert die eigenen Blender-Einstellungen des Nutzers und Add-ons.
    Für Schritte, die ein installiertes Add-on brauchen (z. B. import_3dm), auf False setzen.
    """
    if not script.is_file():
        raise BlenderError(f"Worker script not found: {script}")

    cmd = [str(blender), "-b"]
    if factory_startup:
        cmd.append("--factory-startup")
    cmd += ["--python-exit-code", "1", "--python", str(script), "--", *args]

    try:
        proc = subprocess.run(
            cmd,
            # Leere Eingabe: Sonst erbt Blender unser stdin. Im MCP-Server ist das die Leitung
            # zur KI-App, und Blender blieb dort beim Start hängen (T-030).
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
        )
    except subprocess.TimeoutExpired as exc:
        _write_log(log_file, cmd, _as_text(exc.stdout), _as_text(exc.stderr), "ZEITLIMIT")
        raise BlenderError(
            f"Blender did not answer within {timeout_s:.0f} s ({script.name})."
        ) from exc

    _write_log(log_file, cmd, proc.stdout, proc.stderr, f"Exit-Code {proc.returncode}")

    result = parse_result(proc.stdout)
    if proc.returncode != 0 or result is None or not result.get("ok", False):
        message = (result or {}).get("error") or _last_lines(proc.stderr or proc.stdout)
        raise BlenderError(f"Worker {script.name} failed: {message}")
    return result


def _as_text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _write_log(
    log_file: Path | None, cmd: list[str], stdout: str, stderr: str, status: str
) -> None:
    """Schreibt die komplette Blender-Ausgabe mit – auch wenn etwas schiefgeht."""
    if log_file is None:
        return
    log_file.parent.mkdir(parents=True, exist_ok=True)
    text = (
        f"$ {' '.join(cmd)}\nStatus: {status}\n\n--- stdout ---\n{stdout}\n--- stderr ---\n{stderr}"
    )
    log_file.write_text(text, encoding="utf-8")


def _last_lines(text: str, n: int = 5) -> str:
    lines = [line for line in text.strip().splitlines() if line.strip()]
    return " | ".join(lines[-n:]) if lines else "no output"
