# SPDX-License-Identifier: GPL-3.0-or-later
"""Flugwerk-Worker: Rhino-Modell vorbereiten.

Läuft nur in Blender:
    blender -b --factory-startup --python prepare_scene.py -- --input modell.3dm --out-dir jobs/x

Schritte:
1. leere Szene in Metern anlegen
2. .3dm mit dem Add-on import_3dm laden (Ebenen werden Collections, Blöcke Collection-Instanzen).
   Liegt das Modell weit weg vom Ursprung (Landeskoordinaten), wird vorher eine verschobene Kopie
   gemacht und diese geladen (siehe local_origin_m).
3. scene.blend speichern
4. alle sichtbaren Dreiecke in Welt-Koordinaten (Meter) als mesh.npz exportieren
5. layers.json schreiben: je Ebene Name, Pfad, Dreiecksanzahl und Bounding Box,
   dazu die Rhino-Materialien mit Farbe (für den realistischen Look, T-050)

Format von mesh.npz und layers.json: docs/ARCHITEKTUR.md.
Am Ende steht genau eine Zeile  FLUGWERK_RESULT {json}  auf stdout.
"""

import argparse
import json
import math
import os
import shutil
import tempfile
import sys
import time
import traceback

import addon_utils
import bpy
import numpy as np

RESULT_PREFIX = "FLUGWERK_RESULT "
FORMAT_VERSION = 1

# Grenzen für Plausibilitäts-Warnungen (keine Fehler, nur Hinweise an den Nutzer).
LARGE_MODEL_M = 5000.0  # größer als 5 km: vermutlich falsche Einheit (mm-Werte als Meter)
SMALL_MODEL_M = 0.5  # kleiner als 50 cm: vermutlich falsche Einheit (Meter-Werte als mm)
FAR_FROM_ORIGIN_M = 10000.0  # float32 ist ab ~10 km vom Ursprung nur noch auf ~1 mm genau
LOCAL_ORIGIN_STEP_M = 100.0  # der lokale Nullpunkt liegt auf runden 100 m (leichter zu lesen)
LOCAL_COPY_PREFIX = "_lokal_"  # eigener, neuer Unterordner für die verschobene Kopie

# Diese Rhino-Objekttypen werden zu Flächen. Kurven, Texte, Punkte usw. ignorieren wir:
# sie sind im Video nicht zu sehen und stören die Kollisionsprüfung.
SURFACE_TYPES = ("Brep", "Extrusion", "Mesh", "SubD")


class PrepareFailed(Exception):
    """Fehler mit einer verständlichen deutschen Meldung für den Nutzer."""


def report(data: dict) -> None:
    print(RESULT_PREFIX + json.dumps(data, ensure_ascii=False), flush=True)


def parse_args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True, help="path to the .3dm file")
    parser.add_argument("--out-dir", required=True, help="job folder for the results")
    return parser.parse_args(argv)


# ---------------------------------------------------------------------------
# 1. Add-on laden
# ---------------------------------------------------------------------------


def enable_import_3dm():
    """Schaltet import_3dm ein und gibt das Modul rhino3dm zurück.

    Blender läuft mit --factory-startup (ohne die Einstellungen des Nutzers). Darum schalten wir
    das Add-on hier selbst ein. Als Erweiterung heißt es z. B. 'bl_ext.user_default.import_3dm'.
    """
    names = [m.__name__ for m in addon_utils.modules() if m.__name__.split(".")[-1] == "import_3dm"]
    for name in names:
        addon_utils.enable(name, default_set=False)
        try:
            import rhino3dm
        except ImportError:
            continue
        if hasattr(bpy.ops.import_3dm, "some_data"):
            return rhino3dm
    raise PrepareFailed(IMPORT_3DM_MISSING)


# Eine Meldung für prepare UND für 'flugwerk doctor' (check_import_3dm.py benutzt sie auch).
IMPORT_3DM_RELEASES = "https://github.com/jesterKing/import_3dm/releases/latest"
IMPORT_3DM_MISSING = (
    "The Blender extension 'Import Rhinoceros 3D' (import_3dm) is missing or does not match "
    "this Blender version. Without it Flugwerk cannot read Rhino files. How to install it:\n"
    f"  1) Download the ZIP for Windows: {IMPORT_3DM_RELEASES}\n"
    "     (file 'import_3dm-<version>-windows_x64.zip', do not unpack it)\n"
    "  2) Open Blender > Edit > Preferences... > Extensions >\n"
    "     small arrow at the top right > 'Install from Disk...' > choose the ZIP\n"
    "  3) Then run 'uv run flugwerk doctor' again."
)


# ---------------------------------------------------------------------------
# 2. Rhino-Datei lesen (Einheit, Ebenen, welche Objekte auf welcher Ebene liegen)
# ---------------------------------------------------------------------------


def read_rhino_info(r3d, path: str) -> dict:
    model = r3d.File3dm.Read(path)
    if model is None:
        raise PrepareFailed(f"'{os.path.basename(path)}' is not a readable Rhino file (.3dm).")

    unit = model.Settings.ModelUnitSystem
    unit_name = str(unit).split(".")[-1]
    warnings = []
    if unit_name == "CustomUnits":
        raise PrepareFailed(
            "The Rhino file uses a custom unit. In Rhino, under "
            "Document Properties > Units, set metres, centimetres or millimetres."
        )
    if unit_name == "None":
        warnings.append("The Rhino file has no unit. Flugwerk assumes metres.")
        scale = 1.0
    else:
        scale = float(r3d.UnitSystem.UnitScale(unit, r3d.UnitSystem.Meters))
    if not (scale > 0 and np.isfinite(scale)):
        raise PrepareFailed(f"Unknown unit in the Rhino file: {unit_name}.")

    layers = {}
    for index, layer in enumerate(model.Layers):
        layers[str(layer.Id)] = {"order": index, "name": layer.Name, "path": layer.FullPath}

    # Objekte, die nur Teil einer Block-Definition sind, erscheinen nur über ihre Einfügungen.
    idef_objects = set()
    for idef in model.InstanceDefinitions:
        idef_objects.update(str(guid) for guid in idef.GetObjectIds())
    block_has_surface = blocks_with_surfaces(model)

    object_layer = {}
    visible_surfaces = 0  # sichtbare Flächen/Körper/Netze: für die Fehlermeldung unten
    hidden_surfaces = 0  # ausgeblendet oder auf ausgeschalteter Ebene: werden nicht importiert
    extent = Extent()  # wo das Modell liegt (in Rhino-Einheiten), für den lokalen Nullpunkt
    blocks = Blocks(model)
    for obj in model.Objects:
        layer = model.Layers.FindIndex(obj.Attributes.LayerIndex)
        if layer is not None:
            object_layer[str(obj.Attributes.Id)] = str(layer.Id)
        if str(obj.Attributes.Id) in idef_objects:
            continue
        kind = object_type(obj)
        is_surface = kind in SURFACE_TYPES or (
            kind == "InstanceReference"
            and block_has_surface.get(str(obj.Geometry.ParentIdefId), False)
        )
        if not is_surface:
            continue
        # Gleiche Regel wie import_3dm: Objekt sichtbar und seine Ebene eingeschaltet.
        if obj.Attributes.Visible and (layer is None or layer.Visible):
            visible_surfaces += 1
            extent.add_object(obj.Geometry, kind, blocks)
        else:
            hidden_surfaces += 1

    return {
        "unit": unit_name,
        "scale_to_m": scale,
        "layers": layers,
        "object_layer": object_layer,
        "visible_surfaces": visible_surfaces,
        "hidden_surfaces": hidden_surfaces,
        "warnings": warnings,
        "local_origin_m": local_origin_m(extent, scale),
        "far_blocks": len(block_offsets(blocks, scale)),
    }


class Extent:
    """Kleinste und größte Koordinate von Objekten (in Rhino-Einheiten, double)."""

    def __init__(self) -> None:
        self.lo = [math.inf] * 3
        self.hi = [-math.inf] * 3

    @property
    def valid(self) -> bool:
        return all(math.isfinite(v) for v in self.lo + self.hi)

    def add_point(self, x: float, y: float, z: float) -> None:
        for k, v in enumerate((x, y, z)):
            self.lo[k] = min(self.lo[k], v)
            self.hi[k] = max(self.hi[k], v)

    def add_object(self, geometry, kind: str, blocks: "Blocks") -> None:
        if kind == "InstanceReference":
            # Block: die Box seines Inhalts, so gedreht und verschoben wie die Einfügung.
            inner = blocks.extent(str(geometry.ParentIdefId))
            if inner.valid:
                xform = geometry.Xform
                for x in (inner.lo[0], inner.hi[0]):
                    for y in (inner.lo[1], inner.hi[1]):
                        for z in (inner.lo[2], inner.hi[2]):
                            self.add_point(*transform_point(xform, (x, y, z)))
            return
        box = geometry.GetBoundingBox()
        if box.IsValid:
            self.add_point(box.Min.X, box.Min.Y, box.Min.Z)
            self.add_point(box.Max.X, box.Max.Y, box.Max.Z)


def transform_point(xform, point: tuple) -> tuple:
    """Punkt mit einer Rhino-Transformation (4 x 4, ohne Perspektive) abbilden."""
    x, y, z = point
    return (
        xform.M00 * x + xform.M01 * y + xform.M02 * z + xform.M03,
        xform.M10 * x + xform.M11 * y + xform.M12 * z + xform.M13,
        xform.M20 * x + xform.M21 * y + xform.M22 * z + xform.M23,
    )


def rotate_vector(xform, vector: tuple) -> tuple:
    """Nur Drehen/Skalieren (ohne Verschieben): der lineare Teil der Transformation."""
    x, y, z = vector
    return (
        xform.M00 * x + xform.M01 * y + xform.M02 * z,
        xform.M10 * x + xform.M11 * y + xform.M12 * z,
        xform.M20 * x + xform.M21 * y + xform.M22 * z,
    )


class Blocks:
    """Block-Definitionen: welche Objekte drin sind und wo ihr Inhalt liegt (auch verschachtelt)."""

    def __init__(self, model) -> None:
        objects = {str(o.Attributes.Id): o for o in model.Objects}
        self.members = {
            str(idef.Id): [objects[str(g)] for g in idef.GetObjectIds() if str(g) in objects]
            for idef in model.InstanceDefinitions
        }
        self._extents: dict = {}

    def member_ids(self) -> set:
        return {str(o.Attributes.Id) for members in self.members.values() for o in members}

    def extent(self, idef_id: str) -> Extent:
        """Box des Inhalts in den eigenen Koordinaten der Definition (einmal gerechnet)."""
        if idef_id not in self._extents:
            result = Extent()
            self._extents[idef_id] = result  # schon eintragen: schützt vor Block-im-selben-Block
            for obj in self.members.get(idef_id, []):
                result.add_object(obj.Geometry, object_type(obj), self)
        return self._extents[idef_id]


def block_offsets(blocks: Blocks, scale: float) -> dict:
    """Block-Definitionen, deren Inhalt selbst weit vom Ursprung liegt -> Verschiebung (Einheiten).

    Beispiel: Ein Haus wurde in Landeskoordinaten gezeichnet und dann zum Block gemacht, der
    Basispunkt blieb bei 0,0,0. Dann liegt schon der Inhalt der Definition bei y = 5.400.000 m
    und wäre in Blender ungenau, egal wohin der Block eingefügt ist. Gleiche Regel wie fürs
    ganze Modell (local_origin_m).
    """
    result = {}
    for idef_id in blocks.members:
        origin = local_origin_m(blocks.extent(idef_id), scale)
        if any(origin):
            result[idef_id] = tuple(v / scale for v in origin)
    return result


def local_origin_m(extent: Extent, scale: float) -> list:
    """Wohin der Nullpunkt für Flugwerk rückt, in Metern. [0, 0, 0] = nichts verschieben.

    Blender rechnet mit float32 (etwa 7 gültige Stellen). Bei Landeskoordinaten wie
    y = 5.400.000 m bleibt dann nur noch eine Genauigkeit von 0,5 m: Kanten flackern und die
    Abstandsprüfung wird falsch. Darum: Liegt das Modell auf einer Achse weiter als 10 km vom
    Ursprung, rückt der Nullpunkt dort in die Mitte des Modells (auf 100 m gerundet). Beispiel:
    Modell bei y = 5.399.938 bis 5.400.058 m -> Nullpunkt y = 5.400.000 m, lokal -62 bis 58 m.
    """
    origin = []
    for lo, hi in zip(extent.lo, extent.hi):
        if not (math.isfinite(lo) and math.isfinite(hi)):
            origin.append(0.0)
            continue
        lo, hi = lo * scale, hi * scale
        if max(abs(lo), abs(hi)) <= FAR_FROM_ORIGIN_M:
            origin.append(0.0)
        else:
            origin.append(round((lo + hi) / 2 / LOCAL_ORIGIN_STEP_M) * LOCAL_ORIGIN_STEP_M)
    return origin


def _translate(r3d, obj, vector: tuple) -> None:
    if not any(vector):
        return
    if not obj.Geometry.Translate(r3d.Vector3d(*vector)):
        raise PrepareFailed(
            f"An object ({object_type(obj)}) could not be moved to the local origin. "
            "Please move the model closer to 0,0,0 in Rhino."
        )


def write_local_copy(r3d, path: str, folder: str, origin_m: list, scale: float) -> str:
    """Speichert in folder eine Kopie des Modells nahe 0,0,0. Gibt ihren Pfad zurück.

    Verschoben wird mit rhino3dm in doppelter Genauigkeit, also bevor Blender die Zahlen auf
    float32 rundet. Drei Schritte:
    1. Liegt der Inhalt einer Block-Definition selbst weit draußen (block_offsets), wird er um
       d zum Ursprung der Definition geholt.
    2. Jede Einfügung dieses Blocks gleicht das aus, damit am Ende alles am selben Ort steht.
       Ist die Einfügung gedreht (Drehung A), wandert sie um A * d (nicht um d).
    3. Alle Objekte außerhalb von Blöcken (auch die Einfügungen) wandern um -origin_m.
       Inhalte von Blöcken nicht: Sie wandern mit ihren Einfügungen (sonst doppelt).
    Die Kopie heißt wie das Original, weil import_3dm die oberste Collection nach dem
    Dateinamen benennt.
    """
    model = r3d.File3dm.Read(path)
    blocks = Blocks(model)
    offsets = block_offsets(blocks, scale)
    for idef_id, d in offsets.items():  # 1.
        for obj in blocks.members[idef_id]:
            _translate(r3d, obj, tuple(-v for v in d))
    for obj in model.Objects:  # 2. (Einfügungen in und außerhalb von Blöcken)
        if object_type(obj) == "InstanceReference":
            d = offsets.get(str(obj.Geometry.ParentIdefId))
            if d:
                _translate(r3d, obj, rotate_vector(obj.Geometry.Xform, d))
    in_blocks = blocks.member_ids()
    shift = tuple(-v / scale for v in origin_m)
    for obj in model.Objects:  # 3.
        if str(obj.Attributes.Id) not in in_blocks:
            _translate(r3d, obj, shift)
    target = os.path.join(folder, os.path.basename(path))
    if not model.Write(target, 0):
        raise PrepareFailed(f"The shifted copy could not be saved: {target}")
    return target


def object_type(obj) -> str:
    return str(obj.Geometry.ObjectType).split(".")[-1]


def blocks_with_surfaces(model) -> dict:
    """Welche Block-Definitionen enthalten Flächen/Körper/Netze (auch über verschachtelte Blöcke)?

    Nur für die Fehlermeldung: Eine Datei aus lauter Block-Einfügungen ohne Render-Meshes
    soll denselben Rat bekommen wie eine Datei mit normalen Körpern ohne Render-Meshes.
    """
    objects = {str(o.Attributes.Id): o for o in model.Objects}
    has_surface, nested = {}, {}
    for idef in model.InstanceDefinitions:
        key = str(idef.Id)
        has_surface[key] = False
        nested[key] = []
        for guid in idef.GetObjectIds():
            obj = objects.get(str(guid))
            if obj is None:
                continue
            kind = object_type(obj)
            if kind in SURFACE_TYPES:
                has_surface[key] = True
            elif kind == "InstanceReference":
                nested[key].append(str(obj.Geometry.ParentIdefId))
    changed = True
    while changed:  # so lange weitergeben, bis sich nichts mehr ändert (Verschachtelung)
        changed = False
        for key, children in nested.items():
            if not has_surface[key] and any(has_surface.get(c, False) for c in children):
                has_surface[key] = True
                changed = True
    return has_surface


# ---------------------------------------------------------------------------
# 3. In Blender importieren und speichern
# ---------------------------------------------------------------------------


def new_scene_in_meters() -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    units = bpy.context.scene.unit_settings
    units.system = "METRIC"
    units.length_unit = "METERS"
    units.scale_length = 1.0  # import_3dm rechnet mit diesem Wert in Meter um


def import_model(path: str) -> None:
    result = bpy.ops.import_3dm.some_data(
        filepath=path,
        import_brep=True,
        import_extrusions=True,
        import_meshes=True,
        import_subd=True,
        import_instances=True,  # Blöcke
        import_curves=False,
        import_annotations=False,
        import_pointset=False,
        import_views=False,
        import_named_views=False,
        import_groups=False,
        import_hidden_objects=False,  # was in Rhino ausgeblendet ist, kommt nicht ins Video
        import_hidden_layers=False,
        import_layers_as_empties=False,  # Ebenen als Collections
    )
    if "FINISHED" not in result:
        raise PrepareFailed(
            f"Blender could not load '{os.path.basename(path)}' (returned {sorted(result)})."
        )


# ---------------------------------------------------------------------------
# 4. Dreiecksnetz exportieren
# ---------------------------------------------------------------------------


def collect_triangles(info: dict) -> dict:
    """Sammelt alle sichtbaren Dreiecke in Welt-Koordinaten, sortiert nach Rhino-Ebene."""
    depsgraph = bpy.context.evaluated_depsgraph_get()
    object_layer = info["object_layer"]

    local_cache = {}  # gleiche Geometrie (z. B. Block-Einfügungen) nur einmal auslesen
    chunks = []  # (Ebenen-ID, Eckpunkte Welt (n,3), Dreiecke (m,3))
    empty_by_layer = {}

    for inst in depsgraph.object_instances:
        obj = inst.object
        if obj.type != "MESH":
            continue

        # Zu welcher Rhino-Ebene gehört das? Bei Blöcken die Ebene der Einfügung.
        # (Die Block-Definition selbst legt import_3dm in eine ausgeblendete Collection,
        # sie erscheint hier also nur über ihre Einfügungen.)
        owner = inst.parent.original if inst.is_instance and inst.parent else obj.original
        layer_id = object_layer.get(owner.get("rhid")) or object_layer.get(obj.original.get("rhid"))
        if layer_id is None:
            layer_id = "?"

        key = obj.original.name
        if key not in local_cache:
            mesh = obj.to_mesh()
            mesh.calc_loop_triangles()
            co = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
            mesh.vertices.foreach_get("co", co)
            tris = np.empty(len(mesh.loop_triangles) * 3, dtype=np.int32)
            mesh.loop_triangles.foreach_get("vertices", tris)
            obj.to_mesh_clear()
            local_cache[key] = (co.reshape(-1, 3).astype(np.float64), tris.reshape(-1, 3))
        co, tris = local_cache[key]

        if len(tris) == 0:
            empty_by_layer[layer_id] = empty_by_layer.get(layer_id, 0) + 1
            continue

        # Nur Eckpunkte behalten, die zu Dreiecken gehören (keine losen Punkte).
        used, remapped = np.unique(tris, return_inverse=True)
        matrix = np.array(inst.matrix_world, dtype=np.float64)
        world = co[used] @ matrix[:3, :3].T + matrix[:3, 3]
        chunks.append((layer_id, world, remapped.reshape(-1, 3)))

    return {"chunks": chunks, "empty_by_layer": empty_by_layer}


def build_outputs(info: dict, collected: dict) -> tuple:
    """Baut die Arrays für mesh.npz und den Inhalt von layers.json."""
    layers = info["layers"]
    chunks = collected["chunks"]

    # Nur Ebenen mit Dreiecken, in der Reihenfolge der Rhino-Ebenentabelle.
    used_ids = sorted({c[0] for c in chunks}, key=lambda lid: layers.get(lid, {}).get("order", 1e9))
    index_of = {lid: i for i, lid in enumerate(used_ids)}

    vertices, faces, face_layer = [], [], []
    offset = 0
    for layer_id, world, tris in chunks:
        vertices.append(world)
        faces.append(tris + offset)
        face_layer.append(np.full(len(tris), index_of[layer_id], dtype=np.int32))
        offset += len(world)

    # Gleich hier auf float32 runden, wie es in mesh.npz gespeichert wird. Die Bounding Boxes
    # unten passen dann genau zu den gespeicherten Eckpunkten (wichtig weit weg vom Ursprung,
    # wo float32 nur noch auf Millimeter genau ist).
    vertices = np.concatenate(vertices).astype(np.float32)
    faces = np.concatenate(faces).astype(np.int32)
    face_layer = np.concatenate(face_layer)
    if not np.isfinite(vertices).all():
        raise PrepareFailed("The model contains invalid coordinates (infinity or NaN).")

    layer_entries = []
    for i, layer_id in enumerate(used_ids):
        corners = vertices[faces[face_layer == i].ravel()]
        meta = layers.get(layer_id, {"name": "(no layer)", "path": "(no layer)"})
        layer_entries.append(
            {
                "name": meta["name"],
                "path": meta["path"],
                "triangles": int((face_layer == i).sum()),
                "bbox": bbox_dict(corners),
            }
        )

    layers_json = {
        "format": FORMAT_VERSION,
        "source_unit": info["unit"],
        "scale_to_m": info["scale_to_m"],
        "bbox": bbox_dict(vertices),
        "local_origin_m": info["local_origin_m"],
        "layers": layer_entries,
    }
    return vertices, faces, face_layer, layers_json


def bbox_dict(points: np.ndarray) -> dict:
    # Auf 0,1 mm runden: genauer misst niemand, und die Datei bleibt lesbar.
    return {
        "min": [round(float(v), 4) for v in points.min(axis=0)],
        "max": [round(float(v), 4) for v in points.max(axis=0)],
    }


def format_int(value: float) -> str:
    """12345.6 -> '12,346'."""
    return f"{value:,.0f}"


def plausibility_warnings(layers_json: dict) -> list:
    warnings = []
    lo = np.array(layers_json["bbox"]["min"])
    hi = np.array(layers_json["bbox"]["max"])
    size = float((hi - lo).max())
    unit = layers_json["source_unit"]
    if size > LARGE_MODEL_M:
        warnings.append(
            f"The model is {format_int(size)} m in size (unit in Rhino: {unit}). "
            "Is the unit right? Was it perhaps drawn in millimetres but set to metres?"
        )
    elif size < SMALL_MODEL_M:
        warnings.append(
            f"The model is only {size:.3f} m in size (unit in Rhino: {unit}). "
            "Is the unit right? Was it perhaps drawn in metres but set to millimetres?"
        )
    origin = layers_json["local_origin_m"]
    if any(origin):
        shown = ", ".join(format_int(v) for v in origin)
        warnings.append(
            f"The model lies far from the origin (e.g. national grid coordinates). Flugwerk "
            f"therefore works with a shifted origin at ({shown}) m. This does not change the video."
        )
    far = float(np.abs(np.concatenate([lo, hi])).max())
    if far > FAR_FROM_ORIGIN_M:  # trotz Verschiebung: Teile liegen sehr weit auseinander
        warnings.append(
            f"Parts of the model are {format_int(far)} m from the origin. The checks "
            "become imprecise as a result. Are single objects far away from the rest? Check "
            "in Rhino and move them closer together."
        )
    return warnings


def empty_mesh_warnings(info: dict, empty_by_layer: dict) -> list:
    if not empty_by_layer:
        return []
    count = sum(empty_by_layer.values())
    names = sorted(info["layers"].get(lid, {}).get("path", "?") for lid in empty_by_layer)
    return [
        f"{count} object(s) without a render mesh skipped (layer: {', '.join(names)}). "
        "They are missing in the video. Fix: show shaded in Rhino and save normally."
    ]


def no_render_meshes_message(info: dict, path: str) -> str:
    """Erklärt, warum nichts zu rendern ist, und was in Rhino hilft."""
    name = os.path.basename(path)
    visible, hidden = info["visible_surfaces"], info["hidden_surfaces"]
    parts = [f"The model '{name}' contains no render meshes."]
    if visible > 0:
        parts.append(
            f"There are {visible} visible surfaces/solids, but without a saved render mesh. "
            "In Rhino open the file, switch on a shaded view and save with 'Save' "
            "(not 'Save Small' / 'Save geometry only')."
        )
    if hidden > 0:
        parts.append(
            f"{hidden} surfaces/solids are hidden or on layers that are switched off. "
            "Flugwerk only takes what is visible. Show them in Rhino or switch the layers on."
        )
    if visible == 0 and hidden == 0:
        parts.append("There are no surfaces, solids or meshes. Is the file empty?")
    return " ".join(parts)


# ---------------------------------------------------------------------------
# Ablauf
# ---------------------------------------------------------------------------


def tag_layer_paths(info: dict) -> None:
    """Schreibt an jedes Objekt seinen vollen Rhino-Ebenenpfad (Eigenschaft 'flugwerk_layer').

    Der Render-Worker braucht das für Materialien nach Ebenen (T-024). Die Collection-Namen
    reichen nicht: Blender macht aus zwei Unterebenen "Dach" die Namen "Dach" und "Dach.001".
    """
    for obj in bpy.data.objects:
        layer_id = info["object_layer"].get(obj.get("rhid"))
        if layer_id in info["layers"]:
            obj["flugwerk_layer"] = info["layers"][layer_id]["path"]


def material_summary() -> list:
    """Rhino-Materialien mit Farbe und den Ebenen, auf denen sie vorkommen (für layers.json).

    Der Kern ordnet sie nach ihrem Namen Gruppen zu ("Seepark Glas" -> glas), siehe
    flugwerk/look.py. import_3dm legt je Rhino-Material ein Blender-Material mit einem
    "Principled BSDF" an.
    """
    found = {}
    for obj in bpy.data.objects:
        if obj.type != "MESH":
            continue
        for slot in obj.material_slots:
            mat = slot.material
            if mat is None:
                continue
            entry = found.setdefault(mat.name, {"name": mat.name, "layers": set()})
            if "flugwerk_layer" in obj:
                entry["layers"].add(str(obj["flugwerk_layer"]))
            bsdf = None
            if mat.use_nodes and mat.node_tree is not None:
                bsdf = next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
            if bsdf is not None:
                entry["color"] = [round(v, 4) for v in bsdf.inputs["Base Color"].default_value[:3]]
                entry["transmission"] = round(bsdf.inputs["Transmission Weight"].default_value, 3)
                entry["alpha"] = round(bsdf.inputs["Alpha"].default_value, 3)
    for entry in found.values():
        entry["layers"] = sorted(entry["layers"])
    return [found[name] for name in sorted(found)]


def run(input_path: str, out_dir: str) -> dict:
    start = time.time()
    if not os.path.isfile(input_path):
        raise PrepareFailed(f"File not found: {input_path}")
    os.makedirs(out_dir, exist_ok=True)

    new_scene_in_meters()
    r3d = enable_import_3dm()
    info = read_rhino_info(r3d, input_path)
    if any(info["local_origin_m"]) or info["far_blocks"]:
        # Ein eigener, neuer Ordner: Was der Nutzer im Auftragsordner liegen hat, bleibt unberührt.
        folder = tempfile.mkdtemp(prefix=LOCAL_COPY_PREFIX, dir=out_dir)
        try:
            local_copy = write_local_copy(
                r3d, input_path, folder, info["local_origin_m"], info["scale_to_m"]
            )
            import_model(local_copy)
        finally:
            shutil.rmtree(folder, ignore_errors=True)
    else:
        import_model(input_path)

    collected = collect_triangles(info)
    if not collected["chunks"]:
        raise PrepareFailed(no_render_meshes_message(info, input_path))
    vertices, faces, face_layer, layers_json = build_outputs(info, collected)

    warnings = (
        info["warnings"]
        + empty_mesh_warnings(info, collected["empty_by_layer"])
        + plausibility_warnings(layers_json)
    )

    blend_path = os.path.join(out_dir, "scene.blend")
    mesh_path = os.path.join(out_dir, "mesh.npz")
    layers_path = os.path.join(out_dir, "layers.json")

    tag_layer_paths(info)
    layers_json["materials"] = material_summary()
    bpy.ops.wm.save_as_mainfile(filepath=blend_path, check_existing=False, compress=True)
    np.savez_compressed(mesh_path, vertices=vertices, faces=faces, face_layer=face_layer)
    with open(layers_path, "w", encoding="utf-8") as f:
        json.dump(layers_json, f, ensure_ascii=False, indent=2)

    return {
        "ok": True,
        "blender": bpy.app.version_string,
        "seconds": round(time.time() - start, 1),
        "source_unit": layers_json["source_unit"],
        "scale_to_m": layers_json["scale_to_m"],
        "layers": len(layers_json["layers"]),
        "triangles": int(len(faces)),
        "bbox": layers_json["bbox"],
        "local_origin_m": layers_json["local_origin_m"],
        "warnings": warnings,
        "files": {"scene": blend_path, "mesh": mesh_path, "layers": layers_path},
    }


def main() -> None:
    try:
        args = parse_args()
        report(run(os.path.abspath(args.input), os.path.abspath(args.out_dir)))
    except PrepareFailed as exc:
        report({"ok": False, "error": str(exc)})
        sys.exit(1)
    except Exception as exc:  # noqa: BLE001 - jeder Fehler soll als klare Meldung zurückkommen
        traceback.print_exc()
        report({"ok": False, "error": f"Preparing the model aborted: {exc}"})
        sys.exit(1)


# Nur starten, wenn Blender diese Datei direkt ausführt (nicht, wenn check_import_3dm.py
# sie importiert, um enable_import_3dm mitzubenutzen).
if __name__ == "__main__":
    main()
