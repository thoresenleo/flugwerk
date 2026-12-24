"""Tests für Materialien nach Ebenennamen (T-024)."""

import ast
import json
from pathlib import Path

import pytest

from flugwerk import materials, render
from flugwerk.materials import (
    CATEGORY_NAMES,
    category_for_layer,
    markdown_table,
    pattern_matches,
    words,
    write_materials_json,
)

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("layer", "expected"),
    [
        ("Glas", "glas"),
        ("Haus::Verglasung", "glas"),
        ("Isolierglas", "glas"),
        ("Fenster_Süd", "glas"),
        ("Wasser", "wasser"),
        ("See", "wasser"),
        ("Bronze", "metall"),
        ("Fensterrahmen", "metall"),  # "fenster" zählt nur als ganzes Wort
        ("Fensterglas", "glas"),
        ("Fenster::Rahmen", "metall"),  # unterste Ebene zuerst
        ("Holz", "holz"),
        ("Baum_Stamm", "holz"),  # Stamm steht in der Tabelle vor Baum
        ("Baum_Krone", "vegetation"),
        ("Bäume", "vegetation"),
        ("Bepflanzung", "vegetation"),
        ("Gräser", "vegetation"),
        ("Ziergras", "vegetation"),
        ("Sichtbeton", "beton"),
        ("Straße", "asphalt"),
        ("Hauptstrasse", "asphalt"),
        ("Weg", "stein"),
        ("Fußweg", "stein"),
        ("Pflaster", "stein"),
        ("Holzhaus::Fenster", "glas"),
        ("Fassade_Holz", "holz"),
        ("Stahlbeton", "beton"),  # Stahlbeton steht vor Metall
        ("Stahlbetonwand", "beton"),
        ("Betonstahl", "metall"),  # Bewehrung: Stahl
        ("Sockel_Holz", "holz"),  # Material genannt: schlägt "Sockel"
        ("Sockel", "beton"),
        ("Fundament::Stahl", "metall"),
        ("Baum01", "vegetation"),
        ("Baum_02", "vegetation"),
        ("Laubhecke", "vegetation"),
        ("Stahlträger", "metall"),
        ("Apfelbaum", "vegetation"),
        ("Baumkrone", "vegetation"),
        ("Laub", "vegetation"),
    ],
)
def test_layer_names_are_recognized(layer, expected):
    assert category_for_layer(layer) == expected


@pytest.mark.parametrize(
    "layer",
    [
        "Wand",
        "Dach",
        "Boden",
        "Default",
        "Seepark",
        "Grasshopper",
        "Wegweiser_Text",
        "",
        "::",
        "Baumasse",
        "Laubengang",
    ],  # fmt: skip
)
def test_unknown_layers_stay_white(layer):
    assert category_for_layer(layer) is None


def test_digits_are_own_words():
    assert words("Baum01") == ["baum", "01"]
    assert words("Glas2_OG") == ["glas", "2", "og"]


def test_umlaut_spelled_with_combining_dots():
    """'Bäume' mit ä als a + U+0308 (z. B. von macOS) wie das normale ä behandeln."""
    assert words("Ba\u0308ume") == words("Bäume") == ["baeume"]
    assert category_for_layer("Ba\u0308ume") == "vegetation"


@pytest.mark.parametrize(
    "content",
    ['{"layers": [{"path": null}]}', '{"layers": "Haus"}', "[1, 2]", "{kaputt"],
)
def test_broken_layers_json_gives_german_message(job, tmp_path, monkeypatch, content):
    (job / "preview").mkdir()
    (job / "preview" / "frame_01.png").write_bytes(b"letzte gute Vorschau")
    (job / "layers.json").write_text(content, encoding="utf-8")
    monkeypatch.setattr(render, "run_worker", lambda *a, **k: pytest.fail("nicht starten"))
    with pytest.raises(render.RenderError, match="layers.json"):
        render.render_job(
            job, "preview", blender=Path("b.exe"), jobs_root=tmp_path, look="materials"
        )
    assert (job / "preview" / "frame_01.png").read_bytes() == b"letzte gute Vorschau"


def test_words_handle_umlauts_and_separators():
    assert words("Bäume_Stamm 2") == ["baeume", "stamm", "2"]
    assert words("STRASSE-Nord") == ["strasse", "nord"]
    assert words("Straße") == ["strasse"]


@pytest.mark.parametrize(
    ("pattern", "word", "ok"),
    [
        ("see", "see", True),
        ("see", "seepark", False),
        ("glas*", "glasdach", True),
        ("glas*", "isolierglas", False),
        ("*glas", "isolierglas", True),
        ("*pflanz*", "bepflanzung", True),
    ],
)
def test_pattern_rules(pattern, word, ok):
    assert pattern_matches(pattern, word) is ok


def test_categories_have_unique_names():
    assert len(CATEGORY_NAMES) == len(set(CATEGORY_NAMES))


def test_write_materials_json(tmp_path):
    layers = {
        "format": 1,
        "layers": [
            {"name": "Glas", "path": "Haus::Glas", "triangles": 4},
            {"name": "Wand", "path": "Haus::Wand", "triangles": 8},
        ],
    }
    (tmp_path / "layers.json").write_text(json.dumps(layers), encoding="utf-8")
    data = write_materials_json(tmp_path)
    assert data == {"format": 1, "layers": {"Haus::Glas": "glas"}}
    assert json.loads((tmp_path / "materials.json").read_text(encoding="utf-8")) == data


def test_materials_json_symlink_target_is_not_overwritten(tmp_path):
    layers = {"format": 1, "layers": [{"name": "Glas", "path": "Glas", "triangles": 2}]}
    (tmp_path / "layers.json").write_text(json.dumps(layers), encoding="utf-8")
    other = tmp_path / "fremd.json"
    other.write_text("nicht anfassen", encoding="utf-8")
    try:
        (tmp_path / "materials.json").symlink_to(other)
    except OSError:
        pytest.skip("Symbolische Verknüpfungen brauchen hier Admin-Rechte oder Entwicklermodus")
    write_materials_json(tmp_path)
    assert other.read_text(encoding="utf-8") == "nicht anfassen"
    assert not (tmp_path / "materials.json").is_symlink()


def test_materials_json_hardlink_target_is_not_overwritten(tmp_path):
    layers = {"format": 1, "layers": [{"name": "Glas", "path": "Glas", "triangles": 2}]}
    (tmp_path / "layers.json").write_text(json.dumps(layers), encoding="utf-8")
    other = tmp_path / "fremd.json"
    other.write_text("nicht anfassen", encoding="utf-8")
    import os

    os.link(other, tmp_path / "materials.json")
    write_materials_json(tmp_path)
    assert other.read_text(encoding="utf-8") == "nicht anfassen"


def test_doc_table_is_current():
    """docs/MATERIALIEN.md muss die Tabelle aus dem Code enthalten.

    Neu erzeugen: markdown_table() aus flugwerk.materials ausgeben und den Abschnitt
    'Zuordnungstabelle' in docs/MATERIALIEN.md damit ersetzen.
    """
    doc = (ROOT / "docs" / "MATERIALIEN.md").read_text(encoding="utf-8")
    assert markdown_table() in doc


def test_worker_knows_every_category():
    """blender_worker/render.py muss für jede Gruppe ein Aussehen haben (und keine zusätzlichen)."""
    tree = ast.parse(render.WORKER.read_text(encoding="utf-8"))
    looks = next(
        node.value
        for node in tree.body
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "MATERIAL_LOOKS"
    )
    assert sorted(ast.literal_eval(looks)) == sorted(CATEGORY_NAMES)


# ---------------------------------------------------------------------------
# render_job mit look="materials" (ohne Blender)
# ---------------------------------------------------------------------------


@pytest.fixture
def job(tmp_path):
    from test_render import write_path

    job_dir = tmp_path / "job"
    job_dir.mkdir()
    (job_dir / "scene.blend").write_bytes(b"BLENDER")
    write_path(job_dir)
    layers = {"format": 1, "layers": [{"name": "Glas", "path": "Glas", "triangles": 2}]}
    (job_dir / "layers.json").write_text(json.dumps(layers), encoding="utf-8")
    return job_dir


def test_materials_look_passes_mapping_to_worker(job, tmp_path, monkeypatch):
    seen = {}

    def fake(_exe, _script, args, **_kwargs):
        seen["args"] = args
        seen["materials"] = json.loads(Path(args[args.index("--materials") + 1]).read_text("utf-8"))
        (job / "preview").mkdir(exist_ok=True)
        for i in range(1, 10):
            (job / "preview" / f"frame_{i:02d}.png").write_bytes(b"png")
        return {"ok": True, "materials": {"glas": 1}}

    monkeypatch.setattr(render, "run_worker", fake)
    result = render.render_job(
        job, "preview", blender=Path("b.exe"), jobs_root=tmp_path, look="materials"
    )
    assert seen["args"][seen["args"].index("--look") + 1] == "materials"
    assert seen["materials"]["layers"] == {"Glas": "glas"}
    assert result.look == "materials"
    assert result.materials == {"glas": 1}


def test_white_look_writes_no_materials(job, tmp_path, monkeypatch):
    seen = {}

    def fake(_exe, _script, args, **_kwargs):
        seen["args"] = args
        (job / "preview").mkdir(exist_ok=True)
        for i in range(1, 10):
            (job / "preview" / f"frame_{i:02d}.png").write_bytes(b"png")
        return {"ok": True}

    monkeypatch.setattr(render, "run_worker", fake)
    render.render_job(job, "preview", blender=Path("b.exe"), jobs_root=tmp_path, look="white")
    assert seen["args"][seen["args"].index("--look") + 1] == "white"
    assert "--materials" not in seen["args"]
    assert not (job / materials.MATERIALS_JSON).exists()


def test_unknown_look(job, tmp_path):
    with pytest.raises(render.RenderError, match="Unknown look"):
        render.render_job(job, "preview", blender=Path("b.exe"), jobs_root=tmp_path, look="bunt")


def test_materials_look_needs_layers_json(job, tmp_path, monkeypatch):
    (job / "preview").mkdir()
    old_frame = job / "preview" / "frame_01.png"
    old_frame.write_bytes(b"letzte gute Vorschau")
    (job / "layers.json").unlink()
    monkeypatch.setattr(render, "run_worker", lambda *a, **k: pytest.fail("nicht starten"))
    with pytest.raises(render.RenderError, match="layers.json is missing"):
        render.render_job(
            job, "preview", blender=Path("b.exe"), jobs_root=tmp_path, look="materials"
        )
    assert old_frame.read_bytes() == b"letzte gute Vorschau"  # nichts gelöscht


# ---------------------------------------------------------------------------
# Mit echtem Blender
# ---------------------------------------------------------------------------


@pytest.mark.blender
def test_real_materials_with_blocks(tmp_path):
    """test_mm.3dm: Die Bäume sind Blöcke auf Ebene 'Baeume' -> Vegetation über die Einfügung."""
    from orbit_path import orbit_path

    from flugwerk.prepare import prepare_model

    job_dir = tmp_path / "mm"
    prepare_model(ROOT / "samples" / "test_mm.3dm", job_dir, jobs_root=tmp_path)
    path = orbit_path((6, 3, 1), radius=26, height=14, seconds=1)
    (job_dir / "path.json").write_text(json.dumps(path), encoding="utf-8")
    result = render.render_job(job_dir, "preview", jobs_root=tmp_path, look="materials")
    assert result.materials == {"vegetation": 2}  # zwei Einfügungen, je ein echtes Objekt


@pytest.mark.blender
def test_real_prepare_tags_layer_paths(tmp_path):
    """prepare speichert an jedem Objekt den vollen Ebenenpfad (auch Unterebenen)."""
    from flugwerk.blender import find_blender, run_worker
    from flugwerk.prepare import prepare_model

    job_dir = tmp_path / "mm"
    prepare_model(ROOT / "samples" / "test_mm.3dm", job_dir, jobs_root=tmp_path)
    script = tmp_path / "tags.py"
    script.write_text(
        "import bpy, json\n"
        f"bpy.ops.wm.open_mainfile(filepath=r'{job_dir / 'scene.blend'}')\n"
        "tags = sorted({str(o['flugwerk_layer']) for o in bpy.data.objects "
        "if 'flugwerk_layer' in o})\n"
        "print('FLUGWERK_RESULT ' + json.dumps({'ok': True, 'tags': tags}))\n",
        encoding="utf-8",
    )
    result = run_worker(find_blender(), script, [], timeout_s=120)
    assert {"Boden", "Gebaeude", "Gebaeude::Dach", "Baeume"} <= set(result["tags"])


@pytest.mark.blender
def test_real_same_block_on_two_layers_and_nested(tmp_path):
    """test_bloecke_material.3dm: Regal (Brett + innere Kiste) auf 'Holz' bei x = 0 und auf
    'Glas' bei x = 5, einzelne Kiste auf 'Sonstiges' bei x = 10. Geprüft wird das Material
    jedes sichtbaren Teils an seiner Position: Jede Einfügung bekommt die Gruppe ihrer eigenen
    Ebene, die innere Kiste die der äußeren Einfügung (E-016), die Einzelkiste bleibt weiß."""
    from flugwerk.blender import find_blender, run_worker
    from flugwerk.prepare import prepare_model

    job_dir = tmp_path / "bloecke"
    prepare_model(ROOT / "samples" / "test_bloecke_material.3dm", job_dir, jobs_root=tmp_path)
    write_materials_json(job_dir)
    script = tmp_path / "slots.py"
    script.write_text(
        f"""import json, sys
sys.path.insert(0, r"{render.WORKER.parent}")
import bpy
from mathutils import Vector
import render
bpy.ops.wm.open_mainfile(filepath=r"{job_dir / "scene.blend"}")
render.apply_white_model_look(bpy.context.scene)
counts = render.apply_materials_by_layer(render.load_materials(r"{job_dir / "materials.json"}"))
parts = []
for obj in bpy.context.view_layer.objects:
    if obj.type != "MESH" or not obj.visible_get() or obj.dimensions.x > 50:  # Boden weg
        continue
    corners = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    x = round(sum(c.x for c in corners) / 8, 1)
    z = round(sum(c.z for c in corners) / 8, 1)
    parts.append([x, z, sorted({{s.material.name for s in obj.material_slots if s.material}})])
print("FLUGWERK_RESULT " + json.dumps({{"ok": True, "counts": counts, "parts": sorted(parts)}}))
""",
        encoding="utf-8",
    )
    result = run_worker(find_blender(), script, [], timeout_s=180)
    assert result["counts"] == {"holz": 2, "glas": 2}
    assert result["parts"] == [
        [0.5, 0.1, ["Flugwerk holz"]],  # Brett des Holz-Regals
        [0.5, 1.5, ["Flugwerk holz"]],  # innere Kiste im Holz-Regal
        [5.5, 0.1, ["Flugwerk glas"]],
        [5.5, 1.5, ["Flugwerk glas"]],
        [10.5, 0.5, ["Flugwerk Weiß"]],  # einzelne Kiste auf 'Sonstiges'
    ]


@pytest.mark.blender
def test_real_old_scene_without_tags_uses_collection_path(tmp_path):
    """Ältere scene.blend ohne 'flugwerk_layer': Collection-Pfad, '.001' nur wenn nötig weg."""
    from flugwerk.blender import find_blender, run_worker

    script = tmp_path / "alt.py"
    script.write_text(
        f"""import json, sys
sys.path.insert(0, r"{render.WORKER.parent}")
import bpy
import render
bpy.ops.wm.read_factory_settings(use_empty=True)
layers = bpy.data.collections.new("Layers")
bpy.context.scene.collection.children.link(layers)
haus = bpy.data.collections.new("Haus")
layers.children.link(haus)
beton = bpy.data.collections.new("Beton.001")
haus.children.link(beton)
obj = bpy.data.objects.new("Wand", bpy.data.meshes.new("Wand"))
beton.objects.link(obj)
# Mischfall: Rhino-Ebene heißt wirklich "Haus.001", Blender hat nur "Glas" umbenannt.
haus2 = bpy.data.collections.new("Haus.001")
layers.children.link(haus2)
glas = bpy.data.collections.new("Glas.001")
haus2.children.link(glas)
scheibe = bpy.data.objects.new("Scheibe", bpy.data.meshes.new("Scheibe"))
glas.objects.link(scheibe)
result = {{
    "misch": render.layer_of(scheibe, {{"Haus.001::Glas": "glas", "Haus::Glas": "glas"}}),
    "echt": render.layer_of(obj, {{"Haus::Beton.001": "beton"}}),
    "endung": render.layer_of(obj, {{"Haus::Beton": "beton"}}),
    "keins": render.layer_of(obj, {{}}),
    # Gleichstand, beide Glas: dann eben Glas (statt weiß)
    "gleich": render.layer_of(scheibe, {{"Haus.001::Glas": "glas", "Haus::Glas.001": "glas"}}),
    # Gleichstand, verschiedene Gruppen: weiß (Rohpfad)
    "uneins": render.layer_of(scheibe, {{"Haus.001::Glas": "glas", "Haus::Glas.001": "holz"}}),
}}
import time
names = [f"E{{i}}" for i in range(20)]
start = time.perf_counter()
for _ in range(100):
    render.match_collection_path(names, {{"A::B": "glas"}})
result["tief_s"] = time.perf_counter() - start
print("FLUGWERK_RESULT " + json.dumps({{"ok": True, **result}}))
""",
        encoding="utf-8",
    )
    result = run_worker(find_blender(), script, [], timeout_s=120)
    assert result["echt"] == "Haus::Beton.001"  # echte Rhino-Ebene mit Punkt im Namen
    assert result["endung"] == "Haus::Beton"  # Blender-Endung entfernt, weil es so passt
    assert result["keins"] == "Haus::Beton.001"
    assert result["misch"] == "Haus.001::Glas"  # Endung nur dort weg, wo sie Blenders ist
    assert result["gleich"] == "Haus.001::Glas"  # erster alphabetisch, beide Glas
    assert result["uneins"] == "Haus.001::Glas.001"
    assert result["tief_s"] < 1.0  # 100 Objekte mit 20 Ebenen: früher Minuten
