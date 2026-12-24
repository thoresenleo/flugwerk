"""Tests für den Testszenen-Generator (T-002)."""

import numpy as np
import pytest
from scenes import SCENES, write_scene

from flugwerk.prepare import check_mesh_and_layers


@pytest.mark.parametrize("name", sorted(SCENES))
def test_scene_has_same_format_as_prepare(tmp_path, name):
    job_dir = write_scene(name, tmp_path / name)
    layers = check_mesh_and_layers(job_dir / "mesh.npz", job_dir / "layers.json")
    assert layers["source_unit"] == "Meters"
    assert all(layer["triangles"] > 0 for layer in layers["layers"])


def test_haus_mit_baum_layers_and_size(tmp_path):
    layers = check_mesh_and_layers(
        *(write_scene("haus_mit_baum", tmp_path) / f for f in ("mesh.npz", "layers.json"))
    )
    paths = [layer["path"] for layer in layers["layers"]]
    assert paths == ["Boden", "Haus::Wand", "Haus::Dach", "Baum::Stamm", "Baum::Krone"]
    dach = layers["layers"][2]
    assert dach["bbox"] == {"min": [-5, -4, 6], "max": [5, 4, 8]}
    assert layers["bbox"] == {"min": [-20, -20, 0], "max": [20, 20, 8]}


def test_enge_gasse_is_narrow(tmp_path):
    job_dir = write_scene("enge_gasse", tmp_path)
    layers = check_mesh_and_layers(job_dir / "mesh.npz", job_dir / "layers.json")
    by_path = {layer["path"]: layer["bbox"] for layer in layers["layers"]}
    gap = by_path["Zeile_Nord"]["min"][1] - by_path["Zeile_Sued"]["max"][1]
    assert gap == 4
    assert by_path["Brunnen"]["max"][2] == 1.5


def test_box_faces_point_outwards():
    """Normalen der Quader zeigen nach außen (wichtig, falls später jemand rückseitige
    Flächen auswertet)."""
    from scenes import box

    corners, triangles = box((0, 0, 0), (2, 2, 2))
    v = np.array(corners, dtype=float)
    center = v.mean(axis=0)
    for a, b, c in triangles:
        normal = np.cross(v[b] - v[a], v[c] - v[a])
        assert np.dot(normal, (v[a] + v[b] + v[c]) / 3 - center) > 0
