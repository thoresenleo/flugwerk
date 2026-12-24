"""Nutzer-Texte sind Englisch (E-026, T-063): keine Umlaute und keine typisch deutschen Wörter.

Geprüft werden alle Textstellen in src/, rhino/ und blender_worker/ (ohne Kommentare und
Docstrings: die bleiben vorerst Deutsch) sowie die Nutzer-Doku und die .cmd-Dateien.
Ausnahme: Namen, die zu den deutschen Ebenennamen der Modelle gehören (Muster in materials.py).
"""

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CODE_FOLDERS = ("src/flugwerk", "rhino", "blender_worker")
# Dateien, deren Texte absichtlich deutsche Daten enthalten (Ebenennamen-Muster).
# Außerdem erlaubt: interne Blender-Objekt- und Materialnamen, die mit "Flugwerk " beginnen.
DATA_FILES = {"materials.py"}
USER_DOCS = [
    "README.md", "docs/FLUGPLAN.md", "docs/KI-ANSCHLUSS.md", "docs/CODEX-MCP.md",
    "docs/RHINO-KNOPF.md", "docs/VIDEO-REGELN.md", "docs/LIZENZEN.md",
]  # fmt: skip
USER_CMDS = ["setup.cmd", "claude-desktop-einrichten.cmd", "rhino-knopf-einrichten.cmd"]

GERMAN_WORDS = re.compile(
    r"\b(nicht|fehlt|fehlgeschlagen|wurde|werden|keine?|Ebene|Ebenen|Bilder|Auftrag|"
    r"Auftragsordner|Datei|Ordner|Modell|oder|und|für|bitte|zuerst|gefunden|Fehler|"
    r"Hinweis|Sekunden|Minuten|Stunden|Einstellung|Szene|Flugplan|Kamera)\b"
)
UMLAUT = re.compile(r"[äöüÄÖÜß]")


def _docstring_ids(tree: ast.AST) -> set[int]:
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.FunctionDef | ast.ClassDef | ast.AsyncFunctionDef):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                ids.add(id(first.value))
    return ids


def _user_strings(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    skip = _docstring_ids(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
            yield node.lineno, node.value


def _code_files():
    for folder in CODE_FOLDERS:
        yield from sorted((ROOT / folder).glob("*.py"))


def test_no_german_in_user_messages():
    found = []
    for path in _code_files():
        if path.name in DATA_FILES:
            continue
        for line, text in _user_strings(path):
            if text.startswith("Flugwerk "):
                continue
            if UMLAUT.search(text) or GERMAN_WORDS.search(text):
                found.append(f"{path.relative_to(ROOT)}:{line}: {text[:70]!r}")
    assert not found, "German text in user messages:\n" + "\n".join(found)


def test_no_umlauts_in_user_docs_and_scripts():
    found = []
    for name in [*USER_DOCS, *USER_CMDS]:
        for number, line in enumerate((ROOT / name).read_text(encoding="utf-8").splitlines(), 1):
            if UMLAUT.search(line) and "Bäume" not in line and "Gräser" not in line:
                found.append(f"{name}:{number}: {line[:70]}")
    assert not found, "German text in user documents:\n" + "\n".join(found)
