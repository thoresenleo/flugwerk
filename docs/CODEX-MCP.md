# Flugwerk with Codex

## One-time setup

1. If Flugwerk is new on this computer, run `setup.cmd` in the Flugwerk folder. Blender and the
   Rhino import extension must be available on this computer.
2. Open PowerShell in the Flugwerk folder and run these commands.

   ```powershell
   uv sync --locked
   uv run --locked python scripts/setup_codex_mcp.py
   ```

   The setup writes `.codex/config.toml` for this checkout. If a different configuration already
   exists there, the script shows the block to paste or replace manually. It writes the absolute
   paths of the checkout and of `uv` into the block.
3. In the ChatGPT desktop app choose **Codex**, open the Flugwerk folder locally and start a new
   Codex chat. If Codex asks for trust, confirm your own Flugwerk checkout as trusted. Check with
   `/mcp` that `flugwerk` appears. In a terminal you can also run `codex` from the same folder.
   [OpenAI guide for Codex and MCP](https://learn.chatgpt.com/docs/extend/mcp?surface=app)

This setup applies to the local Codex mode. Regular ChatGPT chats in the browser do not read this
project file.
[OpenAI help for ChatGPT and custom MCP servers](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt)

## A video from one sentence

> Use Flugwerk to make a three-second 30° orbit around the layer `Gebaeude` from
> `samples/test_mm.3dm`, check the preview, render the MP4 if planning succeeds and give me the
> path of the finished file.

Codex reads the layers, plans the orbit and first renders the contact sheet. The MP4 is made in
the background, and Codex can ask for the state with `job_status`. The files are in
`jobs/<job>/preview_sheet.png` and `jobs/<job>/video.mp4`. The MCP server plans orbit, approach
and rise for layers or the whole model and can join several scenes.

## If something goes wrong

| What happens? | What helps? |
|---|---|
| `flugwerk` is missing in `/mcp` | Start a new Codex chat in the locally opened Flugwerk folder. With the Codex CLI installed, `codex mcp get flugwerk --json` shows the loaded setup. |
| `flugwerk` does not start after the folder was moved | Run the setup again and replace the printed Flugwerk block in the existing project configuration. |
| Blender or the Rhino import is missing | Run `uv run flugwerk doctor` and fix the reported cause. |
| Preview is there, video still on its way | Let Codex check with `job_status`. If there is an error, details are in the job folder, especially in `log_video.txt`. |
