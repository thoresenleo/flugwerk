# Using Flugwerk with Claude

Flugwerk connects to Claude as an **MCP server**. That means Claude gets seven tools
(find a model, prepare a model, plan a flight, preview, video …) and uses them itself.
You only describe what you want to see.

## Setup

### Claude Desktop (chat)
1. Run `setup.cmd` in the Flugwerk folder once (this installs `uv`).
2. Double-click **`claude-desktop-einrichten.cmd`**. It registers Flugwerk in the settings of
   Claude Desktop (`%APPDATA%\Claude\claude_desktop_config.json`). Other entries (Rhino etc.)
   stay; a backup copy `…-flugwerk.bak` is made first.
3. Quit Claude Desktop **completely** (also the icon at the bottom right in the notification
   area: right-click → Quit) and start it again.
4. In the chat, under the tools symbol (sliders/hammer), "flugwerk" must appear with 7 tools.

To remove it again: in a console in the Flugwerk folder, run `claude-desktop-einrichten.cmd remove`.

### Claude Code
The Flugwerk folder contains `.mcp.json`. At the next start, Claude Code asks once whether it may
use the server "flugwerk" → **allow**. With `/mcp` you can see whether it is connected.

## Describing what you want

You do not need to know any shot types. Describe what someone should see in the video and, if you
like, what for. Claude translates that into a flight plan, first shows you 9 preview frames and
only renders the video once you agree.

Good examples:
- "My park model is on the desktop. To start, I want to see the whole site once, calmly from
  above, so that people understand how the museum sits by the lake."
- "Show how a visitor walks up to the museum with the glass ring, about 12 seconds."
- "The sculptures from a pedestrian's point of view, half a turn clockwise, materials instead of
  the white model."

What helps:
- **Name things as they are called in the model**, or roughly where they are ("the tower in the
  north"). Claude sees all layers with size and position (north, centre, …). If nothing fits for
  sure, Claude asks.
- **Name a direction:** "from the south", "from the pier towards the museum". Flugwerk assumes
  that +Y points north in Rhino. If too much is in the way from that direction, Claude says from
  where it works better.
- **Effect instead of technique:** "overview", "arriving", "all the way around", "like a
  pedestrian", "from the ground up".
- **Read the warnings.** If it says "clearly visible in only 54 % of the frames", something is in
  front (trees, roof). Then try another target or another height.

## What does not exist yet
| Wish | What happens |
|---|---|
| "the one sculpture" (a single object instead of a layer) | only whole layers work |
| "from a pedestrian's view" when something stands in front | Flugwerk raises the camera (the correction is reported) |

## If something does not work
- **"flugwerk" is missing in Claude Desktop:** did you really quit Claude Desktop completely? Log:
  `%APPDATA%\Claude\logs\mcp-server-flugwerk.log`.
- **"File not found":** give the full path, e.g. `C:\Users\Me\Desktop\park.3dm`, or say roughly
  what the file is called (Claude searches the desktop, Documents, Downloads and OneDrive).
- **The video takes long:** a 20-s video takes a few minutes. Keep the laptop plugged in and ask
  "is the video finished?" later.
