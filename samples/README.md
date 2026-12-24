# samples

Testmodelle (nur Kopien, nie Originale).
Hier nur Dateien ablegen, die selbst gemacht sind oder deren Lizenz es erlaubt (siehe docs/LIZENZEN.md).

| Datei | Herkunft | Inhalt |
|---|---|---|
| `beispiel.3dm` | selbst modelliert | Haus + Kugel, Meter, mit Render-Meshes |
| `test_mm.3dm` | erzeugt mit `blender_worker/make_test_models.py` | Millimeter, Unterebene, Block, versteckte Ebene, Objekt ohne Render-Mesh |
| `test_leer.3dm` | erzeugt (wie oben) | leere Datei |
| `test_ohne_rendermesh.3dm` | erzeugt (wie oben) | nur ein Körper ohne Render-Mesh („Klein speichern“) |
| `test_nur_versteckt.3dm` | erzeugt (wie oben) | Netze nur ausgeblendet bzw. auf ausgeschalteter Ebene |
| `test_block_ohne_rendermesh.3dm` | erzeugt (wie oben) | eingefügter (verschachtelter) Block, Körper ohne Render-Mesh |
| `test_bloecke_weit.3dm` | erzeugt (wie oben) | Blöcke, deren Inhalt in Landeskoordinaten gezeichnet ist, gedreht und verschachtelt, Millimeter (T-026) |
| `seepark.3dm` | selbst modelliert, gebaut mit Codex | Museum am See, 152 x 120 m, 27 Ebenen, 158.174 Dreiecke, Meter. Testobjekt für echte Modelle (E-020); verschoben auch für Landeskoordinaten (T-026) |
| `test_bloecke_material.3dm` | erzeugt (wie oben) | Block auf zwei Ebenen (Holz, Glas) und Block im Block, für den Look `materials` (T-024) |
| `Seepark_Atelier.3dm` | selbst modelliert, gebaut mit Codex | Seepark, überarbeitet: 31 Ebenen (neu: Leuchten, Seecafe, Ufer, Hofgarten), 60 Rhino-Materialien, 152 x 120 m, Meter. Aktuelles Testobjekt für Look und Flüge |

Neu erzeugen (braucht Blender mit dem Add-on import_3dm):
```
blender -b --factory-startup --python blender_worker/make_test_models.py -- --out-dir samples
```
