# Flugwerk

Automatic, professional camera flights for architectural models.
Rhino model in, calm video out – no hand-placed camera points, no flying through branches and walls.

Four ways to control it:
- **by hand** with a command (`flugwerk orbit model.3dm`)
- **by Claude** (Claude Desktop / Claude Code) through MCP – [setup](docs/KI-ANSCHLUSS.md)
- **by Codex** in the ChatGPT desktop app through MCP – [setup and first flight](docs/CODEX-MCP.md)
- **by one click in Rhino** – [the Flugwerk button](docs/RHINO-KNOPF.md)

An AI only describes WHAT is shown (a [flight plan](docs/FLUGPLAN.md)); the Python core works out
HOW the camera flies and Blender renders it in the background.

![Lakeside studio, rendered by Flugwerk](docs/look-vergleich/5-t053-standard-final.jpg)

**Status:** pre-release (v0.1 is being prepared). Developed and tested on Windows 11 with Rhino 8
and Blender 5.2. Built with the help of Claude Code and Codex. Code comments and some documents
are in German.

Rhino is a trademark of Robert McNeel & Associates, Blender of the Blender Foundation. This project
is not affiliated with either of them.

## Quick start
1. Blender (4.2 or newer) must be installed.
2. Double-click `setup.cmd`. The script checks Git and uv, installs the Python environment and
   runs a test.
3. At the end it must say: `ALL OK`.

Run the test again at any time: `uv run flugwerk doctor`

## Documents
| File | Content |
|---|---|
| [docs/FLUGPLAN.md](docs/FLUGPLAN.md) | The language between AI and tool |
| [docs/KI-ANSCHLUSS.md](docs/KI-ANSCHLUSS.md) | Using Flugwerk with Claude |
| [docs/CODEX-MCP.md](docs/CODEX-MCP.md) | Using Flugwerk with Codex |
| [docs/RHINO-KNOPF.md](docs/RHINO-KNOPF.md) | The Rhino button |
| [docs/MATERIALIEN.md](docs/MATERIALIEN.md) | Materials by layer name |
| [docs/VIDEO-REGELN.md](docs/VIDEO-REGELN.md) | What a professional architectural film looks like |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Development setup |
| [docs/LIZENZEN.md](docs/LIZENZEN.md) | Licences of all building blocks |

## Licence

[GPL-3.0-or-later](LICENSE), including the sample model `samples/Seepark_Atelier.3dm`.
Third-party software: [THIRD_PARTY.md](THIRD_PARTY.md).
