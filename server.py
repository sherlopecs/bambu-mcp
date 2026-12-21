"""bambu MCP server: Bambu Studio projects, presets, headless slicing, G-code checks and safe GUI control.

Stdio MCP server, standard library only (+ numpy/matplotlib/manifold3d from the project venv for meshes).
Run: <venv>/python.exe -I tools/bambu_mcp/server.py   (registered in the project's .mcp.json as 'bambu').
"""
import base64, json, os, re, sys, traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from bambu import (env, catalog, presets, projects, slicer, gcode, mesh, gui, printer, printer_files,   # noqa: E402
                   hms, control, preflight, camera, meshtools, compare, printlog, watch, cloud, generate)

SERVER_NAME, SERVER_VERSION = "bambu", "2.0.1"
INSTRUCTIONS = """Bambu Lab assistant tools (H2D, Studio 02.09). Rules learned the hard way - follow them:
- Build/modify projects ONLY with project_build / project_set (full project settings + correct
  different_settings_to_system); check with project_inspect: verdict must be OK and settings_studio_will_reset empty.
- Verify with slice_project (headless, GUI-equivalent numbers) before telling the user it is ready; print_preflight
  before sending (filaments on the right AMS/nozzle, enough grams), mesh_bridges before slicing big parts.
- Presets: preset_save only with Studio closed. Never edit BambuStudio.conf.
- Studio runs with single_instance=false: never launch a file while Studio is open unless close_running=true and
  the user agreed (or ask the user to drag the file in). Do not touch the Studio window during a print unless
  the user asks for that action in this message.
- GUI tools refuse the Device tab and Print/Send/Stop/Pause/Load/Unload/Delete controls unless studio_click gets
  job=print|send|control|filament|delete|device + confirm=true (print also plate_clear=true), only when the user
  asked for that action in this message;
  run print_preflight / cloud_status first and check the send dialog (printer, plate type, AMS mapping) by screenshot.
- Printer COMMANDS (print_start, print_control, print_speed, print_skip_objects, printer_gcode, printer_temperature,
  printer_light, camera_setting, ams_load/unload/dry, printer_file_delete) only when the user asks for that action in
  the current message, with confirm=true; print_start also needs the user to say the plate is clear. On the H2D in
  cloud mode the firmware refuses print commands from third-party tools ('mqtt message verify failed'): say so.
- printer_upload stores a job (like 'Send') only when the user asks; it runs the preflight first.
- Cloud login uses an e-mail code (never ask for the password); the token stays on the PC. model_generate sends the
  prompt/image to Hugging Face. Bambu wiki: read it with the user's Chrome, never by spoofing automated fetches.
- bambu_guide(topic) has details: rules, h2d, pla_petg_support, cli, presets, workflow, printer."""

TOOLS = []


def tool(name, description, props=None, required=None):
    def deco(fn):
        TOOLS.append({"name": name, "description": description,
                      "inputSchema": {"type": "object", "properties": props or {}, "required": required or []},
                      "fn": fn})
        return fn
    return deco


def S(t, d, **kw):
    return {"type": t, "description": d, **kw}


def image_result(data, png_path):
    content = [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=1, default=str)}]
    if png_path and os.path.exists(png_path):
        content.append({"type": "image", "mimeType": "image/png",
                        "data": base64.b64encode(open(png_path, "rb").read()).decode("ascii")})
    return {"__mcp_content__": content}


# --------------------------------------------------------------------------- environment & knowledge
@tool("bambu_env", "Bambu Studio installation, profile folders/versions, user preset folder, current selections "
      "(printer/process/filaments, never access codes), project templates, open Studio windows.")
def t_env(a):
    root, ver = env.system_root()
    return {"studio_exe": env.STUDIO_EXE, "studio_version": env.studio_version(), "system_profiles": root,
            "system_profiles_version": ver, "user_presets": env.user_dir(), "conf": env.safe_conf_summary(),
            "templates": projects.template_list(), "studio_windows": env.studio_windows()}


@tool("bambu_guide", "Verified rules and recipes. Topics: rules, h2d, pla_petg_support, cli, presets, workflow "
      "(omit topic for all).", {"topic": S("string", "section name")})
def t_guide(a):
    text = open(os.path.join(env.DATA, "guide.md"), encoding="utf-8").read()
    topic = (a.get("topic") or "").strip().lower()
    if not topic:
        return text
    m = re.search(r"^## " + re.escape(topic) + r"\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    if not m:
        raise env.ToolError("topics: " + ", ".join(re.findall(r"^## (\S+)", text, re.M)))
    return m.group(1).strip()


# --------------------------------------------------------------------------- settings & presets
@tool("settings_search", "Find Studio settings by GUI label, key or words (e.g. 'base pattern', 'brim', "
      "'interface spacing'): key, label, where in the GUI, wiki link, type/unit, allowed values with GUI labels.",
      {"query": S("string", "label, key or words"), "kind": S("string", "process | filament | printer | project"),
       "limit": S("integer", "max results (default 10)")}, ["query"])
def t_settings_search(a):
    return catalog.search(a["query"], a.get("kind"), int(a.get("limit") or 10))


@tool("settings_describe", "Full description of one setting key (tooltip, default, allowed values, GUI place).",
      {"key": S("string", "config key, e.g. support_base_pattern")}, ["key"])
def t_settings_describe(a):
    return catalog.describe(a["key"])


@tool("preset_list", "List presets. kind: process | filament | printer. Filter by name text and compatible printer "
      "(e.g. 'Bambu Lab H2D 0.4 nozzle'); source: all | user | system.",
      {"kind": S("string", "process | filament | printer"), "query": S("string", "name contains"),
       "printer": S("string", "compatible printer preset name"), "source": S("string", "all | user | system")},
      ["kind"])
def t_preset_list(a):
    return presets.index().list(a["kind"], a.get("query", ""), a.get("printer", ""), a.get("source", "all"))


@tool("preset_show", "Flattened values of a preset (as Studio resolves inherits + include), its inheritance chain, "
      "system ancestor and the keys it changes vs that ancestor. Use keys=[...] to limit the output.",
      {"name": S("string", "preset name"), "keys": S("array", "only these keys", items={"type": "string"})},
      ["name"])
def t_preset_show(a):
    idx = presets.index()
    flat = idx.flatten(a["name"])
    anc = idx.system_ancestor(a["name"])
    changed = presets.diff_keys(flat, idx.flatten(anc)) if anc and anc != a["name"] else []
    keys = a.get("keys")
    vals = {k: flat.get(k) for k in keys} if keys else {k: v for k, v in flat.items() if k not in presets.META}
    return {"name": a["name"], "kind": idx.by_name[a["name"]]["kind"], "source": "system" if idx.by_name[a["name"]]["system"] else "user",
            "file": idx.by_name[a["name"]]["path"], "chain": idx.chain(a["name"]), "system_ancestor": anc,
            "changed_vs_system_ancestor": {k: flat.get(k) for k in changed}, "values": vals}


@tool("preset_save", "Create or update a USER preset (Studio must be closed). Values may use GUI labels for enums "
      "('Rectilinear grid'); only keys differing from the parent are stored; .info stamped for cloud sync; old "
      "files backed up.",
      {"kind": S("string", "process | filament | printer"), "name": S("string", "user preset name"),
       "values": S("object", "{key: value}"), "inherits": S("string", "parent preset (required for new)"),
       "replace": S("boolean", "update an existing user preset")}, ["kind", "name", "values"])
def t_preset_save(a):
    return presets.save_user_preset(a["kind"], a["name"], a["values"], a.get("inherits"), bool(a.get("replace")))


# --------------------------------------------------------------------------- projects
@tool("template_list", "Project templates (printer + filament setup captured from projects saved by Studio).")
def t_template_list(a):
    return projects.template_list()


@tool("template_capture", "Save the project settings of a 3MF SAVED BY STUDIO as a named template for project_build "
      "(e.g. after the user sets printer + filaments in Studio and saves).",
      {"path": S("string", "3MF saved by Bambu Studio"), "name": S("string", "template name")}, ["path", "name"])
def t_template_capture(a):
    return projects.template_capture(a["path"], a["name"])


@tool("project_inspect", "Check a 3MF the way Studio will load it: load mode, printer/process/filaments + nozzles, "
      "plates, objects (bbox, per-object settings), settings Studio will silently RESET, nozzle reach, prime tower "
      "overlap, bed compatibility. verdict OK / PROBLEMS.", {"path": S("string", "3MF path")}, ["path"])
def t_project_inspect(a):
    return projects.inspect(a["path"])


OBJ_SCHEMA = {"type": "array", "description": "objects: [{file (stl/obj/3mf), name?, copies?, filament? (slot), "
              "rotate? [x,y,z] deg, positions? [[x,y],...] plate mm (else auto grid in the reachable area), "
              "settings? {per-object key: value}, parts? [{file, filament, name?}] instead of file: one multi-colour "
              "object whose parts keep their relative positions}]", "items": {"type": "object"}}
SET_PROPS = {
    "process_preset": S("string", "load a whole process preset (user or system) into the project"),
    "process": S("object", "process overrides {key: value} (GUI labels accepted for enums)"),
    "filaments": S("object", "per slot overrides {\"2\": {\"nozzle_temperature\": 230}}"),
    "printer": S("object", "printer overrides"),
    "project": S("object", "project keys, e.g. {\"curr_bed_type\": \"Textured PEI Plate\"}"),
    "plate": S("object", "{filament_map_mode: 'Manual', filament_maps: [1,2,2,2] (1=left, 2=right), bed_type?}"),
    "overwrite": S("boolean", "allow replacing an existing file (a backup is kept)"),
}


@tool("project_build", "Create a complete Studio project 3MF from meshes + a template, with a process preset and "
      "overrides written so Studio applies them. Returns project_inspect of the result.",
      {"out": S("string", "output .3mf"), "objects": OBJ_SCHEMA,
       "template": S("string", "template name (template_list) or a Studio-saved .3mf"),
       "gap": S("number", "spacing between auto-placed parts, mm (default 12)"), **SET_PROPS},
      ["out", "objects", "template"])
def t_project_build(a):
    return projects.build(a["out"], a["objects"], a["template"], a.get("process_preset"), a.get("process"),
                          a.get("filaments"), a.get("printer"), a.get("project"), a.get("plate"),
                          float(a.get("gap") or 12), bool(a.get("overwrite")))


@tool("project_set", "Change settings of an existing project (geometry kept; old slicing results dropped). Keeps "
      "different_settings_to_system right. objects: {object id or name: {key: value}} for per-object settings.",
      {"path": S("string", "3MF to modify"), "out": S("string", "write to another file (default: in place, "
                                                                "with backup)"),
       "objects": S("object", "per-object settings"), **SET_PROPS}, ["path"])
def t_project_set(a):
    return projects.modify(a["path"], a.get("out"), a.get("process_preset"), a.get("process"), a.get("filaments"),
                           a.get("printer"), a.get("project"), a.get("plate"), a.get("objects"),
                           bool(a.get("overwrite")))


# --------------------------------------------------------------------------- slicing & G-code
@tool("slice_project", "Slice a project headless with Studio's own engine (works while the GUI is open). "
      "mode 'gui' (default) = same numbers as the GUI; 'strict' = cloud-upload checks. Returns time, grams, "
      "supports per height and filament, temps per nozzle, nozzle mapping, warnings, path of sliced .gcode.3mf.",
      {"path": S("string", "project 3MF"), "plate": S("integer", "0 = all plates (default), n = plate n"),
       "mode": S("string", "gui | strict"), "timeout": S("integer", "seconds (default 1200)")}, ["path"])
def t_slice(a):
    return slicer.slice_project(a["path"], int(a.get("plate") or 0), a.get("mode") or "gui",
                                int(a.get("timeout") or 1200))


@tool("gcode_summary", "Analyze a .gcode or sliced .gcode.3mf (e.g. from slice_project or the GUI): times, grams, "
      "filaments + nozzles, supports per height, temperatures, key settings, checks.",
      {"path": S("string", "file"), "plate": S("integer", "plate number for .gcode.3mf (default 1)")}, ["path"])
def t_gcode_summary(a):
    return gcode.summarize(a["path"], int(a.get("plate") or 1))


@tool("gcode_query", "Extrusion inside an XY box per layer (filament + feature), e.g. to check a hole is bridged or "
      "a wall exists. box = [x0, y0, x1, y1] in plate mm.",
      {"path": S("string", "gcode or gcode.3mf"), "box": S("array", "[x0,y0,x1,y1]", items={"type": "number"}),
       "z_min": S("number", "from z"), "z_max": S("number", "to z"), "plate": S("integer", "plate (3mf)")},
      ["path", "box"])
def t_gcode_query(a):
    return gcode.region_query(a["path"], a["box"], a.get("z_min"), a.get("z_max"), int(a.get("plate") or 1))


@tool("gcode_layer_image", "Image of one sliced layer (colour by feature or filament), optionally zoomed to a box.",
      {"path": S("string", "gcode or gcode.3mf"), "z": S("number", "layer z"),
       "box": S("array", "[x0,y0,x1,y1] zoom", items={"type": "number"}),
       "colour_by": S("string", "feature | filament"), "plate": S("integer", "plate (3mf)")}, ["path", "z"])
def t_layer_image(a):
    png = gcode.layer_image(a["path"], float(a["z"]), a.get("box"), a.get("colour_by") or "feature",
                            int(a.get("plate") or 1))
    return image_result({"png": png}, png)


@tool("gui_last_slice", "Find and analyze the G-code the Studio GUI produced in its last slice (from Studio's "
      "backup folder).")
def t_gui_last(a):
    base = env.safe_conf_summary().get("last_backup_path") or ""
    import glob
    cands = glob.glob(os.path.join(base, "Metadata", "*.gcode")) + glob.glob(os.path.join(base, "Metadata", ".*.gcode"))
    if not cands:
        raise env.ToolError(f"no GUI G-code in {base} (slice in Studio first)")
    g = max(cands, key=os.path.getmtime)
    return {"gcode": g, "analysis": gcode.summarize(g)}


# --------------------------------------------------------------------------- meshes
@tool("mesh_analyze", "Mesh size, volume, health (open/non-manifold edges, parts, genus) and, for 6 orientations, "
      "area needing support (slope below threshold) and bed contact.",
      {"path": S("string", "stl / obj / 3mf"), "threshold_angle": S("number", "support threshold deg (default 30)")},
      ["path"])
def t_mesh_analyze(a):
    return mesh.analyze(a["path"], float(a.get("threshold_angle") or 30))


@tool("mesh_render", "Image of a mesh: shaded views [[elev, azim], ...] and/or cross sections "
      "[{axis: 'x'|'y'|'z', at: [values]}] (great to see holes, walls, slots).",
      {"path": S("string", "stl / obj / 3mf"), "views": S("array", "[[elev, azim], ...]", items={"type": "array"}),
       "sections": S("array", "[{axis, at}]", items={"type": "object"})}, ["path"])
def t_mesh_render(a):
    png = mesh.render(a["path"], a.get("views"), a.get("sections"))
    return image_result({"png": png}, png)


@tool("mesh_bridges", "Bridges/overhangs check: downward flat areas above the bed (in the given orientation) with "
      "their unsupported span (shortest way across), z and position, judged against OUR measured limits (PETG Basic "
      "0.20: <= 10 mm OK, 29 mm bad, in between untested; PLA not measured). Run it before slicing big parts.",
      {"path": S("string", "stl / obj / 3mf"), "rotate": S("array", "[x,y,z] deg, as printed", items={"type": "number"}),
       "material": S("string", "PETG | PLA (default PETG)"),
       "flat_angle": S("number", "max tilt from horizontal still counted as flat (default 15)")}, ["path"])
def t_mesh_bridges(a):
    return meshtools.bridges(a["path"], a.get("rotate") or (0, 0, 0), a.get("material") or "PETG",
                             float(a.get("flat_angle") or 15))


@tool("mesh_repair", "Repair a mesh: drop degenerate/duplicate triangles, make the winding consistent, fill holes, "
      "fix an inside-out mesh; reports if the result is a closed solid. A healthy mesh is copied unchanged.",
      {"path": S("string", ""), "out": S("string", "output .stl")}, ["path"])
def t_mesh_repair(a):
    return meshtools.repair(a["path"], a.get("out"))


@tool("mesh_scale", "Scale a mesh: factor (number or [fx,fy,fz]) or size {x|y|z: mm} (uniform).",
      {"path": S("string", ""), "factor": S("number", ""), "size": S("object", "{axis: mm}"),
       "out": S("string", "")}, ["path"])
def t_mesh_scale(a):
    return meshtools.scale(a["path"], a.get("factor"), a.get("size"), a.get("out"))


@tool("mesh_lay_flat", "Rotate a mesh so its largest flat face lies on the bed.",
      {"path": S("string", ""), "out": S("string", "")}, ["path"])
def t_mesh_lay_flat(a):
    return meshtools.lay_flat(a["path"], a.get("out"))


@tool("mesh_cut", "Cut a solid with a plane (axis x|y|z at a coordinate, default middle) into two STLs, with "
      "matching blind holes and pin STLs for dowels (keeps >= 1.2 mm wall around each hole).",
      {"path": S("string", ""), "axis": S("string", "x | y | z"), "at": S("number", "coordinate on that axis"),
       "dowels": S("integer", "default 2 (0 = none)"), "dowel_d": S("number", "default 5"),
       "dowel_len": S("number", "default 10"), "clearance": S("number", "hole - pin, default 0.2"),
       "out_dir": S("string", "")}, ["path"])
def t_mesh_cut(a):
    return meshtools.cut(a["path"], a.get("axis") or "z", a.get("at"), int(a.get("dowels", 2)),
                         float(a.get("dowel_d") or 5), float(a.get("dowel_len") or 10),
                         float(a.get("clearance") or 0.2), a.get("out_dir"))


@tool("mesh_text_inlay", "Colour text inlay: body with a text-shaped recess + the text as a separate part, for "
      "two-colour printing with project_build parts. face bottom (mirrored, first layers: our method for names) or "
      "top; depth 0.6 mm = 3 layers of 0.2.",
      {"path": S("string", ""), "text": S("string", ""), "face": S("string", "bottom | top"),
       "center": S("array", "[x, y] mm (default: face centre)", items={"type": "number"}),
       "height_mm": S("number", "letter height, default 6"), "depth_mm": S("number", "default 0.6"),
       "rotate_deg": S("number", "text rotation"), "font": S("string", "default DejaVu Sans"),
       "out_dir": S("string", "")}, ["path", "text"])
def t_mesh_text_inlay(a):
    return meshtools.text_inlay(a["path"], a["text"], a.get("face") or "bottom", a.get("center"),
                                float(a.get("height_mm") or 6), float(a.get("depth_mm") or 0.6),
                                float(a.get("rotate_deg") or 0), a.get("font") or "DejaVu Sans", a.get("out_dir"))


# --------------------------------------------------------------------------- printers (LAN): status, files
PRN = {"printer": S("string", "printer name or serial (printer_list); default printer if omitted")}
CONFIRM = {"confirm": S("boolean", "must be true, and only because the user asked for this action in this message")}


@tool("printer_status", "Live printer status over the LAN, or automatically through the Bambu cloud when the printer is "
      "not reachable on this network (away from home, work PC; needs cloud_login on this PC; result 'via': lan|cloud). "
      "Studio NOT needed (read-only MQTT 'pushall'): state, job, "
      "progress, speed, HMS errors decoded (language: env BAMBU_HMS_LANG, default en), AMS units (nozzle each feeds, drying, humidity) and slots (type, "
      "name, colour, remaining % and grams), external spools, nozzles (temp/target, loaded slot), lights, camera "
      "settings. Use it instead of opening Studio to 'sync' filaments. raw=true returns the full firmware report.",
      {"raw": S("boolean", "full report instead of the summary"), **PRN})
def t_printer_status(a):
    return printer.status(bool(a.get("raw")), a.get("printer"))


@tool("printer_discover", "Find Bambu printers on the LAN from their own announcements (serial, IP, model, cloud/lan). "
      "Use when printer_status cannot reach the saved IP.", {"seconds": S("integer", "listen time (default 12)")})
def t_printer_discover(a):
    return printer.discover(int(a.get("seconds") or 12))


@tool("printer_list", "Printers known to the MCP (name, serial, IP, model; never access codes) and the default one.")
def t_printer_list(a):
    return printer.list_printers()


@tool("printer_add", "Add a printer (several printers / a farm). The access code is on the printer screen "
      "(Settings > Network). Saved in the same credentials file as the first printer.",
      {"name": S("string", "short name"), "serial": S("string", ""), "ip": S("string", ""),
       "access_code": S("string", ""), "model": S("string", "e.g. H2D, P1S"),
       "make_default": S("boolean", "")}, ["name", "serial", "ip", "access_code"])
def t_printer_add(a):
    return printer.add_printer(a["name"], a["serial"], a["ip"], a["access_code"], a.get("model"),
                               bool(a.get("make_default")))


@tool("printer_remove", "Remove an added printer (by name or serial).", {"name": S("string", "")}, ["name"])
def t_printer_remove(a):
    return printer.remove_printer(a["name"])


@tool("hms_lookup", "Explain an HMS code ('0300-0100-0001-0001') or a print error ('0300-1234') with Bambu "
      "Studio's own tables (BAMBU_HMS_LANG, else English), no network.",
      {"code": S("string", ""), "model": S("string", "serial or its 3-char prefix (default H2D '094')")}, ["code"])
def t_hms_lookup(a):
    return hms.lookup(a.get("model") or "094", a["code"])


@tool("printer_files", "List the print files on the printer storage (LAN FTPS, Studio NOT needed).",
      {"path": S("string", "folder (default /)"), **PRN})
def t_printer_files(a):
    return printer_files.list_files(a.get("path") or "/", a.get("printer"))


@tool("printer_file_download", "Copy a file from the printer storage to this PC.",
      {"remote": S("string", "name on the printer, e.g. my_part.gcode.3mf"),
       "out_dir": S("string", "folder (default: temp)"), **PRN}, ["remote"])
def t_printer_file_download(a):
    return printer_files.download(a["remote"], a.get("out_dir"), a.get("printer"))


@tool("printer_file_delete", "Delete a file from the printer storage (only when the user asks).",
      {"remote": S("string", ""), **CONFIRM, **PRN}, ["remote", "confirm"])
def t_printer_file_delete(a):
    return printer_files.delete(a["remote"], bool(a.get("confirm")), a.get("printer"))


@tool("printer_upload", "Put a print job on the printer storage like Studio's 'Send' (LAN FTPS, Studio NOT needed), "
      "so the user can start it from the printer screen or Bambu Handy with the PC off. Does NOT start it. "
      "path = sliced .gcode.3mf, or a project .3mf (sliced first in 'strict' mode, one plate). Runs print_preflight "
      "first (filaments on the right AMS/nozzle, enough grams) and refuses on problems unless force=true; checks one "
      "plate, md5, printer model; refuses to overwrite unless overwrite=true. Only when the user asked.",
      {"path": S("string", "project .3mf or sliced .gcode.3mf"), "plate": S("integer", "plate to slice (default 1)"),
       "name": S("string", "file name on the printer (default: source name)"), "overwrite": S("boolean", ""),
       "force": S("boolean", "upload even if the preflight finds problems"), **PRN}, ["path"])
def t_printer_upload(a):
    job, rep0 = printer_files.prepare_upload(a["path"], int(a.get("plate") or 1))
    pf = preflight.preflight(job, 1, a.get("printer"))
    if pf["problems"] and not a.get("force"):
        raise env.ToolError("preflight found problems, nothing uploaded (force=true to upload anyway): " +
                            json.dumps(pf["problems"], ensure_ascii=False))
    name = a.get("name") or os.path.basename(a["path"])       # the prepared job is reused: no second slicing
    rep = printer_files.upload(job, name, 1, bool(a.get("overwrite")), a.get("printer"))
    rep["source"] = a["path"]
    rep["preflight"] = {k: pf[k] for k in ("verdict", "problems", "notes", "filaments", "ams_mapping", "cost")}
    return rep


# --------------------------------------------------------------------------- preflight, cost, compare, log
@tool("print_preflight", "Before sending/printing: what the sliced plate needs (filament id, colour, grams, nozzle) "
      "vs what the AMS holds NOW (right AMS for each nozzle, colour, remaining grams), the ams_mapping to print it, "
      "objects, purge/prime-tower waste, filament changes, cost. verdict OK / PROBLEMS. path = project .3mf (sliced "
      "headless first) or sliced .gcode.3mf.",
      {"path": S("string", ""), "plate": S("integer", "plate (default 1)"), **PRN}, ["path"])
def t_print_preflight(a):
    r = preflight.preflight(a["path"], int(a.get("plate") or 1), a.get("printer"))
    r.pop("sliced", None)
    return r


@tool("print_cost", "Cost and waste of a plate without the printer: grams per filament, EUR (filament_cost of the "
      "presets or config/filament_prices.json), purge into the chute, prime tower, filament changes, time.",
      {"path": S("string", "project .3mf or sliced .gcode.3mf"), "plate": S("integer", "")}, ["path"])
def t_print_cost(a):
    job = preflight.job_info(a["path"], int(a.get("plate") or 1))
    w = preflight.waste(job["sliced"], job["plate_gcode"])
    return {"plate": job["plate"], "predicted_min": job["predicted_min"], "weight_g": job["weight_g"],
            "filaments": [{k: f[k] for k in ("filament", "type", "color", "used_g", "nozzle")} for f in job["filaments"]],
            "waste": w, "cost": preflight.cost(job, w)}


@tool("slice_compare", "Compare variants of a project side by side (each sliced headless, GUI numbers): time, grams, "
      "filament changes, waste, cost, difference vs 'as is'. variants: [{name, process?: {key: value}, "
      "process_preset?, filaments?, plate?: {filament_maps...}, objects?}] (max 8).",
      {"path": S("string", "project 3MF"), "variants": S("array", "", items={"type": "object"}),
       "plate": S("integer", "plate (default 1)")}, ["path", "variants"])
def t_slice_compare(a):
    return compare.compare(a["path"], a["variants"], int(a.get("plate") or 1))


@tool("print_log_add", "Record the real result of a print (on Drive, logs/print_log.jsonl) so later designs use it: "
      "result ok | partial | failed | test, notes (what happened, measures), material, settings, tags.",
      {"project": S("string", ""), "result": S("string", "ok | partial | failed | test"), "notes": S("string", ""),
       "plate": S("string", ""), "material": S("string", ""), "settings": S("object", ""),
       "tags": S("array", "", items={"type": "string"}), "date": S("string", "YYYY-MM-DD (default today)")},
      ["project", "result", "notes"])
def t_print_log_add(a):
    return printlog.add(a["project"], a["result"], a["notes"], a.get("plate"), a.get("material"), a.get("settings"),
                        a.get("tags"), a.get("date"))


@tool("print_log_search", "Search the print log (text, tag, result), e.g. 'bridge', 'PETG', tag 'text'. Check it "
      "before designing parts with bridges, small text, multi-colour plates.",
      {"text": S("string", ""), "tag": S("string", ""), "result": S("string", ""), "limit": S("integer", "")})
def t_print_log_search(a):
    return printlog.search(a.get("text"), a.get("tag"), a.get("result"), int(a.get("limit") or 50))


# --------------------------------------------------------------------------- printer commands (user request only)
CMD_NOTE = (" Only when the user asks for it in the current message (confirm=true). On the H2D in cloud mode the "
            "firmware refuses print commands from outside Bambu's apps ('mqtt message verify failed'); they work in "
            "LAN-only + Developer Mode. Lights work in any mode.")


@tool("print_start", "Start a print: path = project .3mf / sliced .gcode.3mf (preflight, upload, start with the "
      "AMS mapping) or remote = a file already on the printer. Needs plate_clear=true (the user says the plate is "
      "empty) and a printer in IDLE/FINISH/FAILED." + CMD_NOTE,
      {"path": S("string", "local project or sliced file"), "remote": S("string", "file already on the printer"),
       "plate": S("integer", "plate (default 1)"), "plate_clear": S("boolean", "the user said the plate is empty"),
       "timelapse": S("boolean", ""), "bed_leveling": S("boolean", "default true"),
       "flow_cali": S("boolean", "default false"), "force": S("boolean", "ignore preflight problems"),
       **CONFIRM, **PRN}, ["confirm", "plate_clear"])
def t_print_start(a):
    if not a.get("confirm"):
        raise env.ToolError("print_start: confirm=true is required, only on the user's request")
    pname = a.get("printer")
    if a.get("path"):
        job, _ = printer_files.prepare_upload(a["path"], int(a.get("plate") or 1))
    elif a.get("remote"):
        job = printer_files.download(a["remote"], name=pname)["local"]
    else:
        raise env.ToolError("give path (local file) or remote (file on the printer)")
    pf = preflight.preflight(job, 1, pname)
    if pf["problems"] and not a.get("force"):
        raise env.ToolError("preflight problems, not started: " + json.dumps(pf["problems"], ensure_ascii=False))
    if a.get("path"):
        up = printer_files.upload(job, os.path.basename(a["path"]), 1, True, pname)
        remote = up["uploaded_as"].lstrip("/")
    else:
        remote = a["remote"]
    info = preflight.job_info(job, 1)
    import hashlib, zipfile
    with zipfile.ZipFile(job) as z:
        md5 = hashlib.md5(z.read(info["plate_gcode"])).hexdigest().upper()
    r = control.start_print(remote, pf["ams_mapping"], info["plate_gcode"], md5, True, bool(a.get("plate_clear")),
                            bool(a.get("timelapse")), a.get("bed_leveling", True) is not False,
                            bool(a.get("flow_cali")), pname)
    r["preflight"] = {k: pf[k] for k in ("verdict", "problems", "filaments", "ams_mapping")}
    return r


@tool("print_control", "Pause, resume or stop the running print, or clear the printer error." + CMD_NOTE,
      {"action": S("string", "pause | resume | stop | clear_error"), **CONFIRM, **PRN}, ["action", "confirm"])
def t_print_control(a):
    return control.job(a["action"], bool(a.get("confirm")), a.get("printer"))


@tool("print_speed", "Set the print speed level: silent | standard | sport | ludicrous." + CMD_NOTE,
      {"level": S("string", ""), **CONFIRM, **PRN}, ["level", "confirm"])
def t_print_speed(a):
    return control.speed(a["level"], bool(a.get("confirm")), a.get("printer"))


@tool("print_objects", "Objects of the job the printer is running (id + name, for print_skip_objects), read from "
      "its file on the printer storage.", {**PRN})
def t_print_objects(a):
    return printer_files.current_job_objects(a.get("printer"))


@tool("print_skip_objects", "Skip objects of the running print (ids from print_objects), e.g. one that detached."
      + CMD_NOTE, {"ids": S("array", "object ids", items={"type": "integer"}), **CONFIRM, **PRN}, ["ids", "confirm"])
def t_print_skip(a):
    return control.skip_objects(a["ids"], bool(a.get("confirm")), a.get("printer"))


@tool("printer_gcode", "Send G-code lines to the printer (e.g. 'G28', 'M400'). Dangerous moves are the user's "
      "responsibility: say what each line does before sending." + CMD_NOTE,
      {"gcode": S("string", "one or more lines"), **CONFIRM, **PRN}, ["gcode", "confirm"])
def t_printer_gcode(a):
    return control.gcode(a["gcode"], bool(a.get("confirm")), a.get("printer"))


@tool("printer_temperature", "Set a temperature: target nozzle (side left|right) | bed | chamber; 0 = heater off. "
      "Limits nozzle 300, bed 110, chamber 65 C unless force=true." + CMD_NOTE,
      {"target": S("string", "nozzle | bed | chamber"), "value": S("integer", "deg C"),
       "side": S("string", "left | right (nozzle)"), "force": S("boolean", ""), **CONFIRM, **PRN},
      ["target", "value", "confirm"])
def t_printer_temperature(a):
    return control.temperature(a["target"], a["value"], a.get("side"), bool(a.get("confirm")), a.get("printer"),
                               bool(a.get("force")))


@tool("printer_light", "Chamber light (both LEDs) or work light: on | off | flashing.",
      {"mode": S("string", "on | off | flashing"), "node": S("string", "chamber (default) | work"), **CONFIRM, **PRN},
      ["mode", "confirm"])
def t_printer_light(a):
    return control.light(a["mode"], a.get("node") or "chamber", bool(a.get("confirm")), a.get("printer"))


@tool("printer_camera", "Photo from the chamber camera (read-only). H2D/X1/P2S need 'LAN Mode Liveview' enabled on "
      "the printer screen (printer_status camera.lan_liveview).", {**PRN})
def t_printer_camera(a):
    r = camera.snapshot(a.get("printer"))
    return image_result(r, r.get("png"))


@tool("camera_setting", "Turn timelapse or recording on/off for the next prints." + CMD_NOTE,
      {"what": S("string", "timelapse | recording"), "on": S("boolean", ""), **CONFIRM, **PRN},
      ["what", "on", "confirm"])
def t_camera_setting(a):
    return control.camera_setting(a["what"], bool(a.get("on")), bool(a.get("confirm")), a.get("printer"))


@tool("ams_load", "Load AMS <ams> slot <slot> (1-4, as printer_status shows) into the nozzle that AMS feeds."
      + CMD_NOTE, {"ams": S("integer", "AMS id (0, 1...)"), "slot": S("integer", "1-4"),
                   "temp": S("integer", "nozzle temp (default: middle of the spool range)"), **CONFIRM, **PRN},
      ["ams", "slot", "confirm"])
def t_ams_load(a):
    return control.ams_load(a["ams"], a["slot"], bool(a.get("confirm")), a.get("printer"), a.get("temp"))


@tool("ams_unload", "Unload the filament from the left or right nozzle." + CMD_NOTE,
      {"side": S("string", "left | right"), "temp": S("integer", "default 220"), **CONFIRM, **PRN},
      ["side", "confirm"])
def t_ams_unload(a):
    return control.ams_unload(a["side"], bool(a.get("confirm")), a.get("printer"), int(a.get("temp") or 220))


@tool("ams_dry", "Start or stop drying in an AMS 2 Pro / AMS HT. Defaults per filament: PLA 55 C 8 h, PETG 65 C 8 h, "
      "ABS/ASA 80 C 8 h." + CMD_NOTE,
      {"ams": S("integer", "AMS id"), "on": S("boolean", "true start, false stop"), "filament": S("string", "PLA, PETG..."),
       "temp": S("integer", ""), "hours": S("integer", ""), "rotate": S("boolean", "rotate the spools"),
       **CONFIRM, **PRN}, ["ams", "on", "confirm"])
def t_ams_dry(a):
    return control.ams_dry(a["ams"], a.get("on", True) is not False, a.get("filament") or "PETG", a.get("temp"),
                           a.get("hours"), bool(a.get("rotate")), bool(a.get("confirm")), a.get("printer"))


@tool("printer_watch", "Follow a print (read-only) until it finishes/fails/pauses, a new HMS error appears, a layer "
      "or % is reached, or the time is up (max 55 min per call; call again to keep watching).",
      {"minutes": S("number", "default 10"), "interval_s": S("integer", "poll every (default 30)"),
       "until_layer": S("integer", ""), "until_pct": S("number", ""), **PRN})
def t_printer_watch(a):
    return watch.watch(a.get("minutes") or 10, a.get("interval_s") or 30, a.get("until_layer"), a.get("until_pct"),
                       a.get("printer"))


# --------------------------------------------------------------------------- Bambu cloud + MakerWorld
@tool("cloud_login", "Log in to the Bambu cloud WITHOUT a password: call with email -> Bambu e-mails a code; call "
      "again with email + code (and tfa_code if two-factor is on). The token stays on this PC only.",
      {"email": S("string", "account e-mail"), "code": S("string", "code from the e-mail"),
       "tfa_code": S("string", "two-factor code")}, ["email"])
def t_cloud_login(a):
    return cloud.login(a["email"], a.get("code"), a.get("tfa_code"))


@tool("cloud_logout", "Forget the cloud token on this PC.")
def t_cloud_logout(a):
    return cloud.logout()


@tool("cloud_account", "Is this PC logged in to the Bambu cloud, as whom.")
def t_cloud_account(a):
    return cloud.account()


@tool("cloud_devices", "Printers bound to the Bambu account (online, print status, model; no access codes).")
def t_cloud_devices(a):
    return cloud.devices()


@tool("cloud_tasks", "Print history from the Bambu cloud (title, status, device, times, grams, filaments).",
      {"limit": S("integer", "default 20"), "device": S("string", "serial")})
def t_cloud_tasks(a):
    return cloud.tasks(int(a.get("limit") or 20), a.get("device"))


@tool("cloud_status", "Printer status through Bambu's cloud (works away from home, read-only).",
      {"serial": S("string", "default: the main printer"), "region": S("string", "us (default, also Europe) | cn")})
def t_cloud_status(a):
    return cloud.cloud_status(a.get("serial"), a.get("region") or "us")


@tool("makerworld_search", "Search MakerWorld models (public, no login): title, author, likes, downloads, licence, "
      "link.", {"keyword": S("string", ""), "limit": S("integer", "default 10"), "offset": S("integer", "")},
      ["keyword"])
def t_mw_search(a):
    return cloud.mw_search(a["keyword"], int(a.get("limit") or 10), int(a.get("offset") or 0))


@tool("makerworld_model", "Details of a MakerWorld model: description, licence, tags, print profiles (instance id, "
      "printer, time, grams, filaments).", {"id": S("integer", "design id")}, ["id"])
def t_mw_model(a):
    return cloud.mw_model(a["id"])


@tool("makerworld_download", "Download the 3MF of a MakerWorld print profile (needs cloud_login). Respect the "
      "model's licence.", {"instance_id": S("integer", ""), "out_dir": S("string", "")}, ["instance_id"])
def t_mw_download(a):
    return cloud.mw_download(a["instance_id"], a.get("out_dir"))


# --------------------------------------------------------------------------- AI model generation
@tool("model_generate", "Generate a 3D model with AI on Hugging Face Spaces: prompt (text -> image by FLUX -> 3D) or "
      "image (photo/drawing -> 3D). engine hunyuan (default, finer) | fast. Returns GLB + STL scaled to size_mm on "
      "the bed, mesh check, auto-repair. The prompt/image is sent to Hugging Face. Free GPU quota is small: set "
      "HF_TOKEN for more.",
      {"prompt": S("string", ""), "image": S("string", "image path"), "size_mm": S("number", "largest size, default 60"),
       "engine": S("string", "hunyuan | fast"), "seed": S("integer", "")})
def t_model_generate(a):
    return generate.generate(a.get("prompt"), a.get("image"), float(a.get("size_mm") or 60),
                             a.get("engine") or "hunyuan", a.get("seed"))


# --------------------------------------------------------------------------- GUI
@tool("studio_status", "Open Studio windows, title (a leading * = unsaved changes), size/state.")
def t_studio_status(a):
    return gui.status()


@tool("studio_screenshot", "Screenshot of the Bambu Studio window only (brings it to the front). Coordinates in the "
      "image * (1/scale) = window pixels for studio_click.",
      {"scale": S("number", "0.3-1 (default 0.6)"), "crop": S("array", "[x,y,w,h] window pixels",
                                                              items={"type": "number"})})
def t_studio_screenshot(a):
    r = gui.screenshot(float(a.get("scale") or 0.6), a.get("crop"))
    return image_result(r, r.get("path"))


@tool("studio_controls", "Named controls visible in Studio (UI Automation): name, type, window-relative position. "
      "Also says if the Device tab is active (then clicks are refused). ocr=true adds the visible text read by "
      "Windows OCR (ocr_text, window px): popup/toast buttons are custom-drawn and have no UIA name.",
      {"name": S("string", "filter"), "ocr": S("boolean", "also OCR the window text (slower, ~2 s)")})
def t_studio_controls(a):
    return gui.uia_list(a.get("name") or "", bool(a.get("ocr")))


@tool("studio_click", "Click in Studio by control name (preferred, e.g. 'Preview', 'Slice plate') or by window "
      "pixel x,y. A name with no UI Automation match is looked up as visible text by OCR (popup buttons such as "
      "'OK', 'Continue to sync filaments'); the result says matched_by uia|ocr. Device tab and Print/Send/Stop/"
      "Pause/Load/Unload/Delete controls are refused unless job=print|send|control|filament|delete|device + "
      "confirm=true (print also plate_clear=true), only when the user asked for that action in this message. "
      "Studio signs what it sends, so it works also away from home (cloud). Returns a screenshot after the click.",
      {"name": S("string", "control name"), "index": S("integer", "nth match"), "exact": S("boolean", "exact name"),
       "x": S("number", "window x"), "y": S("number", "window y"), "double": S("boolean", ""),
       "right": S("boolean", ""), "wait_ms": S("integer", "wait before the screenshot (default 1200)"),
       "job": S("string", "print|send|control (stop/pause/resume)|filament (load/unload)|delete|device (Device tab only): "
                                   "allow that group (needs confirm)"), **CONFIRM,
       "plate_clear": S("boolean", "user said the plate is clear (required for job='print')")})
def t_studio_click(a):
    r = gui.click(a.get("x"), a.get("y"), a.get("name"), int(a.get("index") or 0), bool(a.get("exact")),
                  bool(a.get("double")), bool(a.get("right")), int(a.get("wait_ms") or 1200), job=a.get("job"), confirm=bool(a.get("confirm")),
                  plate_clear=bool(a.get("plate_clear")))
    return image_result(r, (r.get("shot") or {}).get("path"))


DEVICE = {"device": S("boolean", "allow the Device tab (needs confirm; only when the user asked in this message)")}


@tool("studio_scroll", "Mouse wheel at window x,y (clicks > 0 up, < 0 down). Refused on the Device tab unless "
      "device=true + confirm=true. Returns a screenshot.",
      {"x": S("number", ""), "y": S("number", ""), "clicks": S("integer", ""), **DEVICE, **CONFIRM},
      ["x", "y", "clicks"])
def t_studio_scroll(a):
    r = gui.scroll(a["x"], a["y"], int(a["clicks"]), device=bool(a.get("device")), confirm=bool(a.get("confirm")))
    return image_result(r, (r.get("shot") or {}).get("path"))


@tool("studio_keys", "Send keys to Studio (SendKeys syntax, e.g. '^s'). Print shortcuts refused (use studio_click "
      "job='print'). Refused on the Device tab unless device=true + confirm=true.",
      {"keys": S("string", "keys"), **DEVICE, **CONFIRM}, ["keys"])
def t_studio_keys(a):
    r = gui.keys(a["keys"], device=bool(a.get("device")), confirm=bool(a.get("confirm")))
    return image_result(r, (r.get("shot") or {}).get("path"))


@tool("studio_open", "Open a file in Bambu Studio, or start Studio with an empty project when path is omitted; "
      "returns a screenshot. With a path, if Studio is open it refuses unless close_running=true (Studio is closed "
      "first; unsaved changes need discard_unsaved=true). Ask the user first.",
      {"path": S("string", "file (omit to just start Studio)"), "close_running": S("boolean", ""),
       "discard_unsaved": S("boolean", "")})
def t_studio_open(a):
    r = gui.open_file(a.get("path"), bool(a.get("close_running")), bool(a.get("discard_unsaved")))
    return image_result(r, (r.get("screenshot") or {}).get("path"))


@tool("studio_close", "Close Bambu Studio gracefully (refuses with unsaved changes unless discard_unsaved=true).",
      {"discard_unsaved": S("boolean", "")})
def t_studio_close(a):
    r = gui.close(bool(a.get("discard_unsaved")))
    return image_result(r, (r.get("screenshot") or {}).get("path") if isinstance(r.get("screenshot"), dict) else None)


# =========================================================================== MCP protocol (JSON-RPC over stdio)
def _send(msg):
    sys.stdout.buffer.write(json.dumps(msg, ensure_ascii=False).encode("utf-8") + b"\n")
    sys.stdout.buffer.flush()


def _call(name, args):
    t = next((t for t in TOOLS if t["name"] == name), None)
    if t is None:
        return {"content": [{"type": "text", "text": f"unknown tool {name}"}], "isError": True}
    try:
        res = t["fn"](args or {})
        if isinstance(res, dict) and "__mcp_content__" in res:
            content = res["__mcp_content__"]
        else:
            content = [{"type": "text", "text": res if isinstance(res, str) else
                        json.dumps(res, ensure_ascii=False, indent=1, default=str)}]
        return {"content": content, "isError": False}
    except env.ToolError as e:
        return {"content": [{"type": "text", "text": f"Error: {e}"}], "isError": True}
    except Exception as e:                 # unexpected: give the model enough to act on
        tb = traceback.format_exc(limit=4)
        return {"content": [{"type": "text", "text": f"Internal error {type(e).__name__}: {e}\n{tb}"}],
                "isError": True}


def handle(msg):
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if method == "initialize":
        return {"protocolVersion": params.get("protocolVersion") or "2025-06-18",
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION}, "instructions": INSTRUCTIONS}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [{k: v for k, v in t.items() if k != "fn"} for t in TOOLS]}
    if method == "tools/call":
        return _call(params.get("name"), params.get("arguments"))
    if method in ("resources/list",):
        return {"resources": []}
    if method in ("prompts/list",):
        return {"prompts": []}
    if mid is None:
        return None                         # notification
    raise KeyError(method)


def main():
    for raw in sys.stdin.buffer:
        line = raw.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            _send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue
        batch = msg if isinstance(msg, list) else [msg]
        for m in batch:
            if not isinstance(m, dict) or "method" not in m:
                continue
            try:
                res = handle(m)
                if m.get("id") is not None and res is not None:
                    _send({"jsonrpc": "2.0", "id": m["id"], "result": res})
            except KeyError:
                if m.get("id") is not None:
                    _send({"jsonrpc": "2.0", "id": m["id"], "error": {"code": -32601, "message": f"method not found: {m.get('method')}"}})
            except Exception as e:
                if m.get("id") is not None:
                    _send({"jsonrpc": "2.0", "id": m["id"], "error": {"code": -32603, "message": str(e)}})


if __name__ == "__main__":
    main()
