# Contributing

## Set up and check your changes

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then run these
commands from the repository root.

```sh
uv python install 3.12
uv sync --locked --python 3.12
uv run pytest
uv run ruff check .
```

The default test selection excludes tests marked `blender` so you can test the
Python core without Blender installed.

## Blender license boundary

Keep the Python core in `src/flugwerk/` independent of Blender. Imports from
`bpy`, `mathutils`, and other Blender modules belong in `blender_worker/`. Each
worker file starts with `# SPDX-License-Identifier: GPL-3.0-or-later`. The core
and workers exchange files through the job directory.

## Commits

Keep commits small. Write commit messages in English and start each with the task ID,
as in `T-010: Add Catmull-Rom curve`. (Commits before v0.1 are in German.)
