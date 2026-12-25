# Video rules: what a professional architectural film looks like

Status: 20 Dec 2026. Applies to the core, the workers and every AI that plans films with Flugwerk.
Column "Check": **auto** = the core verifies it, **AI** = the AI judges it on the preview image,
**taste** = a matter of taste. "Source: own" means a recommendation of the project, not a measured
standard. These values may be changed after tests.

## 1. Principle
A film is **not one long flight** but several short, calm shots with **one** message each.
Composition first, then light, then material, then details. More samples do not rescue a bad image.

## 2. Camera
| Rule | Limit | Check | Source |
|---|---|---|---|
| Roll | always 0 | auto | Studio Matrx |
| Eye level | 1.5–1.7 m above the ground **under the camera**, constant | auto | Maxon, Studio Matrx |
| Speed at eye level | aim 0.6–1.0 m/s, at most 1.2 m/s (slow walking) | auto | Super Renders, Studio Matrx |
| Turn rate around the target | aim ≤ 5 °/s, warning from 8 °/s. The 20 °/s project limit remain only the hard limit | auto | own |
| Movement per shot | exactly one: forward, sideways, arc or rise | auto | own |
| Vertical lines | at eye level keep the camera level (pitch 0°), shift the image section with `shift_y`, do not tilt | auto | Maxon |
| Focal length | overview 24–35 mm, detail 50–85 mm | auto | Maxon (there for interiors) |
| Easing in/out | ramp of about 1 s each instead of 20 % of the duration, constant in between; no ramp at cuts | auto | own (a middle way: Chaos wants constant, Studio Matrx soft) |
| Foreground | nothing that covers the target centrally (tree trunk, lamp post) | auto + AI | own |

## 3. Film
| Rule | Limit | Check | Source |
|---|---|---|---|
| Length of a shot | 5–8 s, final shot up to 10 s | auto | own |
| Total length | 30–60 s, at most 90 s for social media; 2–3 min only for formal presentations | auto | Super Renders |
| Transition | hard cut (`cut`). No flights from scene to scene | auto | own |
| Variety | never the same shot type twice in a row; alternate wide → close | auto | own |
| At most one drone shot at the start, possibly one at the end | the rest at eye level | auto | own |
| Frame rate | 25 fps, render as single frames, then the MP4 | auto | Super Renders (single frames) |

About shot length: in a study (IJDesign), 26 award-winning architectural animations had on average
15.4 s per shot. Films with shorter shots were rated better. The study is small and does not prove
a cause.

### Standard film (about 45 s)
| No | Shot | Duration | Camera | Message |
|---|---|---|---|---|
| 1 | Overview | 7 s | orbit, 25–35°, elevated | Where is it, what shape does it have? |
| 2 | Approach | 8 s | eye level, straight to the entrance | This is how you arrive |
| 3 | Reveal | 7 s | sideways move out from behind a tree/wall | Depth, surprise |
| 4 | Detail A | 4 s | 50–85 mm, very slowly forward | Material |
| 5 | Detail B | 4 s | 50–85 mm, sideways | Structure, joint, light |
| 6 | Surroundings | 7 s | eye level, water/square in the foreground | This is how it is used |
| 7 | Final shot | 8 s | best view, evening light, last 2 s still | stays in the mind |

Implemented as the template `flugwerk film` with six shots (41 s): overview (orbit bird, 7 s),
approach (approach, 8 s), detail A (detail push, 5 s, main building), reveal (slide, 7 s,
second target), detail B (detail slide, 5 s, second target), final shot (orbit elevated, 9 s, last
2 s still, from the side of the approach). "Surroundings" is still missing: it needs a target
"square/water" with a foreground (later). The ramps last 1 s (upper end, own choice: better to
start softly). At the cuts the camera is already moving (ramp 0).

## 4. Light and image
| Rule | Limit | Check | Source |
|---|---|---|---|
| Real shadows | darkest 1 % of the pixels below brightness 45 (of 255) | auto | own, measured on the park model |
| No burn-out | at most 1 % of the pixels above 250 | auto | own |
| Sun | 30–60° **to the side** of the viewing direction: one facade bright, one darker; the main facade never fully in shadow | auto | own |
| Sun height | day 20–35°, evening 5–10° | auto | own |
| Horizon | no visible edge, no floating model border | auto + AI | own |
| Colours | no pure white or black, no equal gloss everywhere | auto | Maxon |
| One main motif | plus foreground, middle ground and background | AI | Maxon |
| Effects (bloom, vignette, blur) | barely visible, sparing | AI | Maxon |
| Flicker | render about 30 frames in a row and compare before the whole video runs (`flugwerk video JOB --frames 1-30`). Measured value below 0.5 | auto | Super Renders; limit own, measured on the park model |

Implemented in the image check (`src/flugwerk/image_check.py`): Flugwerk checks shadows, burn-out
and flicker itself after every video, and shadows and burn-out also on the 9 preview frames. An old
video is checked with `flugwerk check JOB`. The result goes to `warnings.json`.
Measured: park model (realistic) shadows 22, flicker 0.40, passes; an old white-model video
shadows 153, fails as "flat"; Cycles without denoiser 0.61 and with a changing noise pattern 0.71,
both fail as "flicker".

## 5. Sound
| Rule | Limit | Check | Source |
|---|---|---|---|
| Natural sound of the place, no music | wind always; leaves and birds with layers of the group Vegetation; water with the group Wasser; crickets in the evening | auto | owner |
| Background only | about -31 dBFS RMS, peak at most -6 dBFS | auto | own |

Implemented in `src/flugwerk/ambience.py`. The layer names decide what is heard ([MATERIALIEN.md](MATERIALIEN.md)).
The levels at the top of the file are a matter of taste. `ambience.wav` stays in the job folder for the edit.

## Sources
- Maxon: https://www.maxon.net/article/architectural-rendering-techniques
- Studio Matrx: https://www.studiomatrx.org/students/architectural-visualization-rendering/camera-paths-and-walkthroughs
- Super Renders: https://superrendersfarm.com/article/what-is-architectural-animation
- Chaos: https://www.chaos.com/blog/these-essential-tips-will-boost-your-next-arch-viz-animation
- IJDesign: https://ijdesign.org/index.php/IJDesign/article/view/479/219
