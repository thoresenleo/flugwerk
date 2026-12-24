# The Flugwerk button in Rhino

One click in Rhino gives a video of the open model. It works without an AI and without a console.

## One-time setup
1. Run `setup.cmd` in the Flugwerk folder once.
2. Double-click **`rhino-knopf-einrichten.cmd`**. It shows the macro for the button and puts it on
   the clipboard at once, for example:
   ```
   ! _-RunPythonScript "C:\Users\Me\Flugwerk\rhino\flugwerk_knopf.py"
   ```
3. In Rhino, right-click an empty spot of a toolbar and choose **New Button**.
   - For **Command (left mouse button)** paste the macro with Ctrl+V.
   - For **Text** enter "Flugwerk", then OK.

   Alternatively as an alias: *Options → Aliases → New*, name `Flugwerk`, command = the macro.
   After that, typing `Flugwerk` in the command line is enough.

Works with Rhino 7 and Rhino 8. If the Flugwerk folder is moved, paste the macro again.

## Using it
- **Select nothing** → video around the whole model.
- **Select an object** → video around its layer (e.g. everything on "Roof").
- Several objects on different layers → Rhino asks which layer.

After the click, Rhino asks once ("Start?"). Then a black window opens that shows the progress:
```
1/4 Preparing the model (Blender in the background) ...
2/4 Planning and checking the flight ...
3/4 Rendering the preview ...
4/4 Rendering the video, stage standard (500 frames, about 28 minutes on a laptop ...) ...
Done.
  Video: C:\...\Flugwerk\jobs\20261219-190512_Park\video.mp4
```
At the end the video opens by itself. A 20-second video takes a few minutes, so keep the laptop
plugged in. Rhino stays usable meanwhile.

## What happens in the background
1. Rhino creates render meshes for all objects and writes a **copy** to
   `Flugwerk\jobs\_rhino\`. Your own file stays as it is. Rhino keeps working with it, not with
   the copy.
2. The window starts the same procedure as `flugwerk orbit copy.3dm --target LAYER`: a 20-s
   orbit with all checks (distance, visibility, turn rate).

## If something goes wrong
| Message | What helps |
|---|---|
| "uv not found" | Run `setup.cmd` in the Flugwerk folder, restart Rhino. |
| "Flugwerk folder not found" | The folder was moved: run `rhino-knopf-einrichten.cmd` again and replace the macro in the button. |
| "Layer … not found" or "invisible" in the black window | Select an object on another layer, or start without a selection. |
| The window closes at once | Run `uv run flugwerk doctor` in the Flugwerk folder. |

More options (other shot types, duration, materials) are available through the AI
(`docs/KI-ANSCHLUSS.md`) or through the commands `flugwerk orbit` and `flugwerk approach`.
