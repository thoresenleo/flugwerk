"""Erstellt die lokale Codex-Konfiguration für den Flugwerk-MCP-Server."""

from __future__ import annotations

import json
import shutil
import tomllib
from pathlib import Path


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    uv = shutil.which("uv")
    if uv is None:
        print("FEHLER: uv wurde nicht gefunden. Zuerst setup.cmd ausführen.")
        return 1

    # Der Desktop-Prozess kann in einem anderen Ordner starten. Beide Pfade sind absolut.
    command = Path(uv).absolute().as_posix()
    block = (
        "[mcp_servers.flugwerk]\n"
        f"command = {json.dumps(command, ensure_ascii=False)}\n"
        'args = ["run", "--locked", "--no-sync", "flugwerk-mcp"]\n'
        f"cwd = {json.dumps(root.as_posix(), ensure_ascii=False)}\n"
        "startup_timeout_sec = 30\n"
        # Aufbereitung und Vorschau warten auf Blender. Das MP4 läuft im Hintergrund.
        "tool_timeout_sec = 660\n"
    )
    config = root / ".codex" / "config.toml"
    try:
        config.parent.mkdir(exist_ok=True)
        with config.open("x", encoding="utf-8", newline="\n") as file:
            file.write(block)
    except FileExistsError:
        try:
            current = tomllib.loads(config.read_text(encoding="utf-8"))
            servers = current.get("mcp_servers", {})
            expected = tomllib.loads(block)["mcp_servers"]["flugwerk"]
            if isinstance(servers, dict) and servers.get("flugwerk") == expected:
                print(f"Flugwerk ist bereits eingerichtet ({config}).")
                return 0
        except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
            print(f"Hinweis: Die vorhandene Konfiguration ließ sich nicht lesen ({exc}).")
        print(
            f"Die vorhandene Datei {config} wurde behalten. "
            "Diesen Block ergänzen oder einen vorhandenen Flugwerk-Block ersetzen:\n"
        )
        print(block, end="")
        return 1
    except OSError as exc:
        print(f"FEHLER: Die Codex-Konfiguration konnte nicht geschrieben werden ({exc}).")
        return 1

    print(f"Flugwerk ist für dieses Projekt eingerichtet ({config}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
