# Architektur

## Überblick
```
 Mensch / Claude / ChatGPT
          │  Befehl (CLI)  oder  MCP-Werkzeug  oder  Rhino-Knopf
          ▼
 ┌──────────────────────── src/flugwerk  (Kern, OHNE bpy) ────────────────────────┐
 │ schema    Flugplan prüfen                                                       │
 │ analysis  Modell auswerten: Größe, Ebenen, mögliche Blickziele                  │
 │ shots     Flugarten → Kontrollpunkte (orbit, approach, rise)                    │
 │ path      glatte Kurve, Tempo, Blickrichtung, Horizont                          │
 │ checks    Abstand, Sichtbarkeit, Drehtempo + Auto-Korrektur (auf mesh.npz)      │
 │ jobs      Auftragsordner anlegen, Zwischenergebnisse speichern                  │
 │ blender   Blender finden und Worker starten                                     │
 │ contact_sheet  9 Bilder → 1 Kontaktbogen                                        │
 │ cli / mcp_server   die Anschlüsse                                               │
 └───────────────┬──────────────────────────────────────────────▲─────────────────┘
                 │ startet  blender -b --python worker.py -- ...│ FLUGWERK_RESULT {json}
                 ▼                                              │
 ┌──────────── blender_worker/  (GPL, MIT bpy) ─────────────────┴──┐
 │ smoke_test.py     Testbild (Doctor)                              │
 │ prepare_scene.py  .3dm → scene.blend + mesh.npz + layers.json    │
 │ render.py         scene.blend + path.json → Bilder / MP4         │
 └──────────────────────────────────────────────────────────────────┘
```

## Ablauf eines Auftrags
1. `prepare` – Worker lädt das .3dm, rechnet auf Meter um, speichert `scene.blend`, `mesh.npz`, `layers.json`.
2. `analyze` – Kern liest `layers.json`: Bounding Boxes, Mittelpunkte, Größen → mögliche Ziele.
3. `plan` – Flugplan prüfen → Kontrollpunkte je Szene → glatte Kurve → Prüfungen auf `mesh.npz` → Korrektur → `path.json` + `warnings.json`.
4. `preview` – Worker rendert 9 Bilder aus `path.json` → Kern baut `preview_sheet.png`.
5. `render` – Worker rendert das Video Bild für Bild nach `frames_<stufe>/`, dann `video.mp4` (T-053). Nach einem Abbruch geht es beim ersten fehlenden Bild weiter.

Jeder Schritt liest und schreibt nur Dateien im Auftragsordner. Schlägt ein Schritt fehl, kann man genau dort neu starten.

## Auftragsordner `jobs/<JJJJMMTT-HHMMSS>_<name>/`
| Datei | Von | Inhalt |
|---|---|---|
| `input.3dm` | Kern | Kopie der Eingabe (Original bleibt unberührt) |
| `scene.blend` | prepare | geladene Szene in Metern |
| `mesh.npz` | prepare | Dreiecksnetz für Prüfungen |
| `layers.json` | prepare | Ebenen mit Bounding Box und Dreiecksanzahl |
| `plan.json` | KI/CLI | der Flugplan |
| `path.json` | plan | Kamera je Bild |
| `warnings.json` | plan | Warnungen/Korrekturen, verständlich formuliert |
| `preview/frame_01..09.png`, `preview_sheet.png` | preview | Vorschau |
| `frames_standard/`, `frames_final/` | render | Einzelbilder `frame_0001.png …` und `frames.json` (Fingerabdruck), nur bis die MP4 fertig ist (T-053) |
| `video.mp4` | render | Ergebnis |
| `probe_standard.mp4`, `probe_final.mp4` | render | Probe aus einem Bildbereich (`--frames 1-30`), z. B. zum Prüfen auf Flimmern |
| `log_prepare.txt`, `log_preview.txt`, `log_video.txt` | je Schritt | Protokoll inkl. Blender-Ausgabe |

## Dateiformate
**mesh.npz**
- `vertices`: float32, Form (N, 3), Meter, Z oben
- `faces`: int32, Form (M, 3), Indizes in `vertices`
- `face_layer`: int32, Form (M,), Index in `layers.json["layers"]`

**layers.json**
```json
{
  "format": 1,
  "source_unit": "Millimeters",
  "scale_to_m": 0.001,
  "bbox": {"min": [0, 0, 0], "max": [12.0, 4.0, 3.2]},
  "local_origin_m": [0, 0, 0],
  "layers": [
    {"name": "Dach", "path": "Bushaltestelle::Dach", "triangles": 1840,
     "bbox": {"min": [0, 0, 2.6], "max": [12.0, 4.0, 3.2]}}
  ]
}
```
Regeln (so baut es `prepare_scene.py`, T-001):
- `layers` enthält nur Ebenen **mit** Dreiecken, in der Reihenfolge der Rhino-Ebenentabelle. `face_layer` zeigt auf diese Liste.
- `name` = Ebenenname, `path` = voller Rhino-Pfad mit `::` (eindeutig, auch wenn zwei Unterebenen gleich heißen).
- Ausgeblendete Objekte und ausgeschaltete Ebenen fehlen. Kurven, Texte, Bemaßungen, Punkte fehlen ebenfalls.
- Blöcke: Jede Einfügung zählt mit ihren Dreiecken zur Ebene der **Einfügung**.
- Alle Koordinaten schon in Metern (`scale_to_m` ist nur zur Info), Bounding Boxes auf 0,1 mm gerundet.
- **Lokaler Nullpunkt (T-026):** Liegt das Modell auf einer Achse weiter als 10 km vom Ursprung (Landeskoordinaten), verschiebt `prepare_scene.py` es vor dem Import mit rhino3dm (doppelt genau) so, dass der Nullpunkt in der Mitte des Modells liegt (auf 100 m gerundet). Blöcke zählen mit ihrem Inhalt (auch gedreht und verschachtelt). Liegt der Inhalt einer Block-Definition selbst weit draußen, wird er zum Ursprung der Definition geholt und jede Einfügung gleicht das aus. Die Zwischenkopie liegt in einem neuen Ordner `_lokal_*` im Auftrag und wird danach gelöscht. `local_origin_m` sagt, wo dieser Nullpunkt in Rhino-Koordinaten liegt (Meter). `mesh.npz`, `scene.blend` und `path.json` sind lokal: Rhino-Punkt = lokaler Punkt + `local_origin_m`. Fehlt der Eintrag (ältere Dateien), gilt `[0, 0, 0]`. Grund: Blender rechnet mit float32, bei y = 5.400.000 m wäre das nur auf 0,5 m genau.
- Prüfen lässt sich das Format mit `flugwerk.prepare.check_mesh_and_layers(mesh.npz, layers.json)`.

**path.json**
```json
{
  "format": 1, "fps": 25, "frames": 500,
  "focal_length_mm": 28,
  "camera": [{"frame": 1, "location": [x, y, z], "look_at": [x, y, z]}]
}
```
Roll ist immer 0 (Up = Welt-Z); deshalb reichen Position und Blickpunkt.
Optional (T-055): `shift_y` für den ganzen Pfad (Objektiv nach oben verschoben, Augenhöhe
waagrecht) sowie je Eintrag `lens` (Brennweite in mm) und `shift_y`, wenn sie sich im Film
ändern (z. B. Detail mit 70 mm). Der Worker setzt dann für jedes Bild einen Keyframe.
Regeln (so prüft es `flugwerk.render.check_path`, T-013):
- `format` = 1, `fps` und `frames` ganze Zahlen (`frames` ≥ 2), `focal_length_mm` und `lens` zwischen 5 und 300 (die Qualitätsregeln 24–35 mm, Detail 50–85 mm prüft der Pfadplaner), `shift_y` zwischen −0,5 und 0,5.
- Genau **ein Eintrag pro Bild**, `frame` = 1, 2, 3 … ohne Lücke. Der Worker glättet nichts mehr, er setzt jedes Bild genau so.
- Bei einem Schnitt nennt `cuts` optional die erste Bildnummer der folgenden Szene. Die
  Abstandsmessung und das Drehtempo überspringen den Sprung an diesen Bildgrenzen.
- `location` ≠ `look_at`, und nicht genau senkrecht nach oben/unten blicken (sonst ist „oben im Bild“ unbestimmt).

**Rendern (T-013)** – `flugwerk.render.render_job(auftrag, "preview" | "video")`
- `preview`: 9 Bilder 640×360 nach `preview/frame_01.png … frame_09.png`, gleichmäßig über den Flug verteilt (erstes und letztes Bild immer dabei, `preview_frames()`).
- `video` (T-053): alle Bilder 1920×1080 einzeln als PNG nach `frames_<stufe>/frame_0001.png …`, danach setzt Blenders eingebautes FFmpeg sie zu `video.mp4` zusammen (H.264; Stufe standard „HIGH“, final „wahrnehmbar verlustfrei“ als Master für den Schnitt). Vor dem Löschen der Einzelbilder prüft sie der Bild-TÜV (T-054). Jedes Bild entsteht erst als `*.part.png` und wird danach umbenannt; ein halbes Bild nach einem Abbruch zählt nie als fertig.
  - **Fortsetzen:** Schon fertige Bilder werden übersprungen. `frames.json` hält fest, wozu sie gehören (Prüfsummen von `path.json`, `look.json`, Worker-Code, dazu Look und Stufe). Passt etwas nicht mehr, wird der Ordner geleert, damit nie alte und neue Bilder gemischt werden. Nach der fertigen MP4 kommen die Einzelbilder weg (mehrere GB).
  - **Stufen:** `standard` = Eevee wie die Vorschau. `final` = Cycles auf der Grafikkarte (OptiX, sonst CUDA/HIP, sonst CPU) mit OpenImageDenoise, adaptivem Sampling, festem Rausch-Seed gegen Flimmern und „persistent data“ (Szene bleibt zwischen den Bildern im Grafikspeicher). Zeiten in `docs/LOOK-PLAN.md`.
  - **Probe:** `frame_range=(1, 30)` rendert nur diesen Bereich nach `probe_<stufe>.mp4`; die Bilder bleiben liegen und zählen später für das ganze Video mit.
  - Befehl: `flugwerk video AUFTRAG [--stage standard|final] [--frames 1-30]` (meldet alle 30 s, wie viele Bilder fertig sind). Bei den Flügen `--stage final`. Über MCP: `output.quality` im Flugplan.
- Look (E-009): alle Flächen weiß (Rhino-Materialien nur im Speicher ersetzt, `scene.blend` bleibt unverändert), Himmel als Farbverlauf, Sonne aus Südwest mit weichem Schatten, runde graue Bodenscheibe, die am Rand in den Horizont übergeht.
- Protokolle: `log_preview.txt`, `log_video.txt`. Während ein Schritt läuft, sperrt `.flugwerk.lock` den Ordner (gilt für prepare, preview und video).

**warnings.json** (T-012)
```json
{
  "format": 1, "ok": true, "rounds": 1,
  "corrections": ["Runde 1: angehoben (Höhe 1.7 m -> 14.0 m, Radius 3.6 m)"],
  "notes": ["Drehwinkel von 360° auf 160° verkleinert: ..."],
  "metrics": {"min_distance_m": 3.0, "min_distance_capped": true,
              "visible_fraction": 0.38, "visible_fraction_strict": 0.38, "max_turn_deg_s": 2.9, "max_pitch_deg": 75.0},
  "warnings": [{"code": "verdeckt", "message": "Das Ziel 'Brunnen' ist nur in 38% ...", "blocking": false}]
}
```
- `ok` = false heißt: abgelehnt, es wird nicht gerendert.
- Codes, die blockieren: `zu_nah` (unter 1,5 m an einer Fläche), `im_koerper` (Kamera in einem geschlossenen Körper), `unsichtbar` (Ziel in keinem Bild zu sehen).
- `visible_fraction_strict`: Sichtbarkeit, wenn auch Teile direkt auf dem Ziel (Fenster, Platten bis 30 cm davor) als Hindernis zählen.
- Codes, die nur warnen: `verdeckt` (Ziel in unter 70 % der Bilder frei), `sicht_unsicher` (nur frei, wenn die Teile direkt davor zum Ziel gehören), `angeschnitten` (Ziel ragt über den Bildrand), `zu_schnell` (über 20 °/s), `drehen_unruhig` (über 8 °/s, T-054), `augenhoehe_schnell` (auf Augenhöhe schneller als 1,2 m/s, T-054), `zu_steil` (Blick steiler als 80°).
- Bild-TÜV (T-054, `image_check.py`): nach jeder Vorschau und jedem Video kommt ein Abschnitt `"image"` dazu (`source` preview/video/probe, `frames`, `ok`, `shadow_level_median`, `burnt_share_max`, beim Video auch `flicker_ratio_max`, `brightness_jump_max`) und je Fund eine Warnung: `flau` (dunkelstes 1 % heller als 45), `ausgebrannt` (über 1 % der Pixel über 250), `flimmern` (Wert über 0,5), `helligkeit_springt`. Alle nur Warnungen; ältere Bild-Warnungen werden beim nächsten Prüfen ersetzt.
- `min_distance_m` wird nur bis 3 m genau gemessen; `min_distance_capped: true` heißt „3 m oder mehr“.

## Pfadplaner (T-010 bis T-012)
| Modul | Aufgabe |
|---|---|
| `ambience.py` | `write_ambience(auftrag, mood)` berechnet die Naturgeräusche zum Flug (`ambience.wav`), `render.py` gibt sie dem Worker als `--audio`. |
| `analysis.py` | `load_model(auftrag)` lädt mesh.npz + layers.json; `find_target(model, ziel)` findet die Ziel-Ebene (Name oder Pfad, Groß/klein egal, mit Unterebenen). Ohne Ziel: ganzes Modell ohne großen flachen Boden. |
| `camera.py` | Bildwinkel (Sensor 36 mm, 16:9, wie im Worker) und Projektion von Punkten ins Bild. |
| `path.py` | Kontrollpunkte → zentripetale Catmull-Rom-Kurve → Abtastung nach Bogenlänge → Tempo (smootherstep-Rampen je 20 %, dazwischen konstant) → Blickpunkt mit Gauß geglättet (σ = 0,5 s). Brennweite 24–35 mm. |
| `shots.py` | Flugart `orbit`: Abstand so, dass das Ziel ~60 % der Bildbreite füllt, nachgeprüft aus 36 Richtungen; Neigung 20°; Drehwinkel wird verkleinert, wenn sonst > 20 °/s. |
| `checks.py` | Mindestabstand (jedes Bild und dazwischen, bis 5 cm genau, Rest vorsichtig geschätzt), Kamera nicht in geschlossenem Körper (Strahlen-Test je Ebene und je geschlossener Hülle über alle Ebenen), Sichtbarkeit (16 Punkte auf der Zieloberfläche, 50 Bilder; Teile ganz in der Ziel-Box bis 30 cm davor zählen zur Oberfläche), Bildausschnitt, Drehtempo, Neigung. Auto-Korrektur bis 3 Runden: nach außen schieben / anheben / steiler / flacher. |
| `image_check.py` | Bild-TÜV (T-054): fertige Bilder mit Pillow/numpy prüfen. Schatten (dunkelstes 1 %), Ausbrennen, Flimmern (Bild i gegen die Mitte von i−1 und i+1, in 8-px-Zellen, im Verhältnis zur Bewegung; Mittel über 1 s), Helligkeitssprünge; harte Schnitte aus `path.json` zählen nicht. `render_job` ruft es nach jedem Video auf, solange die Einzelbilder noch da sind (1125 Bilder etwa 40 s), und nach jeder Vorschau (nur Licht). `check_video()` prüft ein fertiges MP4: Worker `extract_frames.py` holt die Bilder nach `_check_frames/` (danach gelöscht). Befehl: `flugwerk check AUFTRAG`. |
| `contact_sheet.py` | 9 Vorschaubilder → `preview_sheet.png` (3 × 3, Zeitstempel). |
| `jobs.py` | `run_orbit_job()`: der ganze Ablauf für `flugwerk orbit`. |

## Befehl `flugwerk orbit` (T-015, Meilenstein M1)
```
uv run flugwerk orbit modell.3dm [--target EBENE] [--duration 20] [--angle 180] [--focal-length 28]
                                 [--look white|materials] [--preview-only]
```
Legt `jobs/<JJJJMMTT-HHMMSS>_<name>/` an und macht prepare → plan → preview (+ Kontaktbogen) → video.
Bricht vor dem Rendern ab, wenn der Flug abgelehnt wird (Grund in warnings.json).

## MCP-Server (T-030)
`uv run flugwerk-mcp` startet den Server (stdio, E-007, offizielles Python-SDK `mcp`). Die KI-App startet ihn selbst (Einrichtung T-031: `docs/KI-ANSCHLUSS.md`).
| Werkzeug | Was es tut | Dauer |
|---|---|---|
| `find_models(name_hint?)` | sucht `.3dm` auf Desktop, Dokumente, Downloads, OneDrive (ohne Git-Arbeitskopien), neueste zuerst (T-031) | 1–5 s |
| `analyze_model(model_path)` | prepare + Ebenen mit Größe, Lage (`position`: Himmelsrichtung, Mitte oder verteilt) und Oberkante; legt den Auftrag an, gibt `job_id` | 10–60 s |
| `list_shot_types()` | Flugarten (verfügbar: `orbit`, `approach`, `rise`) mit „wofür gut“, Richtungen (`from`), Ziele, Regeln (1–10 Szenen, `smooth`/`cut`), Beispielplan | sofort |
| `plan_flight(job_id, plan)` | Flugplan prüfen (`schema.py`), alle Szenen über `flight.plan_flight` planen, verbinden oder schneiden (T-023) und prüfen; schreibt `plan.json`, `warnings.json` (mit Hinweisen und Korrekturen), bei ok auch `path.json`. Bei Ablehnung wird `path.json` gelöscht, damit kein alter Flug gerendert wird. `camera`: Start (zum Ziel der ersten Szene) und Ende (zum Ziel der letzten) in Worten („im Südwesten, 62 m entfernt“) | 1–30 s |
| `render_preview(job_id)` | 9 Bilder + Kontaktbogen; gibt ihn als JPEG (1280 px breit) an die KI | 10–60 s |
| `render_video(job_id)` | startet das Video in einem eigenen Prozess, antwortet sofort; Stufe aus `output.quality` (`standard`/`final`); Stand in `video_status.json`. Erneut aufgerufen, setzt es beim ersten fehlenden Bild fort | Minuten (final: Stunden) |
| `job_status(job_id?)` | vorbereitet, Plan (ok, Warnungen, Hinweise, Korrekturen), Vorschau, Video (`running` mit `frames_done`/`done`/`error`), nächster Schritt; ohne id: letzte 10 Aufträge | sofort |

- Ein Auftrag = ein vorbereitetes Modell. Ein neuer Plan ersetzt den alten; ältere Vorschau/Videos meldet `job_status` als `outdated`.
- Wird ein Plan abgelehnt, wird `path.json` gelöscht: So kann nichts Altes gerendert werden.
- Noch nicht gebaut (klare Fehlermeldung): mehrere Szenen (T-023), Ziele `object`/`point`. Gültig, aber noch ohne Wirkung (Hinweis in `notes`): `style.preset`, `output.resolution`, `output.quality`.
- Die Server-Anleitung (`INSTRUCTIONS`) erklärt der KI, wie sie beschriebene Wünsche übersetzt: Dinge über Name/Lage/Größe den Ebenen zuordnen, Wirkung → Flugart, mehrere Szenen als shots in einem Plan (T-023), Fehlendes ehrlich sagen, `camera` mit dem Wunsch vergleichen (T-031).
- Himmelsrichtungen: +Y = Norden, +X = Osten (Rhino-Standard).
- Über stdout läuft das Gespräch mit der KI: Nichts darf dorthin schreiben. Blender bekommt deshalb eine leere Eingabe (`stdin=DEVNULL`) und seine Ausgabe wird aufgefangen.

## Rhino-Knopf (T-040)
`rhino/flugwerk_knopf.py` (läuft in Rhino 7/8, IronPython-tauglich) schreibt eine Kopie mit Render-Meshes nach `jobs/_rhino/<Zeit>/<Modell>.3dm` (die Datei des Nutzers und ihr Pfad in Rhino bleiben unverändert) und startet in einem eigenen Konsolenfenster `uv run --directory <Flugwerk> python -m flugwerk.knopf <kopie> [--target EBENE]`. Ziel = Ebene der Auswahl, sonst ganzes Modell; sonst feste Werte (Orbit 20 s, 180°, Weißmodell). Makro: `rhino-knopf-einrichten.cmd`, Anleitung `docs/RHINO-KNOPF.md`.

## Worker-Protokoll
- Aufruf: `blender -b [--factory-startup] --python-exit-code 1 --python <worker.py> -- <args>`
- Letzte Ergebnis-Zeile auf stdout: `FLUGWERK_RESULT {"ok": true, ...}`
- Bei Fehler: `FLUGWERK_RESULT {"ok": false, "error": "deutsche Meldung"}` und Exit-Code ≠ 0.

## Ordnerstruktur
```
Flugwerk/
├─ src/flugwerk/        Kern (ohne bpy)
├─ blender_worker/      Blender-Skripte (GPL)
├─ tests/               pytest; Blender-Tests mit @pytest.mark.blender
├─ samples/             Testmodelle (Kopien)
├─ jobs/                Ausgaben (nicht im Git)
└─ docs/                Doku, Übergaben
```
