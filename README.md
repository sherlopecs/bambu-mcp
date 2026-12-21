# bambu-mcp

An MCP server that lets an AI assistant (Claude Code, Claude Desktop or any MCP client) work with **Bambu Studio and
Bambu Lab printers**: build and slice projects without opening Studio, check a job against the filament that is really
loaded in the AMS, read the printer status (LAN or cloud), fix and cut meshes, generate models with AI, and drive
the Studio window when you ask it to.

![Demo: preflight catches a filament on the wrong nozzle, then printer status](docs/demo.gif)

*Real results on a Bambu Lab H2D with two AMS: the job wanted orange PLA on the left nozzle, where only white PLA is loaded.*

Built and tested on **Windows 11, Bambu Studio 02.09.02, Bambu Lab H2D** (two nozzles, two AMS).

| Tools | Other Bambu printers (X1, P1, A1, H2S...) |
|---|---|
| Projects, slicing, presets, meshes, cost, AI, MakerWorld | Yes: they work on Studio files. Capture a template from a project made for your printer (`template_capture`). |
| Status (MQTT), printer storage (FTPS), cloud | Probably: same protocol, but the status decoding is tuned on the H2D (two nozzles, packed temperatures). Not tested on single-nozzle printers - reports welcome. |
| Camera | Code for X1/H2 (RTSPS) and P1/A1 (JPEG stream); tested on the H2D only. |
| Print commands | Recent firmware blocks third-party print commands on every model (see Known limits). |

The Studio window tools are Windows-only.

> Not affiliated with or endorsed by Bambu Lab. "Bambu Lab", "Bambu Studio", "AMS" and "MakerWorld" are
> trademarks of their owners. Use at your own risk: printer commands move real hardware.

## What it can do (72 tools)

| Area | Tools |
|---|---|
| Knowledge | `bambu_env`, `bambu_guide` (verified rules), `hms_lookup` (error codes from Studio's own tables, offline) |
| Settings | `settings_search`, `settings_describe` (784 Studio options: GUI place, wiki link, values) |
| Presets | `preset_list`, `preset_show` (flattened like Studio), `preset_save` (Studio must be closed) |
| Projects | `template_list`, `template_capture`, `project_inspect`, `project_build`, `project_set` |
| Slicing | `slice_project` (headless, same numbers as the GUI), `slice_compare` (variants side by side), `gcode_summary`, `gcode_query`, `gcode_layer_image`, `gui_last_slice` |
| Before printing | `print_preflight` (job vs live AMS: right nozzle, colour, enough grams; ams_mapping), `print_cost` (cost, purge, prime tower, filament changes) |
| Meshes | `mesh_analyze`, `mesh_render`, `mesh_bridges` (unsupported spans), `mesh_repair`, `mesh_scale`, `mesh_lay_flat`, `mesh_cut` (with dowels), `mesh_text_inlay` (colour names) |
| AI models | `model_generate` (Hugging Face Spaces: FLUX text->image, Hunyuan3D-2.1 / Stable Fast 3D image->3D, GLB->STL, background-panel removal) |
| Printers (read) | `printer_status` (LAN, falls back to the cloud away from home), `printer_discover`, `printer_list`, `printer_add`, `printer_remove`, `printer_watch`, `printer_camera`, `print_objects` |
| Printer storage | `printer_files`, `printer_upload` (preflight first, never starts a print), `printer_file_download`, `printer_file_delete` |
| Printer commands | `print_start`, `print_control`, `print_speed`, `print_skip_objects`, `printer_gcode`, `printer_temperature`, `printer_light`, `camera_setting`, `ams_load`, `ams_unload`, `ams_dry` |
| Cloud / MakerWorld | `cloud_login` (e-mail code, never a password), `cloud_logout`, `cloud_account`, `cloud_devices`, `cloud_tasks`, `cloud_status`, `makerworld_search`, `makerworld_model`, `makerworld_download` |
| Print log | `print_log_add`, `print_log_search` (real results, consulted before designing similar parts) |
| Studio window | `studio_status`, `studio_screenshot`, `studio_controls`, `studio_click`, `studio_scroll`, `studio_keys`, `studio_open`, `studio_close` |

## Safety model

- Every printer command needs `confirm=true`, and the server instructions tell the assistant to send one only when
  the user asked for that action in the same message. `print_start` also needs `plate_clear=true`.
- Temperatures are capped (nozzle 300, bed 110, chamber 65 °C) unless `force` is given.
- `printer_upload` / `print_start` run `print_preflight` first and refuse a job whose filaments are not loaded on
  the right nozzle (override with `force`).
- Studio window: clicks on Print / Send / Stop / Pause / Load / Unload / Delete and on the Device tab are refused
  unless the call names the action group (`job='print'|'send'|'control'|'filament'|'delete'|'device'`) with
  `confirm=true`. Log out / sign out are always refused. Shortcuts that print (Ctrl+P) are always refused.
- The LAN access code is never returned by any tool. Cloud and Hugging Face tokens stay in
  `%LOCALAPPDATA%\bambu_mcp`.

## Known limits (verified)

- **Authorization Control (firmware 2025+)**: in cloud mode the printer accepts only *signed* print commands
  (start, pause, stop, speed, temperatures...). Third-party tools get `mqtt message verify failed` and the screen
  shows HMS 0500-0500-0001-0007. Lights still work. Ways around it without breaking the protection: LAN-only mode +
  Developer Mode (Bambu Handy and the cloud stop working), or let Studio send the job (`studio_click` with
  `job='print'`, Studio signs it, works also through the cloud).
- The camera needs "LAN only liveview" enabled on the printer (Bambu Handy keeps its own video).
- `model_generate` uses public ZeroGPU Spaces: the free daily quota is small; a free Hugging Face Read token raises it.

## Try it on Glama

[![bambu-mcp MCP server](https://glama.ai/mcp/servers/sherlopecs/bambu-mcp/badges/card.svg)](https://glama.ai/mcp/servers/sherlopecs/bambu-mcp)

On the [Glama listing](https://glama.ai/mcp/servers/sherlopecs/bambu-mcp) you can browse the tools, check the quality
score and test the server online with the [MCP Inspector](https://glama.ai/mcp/inspector).

## Install

**One-file install (Claude Desktop and other MCPB clients):** download `bambu-mcp-<version>.mcpb` from the
[latest release](https://github.com/sherlopecs/bambu-mcp/releases/latest) and open it; the client installs Python
and the dependencies with uv. Bambu Studio must be installed. Also listed in the official
[MCP Registry](https://registry.modelcontextprotocol.io) as `io.github.sherlopecs/bambu-mcp`.

**Manual install (Claude Code or any MCP client):**

1. Python 3.12 (python.org, with the `py` launcher) and Bambu Studio 02.09.
2. `start.cmd setup` - creates a venv in `%USERPROFILE%\.venvs\bambu-lab` and installs `requirements.txt`.
3. Add the server to your MCP client, e.g. Claude Code `.mcp.json` in your project folder:

```json
{ "mcpServers": { "bambu": { "command": "cmd", "args": ["/c", "C:\\path\\to\\bambu-mcp\\start.cmd"] } } }
```

4. Add your printer (access code from the printer screen, Settings > Network): ask the assistant to run
   `printer_add`, or create `config/printer.json` (see below). Then `bambu_env` and `printer_status`.

### Configuration

| What | Where |
|---|---|
| Data folder (`config/`, `logs/`) | env `BAMBU_PROJECT_DIR`, default `%LOCALAPPDATA%\bambu_mcp` |
| Printer(s) | `config/printer.json`: `{"serial", "ip", "access_code", "name"}` or `{"printers": [...], "default": "<name>"}`; or env `BAMBU_PRINTER_JSON` |
| Filament prices | `config/filament_prices.json` (otherwise the presets' `filament_cost`) |
| HMS language | env `BAMBU_HMS_LANG` (`it`, `de`, `fr`, ...; default `en`), from Studio's `hms` folder |
| Hugging Face token | `%LOCALAPPDATA%\bambu_mcp\hf_token.txt` or env `HF_TOKEN` |

Project templates (`data/templates`) hold a printer + filament setup captured from a project saved by Studio; the
two examples are for an H2D with two AMS. Capture your own with `template_capture`.

## Credits

Version 2.0 followed a review of about 150 public Bambu/Orca MCP projects: ideas were rewritten, no third-party code
was copied. Protocol details come from reading the Bambu Studio source (DeviceManager.cpp and related, tag
v02.09.01.70); the H2D `project_file` form (`ftp:///name`, `ams_mapping` + `ams_mapping2`) from the notes of
DMontgomery40/bambu-printer-mcp.

## License

MIT - see LICENSE.
