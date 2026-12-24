"""Tests für die Schnittstelle zwischen Flugplan und Pfadplanung."""

import json
from pathlib import Path

import pytest

from flugwerk.schema import FlightPlanError, export_json_schema, validate_flight_plan

ROOT = Path(__file__).resolve().parents[1]


def plan_with(**shot: object) -> str:
    return json.dumps(
        {
            "version": 1,
            "shots": [{"type": "orbit", "target": {"model": True}, "duration_s": 3, **shot}],
        }
    )


def test_dokumentierter_plan_und_export() -> None:
    example = (ROOT / "docs" / "FLUGPLAN.md").read_text(encoding="utf-8").split("```json\n")[1]
    plan = validate_flight_plan(example.split("```")[0], layer_paths=["House::Roof", "WaitingArea"])
    assert [shot.type for shot in plan.shots] == ["orbit", "approach", "rise"]
    assert plan.model_dump(by_alias=True)["shots"][1]["from"] == "s"
    assert (ROOT / "docs" / "flugplan.schema.json").read_text(
        encoding="utf-8"
    ) == export_json_schema()


def test_defaults_and_parent_layer() -> None:
    plan = validate_flight_plan(plan_with(target={"layer": " HAUS "}), layer_paths=["Haus::Dach"])
    assert plan.output.resolution == (1920, 1080)
    assert plan.style.look == "realistic"
    assert plan.shots[0].model_dump()["turn_deg"] is None  # ruhiger Standard: 5 °/s (T-055)


@pytest.mark.parametrize(
    ("shot", "message"),
    [
        ({"target": {"layer": "Fehlt"}}, 'layer "Fehlt" not found.*Haus::Dach'),
        ({"duration_s": 0}, "Scene 1: duration_s: Must be greater"),
        ({"type": "jump"}, "Unknown shot type"),
        ({"target": {"model": 1}}, "give exactly one valid target"),
        ({"target": {"model": True, "point": [0, 0, 0]}}, "give exactly one valid target"),
        ({"duration_s": 121}, "total duration"),
        ({"unknown": True}, "Unknown field"),
    ],
)
def test_invalid_plan(shot: dict, message: str) -> None:
    with pytest.raises(FlightPlanError, match=message):
        validate_flight_plan(plan_with(**shot), layer_paths=["Haus::Dach"])


def test_boolean_is_not_a_version() -> None:
    with pytest.raises(FlightPlanError, match="version: Whole number expected"):
        validate_flight_plan(plan_with().replace('"version": 1', '"version": true'))


@pytest.mark.parametrize(
    ("resolution", "message"),
    [
        ([318, 180], r"output\.resolution\.0: Must be at least 320"),
        ([3842, 2160], r"output\.resolution\.0: Must be at most 3840"),
        ([320, 178], r"output\.resolution\.1: Must be at least 180"),
        ([3840, 2162], r"output\.resolution\.1: Must be at most 2160"),
        ([641, 360], r"output\.resolution\.0: Must be divisible by 2"),
        ([640, 361], r"output\.resolution\.1: Must be divisible by 2"),
    ],
)
def test_invalid_resolution(resolution: list[int], message: str) -> None:
    data = json.loads(plan_with())
    data["output"] = {"resolution": resolution}
    with pytest.raises(FlightPlanError, match=message):
        validate_flight_plan(json.dumps(data))


@pytest.mark.parametrize("resolution", [(320, 180), (3840, 2160)])
def test_resolution_limits(resolution: tuple[int, int]) -> None:
    data = json.loads(plan_with())
    data["output"] = {"resolution": resolution}
    assert validate_flight_plan(json.dumps(data)).output.resolution == resolution


def test_selection_errors_in_german() -> None:
    data = json.loads(plan_with(type="approach", **{"from": "back"}))
    data["output"] = {"fps": 60}
    with pytest.raises(FlightPlanError) as error:
        validate_flight_plan(json.dumps(data))
    assert "output.fps: Allowed values: 24, 25 or 30." in error.value.errors
    assert (
        "Scene 1: from: allowed are front, side, auto, a compass point "
        '(n, ne, e, se, s, sw, w, nw) or a layer as {"layer": "name"}.'
    ) in error.value.errors


def test_empty_shots_message() -> None:
    with pytest.raises(FlightPlanError, match="shots: At least one entry required"):
        validate_flight_plan('{"version": 1, "shots": []}')
