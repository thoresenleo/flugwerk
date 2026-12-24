"""Tests für den Rhino-Knopf (T-040): das Rhino-Skript ohne Rhino und der Ablauf dahinter."""

import ast
import datetime
import importlib.util
from pathlib import Path

import pytest

from flugwerk import knopf
from flugwerk.jobs import FlightJob, JobError

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "rhino" / "flugwerk_knopf.py"


@pytest.fixture(scope="module")
def rhino_script():
    """Das Rhino-Skript als Modul laden. Rhino selbst wird erst in den Rhino-Funktionen
    importiert, darum geht das auch ohne Rhino."""
    spec = importlib.util.spec_from_file_location("flugwerk_knopf", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- Rhino-Skript: Teile ohne Rhino ---------------------------------------------------


def test_target_from_selection(rhino_script):
    assert rhino_script.choose_target([]) is None  # nichts ausgewählt: ganzes Modell
    assert rhino_script.choose_target(["Haus::Dach", "Haus::Dach"]) == "Haus::Dach"
    assert rhino_script.choose_target(["Glas", "Dach", "Glas"]) == ["Dach", "Glas"]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Seepark Entwurf.3dm", "Seepark_Entwurf.3dm"),
        ("Gebäude (v2).3dm", "Gebäude_v2.3dm"),
        ("", "unbenannt.3dm"),  # noch nie gespeichert
        (None, "unbenannt.3dm"),
        ("&&&.3dm", "unbenannt.3dm"),
    ],
)
def test_copy_path(rhino_script, name, expected):
    """Ein Ordner je Klick (Zeitstempel), darin der saubere Modellname."""
    now = datetime.datetime(2026, 12, 19, 19, 0, 0)
    path = rhino_script.copy_path("C:\\F\\jobs\\_rhino", name, now)
    assert path.replace("/", "\\") == "C:\\F\\jobs\\_rhino\\20261219-190000\\" + expected


def test_launcher_arguments_are_quoted(rhino_script):
    args = rhino_script.launcher_arguments(
        "C:\\Users\\du\\Mein Ordner\\Flugwerk", "C:\\x\\Haus 1.3dm", "Haus::Dach"
    )
    assert args == (
        'run --directory "C:\\Users\\du\\Mein Ordner\\Flugwerk" python -m flugwerk.knopf '
        '"C:\\x\\Haus 1.3dm" --target Haus::Dach'
    )
    assert "--target" not in rhino_script.launcher_arguments("C:\\F", "C:\\m.3dm", None)
    assert rhino_script.quote('a "b"') == '"a \\"b\\""'


def test_uv_is_found_in_path_or_usual_place(rhino_script):
    present = {"C:\\Tools\\uv.exe", "C:\\Users\\du\\.local\\bin\\uv.exe"}
    env = {"PATH": "C:\\Windows;C:\\Tools", "USERPROFILE": "C:\\Users\\du"}
    assert rhino_script.find_uv(env, present.__contains__) == "C:\\Tools\\uv.exe"
    env["PATH"] = "C:\\Windows"  # Rhino hat oft einen kürzeren Suchpfad
    assert rhino_script.find_uv(env, present.__contains__).endswith(".local\\bin\\uv.exe")
    assert rhino_script.find_uv({"PATH": ""}, present.__contains__) is None


def test_script_runs_in_rhino7_ironpython():
    """Rhino 7 hat nur IronPython 2.7: keine f-Strings, kein pathlib, keine Typ-Hinweise."""
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    nodes = list(ast.walk(tree))
    assert not any(isinstance(n, ast.JoinedStr) for n in nodes), "f-String"
    assert not any(isinstance(n, ast.NamedExpr) for n in nodes), ":="
    assert not any(isinstance(n, ast.AnnAssign) for n in nodes)
    functions = [n for n in nodes if isinstance(n, ast.FunctionDef)]
    assert not any(f.returns or any(a.annotation for a in f.args.args) for f in functions)
    imports = {a.name for n in nodes if isinstance(n, ast.Import) for a in n.names}
    imports |= {n.module for n in nodes if isinstance(n, ast.ImportFrom)}
    assert "pathlib" not in imports


def test_copy_keeps_render_meshes_and_user_file():
    """Die zwei wichtigsten Einstellungen beim Schreiben der Kopie stehen im Skript."""
    text = SCRIPT.read_text(encoding="utf-8")
    assert "options.IncludeRenderMeshes = True" in text
    assert "options.UpdateDocumentPath = False" in text  # Original bleibt offen
    assert '"jobs", "_rhino"' in text  # Kopie nur unter jobs/


# --- Ablauf im Konsolenfenster ---------------------------------------------------------


def test_run_opens_the_video(tmp_path, monkeypatch):
    calls, opened, lines = {}, [], []

    def fake_job(model, **kwargs):
        calls.update(model=model, **kwargs)
        return FlightJob(tmp_path, "Haus", tmp_path / "sheet.png", tmp_path / "video.mp4",
                         ["Das Ziel ist nur in 60% der Bilder frei zu sehen."])  # fmt: skip

    monkeypatch.setattr(knopf, "run_flight_job", fake_job)
    code = knopf.run(tmp_path / "m.3dm", "Haus", open_file=opened.append, log=lines.append)
    assert code == 0
    assert opened == [tmp_path / "video.mp4"]
    assert calls["ziel"] == "Haus" and calls["settings"].seconds == 20
    text = "\n".join(lines)
    assert "Done." in text and "Note: Das Ziel ist nur in 60%" in text


def test_run_explains_errors_in_german(tmp_path, monkeypatch):
    def failing(model, **kwargs):
        raise JobError("Ebene 'Garage' nicht gefunden. Vorhanden: Haus, Baum.")

    monkeypatch.setattr(knopf, "run_flight_job", failing)
    lines, opened = [], []
    code = knopf.run(tmp_path / "m.3dm", "Garage", open_file=opened.append, log=lines.append)
    assert code == 1 and opened == []
    assert any("ERROR: Ebene 'Garage'" in line for line in lines)
    assert any("Tip:" in line for line in lines)


def test_main_waits_for_enter_and_passes_arguments(tmp_path, monkeypatch):
    seen, waited = [], []
    monkeypatch.setattr(
        knopf, "run", lambda model, ziel, look: seen.append((model, ziel, look)) or 0
    )
    code = knopf.main([str(tmp_path / "m.3dm"), "--target", "Dach"], wait=lambda: waited.append(1))
    assert code == 0 and waited == [1]
    assert seen == [(tmp_path / "m.3dm", "Dach", "realistic")]

    def no_keyboard():
        raise EOFError

    assert knopf.main([str(tmp_path / "m.3dm")], wait=no_keyboard) == 0


def test_macro_points_to_the_script(monkeypatch, capsys):
    monkeypatch.setattr(knopf, "copy_to_clipboard", lambda text: True)
    assert knopf.main(["--macro"]) == 0
    out = capsys.readouterr().out
    assert f'! _-RunPythonScript "{SCRIPT}"' in out
    assert "clipboard" in out
    assert knopf.KNOPF_SCRIPT == SCRIPT
