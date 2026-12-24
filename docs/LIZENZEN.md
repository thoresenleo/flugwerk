# Licences

Every third-party building block is listed here before it is used. *Not legal advice.*

| Building block | Used for | Licence | Consequences for us |
|---|---|---|---|
| Blender | rendering, .3dm import | GPL | only called as a separate program, not shipped |
| Our scripts in `blender_worker/` | use `bpy` | **GPL-3.0-or-later** (required by the Blender FAQ) | source code must be open when passed on |
| Our core `src/flugwerk/` | calculation, CLI, MCP | **GPL-3.0-or-later** (E-025) | like the whole project |
| import_3dm (+ rhino3dm) | load .3dm into Blender | MIT | include a notice; the user installs it themselves |
| numpy | mathematics | BSD-3 | unproblematic |
| pydantic | flight plan schema | MIT | unproblematic |
| Pillow | contact sheet | MIT-CMU (HPND) | unproblematic |
| MCP Python SDK (`mcp` 1.30) | MCP server | MIT | unproblematic. Brings along: anyio, httpx, starlette, uvicorn, sse-starlette, python-multipart (BSD/MIT), jsonschema, pydantic-settings, pyjwt (MIT), pywin32 (PSF) |

## Rules
- No models, textures or HDRIs without an entry here. CC0 preferred (e.g. Poly Haven).
- Test models in `samples/` only if the project lead made them or the licence allows it.
- Licence decided (E-025): GPL-3.0-or-later for everything. See `LICENSE` and `THIRD_PARTY.md`.
- `samples/Seepark_Atelier.3dm` is the project lead's own model and is published under the same
  licence (E-027).
