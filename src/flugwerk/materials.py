"""Materialien nach Rhino-Ebenennamen (T-024).

Standard bleibt das Weißmodell (E-009). Wer den Look "materials" wählt, bekommt einfache
Materialien je nach Ebenenname: Eine Ebene "Verglasung" wird gläsern, "Holzfassade" holzfarben.
Was nicht erkannt wird, bleibt weiß.

Beispiel:
    category_for_layer("Haus::Fenster")         -> "glas"
    category_for_layer("Baeume::Baum_Stamm")    -> "holz"   (Stamm ist genauer als Baum)
    category_for_layer("Seepark::Wege")         -> "stein"
    category_for_layer("Sonstiges")             -> None     (bleibt weiß)

Wie verglichen wird:
- Kleinbuchstaben, Umlaute werden ersetzt (ä -> ae, ö -> oe, ü -> ue, ß -> ss).
- Jede Ebene im Pfad wird in Wörter zerlegt ("Baum_Stamm 2" -> "baum", "stamm", "2").
- Die unterste Ebene zählt zuerst ("Haus::Glas" -> erst "Glas", dann "Haus").
- Innerhalb einer Ebene gewinnt der Eintrag, der in CATEGORIES weiter oben steht (Rang).
  Eine Gruppe kann mehrere Einträge haben (Beton: stark, normal, schwach).
- Muster: "see" = genau dieses Wort, "glas*" = Wort beginnt so, "*glas" = Wort endet so,
  "*pflanz*" = steckt irgendwo im Wort. ("see" darf nicht in "Seepark" passen und "gras" nicht
  in "Grasshopper", darum dort nur das ganze Wort.)

Dieses Modul importiert kein bpy. Das Aussehen der Gruppen (Farbe, Glanz) legt der
Blender-Worker fest (blender_worker/render.py, MATERIAL_LOOKS).
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

MATERIALS_JSON = "materials.json"
FORMAT_VERSION = 1

# (Gruppe, Anzeige-Name, Muster). Reihenfolge = Vorrang bei mehreren Treffern in einer Ebene.
CATEGORIES: list[tuple[str, str, list[str]]] = [
    (
        "glas",
        "Glas",
        ["glas*", "*glas", "glass*", "verglasung*", "fenster", "window*", "scheibe*"],
    ),
    (
        "wasser",
        "Wasser",
        ["wasser*", "*wasser", "water*", "see", "teich*", "pool*", "becken*"],
    ),
    # Eine Gruppe darf mehrmals vorkommen, mit verschieden starken Mustern:
    # "Stahlbeton(wand)" ist Beton (vor Metall), "Betonstahl" ist Bewehrung, also Metall.
    ("beton", "Beton", ["*stahlbeton*"]),
    (
        "metall",
        "Metall",
        [
            "metall*",
            "*metall",
            "metal*",
            "stahl*",
            "*stahl",
            "steel*",
            "alu*",
            "blech*",
            "bronze*",
            "kupfer*",
            "copper*",
            "zink*",
            "gelaender*",
            "rahmen*",
            "*rahmen",
        ],
    ),  # fmt: skip
    ("beton", "Beton", ["*beton*", "concrete*"]),
    (
        "holz",
        "Holz",
        [
            "holz*",
            "*holz",
            "wood*",
            "timber*",
            "parkett*",
            "lamelle*",
            "stamm*",
            "*stamm",
            "trunk*",
            "steg*",
        ],
    ),  # fmt: skip
    (
        "vegetation",
        "Vegetation",
        [
            # Nicht "baum*": sonst würde die "Baumasse" (Gebäudevolumen) grün.
            "baum",
            "*baum",
            "baeum*",
            "baumkrone*",
            "baumgruppe*",
            "baumreihe*",
            "baumbestand*",
            "tree*",
            "krone*",
            "laub",  # nicht "laub*": "Laubengang" ist ein Gebäudeteil
            "laubwerk*",
            "gruen*",
            "*pflanz*",
            "hecke*",
            "*hecke",  # Laubhecke, Buchenhecke
            "rasen*",
            "gras",
            "*gras",
            "grass",
            "grasses",
            "graeser*",
            "busch*",
            "strauch*",
            "*straeucher",
            "blatt*",
            "blaetter*",
            "vegetation*",
            "plant*",
            "bluete*",
            "blume*",
            "wiese*",
        ],
    ),  # fmt: skip
    (
        "asphalt",
        "Asphalt",
        ["asphalt*", "strasse*", "*strasse", "street*", "road*", "fahrbahn*", "parkplatz*"],
    ),
    (
        "stein",
        "Stein / Pflaster",
        [
            "stein*",
            "*stein",
            "stone*",
            "pflaster*",
            "granit*",
            "marmor*",
            "ziegel*",
            "brick*",
            "klinker*",
            "weg",
            "wege",
            "*weg",
            "gehweg*",
        ],
    ),  # fmt: skip
    # Leuchten (T-050): leuchten im realistischen Look. Nur das ganze Wort "licht", damit
    # "Lichthof" oder "Lichtband" (ein Fenster) nicht leuchten.
    (
        "licht",
        "Leuchte",
        ["licht", "lampe*", "*lampe", "leuchte*", "*leuchte", "light", "lights", "lamp", "lamps"],
    ),
    # Bauteile, die meist aus Beton sind, aber nur, wenn kein Material genannt ist:
    # "Sockel_Holz" ist Holz.
    ("beton", "Beton", ["sockel*", "fundament*"]),
]

CATEGORY_NAMES = list(dict.fromkeys(name for name, _label, _patterns in CATEGORIES))

_UMLAUTE = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


def words(layer_name: str) -> list[str]:
    """'Bäume_Stamm 2' -> ['baeume', 'stamm', '2'], 'Baum01' -> ['baum', '01']"""
    # NFC: "ä" kann als ein Zeichen oder als "a" + Pünktchen gespeichert sein (z. B. von macOS).
    text = unicodedata.normalize("NFC", layer_name).lower().translate(_UMLAUTE)
    return re.findall(r"[a-z]+|[0-9]+", text)  # Buchstaben und Ziffern sind eigene Wörter


def pattern_matches(pattern: str, word: str) -> bool:
    core = pattern.strip("*")
    if pattern.startswith("*") and pattern.endswith("*"):
        return core in word
    if pattern.endswith("*"):
        return word.startswith(core)
    if pattern.startswith("*"):
        return word.endswith(core)
    return word == core


def category_for_layer(path: str) -> str | None:
    """Materialgruppe für einen vollen Rhino-Ebenenpfad ("Haus::Fenster") oder None (weiß)."""
    for layer_name in reversed(path.split("::")):  # unterste Ebene zuerst
        layer_words = words(layer_name)
        for name, _label, patterns in CATEGORIES:
            if any(pattern_matches(p, w) for p in patterns for w in layer_words):
                return name
    return None


def write_materials_json(job_dir: Path) -> dict:
    """Schreibt job_dir/materials.json: welche Ebene aus layers.json welche Gruppe bekommt.

    Der Blender-Worker liest diese Datei im Look "materials". Ebenen ohne Treffer fehlen
    in der Liste und bleiben weiß.
    """
    source = job_dir / "layers.json"
    try:
        layers = json.loads(source.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{source} is not valid JSON ({exc}). Prepare the model again.") from exc
    entries = layers.get("layers") if isinstance(layers, dict) else None
    if not isinstance(entries, list):
        raise ValueError(f"{source}: 'layers' is missing or not a list. Prepare the model again.")
    for number, layer in enumerate(entries, start=1):
        if not isinstance(layer, dict) or not isinstance(layer.get("path"), str):
            raise ValueError(
                f"{source}: entry {number} has no layer path ('path'). Prepare the model again."
            )
    mapping = {}
    for layer in entries:
        category = category_for_layer(layer["path"])
        if category is not None:
            mapping[layer["path"]] = category
    data = {"format": FORMAT_VERSION, "layers": mapping}
    target = job_dir / MATERIALS_JSON
    # Erst den alten Eintrag löschen, dann neu anlegen: Wäre materials.json eine Verknüpfung
    # auf eine andere Datei, würde write_text sonst durch sie hindurch schreiben.
    target.unlink(missing_ok=True)
    with open(target, "x", encoding="utf-8") as f:  # "x": nur neu anlegen, nie überschreiben
        json.dump(data, f, ensure_ascii=False, indent=2)
    return data


def markdown_table() -> str:
    """Die Zuordnungstabelle für docs/MATERIALIEN.md (ein Test prüft, dass sie dort steht)."""
    lines = ["| Rank | Group | Pattern in the layer name |", "|---|---|---|"]
    for rank, (_name, label, patterns) in enumerate(CATEGORIES, start=1):
        lines.append(f"| {rank} | {label} | {', '.join(f'`{p}`' for p in patterns)} |")
    return "\n".join(lines)
