# Materials by layer name

The default is the **white model**. If you want colour, choose the look `materials`:

```
uv run python -m flugwerk.render jobs/<job> --mode preview --look materials
```

Flugwerk then looks at the **names of the Rhino layers**. A recognised name gives the layer a
simple material; everything else stays white.
Example: the layer `Haus::Verglasung` becomes glass, `Bäume::Baum_Stamm` wood, `Bäume::Krone`
vegetation, `Haus::Wand` stays white. (The words in the table are German or English layer-name
patterns, because Rhino models often use German names; the group names are shown as they are in
the code.)

## How names are compared
- Upper/lower case does not matter, umlauts are replaced (`Gräser` becomes `graeser`, `Straße`
  becomes `strasse`).
- Every layer name is split into words (`Baum_Stamm 2` → `baum`, `stamm`, `2`).
- The **lowest** layer counts first: `Holzhaus::Fenster` becomes glass, not wood.
- If several groups fit one layer, the one **higher up** in the table wins: `Baum_Stamm` becomes
  wood, not vegetation.
- Patterns: `see` means exactly this word, `glas*` means the word starts like this, `*glas` means
  it ends like this, `*pflanz*` means it occurs anywhere in the word.
  This is why `Seepark` does not become water, `Grasshopper` not grass, `Baumasse` not tree and
  `Laubengang` not foliage.
- `Stahlbeton` (reinforced concrete) becomes concrete, but `Betonstahl` (reinforcement) becomes
  metal: Stahlbeton has rank 3, metal rank 4.
- `Sockel` (plinth) and `Fundament` (foundation) only become concrete if no material is named:
  `Sockel_Holz` becomes wood.
- Digits are words of their own: `Baum01` is read like `Baum 01`.
- **Blocks** get the material of the layer of their **insertion**, as in the triangle mesh.

## Mapping table
(Rank = precedence within a layer; a group can have several rows. The table is generated from
`src/flugwerk/materials.py`; a test checks that both are the same.)

| Rank | Group | Pattern in the layer name |
|---|---|---|
| 1 | Glas | `glas*`, `*glas`, `glass*`, `verglasung*`, `fenster`, `window*`, `scheibe*` |
| 2 | Wasser | `wasser*`, `*wasser`, `water*`, `see`, `teich*`, `pool*`, `becken*` |
| 3 | Beton | `*stahlbeton*` |
| 4 | Metall | `metall*`, `*metall`, `metal*`, `stahl*`, `*stahl`, `steel*`, `alu*`, `blech*`, `bronze*`, `kupfer*`, `copper*`, `zink*`, `gelaender*`, `rahmen*`, `*rahmen` |
| 5 | Beton | `*beton*`, `concrete*` |
| 6 | Holz | `holz*`, `*holz`, `wood*`, `timber*`, `parkett*`, `lamelle*`, `stamm*`, `*stamm`, `trunk*`, `steg*` |
| 7 | Vegetation | `baum`, `*baum`, `baeum*`, `baumkrone*`, `baumgruppe*`, `baumreihe*`, `baumbestand*`, `tree*`, `krone*`, `laub`, `laubwerk*`, `gruen*`, `*pflanz*`, `hecke*`, `*hecke`, `rasen*`, `gras`, `*gras`, `grass`, `grasses`, `graeser*`, `busch*`, `strauch*`, `*straeucher`, `blatt*`, `blaetter*`, `vegetation*`, `plant*`, `bluete*`, `blume*`, `wiese*` |
| 8 | Asphalt | `asphalt*`, `strasse*`, `*strasse`, `street*`, `road*`, `fahrbahn*`, `parkplatz*` |
| 9 | Stein / Pflaster | `stein*`, `*stein`, `stone*`, `pflaster*`, `granit*`, `marmor*`, `ziegel*`, `brick*`, `klinker*`, `weg`, `wege`, `*weg`, `gehweg*` |
| 10 | Leuchte | `licht`, `lampe*`, `*lampe`, `leuchte*`, `*leuchte`, `light`, `lights`, `lamp`, `lamps` |
| 11 | Beton | `sockel*`, `fundament*` |

## What the groups look like
Simple and calm, without image files: uniform colours with a fitting gloss (`MATERIAL_LOOKS` in
`blender_worker/render.py`). Glass is 75 % transparent and casts only a weak shadow. Metal shines
like metal, water reflects the sky.

## A layer is recognised wrongly or not at all?
The easiest way is to rename the layer in Rhino, e.g. `Fassade` → `Fassade_Holz`.
A new word for everybody belongs in `CATEGORIES` in `src/flugwerk/materials.py`, plus a test case
in `tests/test_materials.py`. Then regenerate this file (see the test `test_doc_table_is_current`).
