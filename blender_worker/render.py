# SPDX-License-Identifier: GPL-3.0-or-later
"""Flugwerk-Worker: Kameraflug rendern.

Läuft nur in Blender:
    blender -b --factory-startup --python render.py -- \\
        --scene scene.blend --path path.json --mode preview --out-dir jobs/<auftrag>

Was passiert:
1. scene.blend öffnen (von prepare_scene.py, schon in Metern).
2. Weißmodell-Look: alle Flächen weiß, Himmel mit Verlauf, Sonne mit weichem Schatten,
   heller Boden unter dem Modell.
3. Kamera anlegen und Bild für Bild nach path.json setzen (Position + Blickpunkt, Roll = 0).
   Look "materials" (T-024): Ebenen mit erkanntem Namen (Glas, Holz, ...) bekommen ein
   einfaches Material, alles andere bleibt weiß. Welche Ebene welche Gruppe ist, entscheidet
   der Kern und schreibt es in materials.json (flugwerk/materials.py).
4. Mit Eevee rendern:
   - preview: 9 Einzelbilder 640x360 -> preview/frame_01.png ... frame_09.png
   - video:   alle Bilder 1920x1080 einzeln als PNG in einen Bilderordner, danach daraus
              video.mp4 (H.264). Schon fertige Bilder werden übersprungen: Nach einem Abbruch
              geht es dort weiter (T-053). Stufe standard: Eevee. Stufe final: Cycles auf der
              Grafikkarte mit Entrauschen (Denoiser).
   - stills:  einzelne Standbilder aus stills.json (eigene Kameras, auch mit shift_y)
Look "realistic" (T-050 bis T-052, Standard ab E-022): Rhino-Materialien, Himmel mit Sonne,
Wiese bis zum Horizont, Blätter. Steht in look_real.py; was gezeigt wird, entscheidet der Kern
vorher in look.json (Sonnenrichtung, Stimmung, Materialgruppen).
Am Ende genau eine Zeile FLUGWERK_RESULT {json}.
"""

import argparse
import json
import math
import os
import re
import sys
import time
import traceback

import bpy
import numpy as np
from mathutils import Vector

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # look_real.py liegt daneben
import look_real  # noqa: E402

RESULT_PREFIX = "FLUGWERK_RESULT "

PREVIEW_COUNT = 9
PREVIEW_SIZE = (640, 360)
VIDEO_SIZE = (1920, 1080)

# Eevee-Qualität: Bilder pro Pixel, über die geglättet wird. 16 reicht für die Vorschau.
# Für das Video 32: sauberere Kanten und Schatten, und auf dem Entwicklungsrechner (RTX 5060)
# trotzdem deutlich unter 1 s pro Bild (gemessen).
SAMPLES = {"preview": 16, "video": 32, "stills": 64}
# Realistischer Look: weiche Sonnenschatten und Blätter brauchen mehr Samples, sonst rauscht es.
SAMPLES_REALISTIC = {"preview": 24, "video": 48, "stills": 96}
STAGES = ("draft", "standard", "final")
# Stufe draft (T-060): schneller Probelauf, kleiner und mit wenig Samples, ohne Bewegungsunschärfe.
DRAFT_SIZE = (1280, 720)
DRAFT_SAMPLES = 10
# Bewegungsunschärfe (T-060): kurze Verschlusszeit, 0,25 Bild = 90°-Verschluss. Das wischt
# Kanten bei Fahrt weich, ohne den Film zu verschmieren (Kinofilm: 0,5).
MOTION_SHUTTER = 0.25
# Eevee-Pixelfilter in Pixeln: etwas weicher als 1,5 (Standard) gegen Flimmern feiner Blätter.
EEVEE_FILTER_PX = 2.0
# Stufe final (Cycles): Lichtstrahlen je Pixel. Der Denoiser entfernt das Restrauschen; adaptive
# Sampling hört in ruhigen Bildteilen (Himmel, Wiese) früher auf. Werte aus den Probebildern
# auf dem Entwicklungsrechner (T-053, Zeiten in docs/LOOK-PLAN.md).
CYCLES_SAMPLES = 64
CYCLES_NOISE_THRESHOLD = 0.03
# Reihenfolge, in der eine Grafikkarte gesucht wird: OptiX (NVIDIA RTX) ist am schnellsten.
GPU_KINDS = ("OPTIX", "CUDA", "HIP", "ONEAPI", "METAL")
STILL_SIZE = (1280, 720)

WHITE = (0.80, 0.80, 0.78, 1.0)  # leicht warmes Weiß; reines Weiß (1.0) überstrahlt in der Sonne
GROUND = (0.36, 0.37, 0.35, 1.0)  # Boden deutlich dunkler, damit sich das Modell abhebt
SKY_HORIZON = (0.62, 0.74, 0.88, 1.0)
SKY_ZENITH = (0.16, 0.33, 0.66, 1.0)
SUN_ANGLE_DEG = 4.0  # scheinbare Größe der Sonne: größer = weichere Schattenkanten
SUN_STRENGTH = 4.5


# Aussehen der Materialgruppen aus flugwerk/materials.py (Look "materials").
# Farben sind linear (Blender rechnet so), darum wirken die Zahlen dunkler als im Bild.
# alpha < 1: durchsichtig (Glas). Die Namen müssen zu CATEGORY_NAMES im Kern passen (Test).
MATERIAL_LOOKS = {
    "glas": {"color": (0.55, 0.68, 0.72), "roughness": 0.05, "alpha": 0.25},
    "wasser": {"color": (0.05, 0.16, 0.20), "roughness": 0.05},
    "metall": {"color": (0.55, 0.56, 0.58), "roughness": 0.35, "metallic": 1.0},
    "holz": {"color": (0.36, 0.20, 0.09), "roughness": 0.6},
    "vegetation": {"color": (0.10, 0.24, 0.06), "roughness": 0.8},
    "beton": {"color": (0.45, 0.45, 0.43), "roughness": 0.9},
    "asphalt": {"color": (0.06, 0.06, 0.065), "roughness": 0.9},
    "stein": {"color": (0.48, 0.43, 0.36), "roughness": 0.85},
    "licht": {"color": (0.85, 0.80, 0.70), "roughness": 0.4},
}
LOOKS = ("realistic", "white", "materials")


class RenderFailed(Exception):
    """Fehler mit einer deutschen Meldung für den Nutzer."""


def report(data: dict) -> None:
    print(RESULT_PREFIX + json.dumps(data), flush=True)


def parse_args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--scene", required=True)
    parser.add_argument("--path", help="path.json (not for --mode stills)")
    parser.add_argument("--mode", required=True, choices=["preview", "video", "stills"])
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--look", choices=LOOKS, default="white")
    parser.add_argument("--materials", help="materials.json (only for --look materials)")
    parser.add_argument("--look-file", help="look.json from the core (sun, groups, ground)")
    parser.add_argument("--stills", help="stills.json (only for --mode stills)")
    parser.add_argument("--stage", choices=STAGES, default="standard", help="only for video")
    parser.add_argument("--frames-dir", help="folder for the single frames (only for video)")
    parser.add_argument("--first", type=int, help="first frame (default: 1)")
    parser.add_argument("--last", type=int, help="last frame (default: all)")
    parser.add_argument("--audio", help="WAV for the video, as long as the frame range")
    parser.add_argument("--video-file", help="name of the MP4 in the job (default video.mp4)")
    return parser.parse_args(argv)


# ---------------------------------------------------------------------------
# 1. path.json lesen (die gründliche Prüfung macht der Kern: flugwerk.render.check_path)
# ---------------------------------------------------------------------------


def load_path(path_file: str) -> dict:
    try:
        with open(path_file, encoding="utf-8") as f:
            data = json.load(f)
        cameras = data["camera"]
        frames = int(data["frames"])
        if len(cameras) != frames or frames < 2:
            raise ValueError(f"{len(cameras)} camera entries for {frames} frames")
        return data
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RenderFailed(f"path.json is not readable or incomplete: {exc}") from exc


# ---------------------------------------------------------------------------
# 2. Weißmodell-Look
# ---------------------------------------------------------------------------


def model_bounds(scene) -> tuple[Vector, Vector]:
    """Bounding Box aller sichtbaren Mesh-Objekte in Weltkoordinaten (inkl. Block-Instanzen)."""
    depsgraph = bpy.context.evaluated_depsgraph_get()
    lo = Vector((math.inf,) * 3)
    hi = Vector((-math.inf,) * 3)
    for inst in depsgraph.object_instances:
        obj = inst.object
        if obj.type != "MESH":
            continue
        for corner in obj.bound_box:
            p = inst.matrix_world @ Vector(corner)
            lo = Vector(map(min, lo, p))
            hi = Vector(map(max, hi, p))
    if lo.x == math.inf:
        raise RenderFailed("There is no visible model in scene.blend. Run 'prepare' first.")
    return lo, hi


def white_material(name: str, color: tuple) -> bpy.types.Material:
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    bsdf.inputs["Base Color"].default_value = color
    bsdf.inputs["Roughness"].default_value = 0.8  # matt wie ein Gipsmodell
    return mat


def group_material(category: str) -> bpy.types.Material:
    """Einfaches Material für eine Gruppe aus MATERIAL_LOOKS (ohne Bilddateien)."""
    look = MATERIAL_LOOKS[category]
    mat = white_material(f"Flugwerk {category}", (*look["color"], 1.0))
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    bsdf.inputs["Roughness"].default_value = look["roughness"]
    bsdf.inputs["Metallic"].default_value = look.get("metallic", 0.0)
    if look.get("alpha", 1.0) < 1.0:
        bsdf.inputs["Alpha"].default_value = look["alpha"]
        # Glas wirft nur einen schwachen Schatten (sonst wären Innenräume ganz dunkel).
        if hasattr(mat, "use_transparent_shadow"):
            mat.use_transparent_shadow = True
    return mat


def layer_of(obj, mapping: dict) -> str | None:
    """Rhino-Ebenenpfad eines Objekts: die von prepare gespeicherte Eigenschaft 'flugwerk_layer'.

    Ältere scene.blend haben sie nicht. Dann der Pfad der Collections unter 'Layers',
    abgeglichen mit materials.json (siehe match_collection_path).
    """
    if "flugwerk_layer" in obj:
        return str(obj["flugwerk_layer"])
    names = collection_names(obj)
    if names is None:
        return None
    return match_collection_path(names, mapping)


def match_collection_path(names: list[str], mapping: dict) -> str:
    """Welcher Pfad aus materials.json passt zu den Collection-Namen?

    Blender hängt bei doppelten Namen '.001' an, eine Rhino-Ebene darf aber auch wirklich
    'Haus.001' heißen. Darum wird jeder Pfad aus materials.json mit gleich vielen Teilen
    Stück für Stück verglichen: Ein Teil passt, wenn er gleich ist oder gleich ohne Blenders
    Endung. Es gewinnt der Pfad, für den am wenigsten Endungen wegmussten. Beispiel:
    Collections 'Haus.001' > 'Glas.001', in materials.json stehen 'Haus.001::Glas' (1 Endung
    weg) und 'Haus::Glas' (2 weg) -> 'Haus.001::Glas'.
    Gleichstand: Haben alle besten Pfade dieselbe Materialgruppe, ist egal welcher (der erste
    alphabetisch). Sonst lieber weiß (Rohpfad) als geraten.
    Aufwand: Pfade x Teile. (Früher wurden alle Kombinationen probiert, bei 20 Teilen über
    eine Million je Objekt.)
    """
    raw = "::".join(names)
    if raw in mapping:
        return raw
    stripped = [re.sub(r"\.\d{3}$", "", name) for name in names]
    best, fewest = [], len(names) + 1
    for candidate in mapping:
        parts = candidate.split("::")
        if len(parts) != len(names):
            continue
        removed = 0
        for part, name, short in zip(parts, names, stripped, strict=True):
            if part == name:
                continue
            if part == short:
                removed += 1
                continue
            break  # dieser Teil passt weder mit noch ohne Endung
        else:
            if removed < fewest:
                best, fewest = [candidate], removed
            elif removed == fewest:
                best.append(candidate)
    if len({mapping[c] for c in best}) == 1:
        return sorted(best)[0]
    return raw


def collection_names(obj) -> list[str] | None:
    """Namen der Collections von 'Layers' abwärts bis zum Objekt (so legt import_3dm die
    Rhino-Ebenen an), z. B. ['Haus', 'Glas']. None, wenn das Objekt nicht darunter liegt."""
    parents = {}
    for collection in bpy.data.collections:
        for child in collection.children:
            parents[child.name] = collection
    for collection in obj.users_collection:
        names = []
        current = collection
        while current is not None and current.name != "Layers":
            names.append(current.name)
            current = parents.get(current.name)
        if current is not None:  # unter 'Layers' gefunden
            return list(reversed(names))
    return None


def make_block_insertions_real(mapping: dict) -> int:
    """Macht Block-Einfügungen zu echten Objekten, die die Ebene ihrer Einfügung tragen.

    Warum: In Blender teilen sich alle Einfügungen eines Blocks die Objekte der Vorlage und
    damit ihr Material. Steht derselbe Block auf 'Holz' und auf 'Glas', oder steckt ein Block
    in einem anderen, muss aber jede sichtbare Einfügung ihr eigenes Material bekommen –
    nach der Ebene der äußersten Einfügung, wie im Dreiecksnetz (E-016).
    Nur für den Look 'materials'; das Weißmodell braucht das nicht.
    Gibt zurück, wie viele Einfügungen umgewandelt wurden.
    """
    definitions = {
        obj.instance_collection.name
        for obj in bpy.data.objects
        if obj.instance_type == "COLLECTION" and obj.instance_collection is not None
    }
    view_layer = bpy.context.view_layer
    top_level = [
        obj
        for obj in view_layer.objects  # nur, was in der Szene sichtbar eingefügt ist
        if obj.instance_type == "COLLECTION"
        and obj.instance_collection is not None
        and not any(c.name in definitions for c in obj.users_collection)
    ]
    if not top_level:
        return 0
    insertion_layer = {obj.name: layer_of(obj, mapping) for obj in top_level}
    for obj in view_layer.objects:
        obj.select_set(obj in top_level)
    view_layer.objects.active = top_level[0]
    before = set(bpy.data.objects)
    # use_base_parent: jedes neue Objekt hängt an seiner Einfügung -> daran erkennen wir die Ebene.
    bpy.ops.object.duplicates_make_real(use_base_parent=True, use_hierarchy=False)
    for obj in set(bpy.data.objects) - before:
        parent = obj.parent
        while parent is not None and parent.name not in insertion_layer:
            parent = parent.parent
        layer = insertion_layer.get(parent.name) if parent is not None else None
        if layer is not None:
            obj["flugwerk_layer"] = layer  # überschreibt die Ebene der Vorlage
        elif "flugwerk_layer" in obj:
            del obj["flugwerk_layer"]
    return len(top_level)


def apply_materials_by_layer(mapping: dict) -> dict:
    """Look "materials": Ebenen aus materials.json bekommen ihr Gruppen-Material.

    Gibt zurück, wie viele sichtbare Objekte welche Gruppe bekommen haben (für das Ergebnis).
    """
    make_block_insertions_real(mapping)
    materials = {}
    counts = {}
    for obj in bpy.context.view_layer.objects:  # Block-Vorlagen sind nicht mehr nötig
        if obj.type != "MESH" or not obj.visible_get():
            continue
        category = mapping.get(layer_of(obj, mapping))
        if category not in MATERIAL_LOOKS:
            continue  # unbekannt: bleibt weiß
        if category not in materials:
            materials[category] = group_material(category)
        if not obj.material_slots:
            obj.data.materials.append(materials[category])
        for slot in obj.material_slots:
            # Am Objekt statt am Netz: Teilen sich zwei Objekte ein Netz (z. B. die Kopien
            # eines Blocks auf 'Holz' und auf 'Glas'), bekommt so jedes sein eigenes Material.
            slot.link = "OBJECT"
            slot.material = materials[category]
        counts[category] = counts.get(category, 0) + 1
    return counts


def load_materials(path_file: str | None) -> dict:
    if not path_file:
        raise RenderFailed("The look 'materials' needs materials.json.")
    try:
        with open(path_file, encoding="utf-8") as f:
            return dict(json.load(f)["layers"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RenderFailed(f"materials.json is not readable: {exc}") from exc


def add_sky(scene) -> None:
    """Himmel als Farbverlauf: hell am Horizont, blau oben. Funktioniert in Eevee ohne Bilddatei."""
    world = bpy.data.worlds.new("Flugwerk Himmel")
    world.use_nodes = True
    nodes = world.node_tree.nodes
    links = world.node_tree.links
    nodes.clear()
    coords = nodes.new("ShaderNodeTexCoord")  # "Generated" = Blickrichtung in die Welt
    split = nodes.new("ShaderNodeSeparateXYZ")
    ramp = nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position = 0.0  # Horizont (Z = 0)
    ramp.color_ramp.elements[0].color = SKY_HORIZON
    ramp.color_ramp.elements[1].position = 0.6  # ab hier oben ganz blau
    ramp.color_ramp.elements[1].color = SKY_ZENITH
    background = nodes.new("ShaderNodeBackground")
    background.inputs["Strength"].default_value = 1.0
    out = nodes.new("ShaderNodeOutputWorld")
    links.new(coords.outputs["Generated"], split.inputs["Vector"])
    links.new(split.outputs["Z"], ramp.inputs["Fac"])
    links.new(ramp.outputs["Color"], background.inputs["Color"])
    links.new(background.outputs["Background"], out.inputs["Surface"])
    scene.world = world


def add_sun(scene) -> None:
    data = bpy.data.lights.new("Flugwerk Sonne", "SUN")
    data.energy = SUN_STRENGTH
    data.angle = math.radians(SUN_ANGLE_DEG)
    sun = bpy.data.objects.new("Flugwerk Sonne", data)
    scene.collection.objects.link(sun)
    # Von Südwest, 40° hoch: lange, aber nicht zu lange Schatten, Fassaden unterschiedlich hell.
    sun.rotation_euler = (math.radians(50), 0.0, math.radians(-35))


def ground_radius(lo: Vector, hi: Vector) -> float:
    """Radius der Bodenscheibe: 8-mal die Modellgröße, aber höchstens 2 km, mindestens 500 m.

    Nicht beliebig groß: Bei 20 km reicht Eevees Schattenauflösung nicht mehr und der ganze
    Boden liegt verrauscht im Schatten (ausprobiert).
    Bei riesigen Modellen (über 1,3 km) bleibt die Scheibe trotzdem 1,5-mal so groß wie das Modell.
    """
    size = max(hi.x - lo.x, hi.y - lo.y)
    return max(500.0, min(8.0 * size, 2000.0), 1.5 * size)


def ground_material(radius: float) -> bpy.types.Material:
    """Grauer Boden, der nach außen in die Horizontfarbe übergeht: So sieht man keinen Rand."""
    mat = white_material("Flugwerk Boden", GROUND)
    nodes = mat.node_tree.nodes
    links = mat.node_tree.links
    bsdf = nodes.get("Principled BSDF")
    output = nodes.get("Material Output")
    coords = nodes.new("ShaderNodeTexCoord")
    distance = nodes.new("ShaderNodeVectorMath")
    distance.operation = "LENGTH"
    fade = nodes.new("ShaderNodeMapRange")  # 40 % des Radius: voll Boden, am Rand: voll Horizont
    fade.inputs["From Min"].default_value = 0.4 * radius
    fade.inputs["From Max"].default_value = radius
    fade.interpolation_type = "SMOOTHSTEP"
    horizon = nodes.new("ShaderNodeEmission")  # leuchtet genau wie der Himmel am Horizont
    horizon.inputs["Color"].default_value = SKY_HORIZON
    horizon.inputs["Strength"].default_value = 1.0
    mix = nodes.new("ShaderNodeMixShader")
    links.new(coords.outputs["Object"], distance.inputs[0])
    links.new(distance.outputs["Value"], fade.inputs["Value"])
    links.new(fade.outputs["Result"], mix.inputs["Fac"])
    links.new(bsdf.outputs["BSDF"], mix.inputs[1])
    links.new(horizon.outputs["Emission"], mix.inputs[2])
    links.new(mix.outputs["Shader"], output.inputs["Surface"])
    return mat


def add_ground(scene, lo: Vector, hi: Vector) -> float:
    """Runde Bodenscheibe knapp unter dem Modell, damit es nicht in der Luft schwebt."""
    radius = ground_radius(lo, hi)
    steps = 96
    vertices = [
        (radius * math.cos(2 * math.pi * i / steps), radius * math.sin(2 * math.pi * i / steps), 0)
        for i in range(steps)
    ]
    mesh = bpy.data.meshes.new("Flugwerk Boden")
    mesh.from_pydata(vertices, [], [tuple(range(steps))])
    ground = bpy.data.objects.new("Flugwerk Boden", mesh)
    center = (lo + hi) / 2
    # 1 cm tiefer als das Modell: kein Flimmern, wo Modell-Bodenflächen auf Z-min liegen.
    ground.location = (center.x, center.y, lo.z - 0.01)
    ground.data.materials.append(ground_material(radius))
    scene.collection.objects.link(ground)
    return radius


def apply_white_model_look(scene, look_data: dict | None = None) -> float:
    """Alle Modellflächen weiß, dazu Himmel, Sonne und Boden. Gibt den Bodenradius zurück.

    Die Rhino-Materialien werden nur hier im Speicher ersetzt; scene.blend wird nicht
    gespeichert und bleibt unverändert (T-024 kann sie später nach Ebenen wieder nutzen).
    Mit look.json wird Glas durchsichtig (T-050), der Rest bleibt weiß.
    """
    lo, hi = model_bounds(scene)
    glass = []
    if look_data is not None:
        mapping = look_data["layers"]
        visible = [o for o in bpy.context.view_layer.objects if o.type == "MESH"]
        glass = look_real.find_glass_slots(visible, look_data, lambda o: layer_of(o, mapping))
    white = white_material("Flugwerk Weiß", WHITE)
    for obj in bpy.data.objects:  # auch Block-Vorlagen, damit Instanzen weiß werden
        if obj.type != "MESH":
            continue
        if not obj.material_slots:
            obj.data.materials.append(white)
        for slot in obj.material_slots:
            slot.material = white
    look_real.make_glass(glass)
    add_sky(scene)
    add_sun(scene)
    return add_ground(scene, lo, hi)  # nach dem Weiß, damit der Boden grau bleibt


def apply_realistic_look(scene, data: dict) -> dict:
    """Look "realistic": Materialien, Blätter, Umland, Himmel und Sonne (look_real.py).

    Gibt die Zahlen für das Ergebnis zurück und "see_radius_m": so weit muss die Kamera sehen.
    """
    mood = data.get("mood", "day")
    lo, hi = model_bounds(scene)
    mapping = data["layers"]
    make_block_insertions_real(mapping)  # jede Einfügung eines Blocks eigenes Material
    objects = [o for o in bpy.context.view_layer.objects if o.type == "MESH" and o.visible_get()]
    group_colors = {name: look["color"] for name, look in MATERIAL_LOOKS.items()}
    info = look_real.apply_materials(
        objects, data, lambda o: layer_of(o, mapping), group_colors, mood
    )
    rng = np.random.default_rng(1)  # gleiche Blätter und Bäume bei jedem Rendern (kein Flimmern)
    leaves = look_real.add_foliage(scene, info["plants"], rng)
    see = look_real.add_surroundings(
        scene, info["ground"], lo, hi, mood, rng, look_real.meadow_color(info["ground_colors"])
    )
    look_real.add_sky_and_sun(scene, data["sun"], mood)
    return {
        "materials": info["counts"],
        "leaves": leaves,
        "plants": len(info["plants"]),
        "see_radius_m": see,
    }


def load_look(path_file: str | None) -> dict | None:
    if not path_file:
        return None
    try:
        with open(path_file, encoding="utf-8") as f:
            data = json.load(f)
        for key in ("sun", "materials", "layers", "ground_layers"):
            data[key]  # noqa: B018 - fehlt etwas, kommt unten eine klare Meldung
        return data
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RenderFailed(f"look.json is not readable or incomplete: {exc}") from exc


# ---------------------------------------------------------------------------
# 3. Kamera
# ---------------------------------------------------------------------------


def look_rotation(location, look_at, previous):
    """Drehung der Kamera, damit sie von location auf look_at blickt (je 3 Zahlen).

    Die Richtung wird zuerst mit normalen Python-Zahlen (doppelte Genauigkeit) gebildet.
    Blender-Vektoren haben nur einfache Genauigkeit: Bei Landeskoordinaten wie y = 5 400 000
    fielen 10 cm Unterschied sonst weg, und der Worker sähe einen anderen Blick als der Kern.
    """
    direction = Vector([float(b) - float(a) for a, b in zip(location, look_at, strict=True)])
    if direction.length < 1e-6:
        raise RenderFailed("Camera position and look-at point are the same – viewing direction undefined.")
    if Vector((direction.x, direction.y)).length < 1e-6 * direction.length:
        raise RenderFailed(
            "The camera looks exactly straight up or down. Then it is unclear "
            "where 'up' is in the image. Move the look-at point slightly."
        )
    # -Z der Kamera zeigt zum Ziel, Y der Kamera nach oben (Welt-Z): Horizont gerade, Roll = 0.
    quat = direction.to_track_quat("-Z", "Y")
    # previous: Euler-Winkel des letzten Bildes, damit es keinen Sprung um 360° gibt.
    return quat.to_euler("XYZ", previous) if previous is not None else quat.to_euler("XYZ")


def clip_end_for(path: dict, lo: Vector, hi: Vector, minimum: float) -> float:
    """Wie weit die Kamera sehen muss: bis zur fernsten Ecke von Modell und Boden, von jeder
    Kameraposition aus (+10 %). Sonst verschwände z. B. ein kleines Haus, das man aus 2 km
    Entfernung zeigt. minimum: mindestens so weit (Bodenrand).
    """
    corners = [(x, y, z) for x in (lo.x, hi.x) for y in (lo.y, hi.y) for z in (lo.z, hi.z)]
    far = max(
        math.dist([float(v) for v in entry["location"]], corner)
        for entry in path["camera"]
        for corner in corners
    )
    return max(minimum, 1.1 * far)


HOLD_BEFORE_CUT = 0.99  # so viel vom nächsten Bild bleibt die Kamera der alten Pose treu


def add_camera(scene, path: dict, clip_end: float) -> bpy.types.Object:
    data = bpy.data.cameras.new("Flugwerk Kamera")
    data.lens = float(path.get("focal_length_mm", 28))
    data.sensor_width = 36.0  # Kleinbild: 28 mm wirken wie bei einer normalen Kamera
    data.clip_start = 0.05
    data.clip_end = clip_end  # muss bis hinter den Bodenrand reichen
    camera = bpy.data.objects.new("Flugwerk Kamera", data)
    scene.collection.objects.link(camera)
    scene.camera = camera

    # Jedes Bild hat einen eigenen Schlüssel; dazwischen gibt es nichts zu glätten,
    # die Glättung hat der Kern schon gemacht. LINEAR verhindert, dass Blender nachträglich
    # eigene Kurven (Bezier) hineinlegt.
    bpy.context.preferences.edit.keyframe_new_interpolation_type = "LINEAR"
    data.shift_y = float(path.get("shift_y", 0.0))  # Augenhöhe: waagrecht, Ausschnitt nach oben
    # Eigene Brennweite und shift_y je Bild (T-055): bei Filmen mit Detail-Einstellungen
    per_frame = any("lens" in entry or "shift_y" in entry for entry in path["camera"])
    previous = None
    for entry in path["camera"]:
        frame = int(entry["frame"])
        rotation = look_rotation(entry["location"], entry["look_at"], previous)
        camera.location = Vector(entry["location"])
        camera.rotation_euler = rotation
        camera.keyframe_insert("location", frame=frame)
        camera.keyframe_insert("rotation_euler", frame=frame)
        if per_frame:
            data.lens = float(entry.get("lens", path.get("focal_length_mm", 28)))
            data.shift_y = float(entry.get("shift_y", path.get("shift_y", 0.0)))
            data.keyframe_insert("lens", frame=frame)
            data.keyframe_insert("shift_y", frame=frame)
        previous = rotation
    # Schnitt: Die letzte Pose einer Einstellung kurz halten, sonst zieht die Bewegungsunschärfe
    # einen Streifen zur ersten Pose der nächsten (die Kamera "flöge" im Verschluss dorthin).
    by_frame = {int(entry["frame"]): entry for entry in path["camera"]}
    for cut in path.get("cuts", []):
        last = by_frame.get(int(cut) - 1)
        if last is None:
            continue
        camera.location = Vector(last["location"])
        camera.rotation_euler = look_rotation(last["location"], last["look_at"], None)
        camera.keyframe_insert("location", frame=cut - 1 + HOLD_BEFORE_CUT)
        camera.keyframe_insert("rotation_euler", frame=cut - 1 + HOLD_BEFORE_CUT)
        if per_frame:
            data.lens = float(last.get("lens", path.get("focal_length_mm", 28)))
            data.shift_y = float(last.get("shift_y", path.get("shift_y", 0.0)))
            data.keyframe_insert("lens", frame=cut - 1 + HOLD_BEFORE_CUT)
            data.keyframe_insert("shift_y", frame=cut - 1 + HOLD_BEFORE_CUT)

    scene.frame_start = 1
    scene.frame_end = int(path["frames"])
    scene.render.fps = int(path.get("fps", 25))
    scene.render.fps_base = 1.0
    return camera


# ---------------------------------------------------------------------------
# 4. Rendern
# ---------------------------------------------------------------------------


def add_still_camera(scene, still: dict, clip_end: float) -> bpy.types.Object:
    """Feste Kamera für ein Standbild. shift_y verschiebt den Ausschnitt, ohne zu kippen
    (VIDEO-REGELN: auf Augenhöhe bleiben Senkrechte senkrecht)."""
    data = bpy.data.cameras.new("Flugwerk Standbild")
    data.lens = float(still.get("lens", 28))
    data.sensor_width = 36.0
    data.shift_y = float(still.get("shift_y", 0.0))
    data.clip_start = 0.1
    data.clip_end = clip_end
    camera = bpy.data.objects.new("Flugwerk Standbild", data)
    scene.collection.objects.link(camera)
    camera.location = Vector(still["location"])
    camera.rotation_euler = look_rotation(still["location"], still["look_at"], None)
    scene.camera = camera
    return camera


def load_stills(path_file: str | None) -> dict:
    if not path_file:
        raise RenderFailed("Stills need stills.json.")
    try:
        with open(path_file, encoding="utf-8") as f:
            data = json.load(f)
        for still in data["stills"]:
            str(still["name"]), still["location"], still["look_at"]  # noqa: B018
        return data
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RenderFailed(f"stills.json is not readable or incomplete: {exc}") from exc


def render_stills(scene, out_dir: str, stills: dict, clip_end: float) -> list[str]:
    folder = os.path.join(out_dir, "stills")
    os.makedirs(folder, exist_ok=True)
    scene.render.image_settings.media_type = "IMAGE"
    scene.render.image_settings.file_format = "PNG"
    files = []
    for still in stills["stills"]:
        add_still_camera(scene, still, clip_end)
        scene.render.filepath = os.path.join(folder, f"{still['name']}.png")
        bpy.ops.render.render(write_still=True)
        if not os.path.isfile(scene.render.filepath):
            raise RenderFailed(f"Still {still['name']} was not written.")
        files.append(scene.render.filepath)
    return files


def setup_render(
    scene, mode: str, look: str = "white", exposure: float = 0.0, stage: str = "standard"
) -> dict:
    """Stellt Bildgröße, Farben und die Render-Engine ein. Gibt {"engine", "device"} zurück."""
    scene.render.engine = "BLENDER_EEVEE"
    realistic = look == "realistic"
    scene.eevee.taa_render_samples = (SAMPLES_REALISTIC if realistic else SAMPLES)[mode]
    scene.eevee.use_shadows = True
    scene.render.filter_size = EEVEE_FILTER_PX
    # Helle Einzelpixel (Sonnenglitzern im Laub) dämpfen; sie springen von Bild zu Bild.
    scene.eevee.clamp_surface_indirect = 10.0
    # "Fast GI": weiche Verschattung in Ecken und unter Vordächern (wie Ambient Occlusion).
    scene.eevee.use_fast_gi = True
    scene.render.film_transparent = False
    width, height = {"preview": PREVIEW_SIZE, "video": VIDEO_SIZE, "stills": STILL_SIZE}[mode]
    scene.render.resolution_x = width
    scene.render.resolution_y = height
    scene.render.resolution_percentage = 100
    scene.view_settings.view_transform = "AgX"
    # Etwas mehr Kontrast als Standard: weiße Modelle wirken sonst schnell flau.
    # Der Name hängt von der Blender-Version ab; fehlt er, bleibt der Standard-Look.
    for look in ("AgX - Medium High Contrast", "Medium High Contrast"):
        try:
            scene.view_settings.look = look
            break
        except TypeError:
            continue
    if realistic:
        scene.view_settings.exposure = exposure
        # Raytracing: Spiegelungen in Glas und Wasser, Licht unter Vordächern.
        if hasattr(scene.eevee, "use_raytracing"):
            scene.eevee.use_raytracing = True
    if mode == "video" and stage == "draft":
        scene.render.resolution_x, scene.render.resolution_y = DRAFT_SIZE
        scene.eevee.taa_render_samples = DRAFT_SAMPLES
        if hasattr(scene.eevee, "use_raytracing"):
            scene.eevee.use_raytracing = False
    if mode == "video" and stage != "draft":
        setup_motion_blur(scene)
    if mode == "video" and stage == "final":
        return {"engine": "cycles", "device": setup_cycles(scene)}
    return {"engine": "eevee", "device": "GPU"}


def setup_motion_blur(scene) -> None:
    """Bewegungsunschärfe für Eevee und Cycles (gleiche Einstellung der Szene).

    Der Verschluss öffnet am Bildanfang (START) und schaut nur nach vorn. So verschmiert ein
    Schnitt nie: das letzte Bild einer Einstellung hält seine Pose (siehe add_camera).
    """
    scene.render.use_motion_blur = True
    scene.render.motion_blur_shutter = MOTION_SHUTTER
    scene.render.motion_blur_position = "START"


def setup_cycles(scene) -> str:
    """Stufe final: Cycles mit Denoiser, auf der Grafikkarte, wenn es eine gibt.

    Gibt das Gerät zurück, z. B. "OPTIX: NVIDIA GeForce RTX 5060 Laptop GPU" oder "CPU".
    """
    scene.render.engine = "CYCLES"
    cycles = scene.cycles
    prefs = bpy.context.preferences.addons["cycles"].preferences
    device = "CPU"
    for kind in GPU_KINDS:
        try:
            prefs.compute_device_type = kind
        except TypeError:  # diese Art gibt es in dieser Blender-Version nicht
            continue
        prefs.refresh_devices()
        gpus = [d for d in prefs.devices if d.type == kind]
        if gpus:
            for d in prefs.devices:
                d.use = d.type == kind  # nur die Grafikkarte, die CPU würde nur bremsen
            device = f"{kind}: {gpus[0].name}"
            break
    cycles.device = "CPU" if device == "CPU" else "GPU"
    cycles.samples = CYCLES_SAMPLES
    cycles.use_adaptive_sampling = True
    cycles.adaptive_threshold = CYCLES_NOISE_THRESHOLD
    cycles.use_denoising = True
    cycles.denoiser = "OPENIMAGEDENOISE"  # läuft auf jeder Hardware, auf RTX auf der GPU
    if hasattr(cycles, "denoising_use_gpu"):
        cycles.denoising_use_gpu = device != "CPU"
    cycles.denoising_input_passes = "RGB_ALBEDO_NORMAL"  # Kanten und Texturen bleiben scharf
    cycles.denoising_prefilter = "ACCURATE"
    # Gegen Flimmern: in jedem Bild dasselbe Rauschmuster (fester Seed). Wechselt das Muster von
    # Bild zu Bild, "kocht" das Restrauschen im Video sichtbar.
    cycles.seed = 0
    cycles.use_animated_seed = False
    # Gegen helle Einzelpixel (Glühwürmchen), die von Bild zu Bild springen.
    cycles.sample_clamp_indirect = 10.0
    cycles.caustics_reflective = False
    cycles.caustics_refractive = False
    cycles.blur_glossy = 1.0
    # Szene zwischen den Bildern im Grafikspeicher lassen: spart je Bild das Neuaufbauen.
    scene.render.use_persistent_data = True
    return device


def preview_frames(frames: int) -> list[int]:
    """9 Bilder gleichmäßig verteilt, erstes und letztes Bild immer dabei."""
    return [round(1 + i * (frames - 1) / (PREVIEW_COUNT - 1)) for i in range(PREVIEW_COUNT)]


def render_preview(scene, out_dir: str, frames: int) -> list[str]:
    folder = os.path.join(out_dir, "preview")
    os.makedirs(folder, exist_ok=True)
    scene.render.image_settings.media_type = "IMAGE"
    scene.render.image_settings.file_format = "PNG"
    files = []
    for number, frame in enumerate(preview_frames(frames), start=1):
        scene.frame_set(frame)
        scene.render.filepath = os.path.join(folder, f"frame_{number:02d}.png")
        bpy.ops.render.render(write_still=True)
        if not os.path.isfile(scene.render.filepath):
            raise RenderFailed(f"Preview frame {number} was not written.")
        files.append(scene.render.filepath)
    return files


VIDEO_TMP_DIR = "_video_tmp"  # wie VIDEO_TMP_DIR im Kern (render.py)


def frame_file(frames_dir: str, frame: int) -> str:
    """Name eines Einzelbilds; muss zu frame_file() im Kern passen (Test vergleicht)."""
    return os.path.join(frames_dir, f"frame_{frame:04d}.png")


def render_frames(scene, frames_dir: str, first: int, last: int) -> dict:
    """Rendert die Bilder first..last als PNG. Schon vorhandene Bilder werden übersprungen.

    Jedes Bild entsteht erst unter einem Zwischennamen und wird danach umbenannt. So liegt nach
    einem Abbruch (Laptop aus, Fenster zu) nie ein halb geschriebenes Bild unter dem echten Namen.
    """
    os.makedirs(frames_dir, exist_ok=True)
    settings = scene.render.image_settings
    settings.media_type = "IMAGE"
    settings.file_format = "PNG"
    settings.color_mode = "RGB"
    settings.color_depth = "8"
    seconds, skipped = [], 0
    for frame in range(first, last + 1):
        target = frame_file(frames_dir, frame)
        if os.path.isfile(target):
            skipped += 1
            continue
        part = os.path.join(frames_dir, f"frame_{frame:04d}.part.png")
        scene.frame_set(frame)
        scene.render.filepath = part
        start = time.time()
        bpy.ops.render.render(write_still=True)
        if not os.path.isfile(part):
            raise RenderFailed(f"Frame {frame} was not written.")
        os.replace(part, target)
        seconds.append(round(time.time() - start, 2))
        print(f"FLUGWERK_FRAME {frame} {seconds[-1]}", flush=True)  # Fortschritt im Protokoll
    return {"rendered": len(seconds), "skipped": skipped, "frame_seconds": seconds}


# MP4-Qualität je Stufe (H.264, CRF: kleiner = besser und größer). Gemessen an 30 Seepark-
# Bildern (T-053): CRF 17 ("wahrnehmbar verlustfrei") 37,3 dB, etwa 140 MB für 45 s;
# CRF 20 ("HIGH") 36,4 dB, etwa 90 MB. final ist die Masterdatei für den Schnitt (T-058).
VIDEO_CRF = {"draft": "MEDIUM", "standard": "HIGH", "final": "PERC_LOSSLESS"}


def encode_video(
    frames_dir: str,
    first: int,
    last: int,
    fps: int,
    target: str,
    stage: str = "standard",
    audio: str | None = None,
) -> str:
    """Setzt die Einzelbilder mit Blenders eingebautem FFmpeg zu einer MP4 zusammen (H.264).

    Eigene, leere Szene mit dem Videoschnitt (Sequencer). Farben werden dabei nicht noch einmal
    umgerechnet ("Standard"): Die PNGs haben ihren Look schon.
    """
    files = [frame_file(frames_dir, f) for f in range(first, last + 1)]
    missing = [f for f in files if not os.path.isfile(f)]
    if missing:
        raise RenderFailed(f"The video is missing {len(missing)} frames, e.g. {missing[0]}.")
    cut = bpy.data.scenes.new("Flugwerk Schnitt")
    cut.render.resolution_x, cut.render.resolution_y = VIDEO_SIZE
    cut.render.resolution_percentage = 100
    cut.render.fps, cut.render.fps_base = fps, 1.0
    cut.view_settings.view_transform = "Standard"
    cut.view_settings.look = "None"
    cut.frame_start, cut.frame_end = 1, len(files)
    editor = cut.sequence_editor_create()
    strip = editor.strips.new_image(
        name="Frames", filepath=files[0], channel=1, frame_start=1, fit_method="FIT"
    )
    for name in files[1:]:
        strip.elements.append(os.path.basename(name))
    settings = cut.render.image_settings
    settings.media_type = "VIDEO"
    settings.file_format = "FFMPEG"
    ffmpeg = cut.render.ffmpeg
    ffmpeg.format = "MPEG4"
    ffmpeg.codec = "H264"
    ffmpeg.constant_rate_factor = VIDEO_CRF[stage]
    ffmpeg.ffmpeg_preset = "BEST"
    if audio:
        editor.strips.new_sound(name="Ambience", filepath=audio, channel=2, frame_start=1)
        cut.frame_end = len(files)  # der Ton darf den Film nicht verlängern
        ffmpeg.audio_codec = "AAC"
        ffmpeg.audio_channels = "STEREO"
        ffmpeg.audio_mixrate = 48000
        ffmpeg.audio_bitrate = 192
    else:
        ffmpeg.audio_codec = "NONE"
    # Blender hängt an Videonamen selbst den Bildbereich an ("video_0001-0500.mp4").
    # Darum in einen eigenen Zwischenordner rendern und danach umbenennen. Der Ordner gehört
    # Flugwerk (der Kern leert ihn vorher), so wird nie eine MP4 des Nutzers angefasst.
    temp_dir = os.path.join(os.path.dirname(target), VIDEO_TMP_DIR)
    os.makedirs(temp_dir, exist_ok=True)
    cut.render.filepath = os.path.join(temp_dir, "video_")
    cut.render.use_file_extension = True
    bpy.ops.render.render(animation=True, scene=cut.name)
    produced = [os.path.join(temp_dir, n) for n in os.listdir(temp_dir) if n.endswith(".mp4")]
    if len(produced) != 1:
        raise RenderFailed(f"The video was not written as expected (found: {produced}).")
    if os.path.exists(target):
        os.remove(target)
    os.replace(produced[0], target)
    try:
        os.rmdir(temp_dir)  # leer: weg damit
    except OSError:
        pass  # nicht leer (z. B. Datei vom Nutzer hineingelegt): stehen lassen
    return target


def render_video(scene, out_dir: str, args: argparse.Namespace, frames: int, fps: int) -> dict:
    first = args.first or 1
    last = args.last or frames
    if not 1 <= first < last <= frames:
        raise RenderFailed(f"Frame range {first}–{last} does not fit the flight (1–{frames}).")
    frames_dir = os.path.abspath(args.frames_dir or os.path.join(out_dir, "frames"))
    done = render_frames(scene, frames_dir, first, last)
    target = os.path.join(out_dir, args.video_file or "video.mp4")
    encode_start = time.time()
    encode_video(frames_dir, first, last, fps, target, args.stage, args.audio)
    return {
        "files": [target],
        "frames": [first, last],
        **done,
        "encode_seconds": round(time.time() - encode_start, 1),
    }


def run(args: argparse.Namespace) -> dict:
    out_dir = os.path.abspath(args.out_dir)
    look_data = load_look(args.look_file)
    if args.look == "realistic" and look_data is None:
        raise RenderFailed("The look 'realistic' needs look.json.")
    stills = load_stills(args.stills) if args.mode == "stills" else None
    path = load_path(args.path) if args.mode != "stills" else None
    bpy.ops.wm.open_mainfile(filepath=os.path.abspath(args.scene), load_ui=False)
    scene = bpy.context.scene
    extra = {}
    if args.look == "realistic":
        extra = apply_realistic_look(scene, look_data)
        material_counts = extra.pop("materials")
        see_m = extra["see_radius_m"]
    else:
        see_m = 3.0 * apply_white_model_look(scene, look_data)
        material_counts = {}
        if args.look == "materials":
            material_counts = apply_materials_by_layer(load_materials(args.materials))
    lo, hi = model_bounds(scene)  # jetzt mit Boden
    exposure = float(look_data.get("exposure", 0.0)) if look_data else 0.0
    engine = setup_render(scene, args.mode, args.look, exposure, args.stage)

    start = time.time()
    if args.mode == "stills":
        files = render_stills(scene, out_dir, stills, clip_end=max(see_m, 1000.0))
        seconds = time.time() - start
        return {"ok": True, "mode": "stills", "look": args.look, "materials": material_counts,
                "files": files, "seconds": round(seconds, 1), **extra,
                "blender": bpy.app.version_string}  # fmt: skip
    add_camera(scene, path, clip_end=clip_end_for(path, lo, hi, minimum=see_m))
    if args.mode == "preview":
        files = render_preview(scene, out_dir, int(path["frames"]))
        result = {"files": files, "frames": preview_frames(int(path["frames"]))}
    else:
        fps = int(path.get("fps", 25))
        result = {"stage": args.stage, **engine,
                  **render_video(scene, out_dir, args, int(path["frames"]), fps)}  # fmt: skip
    seconds = time.time() - start
    return {
        "ok": True,
        "mode": args.mode,
        "look": args.look,
        "materials": material_counts,
        **result,
        **extra,
        "seconds": round(seconds, 1),
        "blender": bpy.app.version_string,
    }


def main() -> None:
    try:
        report(run(parse_args()))
    except RenderFailed as exc:
        report({"ok": False, "error": str(exc)})
        sys.exit(1)
    except Exception as exc:  # noqa: BLE001 - jeder Fehler soll als klare Meldung zurückkommen
        traceback.print_exc()
        report({"ok": False, "error": f"Rendering aborted: {exc}"})
        sys.exit(1)


if __name__ == "__main__":
    main()
