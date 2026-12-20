# Bambu Studio guide for the bambu MCP (verified on Bambu Studio 02.09.01.70, H2D, Windows)

## rules
1. Never hand-write a 3MF for Studio. Use project_build / project_set: they write a full project with
   project_settings and keep `different_settings_to_system` right.
2. A 3MF without the `Application=BambuStudio-…` header loads "geometry + colour only"; with the header but without
   Metadata/project_settings.config it loads "geometry only" (old version) and per-object settings are wiped.
3. On load, in each section (process, filament 1..n, printer) Studio RESETS every key that is not listed in
   `different_settings_to_system` to the value of the SYSTEM preset in `inherits_group`. project_inspect reports
   those keys under settings_studio_will_reset.
4. Selecting a preset by editing BambuStudio.conf does not work (Studio falls back to a system preset at start).
   Put `print_settings_id` in the project (project_build process_preset=…).
5. Presets: write only with Studio CLOSED (Studio rewrites/deletes files on exit and reads presets at start).
   preset_save handles the .info cloud-sync stamps (create / update + newer updated_time).
6. Studio runs with single_instance=false: opening a file while Studio is open starts a SECOND window with stale
   settings. Use studio_open(close_running=true) or ask the user to drag the file into the open window.
7. Verify before handing over: project_inspect (verdict OK), slice_project (headless, GUI-equivalent numbers),
   read the analysis (supports, interface filament, nozzle temps, nozzle mapping). Use the GUI only to show the
   result. Print/Send in Studio only when the user asks in this message: studio_click(name='Print plate' or
   'Send', job='print'|'send', confirm=true; print also plate_clear=true after the user says the plate is clear),
   after print_preflight/cloud_status; screenshot the send dialog and check printer, plate type and AMS mapping
   before its final Send. Studio signs the job, so this works also away from home. Same pattern for the Device
   tab and Stop/Pause/Resume (job='control'), Load/Unload (job='filament'), Delete/Remove (job='delete'),
   Device-tab-only clicks (job='device'; studio_scroll/studio_keys use device=true): confirm=true, only when the user asked for that action in this message.
   To put a job on the printer without Studio use printer_upload, only when the user asks; it never starts it.
8. Never touch the Studio window while a print is running unless the user asks (the Device tab is often open).
9. The Bambu wiki blocks automated fetches: read it with the user's Chrome (Claude in Chrome), never by spoofing.

## h2d
- Bambu Lab H2D: two 0.4 nozzles. filament_map values: 1 = LEFT nozzle, 2 = RIGHT nozzle.
  Left reaches X 0-325, right X 25-350 (extruder_printable_area); Y 0-320.
- filament_map_mode: "Auto For Flush" / "Auto For Match" let Studio choose the nozzle at slice time (may not match
  where the spools are). Pin it with plate={"filament_map_mode": "Manual", "filament_maps": [1, 2, 2, 2]}.
- In G-code, `M104 T<p>` addresses the PHYSICAL extruder: physical_extruder_map ["1","0"] -> T1 = left, T0 = right.
- "AMS: Not installed" on the left nozzle does not mean nothing is loaded: the external spool feeds it.
- With the prime tower in use the GUI forces independent_support_layer_height off (slice_project does the same).

## pla_petg_support
Bambu wiki "Printing guide for using PLA Basic and PETG HF/PETG Basic for support" (H2D), scenario A, PETG part +
PLA Basic support (only Bambu PLA Basic / PETG Basic or HF; dry the filaments):
- Support base PETG (same as the part), support INTERFACE PLA only (PLA as full base: longer, can detach).
- enable_support=1, support_type=tree(auto), threshold 30, top_z 0, bottom_z 0, base pattern Rectilinear grid
  (`rectilinear-grid`), interface pattern Rectilinear Interlaced (`rectilinear_interlaced`), 3 top interface
  layers, interface spacing 0.
- PLA nozzle 230 °C all layers; bed 60 °C for both (Smooth or Textured PEI). PETG nozzle default.
- Best with PLA and PETG on different nozzles (no swaps on one nozzle: ~5 s per switch + purge).
- Scenario B (PLA part, PETG support): PETG interface only, PLA 230 °C, PETG HF 265 °C, PETG max volumetric
  speed 10 mm³/s, bed 60 °C.

## cli
- bambu-studio.exe --no-check --slice 0 --export-3mf sliced.gcode.3mf --outputdir out in.3mf (paths without spaces).
- result.json in outputdir: error_string, return_code, per plate time ('main_predication'), grams per filament.
- --export-png does not work on this install (no OpenGL context); use mesh_render / gcode_layer_image instead.
- --load-settings with presets that use 'inherits' is NOT resolved by the CLI: build a full project instead.

## presets
- Flatten order (as Studio): parent (flattened) -> include templates -> own keys. System profiles are read from
  %APPDATA%/BambuStudio/system/BBL when newer than the install's resources.
- User preset files hold only keys differing from the parent (+ name/inherits/version, process: print_extruder_*).
- New preset .info: sync_info=create, setting_id empty, base_id = system ancestor setting_id.
  Changed preset: sync_info=update, updated_time newer than before.
- Only user filament presets WITHOUT a parent (own filament_id) appear in the AMS slot menu.

## workflow
1. mesh_analyze (size, health, support area per orientation) -> choose orientation.
2. settings_search to find keys/values by GUI label; preset_show to read a preset.
3. project_build (template = Studio-saved project with the user's printer + filaments; process_preset;
   overrides; plate filament map) -> verdict OK.
4. slice_project -> check analysis (time, grams, supports z-ranges + filaments, temps, nozzles); gcode_query /
   gcode_layer_image for local checks (e.g. a hole, a thin wall).
5. studio_open(close_running=true only if the user agrees) -> studio_screenshot to confirm, user prints.
   Or, if the user asks: printer_status (filaments loaded as the project expects?) -> printer_upload -> the user
   starts it from Bambu Handy / the printer screen (PC can be off).
6. Variable layer height ("Adaptive" + "Smooth" in Studio): the CLI ignores adaptive_layer_height. Run
   tools/layer_profile.py <project.3mf> <object.stl> after project_build (writes Metadata/layer_heights_profile.txt;
   the last pair must be at the object top or the slicer drops it silently). Check the layer heights in the G-code.

## printer
- Read first: printer_status (state, HMS errors in Italian, AMS: which nozzle each unit feeds, grams left).
- Before sending or starting: print_preflight (verdict OK) - it builds the ams_mapping and checks grams/colours/nozzle.
- Commands (print_start, print_control, print_speed, print_skip_objects, printer_gcode, printer_temperature,
  printer_light, camera_setting, ams_load, ams_unload, ams_dry, printer_file_delete): ONLY when the user asks for
  that action in the current message, confirm=true. print_start also needs plate_clear=true from the user.
- H2D in cloud mode (verified 2026-12-20): 'print' commands are refused ("mqtt message verify failed", HMS
  0500-0500-0001-0007 shown until dismissed on the screen); lights work. Working commands need LAN-only +
  Developer Mode, which disables Bambu Handy. Do not try commands "to see" - each refusal raises that HMS.
- Camera: needs "LAN Mode Liveview" on the printer. printer_watch to follow a job (read-only).
- Several printers: printer_add, then pass printer=<name> to any printer tool.
- After a print: print_log_add with the real result; print_log_search before designing similar parts.

