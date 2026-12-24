"""Tests für 'flugwerk doctor' (ohne echtes Blender, außer den markierten)."""

import subprocess
import sys
from pathlib import Path

import pytest

from flugwerk import doctor
from flugwerk.blender import BlenderError, find_blender, run_worker

MISSING_TEXT = "The Blender extension 'Import Rhinoceros 3D' (import_3dm) is missing"
RELEASES = "https://github.com/jesterKing/import_3dm/releases/latest"


@pytest.fixture
def fake_blender(tmp_path, monkeypatch):
    """Doctor glaubt, Blender 5.2 sei da. Worker-Aufrufe werden in `calls` gemerkt."""
    calls: list[str] = []
    answers: dict[str, object] = {
        "check_import_3dm.py": {"ok": True, "import_3dm": "0.0.18", "rhino3dm": "8.17.0"},
    }

    def fake_run_worker(_exe, script, _args, **kwargs):
        calls.append(script.name)
        answer = answers.get(script.name)
        if isinstance(answer, Exception):
            raise answer
        if script.name == "smoke_test.py":
            out = Path(_args[_args.index("--out") + 1])
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"png")
            return {"ok": True, "engine": "BLENDER_EEVEE_NEXT", "seconds": 1.0}
        return answer

    monkeypatch.setattr(doctor, "find_blender", lambda: tmp_path / "blender.exe")
    monkeypatch.setattr(doctor, "blender_version", lambda _exe: (5, 2))
    monkeypatch.setattr(doctor, "run_worker", fake_run_worker)
    monkeypatch.setattr(doctor, "PROJECT_ROOT", tmp_path)  # Testbild landet nicht im Projekt
    return calls, answers


def test_all_ok_shows_import_3dm_version(fake_blender, capsys):
    calls, _ = fake_blender
    assert doctor.run_doctor() == 0
    out = capsys.readouterr().out
    assert "[OK    ] Rhino import (import_3dm): Version 0.0.18 (rhino3dm 8.17.0)" in out
    assert "ALL OK" in out
    assert calls == ["check_import_3dm.py", "smoke_test.py"]  # import_3dm wird zuerst geprüft


def test_missing_import_3dm_is_error_with_link(fake_blender, capsys):
    _, answers = fake_blender
    answers["check_import_3dm.py"] = BlenderError(
        f"Worker check_import_3dm.py failed: {MISSING_TEXT}.\n  1) ZIP: {RELEASES}"
    )
    assert doctor.run_doctor() == 1
    out = capsys.readouterr().out
    assert f"[ERROR ] Rhino import (import_3dm): {MISSING_TEXT}" in out
    assert "Worker check_import_3dm.py failed" not in out  # technischer Vorspann weg
    assert f"\n               1) ZIP: {RELEASES}" in out  # Anleitung eingerückt darunter
    assert "ALL OK" not in out


def test_import_3dm_check_that_cannot_start(fake_blender, capsys):
    _, answers = fake_blender
    answers["check_import_3dm.py"] = PermissionError(13, "Zugriff verweigert")
    assert doctor.run_doctor() == 1
    assert "The check could not start" in capsys.readouterr().out


def test_doctor_output_survives_old_codepage(tmp_path):
    """Umgeleitete Ausgabe in cp1252: Sonderzeichen werden '?', kein Absturz."""
    code = (
        "import sys, io; from flugwerk import doctor;"
        "sys.stdout = io.TextIOWrapper(io.BytesIO(), encoding='cp1252');"
        "doctor.use_safe_console(); print('Pfeil \\u2192 und \\u2304'); sys.stdout.flush();"
        "sys.__stdout__.write(sys.stdout.buffer.getvalue().decode('cp1252'))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout
    assert out.strip() == "Pfeil ? und ?"


# ---------------------------------------------------------------------------
# Mit echtem Blender
# ---------------------------------------------------------------------------

WORKER = doctor.WORKER_DIR / "check_import_3dm.py"


@pytest.mark.blender
def test_real_import_3dm_is_found(tmp_path):
    exe = find_blender()
    assert exe is not None
    result = run_worker(exe, WORKER, [], timeout_s=120, log_file=tmp_path / "log.txt")
    assert result["import_3dm"] != "?"
    assert result["rhino3dm"] != "?"


@pytest.mark.blender
def test_real_missing_import_3dm_gives_instructions(tmp_path, monkeypatch):
    """Leerer Erweiterungsordner = so, als wäre import_3dm nie installiert worden."""
    exe = find_blender()
    assert exe is not None
    empty = tmp_path / "keine_erweiterungen"
    empty.mkdir()
    monkeypatch.setenv("BLENDER_USER_EXTENSIONS", str(empty))
    with pytest.raises(BlenderError) as info:
        run_worker(exe, WORKER, [], timeout_s=120, log_file=tmp_path / "log.txt")
    message = str(info.value)
    assert MISSING_TEXT in message
    assert RELEASES in message
    assert "Install from Disk..." in message
