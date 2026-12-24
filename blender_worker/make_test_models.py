# SPDX-License-Identifier: GPL-3.0-or-later
"""Erzeugt kleine Rhino-Testmodelle für die Tests von prepare_scene.py.

Läuft in Blender, weil das Add-on import_3dm die Bibliothek rhino3dm mitbringt:
    blender -b --factory-startup --python make_test_models.py -- --out-dir samples

Erzeugt drei Dateien (alle Maße unten sind in der Datei-Einheit angegeben):

test_mm.3dm  (Einheit Millimeter)
    Ebene "Boden"              Platte  x -5000..15000, y -5000..11000, z 0          -> 2 Dreiecke
    Ebene "Gebaeude"           Quader  x 0..10000,     y 0..6000,      z 0..3000    -> 12 Dreiecke
    Ebene "Gebaeude::Dach"     Pyramide auf dem Quader, Spitze z = 4500             -> 4 Dreiecke
    Ebene "Baeume"             Block "Baum" (Quader 1000 x 1000 x 5000) zweimal
                               eingesetzt bei (17000, 2000) und (17000, 8000)      -> 2 x 12 Dreiecke
    Ebene "OhneMesh"           Brep-Quader OHNE Render-Mesh                         -> wird übersprungen
    Ebene "Versteckt"          ausgeschaltete Ebene mit Quader weit draußen         -> darf nicht vorkommen
    Ebene "Boden", unsichtbar  ausgeblendetes Objekt weit draußen                   -> darf nicht vorkommen
    Erwartet in Metern: bbox min (-5, -5, 0), max (17.5, 11, 5), 42 Dreiecke.

test_leer.3dm             Datei ohne Objekte.
test_ohne_rendermesh.3dm  Nur ein Brep-Quader ohne Render-Mesh (wie "Klein speichern" in Rhino).
test_nur_versteckt.3dm    Netze mit Dreiecken, aber alle ausgeblendet oder auf ausgeschalteter Ebene.
test_block_ohne_rendermesh.3dm  Ein sichtbar eingefügter Block, dessen einziger Körper kein
                          Render-Mesh hat (der Block steckt in einem zweiten, äußeren Block).
"""

import argparse
import math
import os
import sys

import addon_utils


def load_rhino3dm():
    for mod in addon_utils.modules():
        if mod.__name__.split(".")[-1] == "import_3dm":
            addon_utils.enable(mod.__name__, default_set=False)
            break
    import rhino3dm

    return rhino3dm


r3d = load_rhino3dm()

# rhino3dm greift manchmal noch auf Objekte zu, die Python schon freigegeben hat
# (Absturz "EXCEPTION_ACCESS_VIOLATION"). Darum heben wir alles bis zum Schreiben auf.
KEEP_ALIVE = []


def keep(obj):
    KEEP_ALIVE.append(obj)
    return obj


def far_away(mesh, dy):
    """Netz um dy nach Norden schieben, doppelt genau (wie Rhino bei Netzen weit draußen).

    Direkt bei y = 5.400.000 m angelegt, wären die Eckpunkte nur float32 (0,5 m genau):
    Vertices.Add nimmt float32. Darum am Ursprung bauen und dann mit Translate verschieben.
    """
    mesh.Vertices.UseDoublePrecisionVertices = True
    mesh.Translate(r3d.Vector3d(0, dy, 0))
    return mesh


def box_mesh(x0, y0, z0, x1, y1, z1):
    """Geschlossener Quader als Netz aus 6 Vierecken."""
    mesh = r3d.Mesh()
    for x, y, z in [
        (x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
        (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1),
    ]:
        mesh.Vertices.Add(x, y, z)
    for face in [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]:
        mesh.Faces.AddFace(*face)
    return keep(mesh)


def plate_mesh(x0, y0, x1, y1, z):
    mesh = r3d.Mesh()
    for x, y in [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]:
        mesh.Vertices.Add(x, y, z)
    mesh.Faces.AddFace(0, 1, 2, 3)
    return keep(mesh)


def pyramid_mesh(x0, y0, x1, y1, z0, apex_z):
    mesh = r3d.Mesh()
    for x, y in [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]:
        mesh.Vertices.Add(x, y, z0)
    mesh.Vertices.Add((x0 + x1) / 2, (y0 + y1) / 2, apex_z)
    for a, b in [(0, 1), (1, 2), (2, 3), (3, 0)]:
        mesh.Faces.AddFace(a, b, 4)
    return keep(mesh)


def add_layer(model, name, parent_index=None, visible=True):
    layer = keep(r3d.Layer())
    layer.Name = name
    layer.Visible = visible
    if parent_index is not None:
        layer.ParentLayerId = model.Layers.FindIndex(parent_index).Id
    return model.Layers.Add(layer)


def attributes(layer_index, name, visible=True):
    attr = r3d.ObjectAttributes()
    attr.LayerIndex = layer_index
    attr.Name = name
    attr.Visible = visible
    return keep(attr)


def brep_box(x0, y0, z0, x1, y1, z1):
    return keep(
        r3d.Brep.CreateFromBoundingBox(
            keep(r3d.BoundingBox(r3d.Point3d(x0, y0, z0), r3d.Point3d(x1, y1, z1)))
        )
    )


def make_mm_model(path):
    model = r3d.File3dm()
    model.Settings.ModelUnitSystem = r3d.UnitSystem.Millimeters

    boden = add_layer(model, "Boden")
    gebaeude = add_layer(model, "Gebaeude")
    dach = add_layer(model, "Dach", parent_index=gebaeude)
    baeume = add_layer(model, "Baeume")
    ohne_mesh = add_layer(model, "OhneMesh")
    versteckt = add_layer(model, "Versteckt", visible=False)

    model.Objects.AddMesh(plate_mesh(-5000, -5000, 15000, 11000, 0), attributes(boden, "Boden"))
    model.Objects.AddMesh(box_mesh(0, 0, 0, 10000, 6000, 3000), attributes(gebaeude, "Haus"))
    model.Objects.AddMesh(pyramid_mesh(0, 0, 10000, 6000, 3000, 4500), attributes(dach, "Dach"))
    model.Objects.AddBrep(brep_box(2000, 2000, 0, 3000, 3000, 1000), attributes(ohne_mesh, "Kiste"))
    model.Objects.AddMesh(
        box_mesh(90000, 0, 0, 91000, 1000, 1000), attributes(versteckt, "AufVersteckterEbene")
    )
    model.Objects.AddMesh(
        box_mesh(-90000, 0, 0, -89000, 1000, 1000),
        attributes(boden, "Ausgeblendet", visible=False),
    )

    # Block "Baum": Definition liegt um den Ursprung, eingesetzt wird er zweimal.
    tree_mesh = box_mesh(-500, -500, 0, 500, 500, 5000)
    tree_attr = attributes(baeume, "Baumstamm")
    idef_index = model.InstanceDefinitions.Add(
        "Baum", "Testbaum", "", "", r3d.Point3d(0, 0, 0), (tree_mesh,), (tree_attr,)
    )
    idef_id = model.InstanceDefinitions.FindIndex(idef_index).Id
    for x, y in [(17000, 2000), (17000, 8000)]:
        ref = keep(r3d.InstanceReference(idef_id, keep(r3d.Transform.Translation(x, y, 0))))
        model.Objects.AddInstanceObject(ref, attributes(baeume, f"Baum_{y}"))

    write(model, path)


def make_empty_model(path):
    model = r3d.File3dm()
    model.Settings.ModelUnitSystem = r3d.UnitSystem.Meters
    write(model, path)


def make_no_render_mesh_model(path):
    model = r3d.File3dm()
    model.Settings.ModelUnitSystem = r3d.UnitSystem.Meters
    layer = add_layer(model, "Gebaeude")
    model.Objects.AddBrep(brep_box(0, 0, 0, 10, 6, 3), attributes(layer, "Haus"))
    write(model, path)


def make_hidden_only_model(path):
    model = r3d.File3dm()
    model.Settings.ModelUnitSystem = r3d.UnitSystem.Meters
    off = add_layer(model, "Ausgeschaltet", visible=False)
    on = add_layer(model, "Sichtbar")
    model.Objects.AddMesh(box_mesh(0, 0, 0, 10, 6, 3), attributes(off, "Haus"))
    model.Objects.AddMesh(box_mesh(20, 0, 0, 22, 2, 2), attributes(on, "Kiste", visible=False))
    write(model, path)


def make_block_without_render_mesh_model(path):
    model = r3d.File3dm()
    model.Settings.ModelUnitSystem = r3d.UnitSystem.Meters
    layer = add_layer(model, "Moebel")
    inner_geo = brep_box(0, 0, 0, 1, 1, 1)
    inner_attr = attributes(layer, "Kiste")
    inner_index = model.InstanceDefinitions.Add(
        "Kiste", "", "", "", r3d.Point3d(0, 0, 0), (inner_geo,), (inner_attr,)
    )
    inner_id = model.InstanceDefinitions.FindIndex(inner_index).Id
    # Äußerer Block "Regal" enthält nur eine Einfügung von "Kiste" (verschachtelt).
    nested_ref = keep(r3d.InstanceReference(inner_id, keep(r3d.Transform.Translation(0, 0, 1))))
    outer_attr = attributes(layer, "KisteImRegal")
    outer_index = model.InstanceDefinitions.Add(
        "Regal", "", "", "", r3d.Point3d(0, 0, 0), (nested_ref,), (outer_attr,)
    )
    outer_id = model.InstanceDefinitions.FindIndex(outer_index).Id
    ref = keep(r3d.InstanceReference(outer_id, keep(r3d.Transform.Translation(5, 5, 0))))
    model.Objects.AddInstanceObject(ref, attributes(layer, "Regal_1"))
    write(model, path)


def make_block_materials_model(path):
    """Blöcke für den Look 'materials' (T-024): gleicher Block auf zwei Ebenen + Block im Block.

    Erwartung: Regal auf Ebene 'Holz' -> Brett und innere Kiste Holz; Regal auf 'Glas' -> Glas;
    die einzelne Kiste auf 'Sonstiges' bleibt weiß. Die Vorlagen selbst liegen auf 'Sonstiges'.
    """
    model = r3d.File3dm()
    model.Settings.ModelUnitSystem = r3d.UnitSystem.Meters
    sonstiges = add_layer(model, "Sonstiges")
    holz = add_layer(model, "Holz")
    glas = add_layer(model, "Glas")
    kiste_index = model.InstanceDefinitions.Add(
        "Kiste", "", "", "", r3d.Point3d(0, 0, 0),
        (box_mesh(0, 0, 0, 1, 1, 1),), (attributes(sonstiges, "Kiste"),),
    )  # fmt: skip
    kiste_id = model.InstanceDefinitions.FindIndex(kiste_index).Id
    kiste_im_regal = keep(r3d.InstanceReference(kiste_id, keep(r3d.Transform.Translation(0, 0, 1))))
    regal_index = model.InstanceDefinitions.Add(
        "Regal", "", "", "", r3d.Point3d(0, 0, 0),
        (box_mesh(-0.5, -0.5, 0, 1.5, 1.5, 0.2), kiste_im_regal),
        (attributes(sonstiges, "Brett"), attributes(sonstiges, "KisteImRegal")),
    )  # fmt: skip
    regal_id = model.InstanceDefinitions.FindIndex(regal_index).Id
    for x, layer, name in ((0, holz, "Regal_Holz"), (5, glas, "Regal_Glas")):
        ref = keep(r3d.InstanceReference(regal_id, keep(r3d.Transform.Translation(x, 0, 0))))
        model.Objects.AddInstanceObject(ref, attributes(layer, name))
    ref = keep(r3d.InstanceReference(kiste_id, keep(r3d.Transform.Translation(10, 0, 0))))
    model.Objects.AddInstanceObject(ref, attributes(sonstiges, "Kiste_einzeln"))
    write(model, path)


def make_far_blocks_model(path):
    """Blöcke in Landeskoordinaten (T-026), in Millimetern.

    Der Inhalt der Definition "Haus" wurde bei y = 5.400.000 m gezeichnet, der Basispunkt
    blieb bei 0,0,0. Eingefügt wird er (a) unverändert, (b) um 90° um seine Mitte gedreht und
    (c) in einem zweiten Block "Siedlung", dort um 180° gedreht. Dazu ein Boden ohne Block.
    Erwartung nach prepare (lokal, Meter, Nullpunkt y = 5.400.000):
      Haus_einzeln (0, 0, 0)-(10, 6, 3), Haus_gedreht (2, -2, 0)-(8, 8, 3),
      Siedlung (20, 0, 0)-(30, 6, 3), Boden (-10, -10, 0)-(40, 20, 0).
    """
    far = 5_400_000_000  # mm
    model = r3d.File3dm()
    model.Settings.ModelUnitSystem = r3d.UnitSystem.Millimeters
    vorlagen = add_layer(model, "Vorlagen")
    boden = add_layer(model, "Boden")
    einzeln = add_layer(model, "Haus_einzeln")
    gedreht = add_layer(model, "Haus_gedreht")
    siedlung = add_layer(model, "Siedlung")
    up = r3d.Vector3d(0, 0, 1)

    model.Objects.AddMesh(far_away(plate_mesh(-10000, -10000, 40000, 20000, 0), far),
                          attributes(boden, "Boden"))  # fmt: skip
    haus_index = model.InstanceDefinitions.Add(
        "Haus", "", "", "", r3d.Point3d(0, 0, 0),
        (far_away(box_mesh(0, 0, 0, 10000, 6000, 3000), far),), (attributes(vorlagen, "Haus"),),
    )  # fmt: skip
    haus_id = model.InstanceDefinitions.FindIndex(haus_index).Id
    ref = keep(r3d.InstanceReference(haus_id, keep(r3d.Transform.Identity())))
    model.Objects.AddInstanceObject(ref, attributes(einzeln, "Haus_einzeln"))
    turn = keep(r3d.Transform.Rotation(math.pi / 2, up, r3d.Point3d(5000, far + 3000, 0)))
    model.Objects.AddInstanceObject(
        keep(r3d.InstanceReference(haus_id, turn)), attributes(gedreht, "Haus_gedreht")
    )
    half = keep(r3d.Transform.Rotation(math.pi, up, r3d.Point3d(15000, far + 3000, 0)))
    nested = keep(r3d.InstanceReference(haus_id, half))
    siedlung_index = model.InstanceDefinitions.Add(
        "Siedlung", "", "", "", r3d.Point3d(0, 0, 0), (nested,),
        (attributes(vorlagen, "HausInSiedlung"),),
    )  # fmt: skip
    siedlung_id = model.InstanceDefinitions.FindIndex(siedlung_index).Id
    ref = keep(r3d.InstanceReference(siedlung_id, keep(r3d.Transform.Identity())))
    model.Objects.AddInstanceObject(ref, attributes(siedlung, "Siedlung"))
    write(model, path)


def write(model, path):
    if not model.Write(path, 8):
        raise RuntimeError(f"Could not write {path}")
    print(f"geschrieben: {path}")


def main():
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", required=True)
    args = parser.parse_args(argv)
    out_dir = os.path.abspath(args.out_dir)
    os.makedirs(out_dir, exist_ok=True)
    make_mm_model(os.path.join(out_dir, "test_mm.3dm"))
    make_empty_model(os.path.join(out_dir, "test_leer.3dm"))
    make_no_render_mesh_model(os.path.join(out_dir, "test_ohne_rendermesh.3dm"))
    make_hidden_only_model(os.path.join(out_dir, "test_nur_versteckt.3dm"))
    make_block_without_render_mesh_model(os.path.join(out_dir, "test_block_ohne_rendermesh.3dm"))
    make_block_materials_model(os.path.join(out_dir, "test_bloecke_material.3dm"))
    make_far_blocks_model(os.path.join(out_dir, "test_bloecke_weit.3dm"))


main()
