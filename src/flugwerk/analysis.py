"""Modell auswerten: Dreiecksnetz laden und das Blickziel finden.

Beispiel:
    model = load_model(Path("jobs/.../"))
    target = find_target(model, "Haus")     # Ebene "Haus" samt Unterebenen
    target = find_target(model, None)       # ganzes Modell (ohne großen flachen Boden)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from flugwerk.prepare import (
    LAYERS_JSON,
    MESH_NPZ,
    PrepareError,
    check_mesh_and_layers,
    local_origin,
)

# Ein Boden ist flach (Höhe < 2 % seiner Breite) und fast so groß wie das ganze Modell.
GROUND_FLATNESS = 0.02
GROUND_COVERAGE = 0.8


class AnalysisError(RuntimeError):
    """Das Modell oder das Ziel passt nicht. Die Meldung ist auf Deutsch."""


@dataclass
class Model:
    vertices: np.ndarray  # (N, 3) float64, Meter
    faces: np.ndarray  # (M, 3) int
    face_layer: np.ndarray  # (M,) Index in layers
    layers: list[dict]  # aus layers.json
    lo: np.ndarray
    hi: np.ndarray
    # Lokaler Nullpunkt in Rhino-Koordinaten (Meter, T-026). Alle Koordinaten oben sind lokal.
    local_origin_m: np.ndarray = field(default_factory=lambda: np.zeros(3))
    # Zwischenergebnisse, die sich nur einmal je Modell zu rechnen lohnen (z. B. geschlossene
    # Hüllen für die Prüfungen). Gehört nicht zum Inhalt des Modells.
    cache: dict = field(default_factory=dict, repr=False, compare=False)

    @property
    def triangles(self) -> np.ndarray:
        """Eckpunkte je Dreieck, Form (M, 3, 3)."""
        return self.vertices[self.faces]


@dataclass
class Target:
    name: str  # für Meldungen, z. B. "Haus" oder "ganzes Modell"
    layer_indices: list[int]
    lo: np.ndarray
    hi: np.ndarray

    @property
    def center(self) -> np.ndarray:
        return (self.lo + self.hi) / 2

    @property
    def size(self) -> np.ndarray:
        return self.hi - self.lo


def load_model(job_dir: Path) -> Model:
    job_dir = Path(job_dir)
    try:
        layers = check_mesh_and_layers(job_dir / MESH_NPZ, job_dir / LAYERS_JSON)
    except PrepareError as exc:
        raise AnalysisError(f"{exc} Prepare the model first (prepare).") from exc
    with np.load(job_dir / MESH_NPZ, allow_pickle=False) as data:
        vertices = data["vertices"].astype(np.float64)
        faces = data["faces"].astype(np.int64)
        face_layer = data["face_layer"].astype(np.int64)
    used = vertices[faces.ravel()]
    return Model(
        vertices, faces, face_layer, layers["layers"], used.min(0), used.max(0),
        local_origin_m=np.array(local_origin(layers), dtype=np.float64),
    )  # fmt: skip


def ground_layers(model: Model) -> list[int]:
    """Ebenen, die wie ein Boden aussehen: flach und fast so groß wie das Modell."""
    extent = (model.hi - model.lo)[:2]
    result = []
    for index, layer in enumerate(model.layers):
        lo, hi = np.array(layer["bbox"]["min"]), np.array(layer["bbox"]["max"])
        width = max(hi[0] - lo[0], hi[1] - lo[1])
        flat = (hi[2] - lo[2]) <= GROUND_FLATNESS * width
        covers = ((hi - lo)[:2] >= GROUND_COVERAGE * extent).all()
        if flat and covers and width > 0:
            result.append(index)
    return result


def ground_footprint(model: Model) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """Grundriss des Bodens (Gelände, Platte): kleinste und größte Ecke aller Boden-Ebenen
    und die Bodendreiecke von oben gesehen (Form (n, 3, 2), nur x und y).

    Die Ecken reichen für eine schnelle Vorauswahl. Die Dreiecke braucht es für Gelände, das
    kein Rechteck ist (L-Form): Dort liegt in der Ecke der umschließenden Box kein Boden
    (Etappe-2-Review, Befund 3). Senkrechte Dreiecke (Plattenrand) fallen weg.

    None, wenn das Modell keinen Boden hat. Dann schwebt es vor dem Hintergrund, und es gibt
    keinen Geländerand, über den man schauen könnte (T-027).
    """
    ground = ground_layers(model)
    if not ground:
        return None
    lows = np.array([model.layers[i]["bbox"]["min"] for i in ground], dtype=float)
    highs = np.array([model.layers[i]["bbox"]["max"] for i in ground], dtype=float)
    flat = model.vertices[model.faces[np.isin(model.face_layer, ground)]][:, :, :2]
    edge1, edge2 = flat[:, 1] - flat[:, 0], flat[:, 2] - flat[:, 0]
    area = np.abs(edge1[:, 0] * edge2[:, 1] - edge1[:, 1] * edge2[:, 0])
    return lows.min(axis=0), highs.max(axis=0), flat[area > 1e-9]


def find_target(model: Model, ziel: str | None) -> Target:
    """Das Blickziel: alle Ebenen, deren Name oder Pfad ziel heißt (samt Unterebenen).

    Ohne ziel: das ganze Modell, aber ohne Ebenen, die wie ein großer flacher Boden aussehen
    (sonst würde der Orbit um die Bodenplatte statt um das Gebäude fliegen).
    """
    if ziel is None or not ziel.strip():
        ground = set(ground_layers(model))
        indices = [i for i in range(len(model.layers)) if i not in ground] or list(
            range(len(model.layers))
        )
        name = "whole model"
    else:
        key = ziel.strip().casefold()
        paths = [layer["path"].casefold() for layer in model.layers]
        found = {  # Treffer nach Name ("Fenster") oder ganzem Pfad ("Haus::Fenster")
            path
            for path, layer in zip(paths, model.layers, strict=True)
            if key in (layer["name"].casefold(), path)
        }
        parents = found | {key}  # dazu alle Unterebenen ("Haus::Fenster::Rahmen")
        indices = [
            i
            for i, path in enumerate(paths)
            if path in found or any(path.startswith(parent + "::") for parent in parents)
        ]
        if not indices:
            names = ", ".join(layer["path"] for layer in model.layers)
            raise AnalysisError(f"Layer '{ziel}' not found. Available layers: {names}")
        name = ziel.strip()
    mask = np.isin(model.face_layer, indices)
    corners = model.vertices[model.faces[mask].ravel()]
    return Target(name, indices, corners.min(0), corners.max(0))
