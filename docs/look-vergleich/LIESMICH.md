# Look-Vergleich (20.12.2026)

| Datei | Was |
|---|---|
| `1-vorher-luft.jpg` | Bild 126 aus `jobs/20261220-092034_testwelt/video.mp4` (Weißmodell, Eevee) |
| `2-nachher-luft.jpg` | gleiche Szene, gleiche Kamera, Prototyp-Look (Cycles, 40 Samples) |
| `3-nachher-augenhoehe.jpg` | Augenhöhe vor dem Eingang, 24 mm, waagrecht mit `shift_y` (Cycles, 48 Samples) |
| `look_prototyp.py.txt` | Skript mit allen Werten, nur zum Nachlesen |

Gemessene Helligkeit (0–255):
| Bild | dunkelstes 1 % | hellstes 1 % | Streuung |
|---|---|---|---|
| vorher Luft | 152 | 218 | 16 |
| nachher Luft | 14 | 226 | 55 |
| nachher Augenhöhe | 1 | 232 | 71 |

## Was am Prototyp noch nicht gut ist
- Blätter sind aus der Nähe als Rauten zu erkennen: kleiner, mehr, leicht gebogen, oder nahe Bäume feiner als ferne.
- Blühende Büsche sind noch Klumpen.
- Wiese ist glatt: in Kameranähe fehlen Grashalme.
- Schatten unter dem Vordach sind sehr dunkel: etwas aufhellen.
- Nur Standbilder geprüft. Ob Blätter oder Denoiser im Video flimmern, ist offen (T-053).
