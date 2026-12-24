# Look-Plan: vom Weißmodell zum fertigen Film

Stand: 20.12.2026. Die Kürzel T-0xx und E-0xx im Code und in den Dokumenten sind interne Aufgaben- und Entscheidungsnummern.
Vergleichsbilder und Prototyp: `docs/look-vergleich/`.

## Was am letzten Video nicht stimmt
Untersucht: `jobs/20261220-092034_testwelt/video.mp4` (500 Bilder, 1920×1080) und `blender_worker/render.py`.

| Befund | Beleg | Ursache im Code |
|---|---|---|
| **Keine Schatten, alles milchig** | dunkelstes Pixel im Testbild (5 s) = 145 von 255 | Himmel mit Stärke 1,0 hellt alles gleichmäßig auf (`add_sky`), dagegen ist die Sonne (4,5) zu schwach |
| **Farben weggeworfen** | `scene.blend` enthält 37 Rhino-Materialien (Ziegel, Kupferdach, Ahorn, Linde, Wasser …). Im Video ist alles weiß, sogar die Schrift „MUSEUM“ | `apply_white_model_look` ersetzt alle Slots. Auch der Look `materials` startet von Weiß: Dach, Wände, Gelände und Weg bleiben weiß |
| **Glas und Wasser weiß** | Fassade wirkt wie eine geschlossene Wand | gleiche Stelle |
| **Modell schwebt auf Grau** | gerade Geländekante, graue Fläche, verwischter Streifen statt Horizont | `ground_material` blendet erst ab 40 % des Radius über; Boden liegt auf `lo.z`, also unter dem Geländerand |
| **Fassade im Schatten** | Job `20261220-084612`: Flug vom Steg zeigt nur die Schattenseite | `add_sun` hat eine feste Richtung, egal wohin die Kamera schaut |
| **Bäume sind Klumpen** | große flache Flächen | Low-Poly-Kronen werden unverändert gerendert |
| **Kein Film** | eine Einstellung, 20 s Orbit | T-023 offen |

**Wichtig:** Der Pfadplaner ist gut. Gleichmäßiges Tempo, gerader Horizont und Kollisionsprüfung bleiben, wie sie sind. Es fehlt am Bild, nicht am Flug.

## Was der Prototyp zeigt
Gleiche `scene.blend`, Blender 5.2.3, keine fremden Assets. Gerendert mit **Cycles auf der CPU**, nicht mit Eevee.
Die Werte sind also ein Startpunkt und müssen für Eevee nachgestellt werden.

| Baustein | Wert im Prototyp |
|---|---|
| Himmel | `ShaderNodeTexSky`, `MULTIPLE_SCATTERING`, `aerosol_density` 1,3, Background-Stärke 0,1 |
| Sonne | im Himmel (`sun_disc`), Höhe 20–22°, Größe 1,2°, Richtung passend zur Kamera |
| Farbraum | AgX, „Medium High Contrast“, Belichtung +0,5 |
| Rhino-Farben | behalten, auf 0,02–0,72 begrenzt |
| Rauheit | **Achtung: import_3dm liefert bei allen Materialien Roughness 0,0 (spiegelglatt).** Standard 0,75, Dach 0,42, Holz 0,55, Metall 0,30–0,35, Glas/Wasser unter 0,06 |
| Metall | Metallic 0,85 für Bronze, Rahmen, Blech |
| Glas | dünne Scheibe: Transparent + Spiegelung über Fresnel (IOR 1,5) |
| Wasser | fast schwarz (0,012 / 0,05 / 0,055), Roughness 0,04, kleine Wellen über Bump 0,06 |
| Leben in Flächen | Noise in Weltkoordinaten: Helligkeit ±12 %, Pflanzen ±35 % |
| Laub | auf jede Krone Blättchen gestreut (55 je m², 17 cm), 35 % Licht durchscheinend |
| Umland | Wiese schließt an den **Geländerand** an und geht bis zum Horizont, dazu Bäume ab 130 m |
| Dunst | Pflanzen und Wiese gehen zwischen 90 und 1100 m in die Horizontfarbe über |
| Kamera | Augenhöhe, waagrecht, `shift_y` 0,12 statt Kippen |

## Wo KI wirklich hilft – und wo nicht
| Einsatz | Urteil |
|---|---|
| **Regie:** KI wählt aus `analyze_model` Motive und schreibt den Film-Plan | ja, T-055 |
| **Bildkritik:** KI sieht 1 Standbild je Einstellung, füllt die Bewertung aus, ändert nur erlaubte Regler, höchstens 3 Runden | ja, **größter Hebel**, T-056 |
| **Materialien zuordnen:** KI ordnet unklare Ebenennamen einer Materialgruppe zu, Ergebnis wird gespeichert | ja, in T-050 vorbereiten |
| **KI-Video über das fertige Rendering** | nur Versuch, T-059. Solche Modelle können Fenster, Stützen und Proportionen verändern. Für Schulabgaben muss die Geometrie stimmen |

Grundsatz bleibt (E-005, E-006): Die KI entscheidet, **was** gut aussieht, der Kern rechnet und prüft.

### Bewertungsbogen für die Bildkritik (T-056)
Je 0–2 Punkte, Ziel mindestens 10 von 12 und kein Punkt mit 0:
1. Hauptmotiv sofort erkennbar, nichts davor
2. Licht: helle und dunkle Seite, klare Schatten
3. Tiefe: Vorder-, Mittel- und Hintergrund
4. Materialien glaubwürdig (Glas ist Glas, nichts versehentlich weiß)
5. Rand und Horizont sauber, nichts schwebt
6. Linien: Senkrechte senkrecht, Ausschnitt ruhig

Erlaubte Regler: Sonnenrichtung, Sonnenhöhe, Belichtung (±1), Brennweite, Startrichtung, Abstand, `shift_y`.
Nicht erlaubt: Geometrie ändern, Prüfungen abschalten, Grenzwerte umgehen.

## Qualitätsstufen
| Stufe | Wofür | Technik |
|---|---|---|
| `preview` | 1 Standbild je Einstellung + Kontaktbogen | Eevee, klein |
| `standard` | schnelles Video | Eevee mit Raytracing, 1080p |
| `final` | Abgabe, Demo | Cycles auf der GPU mit Denoiser, 1080p, als Einzelbilder, fortsetzbar |

**Gemessen auf dem Entwicklungsrechner (RTX 5060 Laptop, 8 GB), Seepark_Atelier, Look realistic, 1920×1080 (T-053):**

| Stufe | Einstellung | je Bild | 45 s = 1125 Bilder | MP4 (45 s) |
|---|---|---|---|---|
| `draft` (T-060) | Eevee, 10 Samples, 1280×720, ohne Raytracing und Bewegungsunschärfe | 1,2 s | ca. 21 Minuten | CRF mittel, klein |
| `standard` | Eevee, 48 Samples, Raytracing, Bewegungsunschärfe (T-060) | 3,1–4,7 s (Café am meisten) | ca. 1 Stunde | CRF 20, ca. 90 MB |
| `final` | Cycles OptiX, 64 Samples, adaptiv 0,03, OpenImageDenoise | 6,8 s | ca. 2 Stunden 10 Minuten | CRF 17, ca. 140 MB |

**T-060 (Bewegung, Horizont, Glas):** Bewegungsunschärfe in `standard` und `final` mit Verschluss 0,25 (90°); vor jedem Schnitt hält die Kamera die letzte Pose, damit am Schnitt kein Streifen entsteht (`docs/look-vergleich/7-…`). Himmel knapp über dem Horizont hat die Dunstfarbe der Wiese: größter Zeilensprung in den obersten 60 Zeilen von 13 auf 1 (von 255; `6-…`; Test `test_seepark_elevated_view_has_no_hard_horizon_strip`). Eevee-Pixelfilter 2,0 px und Dämpfung heller Einzelpixel: Flimmern am Seecafé (Standardstufe, Bilder 520–550) 0,29, Grenze 0,5. Glas dunkler (Tönung 0,45/0,56/0,56) und mit mehr Spiegelung (Brechzahl 2,2).

Dazu kommen einmalig etwa 30 s für Blender-Start, Szene und Look, und das Zusammensetzen der MP4.
Getestet wurden auch 128 Samples (10,3 s je Bild): Das Bild weicht im Mittel um 0,9 von 255 ab, und das Flimmern ist gleich (Messung unten). Darum gilt 64.
Einzelbilder brauchen etwa 3 MB je Bild, also rund 3,5 GB für 45 s. Nach der fertigen MP4 löscht Flugwerk sie wieder.

**Flimmern (30 Bilder am Stück, Orbit um das Dach):** Gemessen wird, wie stark jedes Bild vom Mittel seiner beiden Nachbarn abweicht. Gleichmäßige Bewegung fällt dabei fast heraus, springendes Rauschen nicht.
- In beiden Stufen steigt der Wert gleichmäßig mit der Kamerageschwindigkeit, ohne Ausreißer.
- Auf ruhigen Flächen (Himmel, Wiese, Dächer) liegt der Wert bei 0,47–0,48 von 255, Helligkeitssprünge des ganzen Bildes höchstens bei 0,05.
- Sichtbares Flimmern: keins. Die Unterschiede sitzen an bewegten Kanten und Blättern.
- Gegen Flimmern in Cycles hilft ein fester Rausch-Seed: Das Restrauschen springt dann nicht von Bild zu Bild.
- Der automatische Flimmer-Test für jedes Video kommt mit T-054.
