"""Flugwerk in Claude Desktop eintragen (T-031).

Claude Desktop liest beim Start die Datei claude_desktop_config.json. Darin steht unter
"mcpServers", welche Programme es als Werkzeuge starten soll. Wir ergänzen dort einen Eintrag:

    "flugwerk": {"command": "C:/Users/du/.local/bin/uv.exe",
                 "args": ["run", "--directory", "C:/.../Flugwerk", "flugwerk-mcp"]}

Andere Einträge (z. B. Rhino) bleiben, wie sie sind. Vorher legen wir eine Sicherungskopie an
(claude_desktop_config.json.<Datum>-flugwerk.bak). Der volle Pfad zu uv steht drin, weil
Claude Desktop nicht immer denselben Suchpfad (PATH) hat wie die Konsole.

Start per Doppelklick: claude-desktop-einrichten.cmd (ruft `python -m
flugwerk.connect claude-desktop` auf). Rückgängig: claude-desktop-einrichten.cmd entfernen.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

from flugwerk.prepare import PROJECT_ROOT

SERVER_NAME = "flugwerk"
CONFIG_NAME = "claude_desktop_config.json"


class ConnectError(RuntimeError):
    """Eintragen ging nicht. Die Meldung ist deutsch und sagt, was zu tun ist."""


def config_dirs() -> list[Path]:
    """Ordner, in denen Claude Desktop seine Einstellungen haben kann.

    Normal: %APPDATA%/Claude. Die Store-Version von Claude liest stattdessen eine Kopie unter
    %LOCALAPPDATA%/Packages/Claude_.../LocalCache/Roaming/Claude. Wir nehmen alle, die es gibt,
    und sonst den normalen Ordner.
    """
    found: list[Path] = []
    appdata, local = os.environ.get("APPDATA"), os.environ.get("LOCALAPPDATA")
    if appdata and (Path(appdata) / "Claude").is_dir():
        found.append(Path(appdata) / "Claude")
    if local:
        for package in sorted((Path(local) / "Packages").glob("Claude_*")):
            store = package / "LocalCache" / "Roaming" / "Claude"
            if store.is_dir():
                found.append(store)
    if not found and appdata:
        found.append(Path(appdata) / "Claude")
    if not found:
        raise ConnectError("Cannot find the Claude Desktop settings folder (APPDATA is missing).")
    return found


def server_entry(project_dir: Path, uv: str) -> dict:
    return {"command": uv, "args": ["run", "--directory", str(project_dir), "flugwerk-mcp"]}


def update_config(config: Path, entry: dict | None, *, now: datetime | None = None) -> str:
    """Eintrag setzen (entry) oder entfernen (None). Gibt zurück, was passiert ist (deutsch)."""
    data: dict = {}
    if config.is_file():
        text = config.read_text(encoding="utf-8-sig")  # -sig: verträgt auch ein BOM am Anfang
        try:
            data = json.loads(text) if text.strip() else {}
        except json.JSONDecodeError as exc:
            raise ConnectError(
                f"{config} is not valid JSON (line {exc.lineno}). Please repair it first "
                "or rename the file; I will not change it as it is."
            ) from exc
        if not isinstance(data, dict):
            raise ConnectError(f"{config} has an unexpected structure; I will not change it.")
        stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
        shutil.copy2(config, config.with_name(f"{config.name}.{stamp}-flugwerk.bak"))
    servers = data.setdefault("mcpServers", {})
    if entry is None:
        if servers.pop(SERVER_NAME, None) is None:
            return f"{config}: Flugwerk was not registered."
        result = f"{config}: Flugwerk removed."
    else:
        result = f"{config}: Flugwerk {'updated' if SERVER_NAME in servers else 'registered'}."
        servers[SERVER_NAME] = entry
    config.parent.mkdir(parents=True, exist_ok=True)
    # ohne BOM schreiben: Claude Desktop liest die Datei sonst nicht
    config.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def find_uv() -> str:
    uv = os.environ.get("UV") or shutil.which("uv")  # UV setzt `uv run` selbst
    if not uv:
        raise ConnectError("uv not found. Run setup.cmd first.")
    return str(Path(uv).resolve())


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args[:1] != ["claude-desktop"] or args[1:] not in ([], ["remove"]):
        print("Usage: python -m flugwerk.connect claude-desktop [remove]")
        return 2
    try:
        entry = None if args[1:] == ["remove"] else server_entry(PROJECT_ROOT, find_uv())
        for folder in config_dirs():
            print(update_config(folder / CONFIG_NAME, entry))
    except (ConnectError, OSError) as exc:
        print(f"ERROR: {exc}")
        return 1
    print(
        "Now quit Claude Desktop completely (also in the system tray at the bottom right) "
        "and start it again."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
