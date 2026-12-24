"""Testszenen ohne Blender (T-002): schreiben mesh.npz + layers.json direkt.

Damit lassen sich Pfadplaner und Prüfungen in Sekunden testen. Das Format ist genau das von
prepare_scene.py (docs/ARCHITEKTUR.md); ein Test prüft es mit check_mesh_and_layers().

Die drei Szenen (Meter, Z oben):
- "haus_mit_baum":  Boden 40 x 40, Haus 10 x 8 x 6 mit Satteldach (First 8 m), Baum daneben.
                    Normalfall: Orbit um das Haus muss ohne Korrektur gehen.
- "enge_gasse":     zwei Häuserzeilen (12 m hoch) mit 4 m breiter Gasse, darin ein Brunnen.
                    Ein Orbit um den Brunnen würde durch die Häuser fliegen: Die Prüfung muss
                    korrigieren oder klar ablehnen, nie still durchfliegen.
- "offenes_feld":   großer Boden 200 x 200 mit einer kleinen Skulptur (2 x 2 x 4) in der Mitte.
                    Kleines Ziel, viel Platz.

Benutzung:
    from scenes import write_scene
    job_dir = write_scene("haus_mit_baum", tmp_path / "haus")
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

Point = tuple[float, float, float]


def box(lo: Point, hi: Point) -> tuple[list[Point], list[tuple[int, int, int]]]:
    """Quader als 8 Ecken und 12 Dreiecke (nach außen gerichtet)."""
    (x0, y0, z0), (x1, y1, z1) = lo, hi
    corners = [
        (x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
        (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1),
    ]  # fmt: skip
    quads = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    triangles = []
    for a, b, c, d in quads:
        triangles += [(a, b, c), (a, c, d)]
    return corners, triangles


def plate(x0: float, y0: float, x1: float, y1: float, z: float):
    """Waagrechte Fläche (2 Dreiecke), z. B. ein Boden."""
    return [(x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z)], [(0, 1, 2), (0, 2, 3)]


def quad(a: Point, b: Point, c: Point, d: Point):
    """Beliebiges Viereck (2 Dreiecke), z. B. eine einzelne Wand."""
    return [a, b, c, d], [(0, 1, 2), (0, 2, 3)]


def cube_sides(lo: Point, hi: Point) -> list[tuple[str, tuple]]:
    """Quader, dessen sechs Seiten auf sechs Ebenen liegen (Seite_xmin, Seite_xmax, ...).
    Jede Seite allein ist offen, zusammen sind sie dicht."""
    corners, triangles = box(lo, hi)
    names = ["Seite_unten", "Seite_oben", "Seite_ymin", "Seite_xmax", "Seite_ymax", "Seite_xmin"]
    parts = []
    for k, name in enumerate(names):
        used = triangles[2 * k : 2 * k + 2]
        points = sorted({i for t in used for i in t})
        parts.append((name, ([corners[i] for i in points],
                             [tuple(points.index(i) for i in t) for t in used])))  # fmt: skip
    return parts


def gable_roof(x0: float, y0: float, x1: float, y1: float, eaves: float, ridge: float):
    """Satteldach über dem Rechteck, First parallel zu x."""
    ym = (y0 + y1) / 2
    corners = [
        (x0, y0, eaves), (x1, y0, eaves), (x1, y1, eaves), (x0, y1, eaves),
        (x0, ym, ridge), (x1, ym, ridge),
    ]  # fmt: skip
    triangles = [(0, 1, 5), (0, 5, 4), (2, 3, 4), (2, 4, 5), (0, 4, 3), (1, 2, 5)]
    return corners, triangles


# Szene = Liste von (Ebenenpfad, Teil). Mehrere Teile dürfen auf derselben Ebene liegen.
SCENES: dict[str, list[tuple[str, tuple]]] = {
    "haus_mit_baum": [
        ("Boden", plate(-20, -20, 20, 20, 0)),
        ("Haus::Wand", box((-5, -4, 0), (5, 4, 6))),
        ("Haus::Dach", gable_roof(-5, -4, 5, 4, 6, 8)),
        ("Baum::Stamm", box((9.7, 5.7, 0), (10.3, 6.3, 3))),
        ("Baum::Krone", box((8.5, 4.5, 3), (11.5, 7.5, 7))),
    ],
    "enge_gasse": [
        ("Boden", plate(-30, -20, 30, 20, 0)),
        ("Zeile_Nord", box((-25, 2, 0), (25, 14, 12))),
        ("Zeile_Sued", box((-25, -14, 0), (25, -2, 12))),
        ("Brunnen", box((-0.6, -0.6, 0), (0.6, 0.6, 1.5))),
    ],
    "offenes_feld": [
        ("Boden", plate(-100, -100, 100, 100, 0)),
        ("Skulptur", box((-1, -1, 0), (1, 1, 4))),
    ],
    # Fehlerfall: Die Skulptur steckt in einem geschlossenen Betonblock (z. B. falsche Ebene
    # ausgeblendet vergessen). Ein Orbit läge ganz im Block, weit weg von jeder Fläche.
    "skulptur_im_block": [
        ("Boden", plate(-60, -60, 60, 60, 0)),
        ("Beton", box((-40, -40, 0), (40, 40, 20))),
        ("Skulptur", box((-1, -1, 0), (1, 1, 4))),
    ],
    # Codex-Fund M1: derselbe Fehler, aber jede Seite des Blocks liegt auf einer eigenen Ebene.
    "skulptur_im_wuerfel": [
        ("Boden", plate(-60, -60, 60, 60, -0.5)),
        *cube_sides((-20, -20, 0), (20, 20, 20)),
        ("Skulptur", box((-1, -1, 0), (1, 1, 4))),
    ],
}


def write_scene(name: str, job_dir: Path) -> Path:
    """Schreibt job_dir/mesh.npz und job_dir/layers.json für eine Szene. Gibt job_dir zurück."""
    return write_parts(SCENES[name], job_dir)


def write_parts(parts: list[tuple[str, tuple]], job_dir: Path) -> Path:
    """Wie write_scene, aber für eine eigene Liste von (Ebenenpfad, Teil)."""
    layer_paths: list[str] = []
    for path, _part in parts:
        if path not in layer_paths:
            layer_paths.append(path)

    vertices: list[Point] = []
    faces: list[tuple[int, int, int]] = []
    face_layer: list[int] = []
    for path, (corners, triangles) in parts:
        offset = len(vertices)
        vertices += corners
        faces += [(a + offset, b + offset, c + offset) for a, b, c in triangles]
        face_layer += [layer_paths.index(path)] * len(triangles)

    v = np.array(vertices, dtype=np.float32)
    f = np.array(faces, dtype=np.int32)
    fl = np.array(face_layer, dtype=np.int32)

    def bbox(points: np.ndarray) -> dict:
        return {
            "min": [round(float(x), 4) for x in points.min(axis=0)],
            "max": [round(float(x), 4) for x in points.max(axis=0)],
        }

    layers = []
    for index, path in enumerate(layer_paths):
        corners = v[f[fl == index].ravel()]
        layers.append(
            {
                "name": path.split("::")[-1],
                "path": path,
                "triangles": int((fl == index).sum()),
                "bbox": bbox(corners),
            }
        )
    data = {
        "format": 1,
        "source_unit": "Meters",
        "scale_to_m": 1.0,
        "bbox": bbox(v[f.ravel()]),
        "layers": layers,
    }
    job_dir.mkdir(parents=True, exist_ok=True)
    np.savez(job_dir / "mesh.npz", vertices=v, faces=f, face_layer=fl)
    (job_dir / "layers.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    return job_dir
