"""Tests für das Raster der Sichtstrahlen (T-025)."""

import numpy as np
import pytest

from flugwerk import grid as grid_module
from flugwerk.checks import ray_parameters, segment_hits
from flugwerk.grid import TriangleGrid


def _random_triangles(rng: np.random.Generator, count: int) -> np.ndarray:
    """Kleine und ein paar große Dreiecke in einem 40-m-Würfel (wie Möbel und Gelände)."""
    centers = rng.uniform(-20, 20, size=(count, 1, 3))
    sizes = np.where(rng.random(count) < 0.1, 15.0, 1.5)[:, None, None]
    return centers + rng.uniform(-1, 1, size=(count, 3, 3)) * sizes


def _hit(start: np.ndarray, end: np.ndarray, tri: np.ndarray) -> np.ndarray:
    t = ray_parameters(start, end - start, tri)
    return np.flatnonzero((t >= 0) & (t <= 1))


@pytest.mark.parametrize("cell", [0.5, 2.0, 7.0])
def test_grid_never_misses_a_hit_triangle(cell):
    """Jedes Dreieck, das die Strecke trifft, ist unter den Kandidaten (auch an Zellgrenzen
    und bei Strecken, die nur eine Ecke einer Zelle streifen)."""
    rng = np.random.default_rng(7)
    tri = _random_triangles(rng, 3000)
    grid = TriangleGrid(tri, cell)
    for _ in range(300):
        start, end = rng.uniform(-30, 30, size=(2, 3))
        near = grid.near_segment(start, end)
        assert set(_hit(start, end, tri).tolist()) <= set(near.tolist())
        assert segment_hits(start, end, tri) == segment_hits(start, end, tri[near])


def test_grid_returns_few_candidates():
    """Der Sinn des Rasters: Eine kurze Strecke bekommt nur einen kleinen Teil der Dreiecke."""
    rng = np.random.default_rng(1)
    grid = TriangleGrid(_random_triangles(rng, 3000), 2.0)
    near = grid.near_segment(np.array([0.0, 0, 0]), np.array([3.0, 0, 0]))
    assert len(near) < 300


def test_axis_parallel_ray_on_cell_boundary():
    """Strecke genau auf einer Zellfläche, beide Enden außerhalb (Fall aus dem Etappe-1-Review).

    Das Dreieck reicht in x von 1 bis 3, vergrößert um eine halbe Zelle von 0 bis 4: Der
    Rasterursprung liegt bei x = 0, die Zellgrenze bei x = 2. Die Strecke läuft genau dort.
    """
    tri = np.array([[[1.0, 0, -2], [3.0, 0, -2], [2.0, 0, 2]]])
    grid = TriangleGrid(tri, 2.0)
    assert grid.origin[0] == 0.0
    start, end = np.array([2.0, -50, 0]), np.array([2.0, 50, 0])
    assert segment_hits(start, end, tri)
    assert list(grid.near_segment(start, end)) == [0]


def test_huge_triangle_does_not_overflow():
    """Ein Dreieck über 8000 km: Seine Box hätte 2^66 Zellen. Früher lief die Ganzzahl über,
    das Raster meldete 0 Einträge und verlor den Treffer (Etappe-1-Review)."""
    side = 8388604.0
    tri = np.array([[[0.0, 0, 0], [side, side, 0], [0, 0, side]]])
    grid = TriangleGrid(tri, 2.0)
    start, end = np.array([0.0, 2, 2]), np.array([4.0, 2, 2])
    assert segment_hits(start, end, tri)
    assert list(grid.near_segment(start, end)) == [0]


def test_far_apart_triangles_keep_cell_numbers_in_range():
    """Zwei kleine Dreiecke 10.000 km auseinander: zu viele Zellen für eine 64-Bit-Zahl.
    Dann werden die Zellen gröber, statt dass sich Zellnummern überschneiden."""
    small = np.array([[0.0, 0, 0], [1, 0, 0], [0, 1, 0]])
    tri = np.stack([small, small + 1e7])
    grid = TriangleGrid(tri, 2.0)
    assert float(np.prod(grid.size.astype(float))) < 2.0**62
    assert list(grid.near_segment(np.array([0.2, 0.2, 1]), np.array([0.2, 0.2, -1]))) == [0]
    far = np.array([0.2, 0.2, 0]) + 1e7
    assert list(grid.near_segment(far + [0, 0, 1], far - [0, 0, 1])) == [1]


def test_too_many_triangles_fall_back_to_all(monkeypatch):
    """Mehr Dreiecke als erlaubte Einträge: Kein Raster passt (jedes Dreieck braucht einen
    Eintrag). Dann liefert jede Abfrage alle Dreiecke: langsam, aber richtig."""
    monkeypatch.setattr(grid_module, "MAX_ENTRIES", 50)
    tri = _random_triangles(np.random.default_rng(3), 100)
    grid = TriangleGrid(tri, 2.0)
    assert grid.all_triangles
    assert list(grid.near_segment(np.zeros(3), np.ones(3))) == list(range(100))


def test_long_segments_are_cut_to_the_grid_box():
    """5400 km lange Strecken: Abgetastet wird nur das Stück in der Rasterbox, sonst wären es
    2,7 Mio. Prüfpunkte (Etappe-1-Review). Ganz daneben: sofort nichts."""
    rng = np.random.default_rng(5)
    tri = _random_triangles(rng, 500)
    grid = TriangleGrid(tri, 2.0)
    calls = []
    original = np.linspace

    def counting_linspace(*args, **kwargs):
        calls.append(args[2])
        return original(*args, **kwargs)

    far = 5.4e6
    miss = grid.near_segment(np.array([-far, 100, 0]), np.array([far, 100, 0]))
    assert len(miss) == 0
    start, end = np.array([-far, 0.3, 0.1]), np.array([far, 0.3, 0.1])
    np.linspace = counting_linspace
    try:
        near = grid.near_segment(start, end)
    finally:
        np.linspace = original
    assert calls and calls[0] < 100  # rund 60 m Rasterbox / 2 m, nicht 2,7 Mio.
    assert set(_hit(start, end, tri).tolist()) <= set(near.tolist())


def test_invalid_coordinates_are_reported():
    tri = np.array([[[0.0, 0, 0], [np.inf, 0, 0], [0, 1, 0]]])
    with pytest.raises(ValueError, match="invalid coordinates"):
        TriangleGrid(tri)


def test_empty_grid_and_segment_outside():
    empty = TriangleGrid(np.zeros((0, 3, 3)))
    assert len(empty.near_segment(np.zeros(3), np.ones(3))) == 0
    grid = TriangleGrid(np.array([[[0.0, 0, 0], [1, 0, 0], [0, 1, 0]]]))
    assert len(grid.near_segment(np.array([50.0, 50, 50]), np.array([60.0, 50, 50]))) == 0
    assert list(grid.near_segment(np.array([0.2, 0.2, 0]), np.array([0.2, 0.2, 0]))) == [0]


def test_huge_triangles_make_cells_coarser(monkeypatch):
    """Ein 1-km-Gelände würde Millionen Zellen füllen: Dann werden die Zellen größer, und
    das Raster findet trotzdem alles."""
    monkeypatch.setattr(grid_module, "MAX_ENTRIES", 10_000)
    ground = np.array([[[-500.0, -500, 0], [500, -500, 0], [0, 500, 0]]])
    grid = TriangleGrid(ground, 2.0)
    assert grid.cell > 2.0
    assert list(grid.near_segment(np.array([0.0, 0, 5]), np.array([0.0, 0, -5]))) == [0]


def test_cell_size_must_be_positive():
    with pytest.raises(ValueError, match="greater than 0"):
        TriangleGrid(np.zeros((1, 3, 3)), 0)
