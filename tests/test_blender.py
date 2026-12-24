"""Tests für flugwerk.blender (ohne echtes Blender)."""

from pathlib import Path

import pytest

from flugwerk import blender
from flugwerk.blender import BlenderError, parse_result, parse_version, run_worker


def test_parse_version_reads_first_number():
    assert parse_version("Blender 4.5.3 LTS") == (4, 5)
    assert parse_version("Blender 4.2") == (4, 2)
    assert parse_version("kein Blender") is None


def test_parse_result_takes_last_result_line():
    stdout = "\n".join(
        [
            "Blender 4.5.3",
            'FLUGWERK_RESULT {"ok": false}',
            "irgendwas",
            'FLUGWERK_RESULT {"ok": true, "engine": "BLENDER_EEVEE_NEXT"}',
        ]
    )
    assert parse_result(stdout) == {"ok": True, "engine": "BLENDER_EEVEE_NEXT"}


def test_parse_result_without_line_or_with_bad_json():
    assert parse_result("nur Text") is None
    assert parse_result("FLUGWERK_RESULT {kaputt") is None


def test_env_var_wins(tmp_path, monkeypatch):
    exe = tmp_path / "blender.exe"
    exe.write_text("")
    monkeypatch.setenv(blender.ENV_VAR, str(exe))
    assert blender.find_blender() == exe


def test_newest_program_files_version_first(tmp_path, monkeypatch):
    root = tmp_path / "Blender Foundation"
    for version in ("Blender 4.2", "Blender 4.10", "Blender 4.5"):
        (root / version).mkdir(parents=True)
        (root / version / "blender.exe").write_text("")
    monkeypatch.delenv(blender.ENV_VAR, raising=False)
    monkeypatch.setattr(blender.shutil, "which", lambda _name: None)
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "leer"))
    assert blender.find_blender() == root / "Blender 4.10" / "blender.exe"


def test_nothing_found(tmp_path, monkeypatch):
    monkeypatch.delenv(blender.ENV_VAR, raising=False)
    monkeypatch.setattr(blender.shutil, "which", lambda _name: None)
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path))
    assert blender.find_blender() is None


def test_run_worker_missing_script(tmp_path):
    with pytest.raises(BlenderError, match="not found"):
        run_worker(Path("blender.exe"), tmp_path / "fehlt.py", [])


@pytest.mark.blender
def test_smoke_render_with_real_blender(tmp_path):
    exe = blender.find_blender()
    if exe is None:
        pytest.skip("Blender nicht installiert")
    script = Path(__file__).resolve().parents[1] / "blender_worker" / "smoke_test.py"
    out = tmp_path / "smoke.png"
    result = run_worker(exe, script, ["--out", str(out)], timeout_s=300)
    assert result["ok"] and out.is_file()
