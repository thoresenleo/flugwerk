"""Flugplan v1 vor der Pfadberechnung prüfen (T-020)."""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

from flugwerk.path import DETAIL_FOCAL_RANGE_MM, FOCAL_RANGE_MM

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
PositiveNumber = Annotated[float, Field(gt=0)]
PixelWidth = Annotated[int, Field(ge=320, le=3840, multiple_of=2)]
PixelHeight = Annotated[int, Field(ge=180, le=2160, multiple_of=2)]

MIN_DURATION_S = 3
MAX_DURATION_S = 120


class FlightPlanError(ValueError):
    """Der Flugplan ist ungültig. Die Meldungen sind für Nutzer auf Deutsch."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__("\n".join(errors))


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False, loc_by_alias=True)


def _require_int(value: object) -> object:
    if type(value) is not int:
        raise ValueError("Whole number expected.")
    return value


def _require_true(value: object) -> object:
    if value is not True:
        raise ValueError("For the whole model, model must be true.")
    return value


class Output(StrictModel):
    # Video-Stufe (T-053): standard = Eevee (Minuten), final = Cycles auf der Grafikkarte
    # (Stunden). "preview" ist der alte Name für standard und wird weiter angenommen.
    quality: Literal["draft", "standard", "final", "preview"] = "standard"
    resolution: tuple[PixelWidth, PixelHeight] = (1920, 1080)
    fps: Annotated[Literal[24, 25, 30], BeforeValidator(_require_int)] = 25


class Style(StrictModel):
    preset: Literal["calm", "dynamic"] = "calm"
    focal_length_mm: Annotated[float, Field(ge=FOCAL_RANGE_MM[0], le=FOCAL_RANGE_MM[1])] = 28
    look: Literal["realistic", "white_model", "materials"] = "realistic"  # E-022


class LayerTarget(StrictModel):
    layer: Text


class ObjectTarget(StrictModel):
    object: Text


class PointTarget(StrictModel):
    point: tuple[float, float, float]


class ModelTarget(StrictModel):
    model: Annotated[Literal[True], BeforeValidator(_require_true)]


Target = LayerTarget | ObjectTarget | PointTarget | ModelTarget


# Richtung (T-027): Himmelsrichtung, aus der die Kamera kommt (+Y = Norden), oder eine Ebene
# („vom Steg aus“). Siehe flugwerk.directions.
Compass = Literal["n", "ne", "e", "se", "s", "sw", "w", "nw"]


class LayerDirection(StrictModel):
    layer: Text


Direction = Compass | LayerDirection


class Shot(StrictModel):
    target: Target
    duration_s: PositiveNumber
    # So lange steht die Kamera am Ende still (in duration_s enthalten), z. B. 2 s beim
    # Schlussbild (VIDEO-REGELN, T-055). Höchstens die halbe Dauer.
    hold_s: Annotated[float, Field(ge=0)] = 0

    @model_validator(mode="after")
    def check_hold(self) -> Self:
        if self.hold_s > self.duration_s / 2:
            raise ValueError(
                f"hold_s may be at most half the duration ({self.duration_s / 2:g} s)."
            )
        return self


class OrbitShot(Shot):
    type: Literal["orbit"]
    # Ohne Angabe: ruhige 5 °/s (T-055). Zu schnelle Wünsche begrenzt Flugwerk auf 8 °/s.
    turn_deg: Annotated[float, Field(gt=0, le=360)] | None = None
    direction: Literal["cw", "ccw"] | None = None
    height: Literal["eye", "elevated", "bird"] | None = None
    from_side: Direction | None = Field(default=None, alias="from")  # Startrichtung


class ApproachShot(Shot):
    type: Literal["approach"]
    from_side: Literal["front", "side", "auto"] | Direction | None = Field(
        default=None, alias="from"
    )
    end_distance_m: PositiveNumber | None = None


class RiseShot(Shot):
    type: Literal["rise"]
    end_height: Literal["elevated", "bird"] | None = None
    from_side: Direction | None = Field(default=None, alias="from")  # Startseite


class SlideShot(Shot):
    """Seitliche Fahrt quer zur Blickrichtung (T-055)."""

    type: Literal["slide"]
    from_side: Direction | None = Field(default=None, alias="from")  # wo die Kamera steht
    height: Literal["eye", "elevated"] | None = None  # Standard: eye
    direction: Literal["left", "right"] | None = None  # Standard: right (aus Kamerasicht)


class DetailShot(Shot):
    """Detail mit langer Brennweite, ganz langsam (T-055)."""

    type: Literal["detail"]
    from_side: Direction | None = Field(default=None, alias="from")
    height: Literal["eye", "elevated"] | None = None  # Standard: eye
    move: Literal["push", "slide"] | None = None  # Standard: push (langsam vorwärts)
    focal_length_mm: Annotated[
        float, Field(ge=DETAIL_FOCAL_RANGE_MM[0], le=DETAIL_FOCAL_RANGE_MM[1])
    ] = 70


SHOT_TYPES = ("orbit", "approach", "rise", "slide", "detail")
ShotType = Annotated[
    OrbitShot | ApproachShot | RiseShot | SlideShot | DetailShot, Field(discriminator="type")
]


class FlightPlan(StrictModel):
    version: Annotated[Literal[1], BeforeValidator(_require_int)]
    name: Text | None = None
    output: Output = Field(default_factory=Output)
    style: Style = Field(default_factory=Style)
    shots: Annotated[list[ShotType], Field(min_length=1, max_length=10)]
    transition: Literal["smooth", "cut"] = "smooth"

    @model_validator(mode="after")
    def check_total_duration(self) -> Self:
        duration = sum(shot.duration_s for shot in self.shots)
        if not MIN_DURATION_S <= duration <= MAX_DURATION_S:
            raise ValueError(
                f"The total duration must be between {MIN_DURATION_S} and {MAX_DURATION_S} s. "
                f"Given: {duration:g} s."
            )
        return self


def validate_flight_plan(source: str | bytes, *, layer_paths: Iterable[str] = ()) -> FlightPlan:
    """Liest JSON. Ebenenziele werden gegen die vollen Pfade aus layers.json geprüft."""
    try:
        plan = FlightPlan.model_validate_json(source)
    except ValidationError as exc:
        raise FlightPlanError(
            list(dict.fromkeys(_error_message(error) for error in exc.errors()))
        ) from exc

    paths = sorted(set(layer_paths), key=str.casefold)
    keys = [path.casefold() for path in paths]
    errors = []
    for index, shot in enumerate(plan.shots, start=1):
        for field, ref in (("", shot.target), ("from: ", shot.from_side)):
            if not isinstance(ref, LayerTarget | LayerDirection):
                continue
            layer = ref.layer
            key = layer.casefold()
            if not any(
                path == key or path.rsplit("::", 1)[-1] == key or path.startswith(key + "::")
                for path in keys
            ):
                options = ", ".join(paths) if paths else "no layers available"
                errors.append(
                    f'Scene {index}: {field}layer "{layer}" not found. Available: {options}.'
                )
    if errors:
        raise FlightPlanError(errors)
    return plan


def _error_message(error: dict) -> str:
    location = list(error["loc"])
    kind = error["type"]
    context = error.get("ctx", {})
    prefix = ""
    if location[:1] == ["shots"] and len(location) >= 2:
        prefix = f"Scene {location[1] + 1}: "
        location = location[2:]
        if location[:1] and location[0] in SHOT_TYPES:
            error = {**error, "_approach": location[0] == "approach"}
            location.pop(0)
    if kind == "union_tag_invalid":
        return f"{prefix}Unknown shot type. Allowed: {', '.join(SHOT_TYPES)}."
    if kind == "union_tag_not_found":
        return f"{prefix}Shot type missing. Please give type ({', '.join(SHOT_TYPES)})."
    if location[:1] == ["from"]:
        extra = "front, side, auto, " if error.get("_approach") else ""
        return (
            f"{prefix}from: allowed are {extra}a compass point (n, ne, e, se, s, sw, w, nw) "
            'or a layer as {"layer": "name"}.'
        )
    if location[:1] == ["target"] and (kind != "missing" or len(location) > 1):
        return (
            f"{prefix}target: give exactly one valid target "
            "(layer: text, object: text, point: three numbers or model: true)."
        )
    field = ".".join(map(str, location))
    label = prefix + (f"{field}: " if field else "")
    if kind == "value_error":
        return label + str(context["error"])
    if kind == "literal_error":
        expected = context["expected"]
        return f"{label}Allowed values: {expected}."
    if kind == "too_short":
        minimum = context["min_length"]
        required = "one entry" if minimum == 1 else f"{minimum} entries"
        return f"{label}At least {required} required."
    messages = {
        "missing": "Required field is missing.",
        "extra_forbidden": "Unknown field.",
        "greater_than": f"Must be greater than {context.get('gt')}.",
        "greater_than_equal": f"Must be at least {context.get('ge')}.",
        "less_than_equal": f"Must be at most {context.get('le')}.",
        "multiple_of": f"Must be divisible by {context.get('multiple_of')}.",
        "too_long": f"At most {context.get('max_length')} entries allowed.",
        "string_too_short": "Text must not be empty.",
        "string_type": "Text expected.",
        "int_type": "Whole number expected.",
        "finite_number": "Finite number expected.",
        "float_type": "Number expected.",
        "model_type": "JSON object expected.",
        "list_type": "List expected.",
        "tuple_type": "List expected.",
        "json_invalid": "Invalid JSON.",
    }
    return label + messages.get(kind, "Invalid value.")


def export_json_schema() -> str:
    """Erzeugt das veröffentlichte JSON-Schema für Struktur und Wertebereiche."""
    schema = FlightPlan.model_json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["description"] = (
        "Flight plan v1. Total duration 3 to 120 seconds and layer names "
        "are additionally checked by the Flugwerk core."
    )
    return json.dumps(schema, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


if __name__ == "__main__":
    print(export_json_schema(), end="")
