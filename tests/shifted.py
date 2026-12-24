"""Hilfe für Tests (T-026): ein Rhino-Modell "in Landeskoordinaten" verschieben (braucht Blender).

Benutzung:
    from shifted import shifted_copy
    far = shifted_copy(SAMPLES / "beispiel.3dm", tmp_path / "weit", dy=5_400_000)
"""

from __future__ import annotations

from pathlib import Path

import pytest

from flugwerk.blender import find_blender, run_worker

SCRIPT = Path(__file__).resolve().parents[1] / "blender_worker" / "shift_model.py"


def shifted_copy(source: Path, folder: Path, *, dx: float = 0, dy: float = 0) -> Path:
    """Speichert folder/<Name>.3dm, um dx/dy Meter verschoben. Das Original bleibt, wie es ist."""
    exe = find_blender()
    if exe is None:
        pytest.skip("Blender nicht installiert")
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / source.name
    args = ["--input", str(source), "--output", str(target), "--dx", str(dx), "--dy", str(dy)]
    result = run_worker(exe, SCRIPT, args, timeout_s=300)
    assert result["ok"], result
    return target
