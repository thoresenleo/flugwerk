# The flight plan (schema v1)

The flight plan is the **only** language between the AI and the tool.
The AI describes what should be shown. The tool does all the geometry.
The [JSON schema](flugplan.schema.json) checks the structure and the value ranges. The Python
core additionally checks the total duration and the available layers.

## Example
```json
{
  "version": 1,
  "name": "bus_stop_submission",
  "output": {"quality": "standard", "resolution": [1920, 1080], "fps": 25},
  "style": {"preset": "calm", "focal_length_mm": 28, "look": "realistic"},
  "shots": [
    {"type": "orbit",    "target": {"layer": "Roof"},         "duration_s": 15, "turn_deg": 120},
    {"type": "approach", "target": {"layer": "WaitingArea"}, "duration_s": 10, "from": "s"},
    {"type": "rise",     "target": {"model": true},          "duration_s": 8}
  ],
  "transition": "smooth"
}
```

## Fields
| Field | Required | Values | Default |
|---|---|---|---|
| `version` | yes | `1` | – |
| `name` | no | text | file name |
| `output.quality` | no | `draft` (quick test run, 720p), `standard` (Eevee, minutes), `final` (Cycles on the graphics card, hours); `preview` = old name for `standard` | `standard` |
| `output.resolution` | no | [width, height] in pixels. Both even, width 320–3840, height 180–2160. | [1920, 1080] |
| `output.fps` | no | 24, 25, 30 | 25 |
| `style.preset` | no | `calm`, `dynamic` | `calm` |
| `style.focal_length_mm` | no | 24–35 | 28 |
| `style.look` | no | `realistic` (Rhino colours, sun, surroundings), `white_model`, `materials` | `realistic` |
| `shots` | yes | 1–10 scenes | – |
| `transition` | no | `smooth`, `cut` | `smooth` |

## Target (`target`) – exactly one entry
| Form | Meaning |
|---|---|
| `{"layer": "Roof"}` | centre of the layer (case-insensitive, sublayers with `::`) |
| `{"object": "Bench_01"}` | centre of an object |
| `{"point": [x, y, z]}` | a fixed point in metres |
| `{"model": true}` | the whole model |

## Shot types
| `type` | What happens | Own fields (optional) |
|---|---|---|
| `orbit` | Circles around the target | `turn_deg` (default: a calm 5°/s, about 90° in 20 s; more than 8°/s is shortened), `direction` (`ccw` counter-clockwise = default, `cw`), `height` (`eye` = 5° pitch, `elevated` = 20° = default, `bird` = 50°), `from` (start direction, default `sw`) |
| `approach` | Moves towards the target | `from` (`front`, `side`, `auto` = default, or a direction), `end_distance_m` |
| `rise` | Rises from eye level to a bird's-eye view | `end_height` (`elevated` = looking 20° down, `bird` = 50° = default), `from` (side of the rise, default `sw`) |
| `slide` | Sideways move across the viewing direction, without turning | `from` (where the camera stands, default: a free broad side), `height` (`eye` = default, `elevated`), `direction` (`right` = default, `left`, from the camera's point of view) |
| `detail` | Close-up with a long focal length, very slow | `from`, `height` (`eye` = default, `elevated`), `move` (`push` = slowly forward, default; `slide` = sideways), `focal_length_mm` (50–85, default 70) |

For all shot types:
- `hold_s` (default 0): for this many seconds the camera stands still at the end. It is included
  in `duration_s` and may be at most half the duration. Use 2 s for the final shot.
- Easing in and out takes about 1 s each. With `transition: "cut"` the camera already moves at
  full speed at the cuts (ramp 0); it only brakes at the start, at the end of the film and
  before a `hold_s`.
- At eye level (`eye`) the camera stays level; like an architectural photographer it shifts the
  image section upwards (`shift_y` in path.json) so that vertical edges stay vertical.

## The "film" template (`flugwerk film model.3dm`)
Without a plan of your own, `flugwerk film` builds a film of six shots with hard cuts
(41 s): `orbit` bird 7 s → `approach` 8 s → `detail` push 5 s → `slide` 7 s (second target) →
`detail` slide 5 s (second target) → `orbit` elevated 9 s with `hold_s` 2. Flugwerk finds the
targets itself (compact building parts, by size and closeness to the centre; whatever lies
outside the main building becomes the second target). With `--main LAYER` and `--second LAYER`
you set them yourself. The plan ends up as `plan.json` in the job and can be edited.

## Direction (`from`)
`from` says **where the camera stands as seen from the target** – for an orbit at the start, for
an approach the side it comes from, for a rise the side where it climbs.
| Form | Meaning | Example from a description |
|---|---|---|
| `"n"`, `"ne"`, `"e"`, `"se"`, `"s"`, `"sw"`, `"w"`, `"nw"` | compass point. Assumption: **+Y = north**, +X = east | "towards the museum from the south" → `"s"` |
| `{"layer": "Pier"}` | from the direction of this layer (centre to centre in plan) | "from the pier" → `{"layer": "Pier"}` |

If the named layer lies in the middle of the target (e.g. `{"layer": "Roof"}` for the target
museum), there is an error message, because no direction can be read from it. If something is in
the way from the wanted direction, approach and rise deviate by at most 30° and say so in `notes`.

Distance and height in metres may be left out – the tool chooses them from the target size.

For `rise` the camera starts 1.70 m above the bottom of the target box and climbs vertically next
to the target. It looks at the same look-at point throughout. If the duration is not long enough
for the wanted end pitch, the rise ends lower and the core gives a note.

For `approach`, `end_distance_m` is the wanted horizontal distance to the near side of the target
box. The camera may stay further away so that the whole target fits the frame and the minimum
distance is kept. `front` takes the broad side of the target box, `side` the narrow side, in each
case from the negative coordinate side. With `auto` the core also tries the opposite and narrow
sides if needed. The orientation of an actual entrance facade cannot be read from the target box
– use `from` with a compass point or a layer for that.

The approach starts about 60 % further away than it ends, but if possible **above the ground of
the model** (terrain or base plate, 1 m inside the edge). This way the first frame does not look
over the terrain edge. If there is not enough room, the move ends closer to the target (it then
fills more than the frame at the end; `notes` says so). If the target stands right at the edge or
`end_distance_m` is given, the move gets shorter instead (at least 25 % of the end distance).
Models without a ground have no edge; this does not apply to them.

## Transitions between scenes

A flight plan gives one camera path with continuous frame numbers. The total duration is the sum
of the scene durations, rounded to whole frames.

- `smooth` is the default. The camera brakes gently at the end of the scene, moves and turns
  softly to the start pose of the next scene and starts moving again from there. Without its own
  `from`, the next scene starts on the side where the camera arrives, if possible. The connection
  takes its speed limit from the neighbouring scenes. Its duration is taken from the two scenes,
  and shortened scenes appear in `notes` with their actual duration. Each scene keeps at least
  half its duration and two frames. If there is not enough time or clearance on the straight
  connection, the film cuts at this point. The reason is in `notes`.
- `cut` puts the next scene directly into the following frame. The camera does not travel
  between the two scenes.

With a single scene, transitions do not matter. The visibility check refers to the respective
scene target and is summarised over the scene frames.

## What the tool returns
- `ok`: true/false
- `errors`: messages, e.g. `Scene 2: layer "WaitingArea" not found. Available: Roof, Columns, Bench.`
- `warnings`: e.g. "Scene 2: camera raised by 1.2 m because a tree was in the way."
- `job_id`, paths to `path.json`, `preview_sheet.png`

## Rules
- Every scene needs a positive duration in seconds.
- Unknown fields → error (no silent ignoring).
- Total duration 3–120 s.
- Before planning, the AI gets `analyze_model` (layers, sizes) so that it only names real targets.
