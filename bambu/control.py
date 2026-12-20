"""Printer commands over the LAN (MQTT), built like Bambu Studio 02.09.01.70 builds them (DeviceManager.cpp,
DevLampCtrl.cpp, DevFilaSystemCtrl.cpp, DevChamberCtrl.cpp); the H2D project_file form follows the public
OpenBambuAPI notes and DMontgomery40/bambu-printer-mcp (ftp:///<name>, ams_mapping + ams_mapping2).

SAFETY (user's decision 2026-12-20): these tools exist, but Claude uses them only when the user asks for that action
in the current message. Every tool needs confirm=true. Starting a print also needs plate_clear=true (the user says the
plate is empty) and a passing preflight.

FIRMWARE NOTE (verified 2026-12-20 on the H2D in cloud mode): 'system' commands such as the chamber light are
accepted over the LAN; 'print' commands (speed, pause, temperatures, project_file...) are refused with
"mqtt message verify failed" (Bambu's authorization control). They work when the printer is in LAN-only mode with
Developer Mode on - which disables Bambu Handy/cloud printing. Each result reports this plainly.
"""
import time
from . import env, printer

VERIFY_HINT = ("The printer refused the command: 'mqtt message verify failed'. In cloud mode the H2D firmware only "
               "accepts print commands signed by Bambu's own apps. To use this tool the printer must be in LAN-only "
               "mode with Developer Mode enabled (printer screen > Settings > Network) - which turns off Bambu Handy "
               "and cloud printing. Lights and status work in either mode.")


def _need_confirm(confirm, what):
    if not confirm:
        raise env.ToolError(f"{what}: pass confirm=true, and only because the user asked for it in this message")


def _result(r, action):
    rep = r.get("reply")
    out = {"action": action, "sent": r.get("sent")}
    if rep is None:
        out.update(ok=None, note="no reply from the printer within the wait time: check printer_status")
    else:
        res = (rep.get("result") or "").lower()
        out["ok"] = res in ("success", "ok", "")  and not rep.get("err_code")
        out["reply"] = {k: rep.get(k) for k in ("result", "reason", "err_code") if k in rep}
        if "verify" in (rep.get("reason") or "").lower():
            out["ok"] = False
            out["hint"] = VERIFY_HINT
    return out


def send(section, payload, action, name=None, wait=8):
    with printer.connect(name) as s:
        return _result(s.command(section, payload, wait=wait), action)


# ----------------------------------------------------------------------------- job control
def job(action, confirm=False, name=None):
    """pause | resume | stop | clear_error"""
    _need_confirm(confirm, f"print {action}")
    if action in ("pause", "resume", "stop"):
        return send("print", {"command": action, "param": ""}, action, name)
    if action == "clear_error":
        return send("print", {"command": "clean_print_error", "subtask_id": "", "print_error": 0}, action, name)
    raise env.ToolError("action: pause | resume | stop | clear_error")


def speed(level, confirm=False, name=None):
    lv = {"silent": 1, "standard": 2, "sport": 3, "ludicrous": 4}.get(str(level).lower(), level)
    lv = int(lv)
    if lv not in (1, 2, 3, 4):
        raise env.ToolError("level: silent | standard | sport | ludicrous (1-4)")
    _need_confirm(confirm, "print speed")
    return send("print", {"command": "print_speed", "param": str(lv)}, f"speed {printer.SPEED[lv]}", name)


def skip_objects(ids, confirm=False, name=None):
    _need_confirm(confirm, "skip objects")
    ids = [int(i) for i in ids]
    if not ids:
        raise env.ToolError("give the object ids (print_objects lists them)")
    return send("print", {"command": "skip_objects", "obj_list": ids}, f"skip objects {ids}", name)


def gcode(lines, confirm=False, name=None):
    _need_confirm(confirm, "G-code")
    text = "\n".join(l.strip() for l in (lines if isinstance(lines, list) else str(lines).splitlines()) if l.strip())
    if not text:
        raise env.ToolError("no G-code")
    return send("print", {"command": "gcode_line", "param": text + "\n"}, "gcode", name)


LIMITS = {"nozzle": 300, "bed": 110, "chamber": 65}


def temperature(target, value, side=None, confirm=False, name=None, force=False):
    """target: nozzle (side left|right) | bed | chamber. 0 = heater off."""
    value = int(value)
    _need_confirm(confirm, f"{target} temperature")
    if value < 0 or (value > LIMITS.get(target, 0) and not force):
        raise env.ToolError(f"{target} {value} C outside 0-{LIMITS.get(target)} (force=true to override)")
    if target == "nozzle":
        if side not in printer.SIDE_TO_EXTRUDER:
            raise env.ToolError("side: left | right")
        return send("print", {"command": "set_nozzle_temp", "extruder_index": printer.SIDE_TO_EXTRUDER[side],
                              "target_temp": value}, f"{side} nozzle {value} C", name)
    if target == "bed":
        r = send("print", {"command": "set_bed_temp", "temp": value}, f"bed {value} C", name)
        if r.get("ok") is False and not r.get("hint"):          # older firmware: G-code route, as Studio does
            r = send("print", {"command": "gcode_line", "param": f"M140 S{value}\n"}, f"bed {value} C (M140)", name)
        return r
    if target == "chamber":
        return send("print", {"command": "set_ctt", "ctt_val": value}, f"chamber {value} C", name)
    raise env.ToolError("target: nozzle | bed | chamber")


def light(mode="on", node="chamber", confirm=False, name=None):
    """node: chamber (both chamber LEDs, as Studio does) | work. mode: on | off | flashing"""
    _need_confirm(confirm, "light")
    if mode not in ("on", "off", "flashing"):
        raise env.ToolError("mode: on | off | flashing")
    nodes = ["chamber_light", "chamber_light2"] if node == "chamber" else ["work_light"] if node == "work" else [node]
    res = []
    for n in nodes:
        res.append(send("system", {"command": "ledctrl", "led_node": n, "led_mode": mode, "led_on_time": 500,
                                   "led_off_time": 500, "loop_times": 0, "interval_time": 0}, f"{n} {mode}", name))
    return {"ok": all(r.get("ok") for r in res), "results": res}


def camera_setting(what, on, confirm=False, name=None):
    """what: timelapse | recording (camera section, as Studio's Device tab)."""
    _need_confirm(confirm, f"camera {what}")
    if what == "timelapse":
        return send("camera", {"command": "ipcam_timelapse", "control": "enable" if on else "disable"},
                    f"timelapse {'on' if on else 'off'}", name)
    if what == "recording":
        return send("camera", {"command": "ipcam_record_set", "control": "enable" if on else "disable"},
                    f"recording {'on' if on else 'off'}", name)
    raise env.ToolError("what: timelapse | recording")


# ----------------------------------------------------------------------------- AMS
def ams_load(ams, slot, confirm=False, name=None, temp=None):
    """Load AMS <ams> (0-based unit id as printer_status shows) slot <slot> (1-4) into the nozzle it feeds."""
    _need_confirm(confirm, "AMS load")
    c, p = printer.report(name)
    st = printer.summarize(c, p)
    unit = next((u for u in st["ams"] if str(u["id"]) == str(ams)), None)
    if not unit:
        raise env.ToolError(f"AMS {ams} not found")
    tray = next((t for t in unit["trays"] if t["slot"] == int(slot)), None)
    if not tray or tray.get("empty"):
        raise env.ToolError(f"AMS {ams} slot {slot} is empty")
    side = unit.get("nozzle")
    tmax = int((tray.get("nozzle_temp") or [0, 0])[1] or 0)
    tmin = int((tray.get("nozzle_temp") or [0, 0])[0] or 0)
    tar = int(temp or (tmin + tmax) // 2 or 220)
    payload = {"command": "ams_change_filament", "curr_temp": tar, "tar_temp": tar, "ams_id": int(ams),
               "target": int(ams) * 4 + int(slot) - 1 if (int(ams) * 4 + int(slot) - 1) else int(ams),
               "slot_id": int(slot) - 1}
    if side in printer.SIDE_TO_EXTRUDER:
        payload["extruder_id"] = printer.SIDE_TO_EXTRUDER[side]
    r = send("print", payload, f"load AMS {ams} slot {slot} ({tray.get('name')} {tray.get('color')}) "
                               f"into the {side} nozzle at {tar} C", name, wait=10)
    return r


def ams_unload(side, confirm=False, name=None, temp=220):
    _need_confirm(confirm, "AMS unload")
    if side not in printer.SIDE_TO_EXTRUDER:
        raise env.ToolError("side: left | right")
    c, p = printer.report(name)
    st = printer.summarize(c, p)
    noz = next((n for n in st.get("nozzles") or [] if n["side"] == side), {})
    loaded = noz.get("loaded") or {}
    ams_id = loaded.get("ams", 255)
    return send("print", {"command": "ams_change_filament", "curr_temp": int(temp), "tar_temp": int(temp),
                          "ams_id": ams_id, "target": 255, "slot_id": 255,
                          "extruder_id": printer.SIDE_TO_EXTRUDER[side]}, f"unload {side} nozzle", name, wait=10)


DRY_DEFAULTS = {"PLA": (55, 8), "PETG": (65, 8), "ABS": (80, 8), "ASA": (80, 8), "TPU": (65, 8), "PA": (80, 12),
                "PC": (80, 8)}


def ams_dry(ams, on=True, filament="PETG", temp=None, hours=None, rotate=False, confirm=False, name=None):
    """Start/stop drying in an AMS 2 Pro / AMS HT (DevFilaSystemCtrl.cpp ams_filament_drying, mode 1 = by time)."""
    _need_confirm(confirm, "AMS drying")
    if not on:
        return send("print", {"command": "ams_filament_drying", "ams_id": int(ams), "mode": 0, "filament": "",
                              "temp": 0, "duration": 0, "humidity": 0, "rotate_tray": False, "cooling_temp": 0,
                              "close_power_conflict": False}, f"stop drying AMS {ams}", name)
    dt, dh = DRY_DEFAULTS.get(filament.upper().split()[0], (55, 8))
    t, h = int(temp or dt), int(hours or dh)
    if not 40 <= t <= 85 or not 1 <= h <= 24:
        raise env.ToolError("temp 40-85 C, hours 1-24")
    return send("print", {"command": "ams_filament_drying", "ams_id": int(ams), "zone_id": 0, "mode": 1,
                          "filament": filament, "temp": t, "duration": h, "humidity": 0, "rotate_tray": bool(rotate),
                          "cooling_temp": 45, "close_power_conflict": False},
                f"dry AMS {ams}: {filament} {t} C for {h} h", name)


# ----------------------------------------------------------------------------- start a print
def start_print(remote_name, ams_mapping, plate_path="Metadata/plate_1.gcode", md5="", confirm=False,
                plate_clear=False, timelapse=False, bed_leveling=True, flow_cali=False, name=None):
    """Start a file already on the printer storage (printer_upload). ams_mapping: one entry per PROJECT filament,
    global tray index (ams*4 + slot-1) or -1 if unused. Prefer print_start in server.py, which runs the preflight."""
    _need_confirm(confirm, "start print")
    if not plate_clear:
        raise env.ToolError("start print: the user must say the plate is clear (plate_clear=true)")
    c, p = printer.report(name)
    state = p.get("gcode_state")
    if state not in ("IDLE", "FINISH", "FAILED"):
        raise env.ToolError(f"printer state is {state}: a print can start only from IDLE / FINISH / FAILED")
    m2 = [({"ams_id": v // 4, "slot_id": v % 4} if v >= 0 else {"ams_id": 255, "slot_id": 255}) for v in ams_mapping]
    sid = str(int(time.time()) & 0x7FFFFFFF)
    payload = {"command": "project_file", "param": plate_path, "url": f"ftp:///{remote_name}", "file": remote_name,
               "md5": md5, "bed_type": "auto", "timelapse": bool(timelapse), "bed_leveling": bool(bed_leveling),
               "auto_bed_leveling": 1 if bed_leveling else 0, "flow_cali": bool(flow_cali), "vibration_cali": False,
               "layer_inspect": True, "use_ams": True, "cfg": "0", "extrude_cali_flag": 0,
               "subtask_name": remote_name.replace(".gcode.3mf", ""), "profile_id": "0", "project_id": sid,
               "subtask_id": sid, "task_id": sid, "ams_mapping": list(ams_mapping), "ams_mapping2": m2}
    with printer.connect(name) as s:
        r = _result(s.command("print", payload, wait=10), f"start {remote_name}")
        if r.get("ok") is not False:
            time.sleep(3)
            st = s.pushall()["print"]
            r["state_after"] = st.get("gcode_state")
            r["job_after"] = st.get("subtask_name")
    return r
