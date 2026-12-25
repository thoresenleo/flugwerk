# Changelog

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## 0.1.0 (unreleased)

### Added

- Analyze Rhino models and use the whole model or a layer as the camera target.
- Validate JSON flight plans, including shot settings, target layers, and total duration.
- Generate orbit, approach, rise, slide, and close-up shots with adjustable framing and focal length.
- Join shots with smooth camera transitions or hard cuts, and hold the final frame of a shot.
- Generate a six-shot film plan automatically, with optional main and secondary targets.
- Check camera clearance and target visibility, and produce a camera path and preview contact sheet.
- Add natural ambient sound to every video: wind, leaves and birds near plants, water near water layers, crickets in the evening. Volume and side follow the camera. All sounds are synthesized, no recordings and no music. `flugwerk video JOB --no-sound` keeps it silent.
- Render in Blender with Eevee or Cycles (draft, standard, and final quality stages) in 1920x1080 at 25 fps, with a realistic, white-model, or materials look.
