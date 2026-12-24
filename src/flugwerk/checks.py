"""Prüfungen und Auto-Korrektur (T-012), gerechnet auf dem Dreiecksnetz mesh.npz.

Was geprüft wird (Qualitätsregeln des Projekts):
- Mindestabstand: Die Kamera bleibt überall mindestens 1,5 m von jeder Fläche weg, auch
  zwischen zwei Bildern. Und sie steckt nie in einem geschlossenen Körper (z. B. mitten in
  einem Betonblock, wo jede Wand weit weg ist). Wird das verletzt und lässt sich nicht
  korrigieren, wird der Flug abgelehnt. Nie still durch eine Wand fliegen.
- Sichtbarkeit: Das Ziel ist in mindestens 70 % der Bilder nicht verdeckt (sonst Warnung).
  Ist es in keinem Bild zu sehen, wird abgelehnt: Ein Video ohne Ziel hilft niemandem.
- Bildausschnitt: Das Ziel ragt nicht über den Bildrand (sonst Warnung).
- Drehtempo: höchstens 20 °/s.
- Neigung: nicht steiler als 80° nach oben oder unten (sonst kippt das Bild optisch).

Auto-Korrektur (höchstens 3 Runden): Ist die Kamera zu nah, probieren wir
"nach außen schieben" (größerer Radius) und "anheben" (über die Hindernisse) und nehmen,
was besser ist. Ist das Ziel zu oft verdeckt, schaut die Kamera steiler von oben.

Ergebnis: warnings.json im Auftragsordner, Meldungen auf Deutsch.
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

import numpy as np

from flugwerk.analysis import Model, Target, ground_footprint
from flugwerk.camera import box_corners, path_optics, project
from flugwerk.directions import compass_word
from flugwerk.grid import TriangleGrid
from flugwerk.path import locations_and_targets, pitch_deg, turn_rates_deg_s
from flugwerk.shots import (
    CALM_TURN_DEG_S,
    EYE_HEIGHT_M,
    EYE_LEVEL_MAX_M,
    EYE_SPEED_MAX_M_S,
    MAX_TURN_DEG_S,
    TURN_WARN_DEG_S,
    Approach,
    ApproachSettings,
    Detail,
    DetailSettings,
    Orbit,
    OrbitSettings,
    Rise,
    RiseSettings,
    Slide,
    SlideSettings,
    default_side,
    detail_aim_height,
    detail_target,
    look_point,
    plan_approach,
    plan_detail,
    plan_orbit,
    plan_rise,
    plan_slide,
)

MIN_DISTANCE_M = 1.5
MIN_VISIBLE_FRACTION = 0.7
MAX_PITCH_DEG = 80.0
MAX_ROUNDS = 3
VISIBILITY_FRAMES = 50  # so viele Bilder (gleichmäßig verteilt) für die Sichtprüfung
VISIBILITY_SAMPLES = 16  # so viele Punkte auf der Oberfläche des Ziels
# Liegt weniger als ein Zehntel der Zielfläche frei, warnen (kaum_frei). Ein Zehntel: Im Seepark
# liegen bei "Wände" nur 8 % frei (Deckenplatten stecken in den Nachbarhäusern); der Hinweis ist
# dort richtig. Bei allen anderen Ebenen sind es mindestens 44 % (Fenster).
MIN_EXPOSED_SHARE = 0.1
# Aus so vielen Kandidaten werden die Punkte gewählt; Kandidaten, die in einem anderen
# geschlossenen Körper stecken, fallen weg (siehe target_samples).
SAMPLE_CANDIDATES = 256
CORRECTION_PITCH_DEG = 75.0  # beim Anheben höchstens so steil schauen
# Fenster, Rahmen und Fassadenplatten liegen oft auf eigenen Ebenen direkt auf der Wand. Was ganz
# in der Box des Ziels liegt und höchstens so weit vor dem Ziel, verdeckt es deshalb nicht.
SURFACE_TOLERANCE_M = 0.3
REFINE_STEP_M = 0.05  # zwischen zwei Bildern bis auf 5 cm genau nachprüfen (Fehler ≤ 2,5 cm)
# Drei schräge Richtungen für den Innen-Test (nicht achsparallel, damit ein Strahl nicht
# genau eine Kante zweier Dreiecke trifft und doppelt zählt).
INSIDE_RAYS = np.array([[0.31, 0.27, 0.91], [-0.53, 0.61, -0.59], [0.72, -0.66, 0.21]])
INSIDE_RAYS = INSIDE_RAYS / np.linalg.norm(INSIDE_RAYS, axis=1, keepdims=True)
WELD_M = 1e-3  # Rastergröße zum Zusammenlegen gleicher Eckpunkte (siehe weld_points)
WARNINGS_JSON = "warnings.json"
# Strengere Werte aus docs/VIDEO-REGELN.md (T-054) stehen in shots.py (CALM_TURN_DEG_S,
# TURN_WARN_DEG_S, EYE_SPEED_MAX_M_S, EYE_LEVEL_MAX_M): Die Planer halten sie von selbst ein
# (T-055), die Prüfung warnt, wenn ein Flug sie trotzdem verletzt. MAX_TURN_DEG_S (20 °/s)
# bleibt die harte Grenze des Projekts mit eigener Meldung.


class CheckError(RuntimeError):
    """Der Flug wurde abgelehnt. Die Meldung ist auf Deutsch und sagt, was zu tun ist."""


@dataclass
class Problem:
    code: str  # zu_nah, im_koerper, unsichtbar, verdeckt, sicht_unsicher, kaum_frei, angeschnitten,
    # zu_schnell, drehen_unruhig, augenhoehe_schnell, zu_steil; Bild-TÜV (image_check.py):
    # flau, ausgebrannt, flimmern, helligkeit_springt
    message: str  # deutsch, für Menschen
    blocking: bool  # True: so wird nicht gerendert


@dataclass
class CheckReport:
    min_distance_m: float
    too_close_frames: list[int]
    visible_fraction: float
    max_turn_deg_s: float
    max_pitch_deg: float
    problems: list[Problem] = field(default_factory=list)
    distance_limit_m: float = MIN_DISTANCE_M  # gemessen wurde bis 2 * diesem Wert
    # Sichtbarkeit, wenn auch Fenster/Platten direkt auf dem Ziel als Hindernis zählen
    strict_visible_fraction: float | None = None

    @property
    def ok(self) -> bool:
        """Darf gerendert werden? (Warnungen sind erlaubt, blockierende Probleme nicht.)"""
        return not any(p.blocking for p in self.problems)


# ---------------------------------------------------------------------------
# Geometrie: Abstand Punkt–Dreieck und Strahl–Dreieck (mit numpy, ohne Blender)
# ---------------------------------------------------------------------------


def point_triangle_distance(p: np.ndarray, tri: np.ndarray) -> np.ndarray:
    """Abstand eines Punkts p (3,) zu vielen Dreiecken tri (M, 3, 3).

    Liegt die senkrechte Projektion des Punkts im Dreieck, ist es der Abstand zur Ebene;
    sonst der Abstand zur nächsten Kante.
    """
    a, b, c = tri[:, 0], tri[:, 1], tri[:, 2]
    n = np.cross(b - a, c - a)
    area = np.linalg.norm(n, axis=1)
    unit = n / np.where(area > 1e-12, area, 1.0)[:, None]
    plane = np.abs(((p - a) * unit).sum(axis=1))
    # Liegt die Projektion innerhalb? Dann zeigen alle drei Kanten-Kreuzprodukte wie n.
    inside = area > 1e-12
    for u, v in ((a, b), (b, c), (c, a)):
        inside &= (np.cross(v - u, p - u) * n).sum(axis=1) >= 0
    edges = np.minimum.reduce(
        [_point_segment_distance(p, a, b), _point_segment_distance(p, b, c),
         _point_segment_distance(p, c, a)]
    )  # fmt: skip
    return np.where(inside, plane, edges)


def _point_segment_distance(p: np.ndarray, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    ab = b - a
    length2 = (ab * ab).sum(axis=1)
    t = np.clip(((p - a) * ab).sum(axis=1) / np.where(length2 > 0, length2, 1.0), 0.0, 1.0)
    closest = a + t[:, None] * ab
    return np.linalg.norm(p - closest, axis=1)


def ray_parameters(origin: np.ndarray, direction: np.ndarray, tri: np.ndarray) -> np.ndarray:
    """Wo trifft der Strahl origin + t * direction die Dreiecke? (Möller-Trumbore)

    Gibt t je Dreieck zurück, NaN wo der Strahl das Dreieck nicht trifft.
    """
    a, e1, e2 = tri[:, 0], tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]
    h = np.cross(direction, e2)
    det = (e1 * h).sum(axis=1)
    ok = np.abs(det) > 1e-12  # Strahl liegt nicht parallel zum Dreieck
    inv = 1.0 / np.where(ok, det, 1.0)
    s = origin - a
    u = (s * h).sum(axis=1) * inv
    q = np.cross(s, e1)
    v = (q * direction).sum(axis=1) * inv
    t = (q * e2).sum(axis=1) * inv
    return np.where(ok & (u >= 0) & (v >= 0) & (u + v <= 1), t, np.nan)


def segment_hits(
    origin: np.ndarray, end: np.ndarray, tri: np.ndarray, end_margin_m: float = 1e-3
) -> bool:
    """Trifft die Strecke origin -> end eines der Dreiecke?

    Treffer ganz am Anfang (1 mm) zählen nicht, dort steht die Kamera. Am Ende zählen
    Treffer innerhalb von end_margin_m nicht (Standard 1 mm, dort liegt der Zielpunkt).
    """
    if len(tri) == 0:
        return False
    direction = end - origin
    length = float(np.linalg.norm(direction))
    if length < 1e-9:
        return False
    t = ray_parameters(origin, direction, tri)  # 0 = Kamera, 1 = Zielpunkt
    return bool(((t > 1e-3 / length) & (t < 1 - end_margin_m / length)).any())


@dataclass
class Shell:
    """Ein Stück Geometrie, das man auf Inhalt prüft: eine Ebene oder eine geschlossene Hülle."""

    name: str  # für Meldungen, z. B. "Beton" oder "Wand_N + Wand_O + …"
    triangles: np.ndarray
    lo: np.ndarray
    hi: np.ndarray
    layers: frozenset[int] = frozenset()  # Nummern der Ebenen, aus denen das Stück besteht


def _components(count: int, edges: np.ndarray) -> np.ndarray:
    """Zusammenhängende Teile: Für jeden Punkt die kleinste Nummer seines Teils.

    Wie beim Zusammenlegen von Gruppen: Hängen zwei Gruppen über eine Kante zusammen, zeigt
    die größere Nummer ab jetzt auf die kleinere. Danach kürzen wir ab, bis jeder Punkt direkt
    auf seine Gruppe zeigt. Wiederholen, bis keine Kante mehr zwei Gruppen verbindet.
    """
    parent = np.arange(count)
    a, b = edges[:, 0], edges[:, 1]
    while True:
        ra, rb = parent[a], parent[b]
        differ = ra != rb
        if not differ.any():
            return parent
        np.minimum.at(parent, np.maximum(ra, rb)[differ], np.minimum(ra, rb)[differ])
        while True:
            up = parent[parent]
            if (up == parent).all():
                break
            parent = up


def weld_points(points: np.ndarray, cell: float = WELD_M) -> np.ndarray:
    """Gleiche Nummer für Punkte, die praktisch am selben Ort liegen (Naht zweier Flächen).

    Ein einziges Raster mit 1-mm-Zellen reicht nicht: x = 0,49 mm und x = 0,51 mm liegen nur
    0,02 mm auseinander, fallen aber in verschiedene Zellen. Darum acht Raster, je Achse um eine
    halbe Zelle versetzt. Liegen zwei Punkte auf jeder Achse weniger als eine halbe Zelle
    (0,5 mm) auseinander, teilen sie in mindestens einem Raster die Zelle und werden sicher
    zusammengelegt. Was weiter als 1 mm je Achse auseinander liegt, nie direkt.
    """
    count = len(points)
    links = []
    for shift in ((0, 0, 0), (0.5, 0, 0), (0, 0.5, 0), (0, 0, 0.5),
                  (0.5, 0.5, 0), (0.5, 0, 0.5), (0, 0.5, 0.5), (0.5, 0.5, 0.5)):  # fmt: skip
        cells = np.floor(points / cell + np.array(shift)).astype(np.int64)
        cells -= cells.min(axis=0)
        size = cells.max(axis=0) + 1
        if float(np.prod(size.astype(np.float64))) < 2**62:  # eine Zahl je Zelle: viel schneller
            keys = np.ravel_multi_index(cells.T, size)
            _, first, inverse = np.unique(keys, return_index=True, return_inverse=True)
        else:  # riesiges Modell: Zellen als Zeilen vergleichen
            _, first, inverse = np.unique(cells, axis=0, return_index=True, return_inverse=True)
        links.append(np.stack([np.arange(count), first[inverse.reshape(-1)]], axis=1))
    return _components(count, np.concatenate(links))


def closed_shells(model: Model) -> list[Shell]:
    """Geschlossene Hüllen im ganzen Modell, egal auf welchen Ebenen ihre Teile liegen.

    Beispiel: Ein Würfel, dessen sechs Seiten auf sechs Ebenen liegen. Jede Seite allein ist
    offen, zusammen sind sie dicht. Vorgehen:
    1. Eckpunkte, die praktisch gleich sind, zusammenlegen (weld_points).
    2. Dreiecke, die eine ganze Kante teilen, gehören zum selben Teil. Ein gemeinsamer
       Eckpunkt reicht nicht: Eine Lamelle, die den Würfel nur an einer Ecke berührt, ist ein
       eigener (offener) Teil und darf den Würfel nicht mit "offen" machen.
    3. Ein Teil ist geschlossen, wenn jede Kante von einer geraden Zahl Dreiecke benutzt wird
       (meist 2): Dann hat er keinen offenen Rand. Bei 4 Dreiecken an einer Kante (zwei
       Quader, die sich an einer Kante berühren) ist das kein eindeutiger Körper mehr, aber der
       Strahlen-Test bleibt richtig: Aus jedem der beiden heraus kreuzt man ungerade oft.
    Einmal je Modell gerechnet, dann gemerkt.
    """
    if "closed_shells" in model.cache:
        return model.cache["closed_shells"]
    tri = model.triangles
    shells: list[Shell] = []
    if len(tri):
        point_id = weld_points(tri.reshape(-1, 3)).reshape(-1, 3)
        edges = np.sort(np.concatenate([point_id[:, [0, 1]], point_id[:, [1, 2]],
                                        point_id[:, [2, 0]]]), axis=1)  # fmt: skip
        owner = np.tile(np.arange(len(tri)), 3)  # zu welchem Dreieck die Kante gehört
        keep = edges[:, 0] != edges[:, 1]  # zu Punkten geschrumpfte Kanten weglassen
        edges, owner = edges[keep], owner[keep]
        order = np.lexsort((edges[:, 1], edges[:, 0]))  # gleiche Kanten liegen jetzt beisammen
        edges, owner = edges[order], owner[order]
        same = (edges[1:] == edges[:-1]).all(axis=1)
        tri_group = _components(len(tri), np.stack([owner[:-1][same], owner[1:][same]], axis=1))
        run_start = np.flatnonzero(np.concatenate([[True], ~same]))
        uses = np.diff(np.append(run_start, len(edges)))
        open_groups = set(tri_group[owner[run_start[uses % 2 == 1]]].tolist())
        order = np.argsort(tri_group, kind="stable")
        starts = np.flatnonzero(np.diff(tri_group[order], prepend=-1))
        for indices in np.split(order, starts[1:]):
            if int(tri_group[indices[0]]) in open_groups or len(indices) < 4:
                continue
            part = tri[indices]
            lo, hi = part.min(axis=(0, 1)), part.max(axis=(0, 1))
            if ((hi - lo) < 1e-6).any():  # flach: umschließt nichts
                continue
            layer_ids = frozenset(int(i) for i in np.unique(model.face_layer[indices]))
            names = sorted(model.layers[i]["path"] for i in layer_ids)
            name = " + ".join(names[:3]) + (" + …" if len(names) > 3 else "")
            shells.append(Shell(name, part, lo, hi, layer_ids))
    model.cache["closed_shells"] = shells
    return shells


def _layer_shells(model: Model) -> list[Shell]:
    """Jede Ebene als eigenes Stück (fängt Körper, die fast, aber nicht ganz dicht sind)."""
    if "layer_shells" not in model.cache:
        model.cache["layer_shells"] = [
            Shell(layer["path"], model.triangles[model.face_layer == index],
                  np.array(layer["bbox"]["min"]), np.array(layer["bbox"]["max"]),
                  frozenset({index}))
            for index, layer in enumerate(model.layers)
        ]  # fmt: skip
    return model.cache["layer_shells"]


def _all_triangles(model: Model) -> np.ndarray:
    """model.triangles, einmal je Modell ausgerechnet und gemerkt."""
    if "triangles" not in model.cache:
        model.cache["triangles"] = model.triangles
    return model.cache["triangles"]


def triangle_grid(model: Model) -> TriangleGrid:
    """Raster aller Dreiecke für schnelle Sichtstrahlen (siehe grid.py), einmal je Modell."""
    if "grid" not in model.cache:
        model.cache["grid"] = TriangleGrid(_all_triangles(model))
    return model.cache["grid"]


def _crossings(origin: np.ndarray, direction: np.ndarray, tri: np.ndarray) -> int:
    """Wie oft kreuzt der Strahl die Dreiecke? Trifft er genau eine Kante zwischen zwei
    Dreiecken, melden beide denselben Treffer: Gleiche Stellen (bis 1 µm) zählen nur einmal."""
    t = ray_parameters(origin, direction, tri)
    return len(np.unique(np.round(t[t > 1e-9], 6)))


def inside_closed_body(
    points: np.ndarray,
    model: Model,
    *,
    skip_layers: frozenset[int] = frozenset(),
    proven_only: bool = False,
) -> list[str | None]:
    """Steckt ein Punkt in einem geschlossenen Körper? Dann sein Name, sonst None.

    Strahlen-Test: Von innen kreuzt jeder Strahl die Hülle eines geschlossenen Körpers
    ungerade oft (1, 3, ...), von außen gerade oft (0, 2, ...). Beispiel: Kamera mitten im
    Würfel -> jeder Strahl trifft genau eine Wand. Geprüft wird je Ebene und je geschlossener
    Hülle (die auch über mehrere Ebenen gehen kann), und nur, wenn der Punkt in ihrer Box liegt.
    Weil Rhino-Modelle oft offene Flächen haben (eine einzelne Dachfläche trifft ein Strahl
    nach oben auch einmal), zählt "innen" nur, wenn alle drei Strahlen ungerade oft treffen.
    Stücke mit einer Ebene aus skip_layers werden übersprungen (z. B. das Ziel selbst, auf
    dessen Oberfläche der Punkt liegt).
    proven_only: nur nachweislich geschlossene Hüllen, nicht die Näherung je Ebene. Für die
    Kamera ist die Näherung gut (lieber einmal zu vorsichtig). Zum Streichen von Messpunkten
    nicht: In einem Würfel ohne Westwand treffen alle drei Strahlen oft trotzdem eine Wand,
    und ein gut sichtbarer Punkt fiele weg (Etappe-1-Review).
    """
    pieces = closed_shells(model) if proven_only else _layer_shells(model) + closed_shells(model)
    shells = [s for s in pieces if not s.layers & skip_layers]
    if not shells:
        return [None] * len(points)
    lows = np.array([s.lo for s in shells])
    highs = np.array([s.hi for s in shells])
    result: list[str | None] = []
    for p in points:
        found = None
        for index in np.flatnonzero(((p > lows) & (p < highs)).all(axis=1)):
            tri = shells[index].triangles
            if all(_crossings(p, d, tri) % 2 == 1 for d in INSIDE_RAYS):
                found = shells[index].name
                break
        result.append(found)
    return result


# ---------------------------------------------------------------------------
# Die Prüfungen
# ---------------------------------------------------------------------------


def camera_distances(path: dict, model: Model, limit: float) -> np.ndarray:
    """Kleinster Abstand der Kamera zum Modell je Bild, auch auf dem Weg zum nächsten Bild.

    Gemessen wird nur bis 2 * limit; mehr wird als 2 * limit gemeldet (schneller, und genauer
    muss es nicht sein).

    Zwischen zwei Bildern fliegt die Kamera bis zu einigen Metern. Damit sie dabei nicht
    unbemerkt eine Kante streift oder eine dünne Wand überspringt, wird nachgeprüft. Der Trick:
    Der Abstand zum Modell ändert sich höchstens so schnell, wie sich die Kamera bewegt. Haben
    die Enden eines Stücks der Länge L die Abstände d0 und d1, ist kein Punkt dazwischen näher
    als (d0 + d1 - L) / 2. Ist das mindestens limit, ist das Stück sicher. Sonst wird es
    halbiert und weiter geprüft, bis auf 5 cm genau. Bleibt ein 5-cm-Stück unsicher und gilt
    sein Bild bisher als in Ordnung, zählt dieser schlechteste mögliche Wert: So kann ein zu
    naher Punkt nie durchrutschen.
    Ein Zwischenpunkt zählt zum näheren Bild.
    """
    loc, _ = locations_and_targets(path)
    tri = model.triangles
    lo = tri.min(axis=1) - 2 * limit
    hi = tri.max(axis=1) + 2 * limit
    # Vorauswahl einmal für den ganzen Flug: nur Dreiecke nahe der Box um alle Positionen.
    keep = ((hi >= loc.min(axis=0)) & (lo <= loc.max(axis=0))).all(axis=1)
    tri, lo, hi = tri[keep], lo[keep], hi[keep]

    def distance(p: np.ndarray) -> float:
        near = ((p >= lo) & (p <= hi)).all(axis=1)  # nur Dreiecke, deren Box nah genug ist
        if not near.any():  # (auch wenn gar keine Dreiecke in der Nähe des Flugs liegen)
            return 2 * limit
        return min(2 * limit, float(point_triangle_distance(p, tri[near]).min()))

    result = np.array([distance(p) for p in loc])
    cuts = set(path.get("cuts", ()))
    for i in range(len(loc) - 1):
        if i + 2 in cuts:
            continue  # nach einem Schnitt steht die Kamera sofort an der nächsten Position
        start, step = loc[i], loc[i + 1] - loc[i]
        length = float(np.linalg.norm(step))
        pending = [(0.0, 1.0, result[i], result[i + 1])]  # Stücke (t von, t bis, Abstände)
        while pending:
            t0, t1, d0, d1 = pending.pop()
            piece = (t1 - t0) * length
            worst = (d0 + d1 - piece) / 2  # näher kann kein Punkt dazwischen sein
            if worst >= limit:
                continue  # sicher weit genug weg
            mid = (t0 + t1) / 2
            frame = i if mid <= 0.5 else i + 1
            if piece <= REFINE_STEP_M:
                # Genauer messen wir nicht. Gilt das Bild bisher als weit genug weg, nehmen wir
                # vorsichtig den schlechtesten möglichen Wert (höchstens 2,5 cm zu streng).
                if result[frame] >= limit:
                    result[frame] = max(0.0, worst)
                continue
            d_mid = distance(start + mid * step)
            result[frame] = min(result[frame], d_mid)
            pending += [(t0, mid, d0, d_mid), (mid, t1, d_mid, d1)]
    return result


def frames_cut_off(path: dict, target: Target) -> list[int]:
    """Bilder (ab 1), in denen eine Ecke der Ziel-Box außerhalb des Bildes liegt."""
    loc, look = locations_and_targets(path)
    focal, shift = path_optics(path)
    xy, depth = project(loc, look, box_corners(target.lo, target.hi), focal, shift)
    outside = (depth <= 0).any(axis=1) | (np.nan_to_num(np.abs(xy), nan=2.0) > 1).any(axis=(1, 2))
    return [int(i) + 1 for i in np.flatnonzero(outside)]


def target_samples(model: Model, target: Target, count: int = VISIBILITY_SAMPLES) -> np.ndarray:
    """Punkte auf der freiliegenden Oberfläche des Ziels (siehe _samples)."""
    return _samples(model, target, count)[0]


def exposed_share(model: Model, target: Target) -> float:
    """Welcher Anteil der Zieloberfläche steckt nicht in anderen geschlossenen Körpern? 0 bis 1."""
    return _samples(model, target, VISIBILITY_SAMPLES)[1]


def _samples(model: Model, target: Target, count: int) -> tuple[np.ndarray, float]:
    """Punkte auf der Oberfläche des Ziels, nach Fläche verteilt (große Flächen bekommen mehr).

    Punkte in der Box um das Ziel wären schlecht: Bei einer Glasfassade läge die Boxmitte im
    Gebäude, und von dort ist natürlich nie etwas zu sehen. Gleiche Eingabe, gleiche Punkte.

    Punkte, die in einem anderen, nachweislich geschlossenen Körper stecken, fallen weg: Die
    kann von nirgends jemand sehen. Beispiel Seepark: Die Ebene "Wände" enthält bei den
    Nachbarhäusern Deckenplatten, die fast ganz im Haus (Ebene "Nachbargebäude") stecken.
    Nach Fläche verteilt lägen fast alle Punkte innen, und die Wände gälten als unsichtbar,
    obwohl man ihren Rand und die Museumswände gut sieht. Darum: 256 Kandidaten nehmen, die
    versteckten streichen und aus dem Rest gleichmäßig count Punkte wählen (bei wenigen freien
    Kandidaten auch mehrfach denselben; das wirkt wie ein Gewicht nach Fläche). Stecken alle
    Kandidaten in anderen Körpern, bleiben sie: Das Ziel ist wirklich verborgen ("unsichtbar").

    Zurück kommt auch der freie Anteil der Fläche (freie Kandidaten / 256, jeder Kandidat steht
    für gleich viel Fläche). Ist er klein, gilt die Sichtprüfung nur für einen kleinen Rest des
    Ziels: check_flight warnt dann ("kaum_frei"). Beispiel: 64 m² im Würfel, 0,25 m² frei ->
    die Prüfung sieht nur die kleine Platte, das soll der Nutzer wissen.

    Näherung: Jeder Kandidat ist der Schwerpunkt eines Dreiecks. Ein großes Dreieck, das nur zum
    Teil in einem Körper steckt, wird darum immer an derselben Stelle geprüft und zählt ganz als
    frei oder ganz als versteckt. Einmal je Ziel gerechnet, dann gemerkt.
    """
    box = tuple(np.round(np.concatenate([target.lo, target.hi]), 3))
    key = ("samples", tuple(sorted(target.layer_indices)), box, count)
    if key in model.cache:
        return model.cache[key]
    tri = model.triangles[np.isin(model.face_layer, target.layer_indices)]
    # Nur der Teil des Ziels in seiner Box zählt. Beim ganzen Ziel ist das alles; beim Detail
    # (T-055) nur der Ausschnitt. Liegt kein Schwerpunkt in der Box (riesige Dreiecke), bleibt
    # die ganze Ebene.
    centers = tri.mean(axis=1)
    inside = ((centers >= target.lo - 1e-6) & (centers <= target.hi + 1e-6)).all(axis=1)
    if inside.any():
        tri = tri[inside]
    area = np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)
    if area.sum() <= 0:
        return tri.mean(axis=1)[:count], 1.0
    cumulative = np.cumsum(area) / area.sum()
    picks = np.searchsorted(cumulative, (np.arange(SAMPLE_CANDIDATES) + 0.5) / SAMPLE_CANDIDATES)
    points = tri[picks].mean(axis=1)  # Schwerpunkte der ausgewählten Dreiecke
    hidden = inside_closed_body(
        points, model, skip_layers=frozenset(target.layer_indices), proven_only=True
    )
    free = points[[name is None for name in hidden]]
    share = len(free) / len(points)
    if len(free) == 0:
        free = points
    model.cache[key] = free[np.linspace(0, len(free) - 1, count).round().astype(int)], share
    return model.cache[key]


def visible_fraction(path: dict, model: Model, target: Target) -> float:
    """Anteil der Bilder, in denen das Ziel nicht verdeckt ist (siehe visibility)."""
    return visibility(path, model, target)[0]


def visibility(path: dict, model: Model, target: Target) -> tuple[float, float]:
    """Anteil der Bilder, in denen das Ziel nicht verdeckt ist: (mit Ausnahme, ohne Ausnahme).

    Ein Bild zählt als sichtbar, wenn mindestens ein Viertel der Oberflächenpunkte des Ziels
    frei zu sehen ist (von einer Seite sieht man ein Haus ohnehin nur zur Hälfte). Verdecken
    kann alles, was nicht zum Ziel gehört. Ausnahme: Teile, die ganz in der Box des Ziels
    liegen (plus 30 cm), gehören zu seiner Oberfläche, z. B. Fenster und Fassadenplatten auf
    eigenen Ebenen. Sie verdecken nur, wenn sie mehr als 30 cm vor dem Punkt liegen. Eine
    Mauer, die über das Ziel hinausragt, verdeckt dagegen immer, auch dicht davor.
    Geprüft werden höchstens 50 Bilder, gleichmäßig über den Flug verteilt.

    Die Ausnahme ist eine Annahme: Eine gleich große, fremde Platte 20 cm vor der Wand sieht
    geometrisch genauso aus wie eine Fassadenverkleidung. Darum kommt der zweite Wert mit:
    der Anteil, wenn auch diese Teile verdecken. Weichen beide stark ab, warnt check_flight.
    """
    loc, _ = locations_and_targets(path)
    frames = np.unique(np.linspace(0, len(loc) - 1, min(VISIBILITY_FRAMES, len(loc))).round())
    tri = _all_triangles(model)
    occluder = ~np.isin(model.face_layer, target.layer_indices)
    if not occluder.any():
        return 1.0, 1.0
    tri_lo, tri_hi = tri.min(axis=1), tri.max(axis=1)
    attached = occluder & ((tri_lo >= target.lo - SURFACE_TOLERANCE_M)
                           & (tri_hi <= target.hi + SURFACE_TOLERANCE_M)).all(axis=1)  # fmt: skip
    foreign = occluder & ~attached
    grid = triangle_grid(model)
    samples = target_samples(model, target)
    visible = strict_visible = 0
    for index in frames.astype(int):
        cam = loc[index]
        free = strict_free = 0
        for point in samples:  # je Sichtstrahl nur Dreiecke aus den Rasterzellen am Strahl
            near = grid.near_segment(cam, point)
            if segment_hits(cam, point, tri[near[foreign[near]]]):
                continue  # fremdes Hindernis: verdeckt, so oder so
            on_surface = tri[near[attached[near]]]
            if not segment_hits(cam, point, on_surface, SURFACE_TOLERANCE_M):
                free += 1
                strict_free += not segment_hits(cam, point, on_surface)
        visible += free * 4 >= len(samples)
        strict_visible += strict_free * 4 >= len(samples)
    return visible / len(frames), strict_visible / len(frames)


def check_flight(
    path: dict, model: Model, target: Target, *, min_distance: float = MIN_DISTANCE_M
) -> CheckReport:
    distances = camera_distances(path, model, min_distance)
    loc, _ = locations_and_targets(path)
    inside = inside_closed_body(loc, model)
    in_body = [i + 1 for i, layer in enumerate(inside) if layer is not None]
    near = [int(i) + 1 for i in np.flatnonzero(distances < min_distance) if inside[i] is None]
    distances[[i - 1 for i in in_body]] = 0.0  # im Körper: so schlecht wie nur möglich
    too_close = sorted(set(near) | set(in_body))
    fraction, strict_fraction = visibility(path, model, target)
    share = exposed_share(model, target)
    turn = float(turn_rates_deg_s(path).max()) if path["frames"] > 1 else 0.0
    pitch = float(np.abs(pitch_deg(path)).max())
    eye_speed = eye_level_speed_m_s(path, target)
    report = CheckReport(
        float(distances.min()),
        too_close,
        fraction,
        turn,
        pitch,
        distance_limit_m=min_distance,
        strict_visible_fraction=strict_fraction,
    )

    if in_body:
        layers = sorted({inside[i - 1] for i in in_body})
        report.problems.append(
            Problem(
                "im_koerper",
                f"The camera is inside a closed body in {len(in_body)} of {path['frames']} frames "
                f"(layer {', '.join(repr(n) for n in layers)}; frames {_ranges(in_body)}).",
                blocking=True,
            )
        )
    if near:
        closest = float(min(distances[i - 1] for i in near))
        report.problems.append(
            Problem(
                "zu_nah",
                f"The camera comes within {closest:.2f} m of the model (allowed from "
                f"{min_distance:g} m), in {len(near)} of {path['frames']} frames "
                f"(frames {_ranges(near)}).",
                blocking=True,
            )
        )
    if fraction == 0:
        report.problems.append(
            Problem(
                "unsichtbar",
                f"The target '{target.name}' is not properly visible in any frame (always more "
                "than "
                "three quarters hidden). Is it inside another body or under a roof? "
                "Choose another layer as the target or check the model.",
                blocking=True,
            )
        )
    elif fraction < MIN_VISIBLE_FRACTION:
        report.problems.append(
            Problem(
                "verdeckt",
                f"The target '{target.name}' is clearly visible in only {fraction:.0%} of the "
                "frames "
                f"(aim: at least {MIN_VISIBLE_FRACTION:.0%}). Something is in front of it.",
                blocking=False,
            )
        )
    if fraction >= MIN_VISIBLE_FRACTION and strict_fraction < MIN_VISIBLE_FRACTION:
        report.problems.append(
            Problem(
                "sicht_unsicher",
                f"The target '{target.name}' is clearly visible in {fraction:.0%} of the frames "
                "only "
                "if the parts directly in front of it (up to 30 cm, e.g. windows or "
                "facade panels) belong to the target. Counted as obstacles, it is only "
                f"{strict_fraction:.0%}. Please check the preview.",
                blocking=False,
            )
        )
    if 0 < share < MIN_EXPOSED_SHARE and fraction > 0:
        report.problems.append(
            Problem(
                "kaum_frei",
                f"Only about {share:.0%} of the surface of '{target.name}' is exposed, the rest "
                "is inside other bodies. The visibility check applies to this exposed part only. "
                "Is that intended? Otherwise check the layers in the model.",
                blocking=False,
            )
        )
    cut = frames_cut_off(path, target)
    if cut:
        report.problems.append(
            Problem(
                "angeschnitten",
                f"The target '{target.name}' extends beyond the frame edge in {len(cut)} of "
                f"{path['frames']} frames (frames {_ranges(cut)}).",
                blocking=False,
            )
        )
    if turn > MAX_TURN_DEG_S + 0.1:
        report.problems.append(
            Problem(
                "zu_schnell",
                f"The camera turns at up to {turn:.0f} °/s (allowed: "
                f"{MAX_TURN_DEG_S:g} °/s). That looks hectic.",
                blocking=False,
            )
        )
    elif turn > TURN_WARN_DEG_S:
        report.problems.append(
            Problem(
                "drehen_unruhig",
                f"The camera turns at up to {turn:.1f} °/s. A film looks calm at "
                f"{CALM_TURN_DEG_S:g} °/s or less (warning from {TURN_WARN_DEG_S:g} °/s). Make "
                "the shot longer or choose a smaller angle.",
                blocking=False,
            )
        )
    if eye_speed > EYE_SPEED_MAX_M_S + 0.05:
        report.problems.append(
            Problem(
                "augenhoehe_schnell",
                f"At eye level the camera moves at up to {eye_speed:.1f} m/s. It feels like a "
                f"pedestrian at 0.6–1.0 m/s, at most {EYE_SPEED_MAX_M_S:g} m/s. "
                "Make the shot longer or start closer.",
                blocking=False,
            )
        )
    if pitch > MAX_PITCH_DEG:
        report.problems.append(
            Problem(
                "zu_steil",
                f"The camera looks up to {pitch:.0f}° steeply down or up "
                f"(allowed: {MAX_PITCH_DEG:g}°).",
                blocking=False,
            )
        )
    return report


def eye_level_speed_m_s(path: dict, target: Target) -> float:
    """Höchstes Tempo der Kamera, solange sie auf Augenhöhe ist (bis 3 m über dem Ziel-Fuß).

    Sprünge an Schnitten (cuts) zählen nicht als Tempo.
    """
    loc, _ = locations_and_targets(path)
    if len(loc) < 2:
        return 0.0
    speeds = np.linalg.norm(np.diff(loc, axis=0), axis=1) * path["fps"]
    for frame in path.get("cuts", ()):
        speeds[frame - 2] = 0.0
    low = loc[:, 2] <= target.lo[2] + EYE_LEVEL_MAX_M
    eye = low[1:] & low[:-1]  # beide Bilder eines Schritts auf Augenhöhe
    return float(speeds[eye].max()) if eye.any() else 0.0


def _ranges(frames: list[int]) -> str:
    """[3, 4, 5, 9] -> '3–5, 9' (höchstens 5 Bereiche, dann '…')."""
    parts: list[str] = []
    start = prev = frames[0]
    for f in [*frames[1:], None]:
        if f is not None and f == prev + 1:
            prev = f
            continue
        parts.append(f"{start}–{prev}" if prev > start else f"{start}")
        if f is not None:
            start = prev = f
    return ", ".join(parts[:5]) + (", …" if len(parts) > 5 else "")


# ---------------------------------------------------------------------------
# Flug planen, prüfen, bei Bedarf korrigieren
# ---------------------------------------------------------------------------


@dataclass
class CheckedOrbit:
    orbit: Orbit
    report: CheckReport
    rounds: int  # wie viele Korrekturrunden gebraucht wurden
    corrections: list[str]  # was geändert wurde, auf Deutsch


@dataclass
class CheckedApproach:
    approach: Approach
    report: CheckReport


@dataclass
class CheckedRise:
    rise: Rise
    report: CheckReport


def plan_checked_rise(
    model: Model,
    target: Target,
    settings: RiseSettings | None = None,
    *,
    min_distance: float = MIN_DISTANCE_M,
) -> CheckedRise:
    """Beginnt im Südwesten und prüft bei Hindernissen weitere Seiten.

    Mit fester Startrichtung (settings.start_deg, T-027) werden nur kleine Abweichungen
    (±30°) probiert: Der Nutzer wollte diese Seite.
    """
    settings = settings or RiseSettings()
    best: CheckedRise | None = None
    if settings.start_deg is None:
        # Zuerst die Gegenseite, dann die beiden Richtungen im rechten Winkel zum Start.
        angles, wanted = [225.0, 45.0, 315.0, 135.0], 225.0
    else:
        wanted = settings.start_deg % 360
        angles = [wanted, wanted + NEARBY_DEG, wanted - NEARBY_DEG]
    for angle in angles:
        rise = plan_rise(target, replace(settings, start_deg=angle), min_clearance=min_distance)
        report = check_flight(rise.path, model, target, min_distance=min_distance)
        if angle != wanted:
            rise.notes.append(_turned_note("Start side changed: rise", wanted, angle))
        result = CheckedRise(rise, report)
        if _good_view(report):
            return result
        if best is None or _better(report, best.report):
            best = result

    assert best is not None
    return best


def plan_checked_approach(
    model: Model,
    target: Target,
    settings: ApproachSettings | None = None,
    *,
    min_distance: float = MIN_DISTANCE_M,
) -> CheckedApproach:
    """Annäherung prüfen. Bei `auto` die erste freie Seite mit guter Sicht bevorzugen.

    Mit fester Richtung (settings.from_deg, T-027) nur kleine Abweichungen (±30°) probieren.
    Der Start liegt möglichst im Grundriss des Bodens (kein Blick über den Geländerand).
    """
    settings = settings or ApproachSettings()
    options = [(settings, False)]
    if settings.from_deg is not None:
        wanted = settings.from_deg % 360
        options = [(replace(settings, from_deg=wanted + turn), False)
                   for turn in (0.0, NEARBY_DEG, -NEARBY_DEG)]  # fmt: skip
    elif settings.from_side == "auto":
        front = replace(settings, from_side="front")
        side = replace(settings, from_side="side")
        options = [(front, False), (front, True), (side, False), (side, True)]

    best: CheckedApproach | None = None
    for candidate, opposite in options:
        approach = plan_approach(
            target, candidate, opposite=opposite, min_clearance=min_distance,
            footprint=ground_footprint(model),
        )  # fmt: skip
        report = check_flight(approach.path, model, target, min_distance=min_distance)
        if settings.from_deg is not None and candidate.from_deg != wanted:
            approach.notes.append(_turned_note("Direction changed: approach", wanted,
                                               candidate.from_deg))  # fmt: skip
        elif settings.from_side == "auto" and (opposite or candidate.from_side == "side"):
            direction = "seitlich" if candidate.from_side == "side" else "frontal"
            if opposite:
                direction += " from the opposite side"
            approach.notes.append(f"Approach direction chosen automatically: {direction}.")
        result = CheckedApproach(approach, report)
        if _good_view(report):
            return result
        if best is None or _better(report, best.report):
            best = result

    assert best is not None  # mindestens die gewünschte Richtung wurde geprüft
    if settings.from_deg is not None:  # gewünschte Richtung geht nicht gut: Auswege nennen
        best.approach.notes += _better_directions(model, target, settings, min_distance)
    return best


@dataclass
class CheckedSlide:
    slide: Slide
    report: CheckReport


@dataclass
class CheckedDetail:
    detail: Detail
    report: CheckReport
    part: Target  # der gezeigte Ausschnitt des Ziels (für Meldungen und Prüfungen)


def _side_angles(wanted: float | None, target: Target) -> tuple[list[float], float]:
    """Welche Seiten nacheinander probiert werden (T-055).

    Mit Wunschrichtung nur kleine Abweichungen (±30°) wie bei der Annäherung. Ohne: zuerst vor
    der Breitseite, dann gegenüber, dann die beiden Schmalseiten.
    """
    if wanted is not None:
        wanted %= 360
        return [wanted, (wanted + NEARBY_DEG) % 360, (wanted - NEARBY_DEG) % 360], wanted
    base = default_side(target)
    return [base, (base + 180) % 360, (base + 90) % 360, (base - 90) % 360], base


def _side_note(what: str, wish: float | None, base: float, used: float) -> str | None:
    if wish is not None and _angle_gap(used, wish % 360) > 1e-6:
        return _turned_note(what, wish % 360, used)
    if wish is None and _angle_gap(used, base) > 1e-6:
        return f"{what}: side chosen automatically, the camera stands in the {compass_word(used)}."
    return None


def plan_checked_slide(
    model: Model,
    target: Target,
    settings: SlideSettings | None = None,
    *,
    min_distance: float = MIN_DISTANCE_M,
) -> CheckedSlide:
    """Seitliche Fahrt prüfen; geht die Seite nicht gut, die nächste probieren."""
    settings = settings or SlideSettings()
    angles, base = _side_angles(settings.from_deg, target)
    best: CheckedSlide | None = None
    for angle in angles:
        slide = plan_slide(target, replace(settings, from_deg=angle), min_clearance=min_distance)
        note = _side_note("Slide", settings.from_deg, base, angle)
        if note:
            slide.notes.append(note)
        result = CheckedSlide(slide, check_flight(slide.path, model, target,
                                                  min_distance=min_distance))  # fmt: skip
        if _good_view(result.report):
            return result
        if best is None or _better(result.report, best.report):
            best = result
    assert best is not None
    return best


def surface_point(model: Model, target: Target, angle_deg: float, z: float) -> np.ndarray:
    """Der Punkt auf der Oberfläche des Ziels, den man aus dieser Richtung auf Höhe z sieht.

    Ein waagrechter Strahl kommt von außen auf die Zielmitte zu; der erste Treffer auf einer
    Fläche des Ziels ist der Punkt. Trifft er nichts (z. B. bei einem Dach unter der Höhe),
    nehmen wir die Flächenmitte, die am weitesten auf diese Seite hinausragt.
    """
    toward = np.array([math.cos(math.radians(angle_deg)), math.sin(math.radians(angle_deg)), 0.0])
    tri = model.triangles[np.isin(model.face_layer, target.layer_indices)]
    reach = float(np.linalg.norm(target.size)) + 10.0
    origin = np.array([*target.center[:2], z]) + toward * reach
    hits = ray_parameters(origin, -toward, tri)
    hits = hits[np.isfinite(hits) & (hits > 0)]
    if len(hits):
        return origin - toward * float(hits.min())
    centers = tri.mean(axis=1)
    return centers[int(np.argmax(centers @ toward))]


def plan_checked_detail(
    model: Model,
    target: Target,
    settings: DetailSettings | None = None,
    *,
    min_distance: float = MIN_DISTANCE_M,
) -> CheckedDetail:
    """Detail prüfen. Sichtbarkeit und Bildrand gelten für den gezeigten Ausschnitt, nicht für
    das ganze Ziel: Ein Detail zeigt absichtlich nur einen Teil."""
    settings = settings or DetailSettings()
    angles, base = _side_angles(settings.from_deg, target)
    height = detail_aim_height(target, settings)
    best: CheckedDetail | None = None
    for angle in angles:
        focus = surface_point(model, target, angle, height)
        detail = plan_detail(target, focus, settings, from_deg=angle)
        note = _side_note("Detail", settings.from_deg, base, angle)
        if note:
            detail.notes.append(note)
        part = detail_target(target, focus, detail.frame_width_m)
        report = check_flight(detail.path, model, part, min_distance=min_distance)
        result = CheckedDetail(detail, report, part)
        if _good_view(report):
            return result
        if best is None or _better(report, best.report):
            best = result
    assert best is not None
    return best


def _better_directions(
    model: Model, target: Target, settings: ApproachSettings, min_distance: float
) -> list[str]:
    """Aus der gewünschten Richtung geht es nicht gut: Welche Himmelsrichtungen gingen?

    So kann die KI dem Nutzer gleich eine Lösung vorschlagen („Vom Steg aus stehen Bäume
    davor. Von Süden sieht man das Glas ganz.“) statt nur „geht nicht“ zu sagen.
    """
    wanted = settings.from_deg % 360
    # Nur genau diese Winkel sind schon geprüft (gewünscht und ±NEARBY_DEG). Liegt die Wunsch-
    # richtung zwischen zwei Himmelsrichtungen (Steg bei 20°), sind 0° und 45° noch offen und
    # werden mitgeprüft (Etappe-2-Review, Befund 2).
    tried = [(wanted + turn) % 360 for turn in (0.0, NEARBY_DEG, -NEARBY_DEG)]
    good = []
    for angle in range(0, 360, 45):
        if any(_angle_gap(angle, done) < 1e-6 for done in tried):
            continue
        approach = plan_approach(
            target, replace(settings, from_deg=float(angle)), min_clearance=min_distance,
            footprint=ground_footprint(model),
        )  # fmt: skip
        report = check_flight(approach.path, model, target, min_distance=min_distance)
        if _good_view(report):
            good.append(compass_word(angle))
    if not good:
        return [f"From no other compass point is '{target.name}' clearly visible at eye level "
                "either. An orbit from above (height elevated or bird) is better."]  # fmt: skip
    return [f"From the {compass_word(wanted)} there is too much in front at eye level. "
            f"'{target.name}' would be clearly visible from: {', '.join(good)}."]  # fmt: skip


def _angle_gap(a: float, b: float) -> float:
    return abs((a - b + 180) % 360 - 180)


def plan_checked_orbit(
    model: Model,
    target: Target,
    settings: OrbitSettings | None = None,
    *,
    min_distance: float = MIN_DISTANCE_M,
) -> CheckedOrbit:
    """Orbit planen und prüfen; bei Problemen bis zu 3 Runden korrigieren."""
    settings = settings or OrbitSettings()
    orbit = plan_orbit(target, settings)
    report = check_flight(orbit.path, model, target, min_distance=min_distance)
    corrections: list[str] = []
    rounds = 0
    while rounds < MAX_ROUNDS and _needs_fix(report):
        rounds += 1
        candidates = _corrections(model, target, orbit, report, min_distance)
        best = None
        for label, candidate_settings in candidates:
            candidate = plan_orbit(target, candidate_settings)
            candidate_report = check_flight(
                candidate.path, model, target, min_distance=min_distance
            )
            if best is None or _better(candidate_report, best[2]):
                best = (label, candidate, candidate_report)
        if best is None or not _better(best[2], report):
            corrections.append(f"Round {rounds}: no correction helped.")
            break
        label, orbit, report = best
        corrections.append(f"Round {rounds}: {label}")
    return CheckedOrbit(orbit, report, rounds, corrections)


def _needs_fix(report: CheckReport) -> bool:
    return any(
        p.code in ("zu_nah", "im_koerper", "unsichtbar", "verdeckt") for p in report.problems
    )


NEARBY_DEG = 30.0  # so weit weicht eine feste Richtung höchstens aus, wenn etwas im Weg ist


def _turned_note(what: str, wanted: float, used: float) -> str:
    """z. B. 'Richtung geändert: Annäherung aus Süden statt Südwesten (+30°), weil …'."""
    return (
        f"{what} from the {compass_word(used)} instead of the {compass_word(wanted)} "
        f"({(used - wanted + 180) % 360 - 180:+.0f}°), because something is in the way "
        "in the requested direction or the view was worse."
    )


def _good_view(report: CheckReport) -> bool:
    return (
        report.ok
        and report.visible_fraction >= MIN_VISIBLE_FRACTION
        and all(p.code != "sicht_unsicher" for p in report.problems)
    )


def _better(a: CheckReport, b: CheckReport) -> bool:
    """Ist a besser als b? Zuerst zählt: darf gerendert werden. Dann: nicht zu nah. Sind
    beide zu nah: weniger schlechte Bilder, bei gleich vielen mehr Abstand. Sonst mehr Sicht.

    Beispiel: Zwei Flüge stecken mit der Kamera im Körper (Abstand gilt dann als 0 m), einer in
    100 Bildern, einer nur in einem. Der zweite ist klar besser und wird weiter korrigiert.
    """
    if a.ok != b.ok:
        return a.ok
    a_close, b_close = bool(a.too_close_frames), bool(b.too_close_frames)
    if a_close != b_close:
        return not a_close
    if a_close:
        if len(a.too_close_frames) != len(b.too_close_frames):
            return len(a.too_close_frames) < len(b.too_close_frames)
        return a.min_distance_m > b.min_distance_m + 1e-6
    return a.visible_fraction > b.visible_fraction + 1e-6


def _corrections(
    model: Model, target: Target, orbit: Orbit, report: CheckReport, min_distance: float
) -> list[tuple[str, OrbitSettings]]:
    """Mögliche Korrekturen für die nächste Runde, mit deutscher Beschreibung."""
    s = orbit.settings
    look = look_point(target)
    candidates = []
    if report.too_close_frames:  # zu nah oder im Körper
        deficit = min_distance - report.min_distance_m
        radius = orbit.radius_m + deficit + 1.0
        candidates.append(
            (
                f"moved outwards (radius {orbit.radius_m:.1f} m -> {radius:.1f} m)",
                replace(s, radius_m=radius, height_m=orbit.height_m),
            )
        )
        top = _obstacle_top(model, target, look, orbit.radius_m, min_distance)
        height = max(orbit.height_m, top + min_distance + 0.5)
        radius_up = max(orbit.radius_m, (height - look[2]) / math.tan(
            math.radians(CORRECTION_PITCH_DEG)))  # fmt: skip
        candidates.append(
            (
                f"raised (height {orbit.height_m:.1f} m -> {height:.1f} m, "
                f"radius {radius_up:.1f} m)",
                replace(s, radius_m=radius_up, height_m=height),
            )
        )
    elif report.visible_fraction < MIN_VISIBLE_FRACTION:  # verdeckt: steiler oder flacher
        # Steiler hilft, wenn etwas davorsteht (Bäume, Nachbarhaus). Flacher hilft, wenn etwas
        # darüber liegt (Glas unter einem Dachüberstand). Beides probieren, das Bessere gewinnt.
        distance = math.hypot(orbit.radius_m, orbit.height_m - look[2])
        current = math.degrees(math.atan2(orbit.height_m - look[2], orbit.radius_m))
        for elevation, label in (
            (min(current + 15, CORRECTION_PITCH_DEG), "steeper from above"),
            (max(current - 15, 5.0), "flatter, more at eye level"),
        ):
            if abs(elevation - current) < 1:  # in diese Richtung geht es nicht weiter
                continue
            radius = distance * math.cos(math.radians(elevation))
            height = max(
                look[2] + distance * math.sin(math.radians(elevation)),
                target.lo[2] + EYE_HEIGHT_M,
            )
            candidates.append(
                (
                    f"{label}, so that nothing is in front (pitch {elevation:.0f}°)",
                    replace(
                        s, elevation_deg=min(elevation, 70.0), radius_m=radius, height_m=height
                    ),
                )
            )
        if not s.start_fixed:  # Richtung frei: auch die anderen drei Seiten probieren
            for turn in (90, 180, 270):
                start = (s.start_deg + turn) % 360
                candidates.append(
                    (
                        f"Start in the {compass_word(start)} instead of the "
                        f"{compass_word(s.start_deg)}, "
                        "because the target is easier to see from there",
                        replace(s, start_deg=start, start_fixed=True),  # nur einmal drehen
                    )
                )
    return candidates


def _obstacle_top(
    model: Model, target: Target, look: np.ndarray, radius: float, margin: float
) -> float:
    """Höchster Punkt von Fremd-Geometrie im Ring um den Flugkreis (Breite 2 * margin + 2 m).
    Über diese Höhe angehoben, kann die Kamera nirgends mehr anstoßen."""
    others = model.triangles[~np.isin(model.face_layer, target.layer_indices)]
    if len(others) == 0:
        return float(target.hi[2])
    # Abstand im Grundriss: Dreiecke flach auf z = 0 legen und den Abstand zum Kreismittelpunkt
    # messen. Nur die Eckpunkte reichen nicht: Eine lange Wand hat ihre Ecken weit weg.
    flat = others.copy()
    flat[:, :, 2] = 0.0
    nearest = point_triangle_distance(np.array([look[0], look[1], 0.0]), flat)
    farthest = np.linalg.norm(others[:, :, :2] - look[:2], axis=2).max(axis=1)
    ring = (nearest <= radius + margin + 1) & (farthest >= radius - margin - 1)
    if not ring.any():
        return float(target.hi[2])
    return float(max(others[ring][:, :, 2].max(), target.hi[2]))


# ---------------------------------------------------------------------------
# warnings.json
# ---------------------------------------------------------------------------


def write_warnings_json(
    job_dir: Path, checked: CheckedOrbit | CheckedApproach | CheckedRise
) -> Path:
    report = checked.report
    if isinstance(checked, CheckedApproach):
        rounds, corrections, notes = 0, [], checked.approach.notes
    elif isinstance(checked, CheckedRise):
        rounds, corrections, notes = 0, [], checked.rise.notes
    else:
        rounds, corrections, notes = checked.rounds, checked.corrections, checked.orbit.notes
    return write_check_report(job_dir, report, rounds=rounds, corrections=corrections, notes=notes)


def write_check_report(
    job_dir: Path, report: CheckReport, *, rounds: int, corrections: list[str], notes: list[str]
) -> Path:
    data = {
        "format": 1,
        "ok": report.ok,
        "rounds": rounds,
        "corrections": corrections,
        "notes": notes,
        "metrics": {
            # Gemessen wird nur bis zum doppelten Mindestabstand: 3.0 heißt "3 m oder mehr".
            "min_distance_m": round(report.min_distance_m, 3),
            "min_distance_capped": report.min_distance_m >= 2 * report.distance_limit_m - 1e-9,
            "visible_fraction": round(report.visible_fraction, 3),
            "visible_fraction_strict": (
                None
                if report.strict_visible_fraction is None
                else round(report.strict_visible_fraction, 3)
            ),
            "max_turn_deg_s": round(report.max_turn_deg_s, 2),
            "max_pitch_deg": round(report.max_pitch_deg, 1),
        },
        "warnings": [asdict(p) for p in report.problems],
    }
    target = Path(job_dir) / WARNINGS_JSON
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return target
