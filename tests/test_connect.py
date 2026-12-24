"""Tests für das Eintragen in Claude Desktop (T-031). Schreibt nur in tmp_path."""

import json
import tomllib
from datetime import datetime
from pathlib import Path

import pytest

from flugwerk import connect
from flugwerk.connect import ConnectError, config_dirs, server_entry, update_config

ROOT = Path(__file__).resolve().parents[1]
ENTRY = server_entry(Path("C:/Projekte/Flugwerk"), "C:/uv/uv.exe")
NOW = datetime(2026, 12, 19, 18, 0, 0)


def test_new_config_is_created(tmp_path):
    config = tmp_path / "Claude" / "claude_desktop_config.json"
    assert "registered" in update_config(config, ENTRY, now=NOW)
    data = json.loads(config.read_text(encoding="utf-8"))
    assert data == {"mcpServers": {"flugwerk": ENTRY}}
    assert ENTRY["args"] == [
        "run",
        "--directory",
        str(Path("C:/Projekte/Flugwerk")),
        "flugwerk-mcp",
    ]


def test_other_servers_and_settings_stay_and_backup_is_made(tmp_path):
    config = tmp_path / "claude_desktop_config.json"
    before = {
        "mcpServers": {"rhino": {"command": "uvx", "args": ["rhinomcp-mod"]}},
        "preferences": {"theme": "dark", "name": "Müller"},
    }
    config.write_text(json.dumps(before, ensure_ascii=False), encoding="utf-8")
    update_config(config, ENTRY, now=NOW)
    data = json.loads(config.read_text(encoding="utf-8"))
    assert data["mcpServers"]["rhino"] == before["mcpServers"]["rhino"]
    assert data["preferences"] == before["preferences"]
    assert data["mcpServers"]["flugwerk"] == ENTRY
    backup = tmp_path / "claude_desktop_config.json.20261219-180000-flugwerk.bak"
    assert json.loads(backup.read_text(encoding="utf-8")) == before
    assert not config.read_bytes().startswith(b"\xef\xbb\xbf")  # kein BOM


def test_second_run_updates_and_remove_works(tmp_path):
    config = tmp_path / "claude_desktop_config.json"
    update_config(config, ENTRY, now=NOW)
    assert "updated" in update_config(config, server_entry(tmp_path, "uv"), now=NOW)
    assert "removed" in update_config(config, None, now=NOW)
    assert json.loads(config.read_text(encoding="utf-8")) == {"mcpServers": {}}
    assert "was not registered" in update_config(config, None, now=NOW)


def test_bom_is_accepted_and_removed(tmp_path):
    config = tmp_path / "claude_desktop_config.json"
    config.write_bytes(b"\xef\xbb\xbf" + json.dumps({"mcpServers": {}}).encode())
    update_config(config, ENTRY, now=NOW)
    assert json.loads(config.read_bytes())["mcpServers"]["flugwerk"] == ENTRY


@pytest.mark.parametrize("content", ['{"mcpServers": {', "[1, 2]"])
def test_broken_config_is_not_touched(tmp_path, content):
    config = tmp_path / "claude_desktop_config.json"
    config.write_text(content, encoding="utf-8")
    with pytest.raises(ConnectError, match="will not change"):
        update_config(config, ENTRY, now=NOW)
    assert config.read_text(encoding="utf-8") == content


def test_config_dirs_finds_normal_and_store_version(tmp_path, monkeypatch):
    appdata, local = tmp_path / "Roaming", tmp_path / "Local"
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    assert config_dirs() == [appdata / "Claude"]  # noch nichts da: der normale Ordner
    (appdata / "Claude").mkdir(parents=True)
    store = local / "Packages" / "Claude_abc123" / "LocalCache" / "Roaming" / "Claude"
    store.mkdir(parents=True)
    assert config_dirs() == [appdata / "Claude", store]


def test_main_writes_every_config(tmp_path, monkeypatch, capsys):
    folders = [tmp_path / "a", tmp_path / "b"]
    monkeypatch.setattr(connect, "config_dirs", lambda: folders)
    monkeypatch.setattr(connect, "find_uv", lambda: "C:/uv/uv.exe")
    assert connect.main(["claude-desktop"]) == 0
    for folder in folders:
        data = json.loads((folder / "claude_desktop_config.json").read_text(encoding="utf-8"))
        assert data["mcpServers"]["flugwerk"]["command"] == "C:/uv/uv.exe"
    assert "quit Claude Desktop" in capsys.readouterr().out
    assert connect.main(["claude-desktop", "remove"]) == 0
    assert connect.main(["chatgpt"]) == 2


def test_project_mcp_json_for_claude_code_starts_the_server():
    """Claude Code liest .mcp.json im Projektordner. Der Befehl muss zum Skript passen."""
    data = json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))
    server = data["mcpServers"]["flugwerk"]
    scripts = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "scripts"
    ]
    assert server["args"][-1] in scripts
    assert scripts[server["args"][-1]] == "flugwerk.mcp_server:main"
