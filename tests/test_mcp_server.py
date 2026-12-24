"""Tests für den MCP-Server (T-030).

Ohne Blender: Der Auftrag wird mit tests/scenes.py vorbereitet (mesh.npz, layers.json und eine
leere scene.blend), Rendern wird ersetzt. Der echte Durchlauf mit Blender steht ganz unten
(@pytest.mark.blender).
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import time
from pathlib import Path

import numpy as np
import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from PIL import Image
from scenes import write_scene

from flugwerk import flight as flight_planner
from flugwerk import mcp_server
from flugwerk.analysis import load_model
from flugwerk.mcp_server import FlugwerkTools, ToolError, create_server
from flugwerk.path import pitch_deg, turn_rates_deg_s
from flugwerk.prepare import LOCK_FILE
from flugwerk.render import RenderError, RenderResult

JOB = "20261219-120000_haus"
TOOLS = ["find_models", "analyze_model", "list_shot_types", "plan_flight", "render_preview",
         "render_video", "job_status"]  # fmt: skip


def orbit_plan(**shot: object) -> dict:
    base = {"type": "orbit", "target": {"layer": "Haus"}, "duration_s": 8, "turn_deg": 90}
    return {"version": 1, "shots": [{**base, **shot}]}


def shot_plan(kind: str) -> dict:
    """Gültiger Plan mit einer anderen Flugart (ohne die Orbit-Felder)."""
    return {"version": 1, "shots": [{"type": kind, "target": {"model": True}, "duration_s": 8}]}


@pytest.fixture
def tools(tmp_path) -> FlugwerkTools:
    job_dir = write_scene("haus_mit_baum", tmp_path / JOB)
    (job_dir / "scene.blend").write_bytes(b"")  # Rendern ist in diesen Tests ersetzt
    return FlugwerkTools(tmp_path)


def _job(tools: FlugwerkTools) -> Path:
    return tools.jobs_root / JOB


# --- MCP: Werkzeugliste ---------------------------------------------------------------


def _with_session(server, action):
    async def run():
        async with create_connected_server_and_client_session(server) as session:
            return await action(session)

    return asyncio.run(run())


def test_all_tools_have_an_example(tmp_path):
    """Akzeptanzkriterium: alle Werkzeuge mit Beispiel in der Beschreibung."""
    listed = _with_session(create_server(tmp_path), lambda s: s.list_tools())
    tools = {tool.name: tool for tool in listed.tools}
    assert sorted(tools) == sorted(TOOLS)
    for name, tool in tools.items():
        assert "Example:" in tool.description, name
        assert f"{name}(" in tool.description, name  # das Beispiel zeigt den Aufruf


def test_plan_flight_over_mcp(tools):
    """Ein echter MCP-Aufruf: Flugplan als JSON-Objekt hinein, Ergebnis als JSON heraus."""
    server = create_server(tools.jobs_root)
    result = _with_session(
        server, lambda s: s.call_tool("plan_flight", {"job_id": JOB, "plan": orbit_plan()})
    )
    assert not result.isError
    data = json.loads(result.content[0].text)
    assert data["ok"] is True and data["target"] == "Haus"


def test_tool_error_reaches_the_ai_in_german(tmp_path):
    result = _with_session(
        create_server(tmp_path), lambda s: s.call_tool("job_status", {"job_id": "gibtsnicht"})
    )
    assert result.isError
    assert "not found" in result.content[0].text and "analyze_model" in result.content[0].text


# --- list_shot_types ------------------------------------------------------------------


def test_example_plan_is_valid_and_honest(tools):
    """Der Beispielplan läuft durch die echte Prüfung; alle Flugarten des Schemas sind da."""
    from flugwerk.schema import SHOT_TYPES

    info = tools.list_shot_types()
    assert tuple(s["type"] for s in info["shot_types"] if s["available"]) == SHOT_TYPES
    assert all(s.get("good_for") for s in info["shot_types"] if s["available"])
    example = info["example_plan"]
    example["shots"][0]["target"] = {"layer": "Haus"}  # Ebene der Testszene statt "Dach"
    assert tools.plan_flight(JOB, example)["ok"] is True


# --- plan_flight ----------------------------------------------------------------------


def test_plan_flight_writes_plan_path_and_warnings(tools):
    result = tools.plan_flight(JOB, orbit_plan())
    assert result["ok"] is True and result["errors"] == []
    assert result["frames"] == 200 and result["seconds"] == 8
    for name in ("plan.json", "path.json", "warnings.json"):
        assert (_job(tools) / name).is_file()
    plan = json.loads((_job(tools) / "plan.json").read_text("utf-8"))
    assert plan["shots"][0]["turn_deg"] == 90 and plan["style"]["look"] == "realistic"
    assert result["next"] == "render_preview"


@pytest.mark.parametrize(
    ("plan", "message"),
    [
        (orbit_plan(target={"layer": "Garage"}), 'layer "Garage" not found'),
        (orbit_plan(duration_s=0), "duration_s: Must be greater"),
        (
            orbit_plan(target={"point": [0, 0, 0]}),
            "Targets with object or point are not supported yet",
        ),
    ],
)
def test_plan_flight_rejects_with_german_message(tools, plan, message):
    result = tools.plan_flight(JOB, plan)
    assert result["ok"] is False
    assert any(message in error for error in result["errors"]), result["errors"]
    assert not (_job(tools) / "path.json").exists()


def test_options_without_effect_are_reported(tools):
    """Gültig, aber noch ohne Wirkung: als Hinweis zurück, nicht still ignorieren."""
    plan = orbit_plan()
    plan["output"] = {"resolution": [1280, 720], "quality": "final"}
    plan["style"] = {"preset": "dynamic"}
    notes = " ".join(tools.plan_flight(JOB, plan)["notes"])
    assert "resolution" in notes and "quality" in notes and "dynamic" in notes


def test_plan_flight_saves_all_three_shot_types_as_one_path(tools):
    plan = orbit_plan(turn_deg=10, **{"from": "s"})
    plan["shots"] += shot_plan("approach")["shots"] + shot_plan("rise")["shots"]
    plan["transition"] = "cut"
    result = tools.plan_flight(JOB, plan)
    assert result["ok"] and result["frames"] == 600 and result["seconds"] == 24
    path = json.loads((_job(tools) / "path.json").read_text("utf-8"))
    assert path["cuts"] == [201, 401]
    saved = json.loads((_job(tools) / "plan.json").read_text("utf-8"))
    assert [shot["type"] for shot in saved["shots"]] == ["orbit", "approach", "rise"]


def test_camera_words_use_first_and_last_target(tools):
    """Etappe-2-Review, Befund 6: Anfang zum Ziel der ersten Szene (Haus, Mitte 0/0), Ende zum
    Ziel der letzten Szene (Baum, Mitte 10/6). Beide Seiten und Entfernungen nachrechnen."""
    plan = orbit_plan(turn_deg=10, **{"from": "s"})
    plan["shots"].append({"type": "orbit", "target": {"layer": "Baum"}, "duration_s": 8,
                          "turn_deg": 10, "from": "n"})  # fmt: skip
    plan["transition"] = "cut"
    result = tools.plan_flight(JOB, plan)
    assert result["ok"], result
    camera = json.loads((_job(tools) / "path.json").read_text("utf-8"))["camera"]
    model = load_model(_job(tools))
    from flugwerk.analysis import find_target

    for key, entry, layer, side in (("start", camera[0], "Haus", "in the south"),
                                    ("end", camera[-1], "Baum", "in the north")):  # fmt: skip
        center = find_target(model, layer).center
        offset = np.array(entry["location"]) - center
        distance = round(float(np.hypot(offset[0], offset[1])))
        assert result["camera"][key].startswith(f"{side}, {distance} m away"), result["camera"]


def test_rejected_direction_blocks_the_old_flight(tools):
    """Etappe-2-Review, Befund 1: Erst ein guter Plan, dann einer mit unmöglicher Richtung
    (Ziel selbst als Richtungsebene). Der alte Flug darf nicht mehr gerendert werden."""
    assert tools.plan_flight(JOB, orbit_plan())["ok"]
    assert (_job(tools) / "path.json").is_file()
    bad = orbit_plan(**{"from": {"layer": "Haus"}})
    result = tools.plan_flight(JOB, bad)
    assert result["ok"] is False and result["errors"]
    assert not (_job(tools) / "path.json").exists()
    with pytest.raises(ToolError, match="rejected"):
        tools.render_preview(JOB)
    status = tools.job_status(JOB)
    assert status["plan"]["ok"] is False
    assert status["plan"]["warnings"] == result["errors"]
    assert status["next"] != "render_preview"


def test_invalid_plan_also_blocks_the_old_flight(tools):
    """Auch ein Plan, der schon an der Form scheitert (unbekannte Ebene), sperrt den alten Flug."""
    assert tools.plan_flight(JOB, orbit_plan())["ok"]
    result = tools.plan_flight(JOB, orbit_plan(target={"layer": "Gibtsnicht"}))
    assert result["ok"] is False
    assert not (_job(tools) / "path.json").exists()
    assert tools.job_status(JOB)["plan"]["ok"] is False


def test_job_status_keeps_notes_and_corrections(tools):
    """Etappe-2-Review, Befund 5: Hinweise (auch 'dynamic gibt es noch nicht') stehen später
    in job_status genauso wie in der Antwort von plan_flight."""
    plan = orbit_plan()
    plan["style"] = {"preset": "dynamic"}
    result = tools.plan_flight(JOB, plan)
    assert any("dynamic" in note for note in result["notes"])
    status = tools.job_status(JOB)["plan"]
    assert status["notes"] == result["notes"]
    assert status["corrections"] == result["corrections"]


def test_plan_flight_saves_smooth_path_over_mcp(tools):
    plan = orbit_plan(turn_deg=10)
    plan["shots"] *= 2
    result = tools.plan_flight(JOB, plan)
    assert result["ok"] and result["frames"] == 400
    path = json.loads((_job(tools) / "path.json").read_text("utf-8"))
    assert "cuts" not in path
    assert turn_rates_deg_s(path).max() <= 20


def test_height_and_direction_are_used(tools):
    """height bird schaut steiler als eye; cw dreht andersherum als ccw."""

    def path_for(**shot):
        tools.plan_flight(JOB, orbit_plan(**shot))
        return json.loads((_job(tools) / "path.json").read_text("utf-8"))

    eye, bird = path_for(height="eye"), path_for(height="bird")
    assert np.abs(pitch_deg(bird)).max() > np.abs(pitch_deg(eye)).max() + 20
    turns = []
    for direction in ("ccw", "cw"):
        loc = np.array([c["location"] for c in path_for(direction=direction)["camera"]])
        angle = np.unwrap(np.arctan2(loc[:, 1], loc[:, 0]))
        turns.append(angle[-1] - angle[0])
    assert turns[0] > 0 > turns[1]


def test_rejected_flight_removes_old_path(tools, monkeypatch):
    """Erst ein guter Plan, dann einer, den die Prüfung ablehnt: Das alte path.json darf
    nicht mehr gerendert werden."""
    tools.plan_flight(JOB, orbit_plan())
    assert (_job(tools) / "path.json").is_file()

    from flugwerk.checks import Problem

    real = flight_planner.plan_checked_orbit

    def refused(*args, **kwargs):
        checked = real(*args, **kwargs)
        checked.report.problems.append(Problem("zu_nah", "Zu nah (Test).", blocking=True))
        return checked

    monkeypatch.setattr(flight_planner, "plan_checked_orbit", refused)
    result = tools.plan_flight(JOB, orbit_plan())
    assert result["ok"] is False and result["errors"] == ["Zu nah (Test)."]
    assert not (_job(tools) / "path.json").exists()
    with pytest.raises(ToolError, match="rejected"):
        tools.render_preview(JOB)
    assert tools.job_status(JOB)["next"] == "plan_flight with another target or height"


# --- job_id und Sperre ------------------------------------------------------------------


@pytest.mark.parametrize("job_id", ["", "..", "../haus", "a/b", "C:/Windows", "gibtsnicht"])
def test_job_id_is_only_a_folder_name_in_jobs(tools, job_id):
    with pytest.raises(ToolError):
        tools.plan_flight(job_id, orbit_plan())


def test_busy_job_refuses_new_plan(tools):
    (_job(tools) / LOCK_FILE).write_text("1")
    with pytest.raises(ToolError, match="currently running"):
        tools.plan_flight(JOB, orbit_plan())


def test_unprepared_job_is_refused(tools):
    (_job(tools) / "scene.blend").unlink()
    with pytest.raises(ToolError, match="not fully prepared"):
        tools.plan_flight(JOB, orbit_plan())


# --- render_preview und render_video (Blender ersetzt) ------------------------------------


def test_render_preview_returns_small_jpeg(tools, monkeypatch):
    tools.plan_flight(
        JOB,
        orbit_plan(),
    )
    calls = {}

    def fake_render(job_dir, mode, **kwargs):
        calls.update(mode=mode, look=kwargs["look"])
        return RenderResult(mode, [], [], 1.0, 2.0)

    def fake_sheet(job_dir, title=None):
        sheet = Path(job_dir) / "preview_sheet.png"
        Image.new("RGB", (1952, 1156), "white").save(sheet)
        return sheet

    monkeypatch.setattr(mcp_server, "render_job", fake_render)
    monkeypatch.setattr(mcp_server, "make_contact_sheet_for_job", fake_sheet)
    summary, jpeg = tools.render_preview(JOB)
    assert calls == {"mode": "preview", "look": "realistic"}
    with Image.open(io.BytesIO(jpeg)) as image:
        assert image.format == "JPEG" and image.width == 1280
    assert summary["preview_sheet"].endswith("preview_sheet.png")
    assert tools.job_status(JOB)["next"] == "render_video"


def test_render_video_starts_background_process(tools, monkeypatch):
    plan = orbit_plan()
    plan["style"] = {"look": "materials"}
    tools.plan_flight(JOB, plan)
    started = {}

    def fake_popen(args, **kwargs):
        started.update(args=args, kwargs=kwargs)

    monkeypatch.setattr(mcp_server.subprocess, "Popen", fake_popen)
    result = tools.render_video(JOB)
    assert result["state"] == "running" and result["frames"] == 200
    assert started["args"][-5:] == ["video", str(_job(tools)), "materials", str(tools.jobs_root),
                                    "standard"]  # fmt: skip
    # stdout gehört dem Gespräch mit der KI: Der Video-Prozess darf es nicht erben.
    assert started["kwargs"]["stdout"] is mcp_server.subprocess.DEVNULL
    assert tools.job_status(JOB)["video"]["state"] == "running"
    with pytest.raises(ToolError, match="currently running"):  # kein zweites Video, kein neuer Plan
        tools.render_video(JOB)


def test_background_video_reports_done_and_error(tools, monkeypatch):
    tools.plan_flight(JOB, orbit_plan())
    job = _job(tools)
    status = job / mcp_server.VIDEO_STATUS_JSON

    def fake_ok(job_dir, mode, **kwargs):
        (Path(job_dir) / "video.mp4").write_bytes(b"mp4")
        return RenderResult(mode, [Path(job_dir) / "video.mp4"], [], 30.0, 41.0)

    status.write_text(json.dumps({"state": "running", "started": time.time()}), "utf-8")
    monkeypatch.setattr(mcp_server, "render_job", fake_ok)
    assert mcp_server.main(["video", str(job), "white", str(tools.jobs_root)]) == 0
    video = tools.job_status(JOB)["video"]
    assert video["state"] == "done" and video["outdated"] is False
    assert tools.job_status(JOB)["next"] == "done: look at the video"

    def fake_fail(*args, **kwargs):
        raise RenderError("Blender crashed (test).")

    monkeypatch.setattr(mcp_server, "render_job", fake_fail)
    assert mcp_server.main(["video", str(job), "white", str(tools.jobs_root)]) == 1
    assert tools.job_status(JOB)["video"] == {
        "state": "error",
        "error": "Blender crashed (test).",
    }


def test_final_quality_renders_with_cycles_and_shows_progress(tools, monkeypatch):
    """T-053: output.quality 'final' -> Stufe final; job_status zählt die fertigen Bilder."""
    plan = orbit_plan()
    plan["output"] = {"quality": "final"}
    notes = tools.plan_flight(JOB, plan)["notes"]
    assert any("Cycles" in note for note in notes)
    started = {}
    monkeypatch.setattr(mcp_server.subprocess, "Popen", lambda args, **kw: started.update(a=args))
    result = tools.render_video(JOB)
    assert result["stage"] == "final" and "about 23 minutes" in result["message"]
    assert started["a"][-1] == "final"
    folder = _job(tools) / "frames_final"
    folder.mkdir()
    for frame in range(1, 8):
        (folder / f"frame_{frame:04d}.png").write_bytes(b"png")
    (folder / "frame_0008.part.png").write_bytes(b"halb")  # zählt nicht
    video = tools.job_status(JOB)["video"]
    assert video["state"] == "running" and video["stage"] == "final"
    assert (video["frames_done"], video["frames"]) == (7, 200)


def test_aborted_video_says_how_to_resume(tools):
    tools.plan_flight(JOB, orbit_plan())
    old = time.time() - mcp_server.VIDEO_START_GRACE_S - 5
    (_job(tools) / mcp_server.VIDEO_STATUS_JSON).write_text(
        json.dumps({"state": "running", "started": old, "frames": 200, "stage": "standard"}),
        "utf-8",
    )
    folder = _job(tools) / "frames_standard"
    folder.mkdir()
    (folder / "frame_0001.png").write_bytes(b"png")
    video = tools.job_status(JOB)["video"]
    assert video["state"] == "error" and "continues at the first missing frame" in video["error"]
    assert video["frames_done"] == 1


def test_vanished_video_process_is_reported(tools):
    """Steht "running" da, aber niemand sperrt den Ordner mehr (Laptop aus): Fehler melden."""
    tools.plan_flight(JOB, orbit_plan())
    old = time.time() - mcp_server.VIDEO_START_GRACE_S - 5
    (_job(tools) / mcp_server.VIDEO_STATUS_JSON).write_text(
        json.dumps({"state": "running", "started": old, "frames": 200}), "utf-8"
    )
    video = tools.job_status(JOB)["video"]
    assert video["state"] == "error" and "interrupted" in video["error"]


def test_job_status_steps_and_list(tools):
    assert tools.job_status(JOB)["next"] == "plan_flight"
    tools.plan_flight(JOB, orbit_plan())
    status = tools.job_status(JOB)
    assert status["plan"]["ok"] is True and status["video"] == {"state": "none"}
    assert status["next"] == "render_preview"
    assert [job["job_id"] for job in tools.job_status()["jobs"]] == [JOB]


def test_analyze_model_reports_missing_file(tmp_path):
    with pytest.raises(ToolError, match="File not found"):
        FlugwerkTools(tmp_path).analyze_model(str(tmp_path / "fehlt.3dm"))
    assert list(tmp_path.iterdir()) == []  # kein leerer Auftrag bei Tippfehler


# --- Echter Durchlauf mit Blender ---------------------------------------------------------


@pytest.mark.blender
def test_real_run_from_model_to_video(tmp_path):
    """Wie eine KI es macht: analysieren, planen, Vorschau, Video im Hintergrund, nachfragen."""
    from flugwerk.blender import find_blender

    if find_blender() is None:
        pytest.skip("Blender nicht installiert")
    tools = FlugwerkTools(tmp_path)
    model = Path(__file__).resolve().parents[1] / "samples" / "test_mm.3dm"
    info = tools.analyze_model(str(model))
    assert info["unit_in_rhino"] == "Millimeters"
    assert "Gebaeude" in [layer["layer"] for layer in info["layers"]]
    job = info["job_id"]

    plan = orbit_plan(target={"layer": "Gebaeude"}, duration_s=3, turn_deg=40)
    assert tools.plan_flight(job, plan)["ok"] is True
    summary, jpeg = tools.render_preview(job)
    assert Path(summary["preview_sheet"]).is_file() and len(jpeg) > 10_000

    tools.render_video(job)
    deadline = time.time() + 600
    while tools.job_status(job)["video"]["state"] == "running" and time.time() < deadline:
        time.sleep(2)
    video = tools.job_status(job)["video"]
    assert video["state"] == "done", video
    assert Path(video["file"]).stat().st_size > 10_000


@pytest.mark.blender
def test_real_server_over_stdio(tmp_path):
    """Den Server als eigenes Programm starten und über stdin/stdout mit ihm sprechen, wie es
    Claude Desktop tut: Modell analysieren, planen, Vorschau als Bild. Schreibt irgendetwas
    (auch Blender) auf stdout, scheitert dieser Test, weil das Gespräch kaputtgeht."""
    import sys

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    from flugwerk.blender import find_blender

    if find_blender() is None:
        pytest.skip("Blender nicht installiert")
    model = Path(__file__).resolve().parents[1] / "samples" / "test_mm.3dm"
    params = StdioServerParameters(command=sys.executable, args=["-m", "flugwerk.mcp_server"])

    async def run():
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            info = await session.call_tool("analyze_model", {"model_path": str(model)})
            assert not info.isError, info.content[0].text
            job = json.loads(info.content[0].text)["job_id"]
            plan = orbit_plan(target={"layer": "Gebaeude"}, duration_s=3, turn_deg=40)
            planned = await session.call_tool("plan_flight", {"job_id": job, "plan": plan})
            assert json.loads(planned.content[0].text)["ok"] is True
            preview = await session.call_tool("render_preview", {"job_id": job})
            assert not preview.isError, preview.content[0].text
            assert [c.type for c in preview.content] == ["text", "image"]
            return job

    job = asyncio.run(run())
    # Der Server legt seine Aufträge in jobs/ des Projekts an: aufräumen.
    import shutil

    from flugwerk.prepare import JOBS_ROOT

    shutil.rmtree(JOBS_ROOT / job)


# --- T-031: beschriebene Wünsche übersetzen ------------------------------------------


def test_instructions_explain_how_to_translate_descriptions():
    """Nutzer sagen selten "orbit": Die Anleitung für die KI erklärt, wie man übersetzt."""
    text = mcp_server.INSTRUCTIONS
    for word in ("describe", "position", "approach", "camera", "honestly", "find_models"):
        assert word in text, word


def test_approach_is_planned(tools):
    """Annäherung (T-021) über plan_flight: geprüft, path.json geschrieben, Kamera in Worten."""
    plan = {"version": 1, "shots": [{"type": "approach", "target": {"layer": "Haus"},
                                      "duration_s": 6, "from": "front"}]}  # fmt: skip
    result = tools.plan_flight(JOB, plan)
    assert result["ok"] is True, result
    assert result["frames"] == 150
    assert (_job(tools) / "path.json").is_file()
    start, end = result["camera"]["start"], result["camera"]["end"]
    distance = [int(text.split(", ")[1].split(" ")[0]) for text in (start, end)]
    assert distance[0] > distance[1]  # fährt auf das Haus zu
    assert start.split(",")[0] == end.split(",")[0]  # gerade, aus derselben Richtung


def test_rise_is_planned(tools):
    """Aufstieg (T-022) über plan_flight: steigt senkrecht, endet über dem Ziel."""
    plan = {"version": 1, "shots": [{"type": "rise", "target": {"layer": "Haus"},
                                      "duration_s": 8, "end_height": "elevated"}]}  # fmt: skip
    result = tools.plan_flight(JOB, plan)
    assert result["ok"] is True, result
    assert result["frames"] == 200
    path = json.loads((_job(tools) / "path.json").read_text("utf-8"))
    loc = np.array([c["location"] for c in path["camera"]])
    assert np.allclose(loc[:, :2], loc[0, :2])  # nur nach oben, nicht zur Seite
    assert loc[-1, 2] > loc[0, 2] + 5
    assert pitch_deg(path)[-1] == pytest.approx(-20, abs=0.01)
    assert result["camera"]["start"].split(",")[0] == result["camera"]["end"].split(",")[0]


def test_rise_without_end_height_goes_to_bird_view(tools):
    plan = {"version": 1, "shots": [{"type": "rise", "target": {"model": True},
                                      "duration_s": 16}]}  # fmt: skip
    assert tools.plan_flight(JOB, plan)["ok"] is True
    path = json.loads((_job(tools) / "path.json").read_text("utf-8"))
    assert pitch_deg(path)[-1] == pytest.approx(-50, abs=0.01)


def test_camera_is_described_in_words(tools):
    """Der Orbit beginnt im Südwesten des Ziels und fliegt 90° gegen den Uhrzeigersinn: endet
    im Südosten. So kann die KI den Flug mit dem Wunsch vergleichen. 16 s: 90° bleiben ruhig."""
    result = tools.plan_flight(JOB, orbit_plan(duration_s=16))
    assert result["camera"]["start"].startswith("in the southwest")
    assert result["camera"]["end"].startswith("in the southeast")
    assert "m away" in result["camera"]["start"]


@pytest.mark.parametrize(
    ("offset", "word"),
    [((10, 0), "east"), ((0, 10), "north"), ((-7, -7), "southwest"), ((7, -7), "southeast"),
     ((-10, 1), "west"), ((1, 1), "center")],
)  # fmt: skip
def test_compass_words(offset, word):
    assert mcp_server.compass(np.array([*offset, 0.0]), near=2) == word


def test_layers_have_position_and_top(tools):
    """analyze_model zeigt die Lage jeder Ebene: Das Haus steht in der Mitte, der Baum im
    Nordosten; der Boden ist als Boden markiert."""
    layers = {x["layer"]: x for x in mcp_server.layer_overview(load_model(_job(tools)))}
    assert layers["Haus::Wand"]["position"] == "center"
    assert layers["Baum::Krone"]["position"] == "northeast"
    assert layers["Haus::Dach"]["top_m"] == 8.0
    assert layers["Boden"]["ground"] is True
    assert layers["Boden"]["position"] == "spread"  # reicht über das ganze Modell


def _touch(path: Path, age_s: float = 0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"3dm")
    stamp = time.time() - age_s
    os.utime(path, (stamp, stamp))
    return path


def test_find_models_newest_first_and_filtered(tmp_path):
    desktop = tmp_path / "Desktop"
    _touch(desktop / "seepark_alt.3dm", age_s=3600)
    _touch(desktop / "Projekte" / "HTL" / "Seepark_neu.3dm")
    _touch(desktop / "haus.3dm", age_s=60)
    _touch(desktop / "notizen.txt")
    tools = FlugwerkTools(tmp_path / "jobs", model_roots=[desktop, tmp_path / "fehlt"])
    names = [m["name"] for m in tools.find_models()["models"]]
    assert names == ["Seepark_neu.3dm", "haus.3dm", "seepark_alt.3dm"]
    hits = tools.find_models("SEEPARK")["models"]
    assert [m["name"] for m in hits] == ["Seepark_neu.3dm", "seepark_alt.3dm"]
    assert Path(hits[0]["path"]).is_file()


def test_find_models_skips_job_and_hidden_folders_and_depth(tmp_path):
    root = tmp_path / "Documents"
    _touch(root / "jobs" / "20261219_x" / "kopie.3dm")
    _touch(root / ".git" / "versteckt.3dm")
    _touch(root / "Flugwerk-Testwelt" / "T-022-worktree" / ".git")  # Arbeitskopie: Datei .git
    _touch(root / "Flugwerk-Testwelt" / "T-022-worktree" / "samples" / "kopie.3dm")
    _touch(root / "a" / "b" / "c" / "d" / "e" / "f" / "zu_tief.3dm")
    _touch(root / "a" / "b" / "c" / "d" / "e" / "gerade_noch.3dm")
    tools = FlugwerkTools(tmp_path / "jobs", model_roots=[root])
    assert [m["name"] for m in tools.find_models()["models"]] == ["gerade_noch.3dm"]


def test_find_models_without_result_says_what_to_do(tmp_path):
    tools = FlugwerkTools(tmp_path / "jobs", model_roots=[tmp_path])
    result = tools.find_models("gibtsnicht")
    assert result["models"] == [] and "full path" in result["message"]


# --- Richtungen (T-027) ----------------------------------------------------------------


def _first_camera(tools: FlugwerkTools) -> np.ndarray:
    path = json.loads((_job(tools) / "path.json").read_text("utf-8"))
    return np.array(path["camera"][0]["location"])


def test_orbit_from_north_starts_in_the_north(tools):
    result = tools.plan_flight(JOB, orbit_plan(**{"from": "n"}))
    assert result["ok"] is True, result
    assert result["camera"]["start"].startswith("in the north")
    start = _first_camera(tools)
    assert start[1] > 10 and abs(start[0]) < 1


def test_approach_from_a_layer_comes_from_there(tools):
    """„Vom Baum aus auf das Haus zugehen“: Der Baum steht nordöstlich vom Haus."""
    plan = {"version": 1, "shots": [{"type": "approach", "target": {"layer": "Haus"},
                                      "duration_s": 6, "from": {"layer": "Baum"}}]}  # fmt: skip
    result = tools.plan_flight(JOB, plan)
    assert result["camera"]["start"].startswith("in the northeast"), result["camera"]
    start = _first_camera(tools)
    assert start[0] > 5 and start[1] > 3


def test_rise_from_east(tools):
    plan = {"version": 1, "shots": [{"type": "rise", "target": {"layer": "Haus"},
                                      "duration_s": 8, "from": "e"}]}  # fmt: skip
    result = tools.plan_flight(JOB, plan)
    assert result["ok"] is True, result
    assert result["camera"]["start"].startswith("in the east")


@pytest.mark.parametrize(
    ("direction", "message"),
    [
        ({"layer": "Garage"}, 'from: layer "Garage" not found'),
        ({"layer": "Haus::Wand"}, "lies in the middle of the target"),
        ("sued", "compass point (n, ne, e, se, s, sw, w, nw)"),
    ],
)
def test_unusable_direction_is_rejected_in_german(tools, direction, message):
    result = tools.plan_flight(JOB, orbit_plan(**{"from": direction}))
    assert result["ok"] is False
    assert any(message in error for error in result["errors"]), result["errors"]


def test_shot_types_explain_directions(tools):
    info = tools.list_shot_types()
    for shot in info["shot_types"]:
        assert "compass point" in shot["fields"]["from"], shot["type"]
    assert not any("not specify yet" in rule for rule in info["rules"])
