# SPDX-License-Identifier: GPL-3.0-or-later
"""Realistischer Look für den Render-Worker (T-050 Materialien, T-051 Licht, T-052 Umgebung).

Läuft nur in Blender, wird von render.py importiert. Was hier passiert, hat der Kern vorher in
look.json entschieden (flugwerk/look.py): Sonnenrichtung, Stimmung, welche Materialien und
Ebenen Glas, Wasser, Metall, Pflanzen ... sind und welche Ebenen der Boden sind.

1. Materialien: Rhino-Farben bleiben, nur der Glanz wird repariert (import_3dm liefert
   Rauheit 0 = spiegelglatt). Glas wird durchsichtig, Wasser dunkel mit kleinen Wellen,
   Pflanzen lassen Licht durch. Leichte Farbunterschiede (Rauschen in Weltkoordinaten), damit
   große Flächen nicht wie Plastik aussehen. Ohne brauchbares Rhino-Material: Farbe der Gruppe.
2. Licht: physikalischer Himmel (Sky-Textur) und eine Sonne in derselben Richtung.
3. Umgebung: Wiese schließt am Geländerand an und reicht bis zum Horizont, Bäume im Umland,
   Dunst in der Ferne. Baumkronen aus wenigen großen Flächen bekommen Blätter.

Alles prozedural, keine Bilddateien, keine fremden Assets. Die Werte stammen aus dem
Cycles-Prototyp (docs/look-vergleich/) und sind für Eevee nachgestellt (docs/LOOK-PLAN.md).
"""

import math

import bpy
import numpy as np
from mathutils import Vector

# ---------------------------------------------------------------------------
# Werte (Farben linear, wie Blender rechnet)
# ---------------------------------------------------------------------------

COLOR_MIN, COLOR_MAX = 0.02, 0.72  # kein reines Schwarz/Weiß (VIDEO-REGELN 4: Farben)
NEUTRAL = (0.55, 0.53, 0.50)  # ohne Material und ohne Gruppe: helles, warmes Grau
DEFAULT_MATERIAL_NAMES = {"default", "material", "default material", "standard"}

# Glanz je Gruppe (Rauheit 0 = Spiegel, 1 = matt) und Farbstreuung (± Anteil der Helligkeit).
SURFACES = {
    None: {"roughness": 0.75, "variation": 0.12},
    "beton": {"roughness": 0.85, "variation": 0.12},
    "stein": {"roughness": 0.80, "variation": 0.12},
    "asphalt": {"roughness": 0.90, "variation": 0.10},
    "holz": {"roughness": 0.55, "variation": 0.12},
    "metall": {"roughness": 0.32, "variation": 0.06, "metallic": 0.85},
    "vegetation": {"roughness": 0.75, "variation": 0.35, "translucent": 0.35},
    "licht": {"roughness": 0.40, "variation": 0.0},
    "glas": {"roughness": 0.06, "variation": 0.0},  # undurchsichtiges Glas (Fenster ohne Innenraum)
}
# Boden-Ebenen und die Wiese daneben: gleich aussehen, damit man keine Naht sieht.
GROUND_SURFACE = {"roughness": 0.9, "variation": 0.22}
# Pflanzenfarben aus Rhino sind oft zu hell (echtes Laub reflektiert 5–20 % des Lichts).
# Hellster Farbkanal höchstens so hoch, Farbton bleibt.
PLANT_MAX = 0.30
GRASS_MAX = 0.16  # Wiese und Gelände noch dunkler, sonst leuchtet die Fläche
GRASS = (0.10, 0.135, 0.048)  # Wiese, wenn das Modell keinen grünen Boden hat (Prototyp)
WATER = (0.012, 0.05, 0.055)  # fast schwarz: Wasser zeigt fast nur die Spiegelung
# Dunkler und mit stärkerer Spiegelung als eine Scheibe mit Brechzahl 1,5: Auf Augenhöhe
# wirkte das Glas wie ein Loch (T-060). Eigene Werte, am Seepark nach Bildern gewählt.
GLASS_TINT = (0.45, 0.56, 0.56)
GLASS_IOR = 2.2  # größere Brechzahl = mehr Spiegelung auch bei Blick von vorn
LAMP = (1.0, 0.75, 0.40)
LAMP_STRENGTH = {
    "day": 2.0,
    "evening": 4.0,
}  # abends heller als tags, aber nicht reinweiß (Runde 4)

# Licht. Himmel und Sonne müssen zusammenpassen: Die Sky-Textur ist in echten Einheiten
# (sehr hell), darum schwach gestellt; die Sonne ist eine eigene Lampe (Eevee wirft so
# saubere Schatten). Werte an Seepark-Standbildern eingestellt (T-050-Übergabe).
SKY_STRENGTH = {"day": 0.10, "evening": 0.14}
SUN_STRENGTH = {"day": 7.0, "evening": 4.0}
SUN_COLOR = {"day": (1.0, 0.95, 0.88), "evening": (1.0, 0.62, 0.36)}
SUN_ANGLE_DEG = 1.2  # scheinbare Größe: klare, leicht weiche Schatten
AEROSOL = 1.3

# Dunst: Pflanzen, Boden und Umland gehen in der Ferne in die Horizontfarbe über.
HAZE = {"day": (0.62, 0.70, 0.78), "evening": (0.60, 0.50, 0.44)}
HAZE_START_M, HAZE_END_M = 90.0, 1100.0
# Abends weniger Dunst: Bei tiefer Sonne wirkt der Prototyp-Wert in Eevee milchig (Runde 3).
HAZE_MAX = {"day": 0.93, "evening": 0.80}
# Höhe über dem Horizont (z der Blickrichtung, 0,2 = 11°), bis zu der der Himmel in die
# Dunstfarbe übergeht (T-060). Eigener Wert, am Seepark nach Bildern gewählt.
HORIZON_BAND = 0.2

# Umland: Ringe um den Geländerand, Abstand nach außen in Metern. Der letzte Ring liegt so weit
# weg, dass er im Dunst verschwindet und man keine Kante sieht.
RING_OFFSETS_M = (0.0, 4.0, 15.0, 50.0, 150.0, 500.0, 1500.0, 6000.0)
FLAT_AFTER_M = 50.0  # bis hierher gleicht sich die Höhe des Rands einer Ebene an
TREE_BELT_GAP_M = 40.0  # Abstand vom Geländerand bis zu den ersten Umlandbäumen
TREE_BELT_DEPTH_M = 900.0
TREE_COUNT = 1300
TREE_VARIANTS = 5

# Blätter auf Kronen (Prototyp: 55/m², 17 cm; Rückmeldung: "aus der Nähe als Rauten zu erkennen",
# darum etwas kleiner, mehr und leicht geknickt).
CROWN_LEAVES = {"per_m2": 70.0, "size": 0.14, "jitter": 0.12}
BUSH_LEAVES = {"per_m2": 110.0, "size": 0.07, "jitter": 0.04}
CROWN_MIN_SIZE_M = 2.0
PLANT_MIN_HEIGHT_M = 0.3  # flacher ist Rasen oder Bodendecker: keine Blätter  # ab dieser Größe ist eine Pflanze eine Baumkrone, sonst ein Busch
MAX_LEAVES = 900_000  # Obergrenze, damit die Vorschau schnell bleibt
FAR_TREE_LEAVES = {"per_m2": 16.0, "size": 0.35, "jitter": 0.10}


# ---------------------------------------------------------------------------
# Hilfen
# ---------------------------------------------------------------------------


def _clamp_color(color, top=COLOR_MAX):
    rgb = [min(COLOR_MAX, max(COLOR_MIN, float(c))) for c in color[:3]]
    peak = max(rgb)
    if peak > top:  # Helligkeit senken, Farbton behalten
        rgb = [max(COLOR_MIN, c * top / peak) for c in rgb]
    return tuple(rgb)


def _is_green(color) -> bool:
    r, g, b = color[:3]
    return g > r and g > b


def _source_color(mat):
    """Farbe und Durchsicht eines Rhino-Materials (Principled BSDF von import_3dm)."""
    bsdf = None
    if mat.use_nodes and mat.node_tree is not None:
        bsdf = next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if bsdf is None:
        return tuple(mat.diffuse_color[:3]), 0.0, 1.0
    return (
        tuple(bsdf.inputs["Base Color"].default_value[:3]),
        float(bsdf.inputs["Transmission Weight"].default_value),
        float(bsdf.inputs["Alpha"].default_value),
    )


def usable(mat) -> bool:
    """Hat das Objekt ein eigenes Rhino-Material (nicht leer, nicht Rhinos Standard)?"""
    return mat is not None and mat.name.strip().casefold() not in DEFAULT_MATERIAL_NAMES


def _new_material(name: str):
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nodes = mat.node_tree.nodes
    nodes.clear()
    out = nodes.new("ShaderNodeOutputMaterial")
    return mat, nodes, mat.node_tree.links, out


def _variation(nodes, links, color, amount: float, scale: float):
    """Farbe mit leichter Helligkeitsstreuung: Rauschen in Weltkoordinaten (keine UVs nötig)."""
    if amount <= 0:
        return None
    geometry = nodes.new("ShaderNodeNewGeometry")
    noise = nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = scale
    noise.inputs["Detail"].default_value = 8.0
    links.new(geometry.outputs["Position"], noise.inputs["Vector"])
    spread = nodes.new("ShaderNodeMapRange")
    spread.inputs["From Min"].default_value = 0.3  # Rauschen liegt meist zwischen 0,3 und 0,7
    spread.inputs["From Max"].default_value = 0.7
    spread.inputs["To Min"].default_value = 1.0 - amount
    spread.inputs["To Max"].default_value = 1.0 + amount
    links.new(noise.outputs["Fac"], spread.inputs["Value"])
    hue = nodes.new("ShaderNodeHueSaturation")
    hue.inputs["Color"].default_value = (*color, 1.0)
    links.new(spread.outputs["Result"], hue.inputs["Value"])
    return hue.outputs["Color"]


def _add_haze(nodes, links, shader_socket, out, mood: str):
    """Mischt mit wachsender Entfernung zur Kamera die Horizontfarbe dazu (Luftperspektive)."""
    camera = nodes.new("ShaderNodeCameraData")
    fade = nodes.new("ShaderNodeMapRange")
    fade.interpolation_type = "SMOOTHSTEP"
    fade.inputs["From Min"].default_value = HAZE_START_M
    fade.inputs["From Max"].default_value = HAZE_END_M
    fade.inputs["To Max"].default_value = HAZE_MAX[mood]
    haze = nodes.new("ShaderNodeEmission")
    haze.inputs["Color"].default_value = (*HAZE[mood], 1.0)
    haze.inputs["Strength"].default_value = 1.0
    mix = nodes.new("ShaderNodeMixShader")
    links.new(camera.outputs["View Distance"], fade.inputs["Value"])
    links.new(fade.outputs["Result"], mix.inputs["Fac"])
    links.new(shader_socket, mix.inputs[1])
    links.new(haze.outputs["Emission"], mix.inputs[2])
    links.new(mix.outputs["Shader"], out.inputs["Surface"])


# ---------------------------------------------------------------------------
# 1. Materialien
# ---------------------------------------------------------------------------


def surface_material(name, color, category, *, ground=False, mood="day", haze=None):
    """Ein undurchsichtiges Material: Farbe (mit Streuung), Glanz nach Gruppe, evtl. Dunst."""
    surface = GROUND_SURFACE if ground else SURFACES.get(category, SURFACES[None])
    if category == "vegetation" or (ground and _is_green(color)):
        color = _clamp_color(color, GRASS_MAX if ground else PLANT_MAX)
    else:
        color = _clamp_color(color)
    mat, nodes, links, out = _new_material(name)
    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Roughness"].default_value = surface["roughness"]
    bsdf.inputs["Metallic"].default_value = surface.get("metallic", 0.0)
    bsdf.inputs["Base Color"].default_value = (*color, 1.0)
    varied = _variation(nodes, links, color, surface["variation"], 0.25 if ground else 0.8)
    if varied is not None:
        links.new(varied, bsdf.inputs["Base Color"])
    shader = bsdf.outputs["BSDF"]
    if category == "licht":
        bsdf.inputs["Emission Color"].default_value = (*LAMP, 1.0)
        bsdf.inputs["Emission Strength"].default_value = LAMP_STRENGTH[mood]
    if surface.get("translucent"):  # Laub lässt Licht durch: Gegenlicht leuchtet grün
        translucent = nodes.new("ShaderNodeBsdfTranslucent")
        translucent.inputs["Color"].default_value = (*color, 1.0)
        if varied is not None:
            links.new(varied, translucent.inputs["Color"])
        mix = nodes.new("ShaderNodeMixShader")
        mix.inputs["Fac"].default_value = surface["translucent"]
        links.new(shader, mix.inputs[1])
        links.new(translucent.outputs["BSDF"], mix.inputs[2])
        shader = mix.outputs["Shader"]
    if haze is None:  # Gebäude stehen nah, Pflanzen und Boden reichen in die Ferne
        haze = category == "vegetation" or ground
    if haze:
        _add_haze(nodes, links, shader, out, mood)
    else:
        links.new(shader, out.inputs["Surface"])
    return mat


def glass_material(name):
    """Dünne Scheibe: durchsichtig, spiegelt flach angeschaut (Fresnel), kaum Schatten."""
    mat, nodes, links, out = _new_material(name)
    glossy = nodes.new("ShaderNodeBsdfGlossy")
    glossy.inputs["Roughness"].default_value = 0.02
    clear = nodes.new("ShaderNodeBsdfTransparent")
    clear.inputs["Color"].default_value = (*GLASS_TINT, 1.0)
    fresnel = nodes.new("ShaderNodeFresnel")
    fresnel.inputs["IOR"].default_value = GLASS_IOR
    mix = nodes.new("ShaderNodeMixShader")
    links.new(fresnel.outputs["Fac"], mix.inputs["Fac"])
    links.new(clear.outputs["BSDF"], mix.inputs[1])
    links.new(glossy.outputs["BSDF"], mix.inputs[2])
    links.new(mix.outputs["Shader"], out.inputs["Surface"])
    if hasattr(mat, "surface_render_method"):
        mat.surface_render_method = "BLENDED"  # Eevee: echte Durchsicht statt Raster
    if hasattr(mat, "use_transparent_shadow"):
        mat.use_transparent_shadow = True
    return mat


def water_material(name):
    mat, nodes, links, out = _new_material(name)
    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Base Color"].default_value = (*WATER, 1.0)
    bsdf.inputs["Roughness"].default_value = 0.04
    geometry = nodes.new("ShaderNodeNewGeometry")
    waves = nodes.new("ShaderNodeTexNoise")
    waves.inputs["Scale"].default_value = 1.6
    waves.inputs["Detail"].default_value = 3.0
    bump = nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = 0.06  # kleine Wellen, kein Sturm
    links.new(geometry.outputs["Position"], waves.inputs["Vector"])
    links.new(waves.outputs["Fac"], bump.inputs["Height"])
    links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
    links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    return mat


def is_transparent_glass(category, mat) -> bool:
    """Durchsichtig nur, wenn Rhino es so will, oder bei einer Glas-Ebene ohne eigenes Material.

    Fenster von Nachbarhäusern sind meist undurchsichtig modelliert (kein Innenraum). Würde man
    sie durchsichtig machen, sähe man in leere Kisten.
    """
    if category != "glas":
        return False
    if not usable(mat):
        return True
    _color, transmission, alpha = _source_color(mat)
    return transmission > 0.05 or alpha < 0.95


def slot_category(slot, data, layer_category):
    """Gruppe eines Material-Slots: zuerst nach dem Materialnamen, sonst nach der Ebene."""
    source = slot.material if usable(slot.material) else None
    return (data["materials"].get(source.name) if source else None) or layer_category


def apply_materials(objects, data, layer_of, group_colors, mood) -> dict:
    """Jedes Objekt bekommt realistische Materialien.

    Gibt zurück: counts (Slots je Gruppe), plants (Kronen und Büsche für die Blätter),
    ground (Boden-Objekte), ground_colors (Rhino-Farben des Bodens, für die Wiese).
    """
    ground_layers = set(data.get("ground_layers", []))
    cache, counts = {}, {}
    plants, ground_objects, ground_colors = [], [], []
    for obj in objects:
        layer = layer_of(obj)
        layer_category = data["layers"].get(layer)
        ground = layer in ground_layers
        if ground:
            ground_objects.append(obj)
        if not obj.material_slots:
            obj.data.materials.append(None)
        categories = set()
        for slot in obj.material_slots:
            source = slot.material if usable(slot.material) else None
            category = slot_category(slot, data, layer_category)
            categories.add(category)
            if ground and source is not None:
                ground_colors.append(_source_color(source)[0])
            transparent = is_transparent_glass(category, slot.material)
            key = (source.name if source else None, category, ground, transparent)
            if key not in cache:
                if source is not None:
                    color = _source_color(source)[0]
                elif ground and category in (None, "vegetation"):
                    color = GRASS  # Gelände ohne Material: Wiese, wie die Wiese außen herum
                elif category in group_colors:
                    color = group_colors[category]
                else:
                    color = NEUTRAL
                label = f"Flugwerk real {key[0] or category or 'neutral'}"
                if transparent:
                    cache[key] = glass_material(label)
                elif category == "wasser":
                    cache[key] = water_material(label)
                else:
                    cache[key] = surface_material(label, color, category, ground=ground, mood=mood)
            slot.link = "OBJECT"  # am Objekt, nicht am Netz: geteilte Netze bleiben getrennt
            slot.material = cache[key]
            name = "glas (durchsichtig)" if transparent else (category or "ohne Gruppe")
            counts[name] = counts.get(name, 0) + 1
        if "vegetation" in categories and not ground and is_plant_volume(obj):
            plants.append(obj)
    return {"counts": counts, "plants": plants, "ground": ground_objects,
            "ground_colors": ground_colors}  # fmt: skip


def find_glass_slots(objects, data, layer_of) -> list:
    """Weißmodell: welche Slots durchsichtiges Glas sind. Vor dem Weißfärben aufrufen."""
    found = []
    for obj in objects:
        layer_category = data["layers"].get(layer_of(obj))
        for index, slot in enumerate(obj.material_slots):
            category = slot_category(slot, data, layer_category)
            if is_transparent_glass(category, slot.material):
                found.append((obj, index))
    return found


def make_glass(found) -> int:
    """Weißmodell (T-050): Glas wird durchsichtig, alles andere bleibt weiß."""
    glass = glass_material("Flugwerk Weiß Glas") if found else None
    for obj, index in found:
        slot = obj.material_slots[index]
        slot.link = "OBJECT"
        slot.material = glass
    return len(found)


def meadow_color(ground_colors):
    """Wiese in der Farbe des grünen Rhino-Geländes, sonst ein ruhiges Grasgrün."""
    green = [c for c in ground_colors if _is_green(c)]
    if not green:
        return GRASS
    return tuple(float(v) for v in np.mean(green, axis=0))


# ---------------------------------------------------------------------------
# 2. Himmel und Sonne
# ---------------------------------------------------------------------------


def sun_vector(azimuth_deg: float, elevation_deg: float) -> Vector:
    """Richtung zur Sonne (0° = Osten, 90° = Norden, Höhe über dem Horizont)."""
    a, e = math.radians(azimuth_deg), math.radians(elevation_deg)
    return Vector((math.cos(e) * math.cos(a), math.cos(e) * math.sin(a), math.sin(e)))


def add_sky_and_sun(scene, sun: dict, mood: str):
    world = bpy.data.worlds.new("Flugwerk Himmel")
    world.use_nodes = True
    nodes, links = world.node_tree.nodes, world.node_tree.links
    nodes.clear()
    sky = nodes.new("ShaderNodeTexSky")
    types = {item.identifier for item in sky.bl_rna.properties["sky_type"].enum_items}
    sky.sky_type = "MULTIPLE_SCATTERING" if "MULTIPLE_SCATTERING" in types else "NISHITA"
    sky.sun_disc = False  # die Sonne ist die Lampe unten; sonst wäre sie doppelt
    sky.sun_elevation = math.radians(sun["elevation_deg"])
    # Gemessen (T-050): Drehung 0 legt die Sonne nach Norden (+Y), 90° nach Osten.
    sky.sun_rotation = math.radians(90.0 - sun["azimuth_deg"])
    if hasattr(sky, "aerosol_density"):
        sky.aerosol_density = AEROSOL
    background = nodes.new("ShaderNodeBackground")
    background.inputs["Strength"].default_value = SKY_STRENGTH[mood]
    output = nodes.new("ShaderNodeOutputWorld")
    links.new(sky.outputs["Color"], background.inputs["Color"])
    # Horizontdunst (T-060): Knapp über dem Horizont hat der Himmel genau die Dunstfarbe, die
    # Wiese und Umland in der Ferne annehmen (HAZE). Sonst steht in erhöhten Ansichten ein
    # harter, heller Streifen dort, wo die Wiese aufhört und der Himmel anfängt.
    haze = nodes.new("ShaderNodeBackground")
    haze.inputs["Color"].default_value = (*HAZE[mood], 1.0)
    haze.inputs["Strength"].default_value = 1.0
    direction = nodes.new("ShaderNodeTexCoord")  # im Himmel: Blickrichtung
    split = nodes.new("ShaderNodeSeparateXYZ")
    fade = nodes.new("ShaderNodeMapRange")  # z = 0 (Horizont) -> 1, z >= HORIZON_BAND -> 0
    fade.inputs["From Min"].default_value = 0.0
    fade.inputs["From Max"].default_value = HORIZON_BAND
    fade.inputs["To Min"].default_value = 1.0
    fade.inputs["To Max"].default_value = 0.0
    fade.clamp = True
    blend = nodes.new("ShaderNodeMixShader")
    links.new(direction.outputs["Generated"], split.inputs["Vector"])
    links.new(split.outputs["Z"], fade.inputs["Value"])
    links.new(fade.outputs["Result"], blend.inputs["Fac"])
    links.new(background.outputs["Background"], blend.inputs[1])
    links.new(haze.outputs["Background"], blend.inputs[2])
    links.new(blend.outputs["Shader"], output.inputs["Surface"])
    scene.world = world

    data = bpy.data.lights.new("Flugwerk Sonne", "SUN")
    data.energy = SUN_STRENGTH[mood]
    data.color = SUN_COLOR[mood]
    data.angle = math.radians(SUN_ANGLE_DEG)
    if hasattr(data, "use_shadow_jitter"):
        data.use_shadow_jitter = True  # weiche Schattenkanten über die Samples
    lamp = bpy.data.objects.new("Flugwerk Sonne", data)
    scene.collection.objects.link(lamp)
    to_sun = sun_vector(sun["azimuth_deg"], sun["elevation_deg"])
    lamp.rotation_euler = (-to_sun).to_track_quat("-Z", "Y").to_euler()  # Licht fällt entlang -Z


# ---------------------------------------------------------------------------
# 3. Blätter
# ---------------------------------------------------------------------------


def _world_triangles(obj):
    mesh = obj.data
    matrix = np.array(obj.matrix_world)
    co = np.empty(len(mesh.vertices) * 3)
    mesh.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3) @ matrix[:3, :3].T + matrix[:3, 3]
    mesh.calc_loop_triangles()
    tris = np.empty(len(mesh.loop_triangles) * 3, dtype=int)
    mesh.loop_triangles.foreach_get("vertices", tris)
    return co, tris.reshape(-1, 3)


def leaf_mesh(co, tris, rng, per_m2, size, jitter, name):
    """Streut kleine, leicht geknickte Blätter über eine Krone. None, wenn es keine Fläche gibt."""
    a, b, c = co[tris[:, 0]], co[tris[:, 1]], co[tris[:, 2]]
    area = np.linalg.norm(np.cross(b - a, c - a), axis=1) / 2
    count = int(per_m2 * area.sum())
    if count == 0:
        return None
    pick = rng.choice(len(tris), count, p=area / area.sum())
    r = rng.random((count, 2))
    s = np.sqrt(r[:, :1])
    points = (1 - s) * a[pick] + s * (1 - r[:, 1:]) * b[pick] + s * r[:, 1:] * c[pick]
    # Etwas nach innen ziehen, damit die Krone voll wirkt und nicht wie eine Hülle.
    center = co.mean(axis=0)
    inward = 1 - rng.random((count, 1)) ** 2 * 0.45
    points = center + (points - center) * inward + rng.normal(0, jitter, (count, 3))
    u = rng.normal(size=(count, 3))
    u /= np.linalg.norm(u, axis=1)[:, None]
    w = np.cross(u, rng.normal(size=(count, 3)))
    w /= np.linalg.norm(w, axis=1)[:, None]
    fold = np.cross(u, w)  # senkrecht zum Blatt: die Seiten heben sich leicht (Knick in der Mitte)
    length = size * (0.6 + 0.8 * rng.random((count, 1)))
    lift = fold * length * 0.25
    verts = np.stack(
        [
            points - u * length,
            points - w * length * 0.5 + lift,
            points + u * length,
            points + w * length * 0.5 + lift,
        ],
        axis=1,
    ).reshape(-1, 3)
    mesh = bpy.data.meshes.new(name)
    mesh.vertices.add(count * 4)
    mesh.vertices.foreach_set("co", verts.ravel())
    mesh.loops.add(count * 4)
    mesh.loops.foreach_set("vertex_index", np.arange(count * 4))
    mesh.polygons.add(count)
    mesh.polygons.foreach_set("loop_start", np.arange(count) * 4)
    mesh.update()
    return mesh


def is_plant_volume(obj) -> bool:
    """Krone oder Busch: ein Körper mit Höhe, keine flache Wiese oder Beetfläche.

    Nicht das Verhältnis Höhe zu Breite: Ein Objekt kann ein ganzes Beet mit vielen Büschen
    sein (breit, aber jeder Busch ist ein Körper).
    """
    return obj.dimensions.z >= PLANT_MIN_HEIGHT_M


def add_foliage(scene, plants, rng) -> int:
    """Ersetzt grobe Kronen und Büsche durch viele kleine Blätter. Gibt die Blattzahl zurück."""
    jobs = []
    for obj in plants:
        co, tris = _world_triangles(obj)
        if len(tris) == 0:
            continue
        a, b, c = co[tris[:, 0]], co[tris[:, 1]], co[tris[:, 2]]
        area = float(np.linalg.norm(np.cross(b - a, c - a), axis=1).sum() / 2)
        params = CROWN_LEAVES if obj.dimensions.z >= CROWN_MIN_SIZE_M else BUSH_LEAVES
        jobs.append((obj, co, tris, area, params))
    wanted = sum(area * params["per_m2"] for _o, _c, _t, area, params in jobs)
    thin = min(1.0, MAX_LEAVES / wanted) if wanted else 1.0  # bei sehr vielen Pflanzen weniger
    total = 0
    for obj, co, tris, _area, params in jobs:
        # Etwas größere Blätter, wenn es weniger werden: die Krone bleibt gleich dicht.
        size = params["size"] / math.sqrt(thin)
        mesh = leaf_mesh(co, tris, rng, params["per_m2"] * thin, size, params["jitter"], "Leaves")
        if mesh is None:
            continue
        mesh.materials.append(obj.material_slots[0].material if obj.material_slots else None)
        leaves = bpy.data.objects.new(f"Leaves {obj.name}", mesh)
        scene.collection.objects.link(leaves)
        obj.hide_render = True  # die Blätter ersetzen die grobe Krone
        total += len(mesh.polygons)
    return total


# ---------------------------------------------------------------------------
# 4. Umgebung: Wiese bis zum Horizont und Bäume im Umland
# ---------------------------------------------------------------------------


def convex_hull_2d(points: np.ndarray) -> np.ndarray:
    """Indizes der konvexen Hülle (gegen den Uhrzeigersinn), Andrew's Monotone Chain.

    Punkte genau auf einer Kante der Hülle bleiben drin: Die Höhe des Geländerands ändert sich
    auch entlang einer geraden Kante (Seepark: Gefälle zum See). Nur mit den Ecken läge die
    Wiese dazwischen tiefer, und die Seitenkante des Geländes wäre als dunkle Linie zu sehen.
    Doppelte Punkte vorher entfernen.
    """
    order = np.lexsort((points[:, 1], points[:, 0]))

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower, upper = [], []
    for i in order:
        while len(lower) >= 2 and cross(points[lower[-2]], points[lower[-1]], points[i]) < -1e-9:
            lower.pop()
        lower.append(i)
    for i in order[::-1]:
        while len(upper) >= 2 and cross(points[upper[-2]], points[upper[-1]], points[i]) < -1e-9:
            upper.pop()
        upper.append(i)
    return np.array(lower[:-1] + upper[:-1])


def ground_outline(ground_objects, lo: Vector, hi: Vector):
    """Rand des Bodens: konvexe Hülle der Boden-Ebenen mit Höhe je Ecke.

    Ohne Boden-Ebene: Rechteck um das Modell, 2 m größer, auf Höhe der Modellunterkante.
    Gibt (Punkte n×3, hat_gelände) zurück.
    """
    if ground_objects:
        pts = np.concatenate([_world_triangles(obj)[0] for obj in ground_objects])
        # Ein Gelände kann eine Platte mit Unterseite sein: je Grundrisspunkt die Oberkante
        # nehmen, sonst läge die Wiese unten und man sähe die Seitenkante der Platte.
        top = {}
        for x, y, z in pts:
            key = (round(x, 3), round(y, 3))
            top[key] = max(z, top.get(key, -math.inf))
        pts = np.array([(x, y, z) for (x, y), z in top.items()])
        hull = convex_hull_2d(pts[:, :2])
        return pts[hull], True
    m = 2.0
    corners = [
        (lo.x - m, lo.y - m),
        (hi.x + m, lo.y - m),
        (hi.x + m, hi.y + m),
        (lo.x - m, hi.y + m),
    ]
    return np.array([(x, y, lo.z) for x, y in corners]), False


def add_meadow(scene, outline: np.ndarray, fill_center: bool, material) -> tuple:
    """Wiese in Ringen vom Bodenrand nach außen. Gibt (Mitte, Radius des Bodens, Grundhöhe)."""
    center = outline[:, :2].mean(axis=0)
    base_z = float(np.median(outline[:, 2])) - 0.03
    rings = []
    for offset in RING_OFFSETS_M:
        ring = []
        share = min(1.0, offset / FLAT_AFTER_M)
        for x, y, z in outline:
            d = np.array([x, y]) - center
            dist = float(np.hypot(*d)) or 1.0
            p = center + d * (1.0 + offset / dist)
            # Innen genau auf der Höhe des Geländerands: Eine Stufe (auch nur 3 cm) wirft in
            # Eevee eine feine dunkle Linie. Überlappen gibt es nicht, die Wiese liegt außen.
            ring.append((p[0], p[1], z * (1 - share) + base_z * share))
        rings.append(ring)
    n = len(outline)
    verts = [v for ring in rings for v in ring]
    faces = [
        (r * n + i, r * n + (i + 1) % n, (r + 1) * n + (i + 1) % n, (r + 1) * n + i)
        for r in range(len(rings) - 1)
        for i in range(n)
    ]
    if fill_center:  # ohne Gelände: auch unter dem Modell eine saubere Fläche
        faces.append(tuple(range(n)))
    mesh = bpy.data.meshes.new("Flugwerk Umland")
    mesh.from_pydata(verts, [], faces)
    mesh.materials.append(material)
    obj = bpy.data.objects.new("Flugwerk Umland", mesh)
    scene.collection.objects.link(obj)
    radius = float(np.max(np.hypot(*(outline[:, :2] - center).T)))
    return center, radius, base_z


def _icosphere(rng, radius_xy, radius_z, subdivisions=2):
    """Unregelmäßige Kugel (Baumkrone) als Punkte und Dreiecke, ohne bpy.ops."""
    t = (1 + 5**0.5) / 2
    verts = [(-1, t, 0), (1, t, 0), (-1, -t, 0), (1, -t, 0), (0, -1, t), (0, 1, t),
             (0, -1, -t), (0, 1, -t), (t, 0, -1), (t, 0, 1), (-t, 0, -1), (-t, 0, 1)]  # fmt: skip
    faces = [(0, 11, 5), (0, 5, 1), (0, 1, 7), (0, 7, 10), (0, 10, 11), (1, 5, 9), (5, 11, 4),
             (11, 10, 2), (10, 7, 6), (7, 1, 8), (3, 9, 4), (3, 4, 2), (3, 2, 6), (3, 6, 8),
             (3, 8, 9), (4, 9, 5), (2, 4, 11), (6, 2, 10), (8, 6, 7), (9, 8, 1)]  # fmt: skip
    verts = [np.array(v, float) / np.linalg.norm(v) for v in verts]
    for _ in range(subdivisions):
        cache, new_faces = {}, []

        def middle(i, j):
            key = (min(i, j), max(i, j))
            if key not in cache:
                m = verts[i] + verts[j]
                verts.append(m / np.linalg.norm(m))
                cache[key] = len(verts) - 1
            return cache[key]

        for a, b, c in faces:
            ab, bc, ca = middle(a, b), middle(b, c), middle(c, a)
            new_faces += [(a, ab, ca), (b, bc, ab), (c, ca, bc), (ab, bc, ca)]
        faces = new_faces
    pts = np.array(verts) * (1 + rng.normal(0, 0.09, (len(verts), 1)))  # Beulen
    pts *= [radius_xy, radius_xy, radius_z]
    return pts, np.array(faces)


def tree_variants(rng, crown_materials, trunk_material) -> list:
    """Einige einfache Bäume für das Umland: Stamm, Krone, lockere Blätter darauf."""
    meshes = []
    for i in range(TREE_VARIANTS):
        rxy, rz = rng.uniform(2.4, 3.8), rng.uniform(2.8, 4.4)
        trunk_h = rng.uniform(2.2, 3.4)
        crown, crown_faces = _icosphere(rng, rxy, rz)
        crown[:, 2] += trunk_h + rz * 0.85
        trunk = [(0.22 * math.cos(a), 0.22 * math.sin(a), z)
                 for z in (0.0, trunk_h + rz) for a in np.linspace(0, 2 * math.pi, 7)[:-1]]  # fmt: skip
        trunk_faces = [(k, (k + 1) % 6, 6 + (k + 1) % 6, 6 + k) for k in range(6)]
        leaves = leaf_mesh(crown, crown_faces, rng, **FAR_TREE_LEAVES, name="tmp")
        leaf_co = np.empty(len(leaves.vertices) * 3)
        leaves.vertices.foreach_get("co", leaf_co)
        leaf_co = leaf_co.reshape(-1, 3)
        leaf_count = len(leaves.polygons)
        bpy.data.meshes.remove(leaves)
        verts = np.concatenate([np.array(trunk), crown, leaf_co])
        start_crown, start_leaves = len(trunk), len(trunk) + len(crown)
        faces = (
            [tuple(f) for f in trunk_faces]
            + [tuple(int(v) + start_crown for v in f) for f in crown_faces]
            + [tuple(start_leaves + 4 * k + j for j in range(4)) for k in range(leaf_count)]
        )
        mesh = bpy.data.meshes.new(f"Flugwerk Umlandbaum {i + 1}")
        mesh.from_pydata(verts.tolist(), [], faces)
        mesh.materials.append(trunk_material)
        mesh.materials.append(crown_materials[i % len(crown_materials)])
        material_index = [0] * len(trunk_faces) + [1] * (len(faces) - len(trunk_faces))
        mesh.polygons.foreach_set("material_index", material_index)
        mesh.update()
        meshes.append(mesh)
    return meshes


def add_tree_belt(scene, center, ground_radius, base_z, meshes, rng) -> int:
    """Lockere Bäume rund um das Gelände, außerhalb davon (Mitte des Modells bleibt frei)."""
    collection = bpy.data.collections.new("Flugwerk Umlandbäume")
    scene.collection.children.link(collection)
    start = ground_radius + TREE_BELT_GAP_M
    for k in range(TREE_COUNT):
        angle = rng.random() * 2 * math.pi
        r = start + rng.random() ** 1.3 * TREE_BELT_DEPTH_M  # innen dichter
        scale = 0.9 + rng.random() * 0.7
        tree = bpy.data.objects.new(f"Umlandbaum {k}", meshes[k % len(meshes)])
        tree.location = (center[0] + math.cos(angle) * r, center[1] + math.sin(angle) * r,
                         base_z - 0.2)  # fmt: skip
        tree.rotation_euler.z = rng.random() * 2 * math.pi
        tree.scale = (scale, scale, scale)
        collection.objects.link(tree)
    return TREE_COUNT


def add_surroundings(scene, ground_objects, lo, hi, mood, rng, meadow_color) -> float:
    """Wiese und Umlandbäume. Gibt den Radius zurück, bis zu dem man sehen muss."""
    outline, has_ground = ground_outline(ground_objects, lo, hi)
    meadow = surface_material("Flugwerk Wiese", meadow_color, "vegetation", ground=True, mood=mood)
    center, radius, base_z = add_meadow(scene, outline, not has_ground, meadow)
    crowns = [
        surface_material(f"Flugwerk Umlandkrone {i}", color, "vegetation", mood=mood)
        for i, color in enumerate([(0.05, 0.14, 0.05), (0.08, 0.17, 0.05), (0.04, 0.11, 0.06)])
    ]
    trunk = surface_material(
        "Flugwerk Umlandstamm", (0.12, 0.08, 0.05), "holz", mood=mood, haze=True
    )
    add_tree_belt(scene, center, radius, base_z, tree_variants(rng, crowns, trunk), rng)
    return radius + RING_OFFSETS_M[-1]
