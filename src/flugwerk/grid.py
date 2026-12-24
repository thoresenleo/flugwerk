"""Räumliches Raster für Dreiecke: Welche Dreiecke liegen nahe an einer Strecke? (T-025)

Warum: Die Sichtprüfung schießt je Flug rund tausend Sichtstrahlen von der Kamera zum Ziel.
Jeden Strahl gegen alle 158.000 Dreiecke des Seeparks zu prüfen, dauert zu lange. Wie bei
einem Schachbrett in 3D teilen wir den Raum in Würfel ("Zellen", Standard 2 m) und merken uns
für jede Zelle, welche Dreiecke in ihre Nähe kommen. Ein Strahl fragt dann nur die Zellen ab,
durch die er läuft.

Damit kein Dreieck durchrutscht (Beweis in einem Satz): Wir prüfen die Strecke an Punkten im
Abstand von höchstens einer Zelle. Jeder Punkt der Strecke liegt also höchstens eine halbe
Zelle von einem Prüfpunkt entfernt. Jedes Dreieck ist in allen Zellen eingetragen, die seine
um eine halbe Zelle vergrößerte Box berührt. Trifft die Strecke ein Dreieck, liegt der
nächste Prüfpunkt deshalb in dieser vergrößerten Box, also in einer Zelle, in der das Dreieck
eingetragen ist. Das Raster liefert also eher ein paar Dreiecke zu viel, aber nie zu wenig.

Vorher schneiden wir die Strecke auf die Box des Rasters zu (Etappe-1-Review): Außerhalb gibt
es keine Dreiecke, und eine 5000 km lange Strecke soll nicht 2,7 Mio. Prüfpunkte kosten. Der
Beweis bleibt gültig, weil jeder Treffer innerhalb der Rasterbox liegt.

Grenzen: höchstens MAX_ENTRIES Einträge. Bei sehr großen Dreiecken (1 km Gelände) werden die
Zellen gröber. Hilft das nicht (mehr Dreiecke als Einträge erlaubt), gibt das Raster einfach
alle Dreiecke zurück: langsam, aber richtig.
"""

from __future__ import annotations

import math

import numpy as np

CELL_M = 2.0  # Kantenlänge einer Zelle; kleiner = weniger Kandidaten, aber mehr Einträge
# Höchstens so viele Einträge. Gemessen: Der Aufbau braucht kurzzeitig etwa 50 Byte je Eintrag,
# bei 5 Mio. also rund 250 MB. (Seepark: 2,2 Mio. Einträge bei 2-m-Zellen, 117 MB.)
MAX_ENTRIES = 5_000_000
CHUNK_ENTRIES = 500_000  # Einträge stückweise erzeugen, damit Zwischenwerte klein bleiben
MAX_KEY = 2.0**62  # Zellnummern müssen in eine 64-Bit-Ganzzahl passen


class TriangleGrid:
    """Dreiecke (M, 3, 3) einsortiert in Würfel der Kantenlänge cell_m."""

    def __init__(self, triangles: np.ndarray, cell_m: float = CELL_M) -> None:
        if not cell_m > 0:
            raise ValueError("The cell size must be greater than 0.")
        self.cell = float(cell_m)
        tri = np.asarray(triangles, dtype=np.float64).reshape(-1, 3, 3)
        if not np.isfinite(tri).all():
            raise ValueError("The model contains invalid coordinates (infinity or NaN).")
        self.count = len(tri)
        self.all_triangles = False  # True: kein Raster möglich, jede Abfrage liefert alle
        self.origin = np.zeros(3)
        self.size = np.ones(3, dtype=np.int64)
        self._keys = np.zeros(0, dtype=np.int64)
        self._starts = np.zeros(1, dtype=np.int64)
        self._triangles = np.zeros(0, dtype=np.int32)
        if self.count == 0:
            return
        if self.count > MAX_ENTRIES:  # jedes Dreieck braucht mindestens einen Eintrag
            self.all_triangles = True
            return
        tri_lo, tri_hi = tri.min(axis=1), tri.max(axis=1)
        extent = float((tri_hi.max(axis=0) - tri_lo.min(axis=0)).max())
        while True:
            margin = self.cell / 2
            lo, hi = tri_lo - margin, tri_hi + margin
            origin = lo.min(axis=0)
            # Erst als Kommazahl rechnen: Bei riesigen Boxen liefe eine Ganzzahl über.
            first = np.floor((lo - origin) / self.cell)
            last = np.floor((hi - origin) / self.cell)
            span = last - first + 1  # Zellen je Achse; das Dreieck kommt in nx * ny * nz Zellen
            per_tri = span.prod(axis=1)
            size = last.max(axis=0) + 1
            if per_tri.sum() <= MAX_ENTRIES and size.prod() < MAX_KEY:
                break
            if self.cell > 4 * extent:  # eine Zelle umfasst schon alles: gröber hilft nicht
                self.all_triangles = True
                return
            self.cell *= 2  # riesige Dreiecke (z. B. 1 km Gelände): gröber, sonst Speicher voll
        self.origin = origin
        self.size = size.astype(np.int64)
        # Jetzt sind alle Werte klein genug für Ganzzahlen
        first, span = first.astype(np.int64), span.astype(np.int64)
        per_tri = per_tri.astype(np.int64)
        keys, owners = [], []
        ends = np.cumsum(per_tri)
        start = 0
        while start < self.count:  # Stücke mit höchstens CHUNK_ENTRIES Einträgen
            stop = max(start + 1, int(np.searchsorted(ends, ends[start] - per_tri[start]
                                                      + CHUNK_ENTRIES, side="right")))  # fmt: skip
            k, o = self._entries(np.arange(start, stop), first, span, per_tri)
            keys.append(k)
            owners.append(o)
            start = stop
        all_keys = np.concatenate(keys)
        all_owners = np.concatenate(owners)
        del keys, owners
        order = np.argsort(all_keys, kind="stable")
        all_keys = all_keys[order]
        self._triangles = all_owners[order]
        del order, all_owners
        self._keys, starts = np.unique(all_keys, return_index=True)
        self._starts = np.append(starts, len(all_keys)).astype(np.int64)

    def _entries(
        self, which: np.ndarray, first: np.ndarray, span: np.ndarray, per_tri: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray]:
        """Zellnummern und Dreiecksnummern für die Dreiecke `which`, ohne Python-Schleife."""
        counts = per_tri[which]
        owner = np.repeat(which, counts)
        # Laufnummer innerhalb des Dreiecks -> (dx, dy, dz)
        offset = np.arange(len(owner)) - np.repeat(np.cumsum(counts) - counts, counts)
        sx, sy = span[owner, 0], span[owner, 1]
        cells = first[owner]
        cells[:, 0] += offset % sx
        cells[:, 1] += (offset // sx) % sy
        cells[:, 2] += offset // (sx * sy)
        return self._key(cells), owner.astype(np.int32)

    def _key(self, cells: np.ndarray) -> np.ndarray:
        """Zelle (i, j, k) -> eine Zahl (schneller zu sortieren und zu suchen)."""
        return (cells[:, 2] * self.size[1] + cells[:, 1]) * self.size[0] + cells[:, 0]

    def _clip(self, start: np.ndarray, end: np.ndarray) -> tuple[float, float] | None:
        """Welcher Teil (t von, t bis) der Strecke liegt in der Rasterbox? None: keiner."""
        box_lo = self.origin
        box_hi = self.origin + self.size * self.cell
        t0, t1 = 0.0, 1.0
        step = end - start
        for axis in range(3):
            if step[axis] == 0:  # parallel zu dieser Achse: ganz drin oder ganz draußen
                if not box_lo[axis] <= start[axis] <= box_hi[axis]:
                    return None
                continue
            a = (box_lo[axis] - start[axis]) / step[axis]
            b = (box_hi[axis] - start[axis]) / step[axis]
            t0, t1 = max(t0, min(a, b)), min(t1, max(a, b))
            if t0 > t1:
                return None
        return t0, t1

    def near_segment(self, start: np.ndarray, end: np.ndarray) -> np.ndarray:
        """Nummern aller Dreiecke, die die Strecke start -> end treffen könnten (sortiert)."""
        if self.count == 0:
            return np.zeros(0, dtype=np.int64)
        if self.all_triangles:
            return np.arange(self.count)
        start, end = np.asarray(start, dtype=np.float64), np.asarray(end, dtype=np.float64)
        part = self._clip(start, end)
        if part is None:  # Strecke verfehlt die Rasterbox: dort gibt es keine Dreiecke
            return np.zeros(0, dtype=np.int64)
        start, end = start + part[0] * (end - start), start + part[1] * (end - start)
        steps = max(1, math.ceil(float(np.linalg.norm(end - start)) / self.cell))
        points = start + np.linspace(0.0, 1.0, steps + 1)[:, None] * (end - start)
        cells = np.floor((points - self.origin) / self.cell).astype(np.int64)
        # Randpunkte genau auf der oberen Boxkante gehören zur letzten Zelle
        cells = np.clip(cells, 0, self.size - 1)
        wanted = np.unique(self._key(cells))
        slot = np.searchsorted(self._keys, wanted)
        found = slot < len(self._keys)
        found[found] = self._keys[slot[found]] == wanted[found]  # leere Zellen fehlen in _keys
        slot = slot[found]
        if len(slot) == 0:
            return np.zeros(0, dtype=np.int64)
        lengths = self._starts[slot + 1] - self._starts[slot]
        # alle Einträge der gefundenen Zellen hintereinander
        index = np.repeat(self._starts[slot] - np.cumsum(lengths) + lengths, lengths)
        index += np.arange(lengths.sum())
        return np.unique(self._triangles[index]).astype(np.int64)
