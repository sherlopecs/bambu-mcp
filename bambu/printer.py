"""Printer access over the LAN (MQTT over TLS, port 8883), stdlib only.

Credentials are read from, in order: $BAMBU_PRINTER_JSON, <BAMBU_PROJECT_DIR or %LOCALAPPDATA%\\bambu_mcp>/config/printer.json, %LOCALAPPDATA%\\bambu_mcp\\printer.json. Formats:
  single printer   {"serial", "ip", "access_code", "name"?}
  several printers {"printers": [{"name", "serial", "ip", "access_code"}, ...], "default": "<name>"}
  (both may be combined: the top-level printer is then one more entry.)
The access code is never returned by any tool.

Status reads publish only {"pushing": {"command": "pushall"}}. Printer COMMANDS live in control.py and are sent
through Session.command(); this module only provides the transport.
"""
import json, os, re, socket, ssl, struct, time, itertools
from . import env, hms

PROJECT_DIR = os.environ.get("BAMBU_PROJECT_DIR") or os.path.join(
    os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "bambu_mcp")   # holds config/ and logs/
CRED_PATHS = [p for p in (os.environ.get("BAMBU_PRINTER_JSON"),
                          os.path.join(PROJECT_DIR, "config", "printer.json"),
                          os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "bambu_mcp",
                                       "printer.json")) if p]
_seq = itertools.count(int(time.time()) % 100000)


# ----------------------------------------------------------------------------- credentials / several printers
def _cred_path():
    return next((p for p in CRED_PATHS if os.path.exists(p)), None)


def _load_all():
    path = _cred_path()
    if not path:
        raise env.ToolError(f"printer credentials not found (looked in {CRED_PATHS}); add one with printer_add")
    try:
        d = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise env.ToolError(f"printer credentials unreadable at {path}: {e}")
    return path, d


def _entries(d):
    out = []
    if d.get("serial"):
        out.append({k: d.get(k) for k in ("name", "serial", "ip", "access_code", "model")})
        out[-1]["name"] = out[-1].get("name") or "H2D"
    for p in d.get("printers") or []:
        out.append(dict(p))
    return out


def _creds(name=None):
    """Credentials of one printer: by name or serial; default = 'default' entry, else the first."""
    path, d = _load_all()
    ents = _entries(d)
    if not ents:
        raise env.ToolError(f"no printer in {path}")
    if name:
        hit = [e for e in ents if name.lower() in ((e.get("name") or "").lower(), (e.get("serial") or "").lower())]
        if not hit:
            raise env.ToolError(f"printer '{name}' not found; known: {[e.get('name') for e in ents]}")
        c = hit[0]
    else:
        c = next((e for e in ents if d.get("default") and e.get("name") == d.get("default")), ents[0])
    for k in ("serial", "ip", "access_code"):
        if not c.get(k):
            raise env.ToolError(f"'{k}' missing for printer {c.get('name')} in {path}")
    return c


def list_printers():
    path, d = _load_all()
    return {"file": path, "default": d.get("default") or (_entries(d)[0].get("name") if _entries(d) else None),
            "printers": [{k: e.get(k) for k in ("name", "serial", "ip", "model")} for e in _entries(d)]}


def add_printer(name, serial, ip, access_code, model=None, make_default=False):
    path = _cred_path() or CRED_PATHS[-1]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    d = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}
    if d.get("serial") == serial or any(p.get("serial") == serial for p in d.get("printers") or []):
        raise env.ToolError(f"printer {serial} already in {path}")
    d.setdefault("printers", []).append({"name": name, "serial": serial, "ip": ip, "access_code": access_code,
                                         "model": model})
    if make_default:
        d["default"] = name
    json.dump(d, open(path, "w", encoding="utf-8"), indent=1)
    return {"saved_in": path, "printers": list_printers()["printers"]}


def remove_printer(name):
    path, d = _load_all()
    before = len(d.get("printers") or [])
    d["printers"] = [p for p in d.get("printers") or [] if name.lower() not in
                     ((p.get("name") or "").lower(), (p.get("serial") or "").lower())]
    if len(d["printers"]) == before:
        raise env.ToolError(f"'{name}' is not among the added printers (the main one in the file is kept)")
    json.dump(d, open(path, "w", encoding="utf-8"), indent=1)
    return list_printers()


def save_ip(new_ip, serial=None):
    """Update the stored IP (after printer_discover) in the credentials file actually in use."""
    path, d = _load_all()
    if not serial or d.get("serial") == serial:
        d["ip"] = new_ip
    for p in d.get("printers") or []:
        if p.get("serial") == serial:
            p["ip"] = new_ip
    json.dump(d, open(path, "w", encoding="utf-8"), indent=1)
    return path


# ----------------------------------------------------------------------------- discovery (SSDP, UDP 2021)
def discover(seconds=12):
    """Listen for the printers' own SSDP announcements (sent every few seconds). No credentials needed."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("", 2021))
    s.settimeout(1)
    found, t0 = {}, time.time()
    try:
        while time.time() - t0 < seconds:
            try:
                data, addr = s.recvfrom(4096)
            except socket.timeout:
                continue
            txt = data.decode("utf-8", "replace")
            g = lambda k: (re.search(k + r":\s*(\S+)", txt) or [None, None])[1]
            sn = g("USN")
            if sn:
                found[sn] = {"serial": sn, "ip": addr[0], "model": g(r"DevModel\.bambu\.com"),
                             "name": g(r"DevName\.bambu\.com"), "connect": g(r"DevConnect\.bambu\.com")}
    finally:
        s.close()
    return list(found.values())


# ----------------------------------------------------------------------------- minimal MQTT 3.1.1 session
def _varlen(n):
    out = bytearray()
    while True:
        b = n % 128
        n //= 128
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _str(s):
    b = s.encode("utf-8")
    return struct.pack("!H", len(b)) + b


def _packet(kind, body):
    return bytes([kind]) + _varlen(len(body)) + body


class Session:
    """One MQTT connection to a printer: subscribe to its reports, publish requests/commands."""

    def __init__(self, c, timeout=15):
        self.c, self.timeout = c, timeout
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # the printer uses a self-signed certificate
        host = c.get("host") or c["ip"]          # cloud: host = <region>.mqtt.bambulab.com, user u_<uid>, token
        if c.get("host"):
            ctx = ssl.create_default_context()  # the cloud broker has a real certificate: verify it
        raw = socket.create_connection((host, 8883), timeout=timeout)
        self.sock = ctx.wrap_socket(raw, server_hostname=host)
        self.pid = 1
        cid = "bambu-mcp-%d" % (int(time.time() * 1000) % 1000000)
        connect = _str("MQTT") + bytes([4, 0xC2]) + struct.pack("!H", 60) + _str(cid) + \
            _str(c.get("user") or "bblp") + _str(c.get("password") or c["access_code"])
        self.sock.sendall(_packet(0x10, connect))
        kind, body = self._read()
        if kind >> 4 != 2 or len(body) < 2:
            raise env.ToolError("unexpected MQTT reply to CONNECT")
        if body[1] != 0:
            reasons = {4: "wrong access code", 5: "not authorized (LAN access disabled?)"}
            raise env.ToolError(f"printer refused the connection: {reasons.get(body[1], 'code %d' % body[1])}")
        self.sock.sendall(_packet(0x82, struct.pack("!H", 1) + _str(f"device/{c['serial']}/report") + b"\x00"))

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def close(self):
        try:
            self.sock.sendall(b"\xe0\x00")
        except OSError:
            pass
        self.sock.close()

    def _recv_exact(self, n):
        buf = bytearray()
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise env.ToolError("printer closed the connection")
            buf += chunk
        return bytes(buf)

    def _read(self):
        first = self._recv_exact(1)[0]
        mult, length = 1, 0
        while True:
            b = self._recv_exact(1)[0]
            length += (b & 0x7F) * mult
            if not b & 0x80:
                break
            mult *= 128
        return first, self._recv_exact(length)

    def publish(self, obj, qos=0):
        topic = _str(f"device/{self.c['serial']}/request")
        payload = json.dumps(obj).encode()
        if qos:
            self.pid = self.pid % 65000 + 1
            self.sock.sendall(_packet(0x32, topic + struct.pack("!H", self.pid) + payload))
        else:
            self.sock.sendall(_packet(0x30, topic + payload))

    def messages(self, seconds):
        """Yield decoded report messages for up to `seconds`."""
        deadline = time.time() + seconds
        while time.time() < deadline:
            self.sock.settimeout(max(0.2, deadline - time.time()))
            try:
                kind, body = self._read()
            except (socket.timeout, TimeoutError):
                return
            if kind >> 4 != 3:
                continue
            tlen = struct.unpack("!H", body[:2])[0]
            off = 2 + tlen + (2 if (kind >> 1) & 3 else 0)
            try:
                yield json.loads(body[off:].decode("utf-8", "replace"))
            except ValueError:
                continue

    def pushall(self):
        self.publish({"pushing": {"sequence_id": str(next(_seq)), "command": "pushall"}})
        for msg in self.messages(self.timeout):
            p = msg.get("print") or {}
            if p.get("command") == "push_status" and ("ams" in p or "gcode_state" in p) and len(p) > 20:
                return msg
        raise env.ToolError("no full status report from the printer within %ds" % self.timeout)

    def command(self, section, payload, wait=8, qos=1):
        """Send {section: payload} with a fresh sequence_id; return the printer's reply for that command
        (matched on command + sequence_id) or {'reply': None} if none came within `wait` seconds."""
        seq = str(next(_seq))
        body = dict(payload, sequence_id=seq)
        self.publish({section: body}, qos)
        sent = {section: body}
        for msg in self.messages(wait):
            for sec, p in msg.items():
                if isinstance(p, dict) and p.get("command") == payload.get("command") and \
                        str(p.get("sequence_id")) == seq:
                    return {"sent": _redact(sent), "reply": p}
        return {"sent": _redact(sent), "reply": None}


def _redact(obj):
    s = json.dumps(obj)
    return json.loads(re.sub(r'("(?:access_code|password|token)":\s*")[^"]*"', r'\1***"', s))


def connect(name=None, timeout=15):
    """Open a Session, rediscovering a changed IP once."""
    c = _creds(name)
    try:
        return Session(c, timeout)
    except (socket.timeout, ConnectionError, OSError) as e:
        hit = next((d for d in discover(8) if d["serial"] == c["serial"]), None)
        if not hit or hit["ip"] == c["ip"]:
            raise env.ToolError(f"cannot reach the printer at {c['ip']}:8883 ({e}) and it does not announce itself "
                                f"on this network: is it on, and is this PC on the home network?")
        save_ip(hit["ip"], c["serial"])
        c["ip"] = hit["ip"]
        return Session(c, timeout)


def report(name=None):
    """(credentials, raw 'print' report)."""
    with connect(name) as s:
        return s.c, s.pushall()["print"]


# ----------------------------------------------------------------------------- summary
def _color(c):
    return ("#" + c[:6].upper()) if c and len(c) >= 6 else None


def _tray(t):
    if not t or not t.get("tray_type"):
        return {"empty": True}
    rem = t.get("remain")
    rfid = bool((t.get("tag_uid") or "").strip("0"))
    # without an RFID tag (external spool, third-party filament) the printer reports remain 0 = unknown
    known = isinstance(rem, int) and rem >= 0 and (rfid or rem > 0)
    out = {"type": t.get("tray_type"), "name": t.get("tray_sub_brands") or None, "color": _color(t.get("tray_color")),
           "filament_id": t.get("tray_info_idx") or None, "rfid": rfid,
           "remain_pct": rem if known else None,
           "nozzle_temp": [t.get("nozzle_temp_min"), t.get("nozzle_temp_max")]}
    if known and isinstance(t.get("remain_g"), (int, float)):
        out["remain_g"] = t["remain_g"]
    return out


# Bambu firmware/Studio convention (H2D): extruder 0 = main = RIGHT nozzle, 1 = deputy = LEFT nozzle;
# external spool ids: 255 = main (right), 254 = deputy (left).
_SIDE = {0: "right", 1: "left"}
SIDE_TO_EXTRUDER = {"right": 0, "left": 1}
_EXT_SIDE = {"255": "right", "254": "left"}
SPEED = {1: "silent", 2: "standard", 3: "sport", 4: "ludicrous"}


def _bits(hexstr, start, count):
    try:
        return (int(hexstr, 16) >> start) & ((1 << count) - 1)
    except (TypeError, ValueError):
        return None


def ams_nozzle(info):
    """AMS 'info' flags (DevFilaSystem.cpp): bits 8-11 = extruder the unit feeds (0 right, 1 left, 0xE shared)."""
    e = _bits(info, 8, 4)
    return _SIDE.get(e, "both" if e == 0xE else None)


def _loaded(stat_slot):
    """extruder 'snow' = (ams_id << 8) | slot; 0xFF.. = nothing / external."""
    if not isinstance(stat_slot, int):
        return None
    ams_id, slot = stat_slot >> 8, stat_slot & 0xFF
    if ams_id == 0xFF or slot == 0xFF:
        return None
    if ams_id in (254, 255):
        return {"external": _EXT_SIDE.get(str(ams_id))}
    return {"ams": ams_id, "slot": slot + 1}


def summarize(c, p):
    out = {"name": c.get("name"), "serial": c["serial"], "ip": c["ip"], "state": p.get("gcode_state"),
           "job": p.get("subtask_name") or None, "progress_pct": p.get("mc_percent"),
           "remaining_min": p.get("mc_remaining_time"), "layer": [p.get("layer_num"), p.get("total_layer_num")],
           "speed": SPEED.get(p.get("spd_lvl"), p.get("spd_lvl")),
           "temps": {"bed": p.get("bed_temper"), "bed_target": p.get("bed_target_temper"),
                     "chamber": p.get("chamber_temper")}}
    errs = hms.decode_hms(c["serial"], p.get("hms"))
    perr = hms.decode_print_error(c["serial"], p.get("print_error"))
    out["errors"] = {"hms": errs, "print_error": perr} if (errs or perr) else None
    ams = p.get("ams") or {}
    units = []
    for u in ams.get("ams") or []:
        units.append({"id": u.get("id"), "nozzle": ams_nozzle(u.get("info")),
                      "humidity_level": u.get("humidity"), "humidity_pct": u.get("humidity_raw"),
                      "temp": u.get("temp"), "drying": bool(_bits(u.get("info"), 4, 4)),
                      "dry_time_left_min": u.get("dry_time") or None,
                      "trays": [dict(slot=int(t.get("id", 0)) + 1, **_tray(t)) for t in u.get("tray") or []]})
    out["ams"] = units
    ext = p.get("vir_slot") or ([p["vt_tray"]] if p.get("vt_tray") else [])
    out["external_spools"] = [dict(side=_EXT_SIDE.get(str(t.get("id")), str(t.get("id"))), **_tray(t)) for t in ext]
    dev = p.get("device") or {}
    if out["temps"]["chamber"] is None:  # H2D: chamber sensor reported under device.ctc
        out["temps"]["chamber"] = ((dev.get("ctc") or {}).get("info") or {}).get("temp")
    exts = {e.get("id"): e for e in (dev.get("extruder") or {}).get("info") or []}
    noz = (dev.get("nozzle") or {}).get("info") or []
    if noz:
        out["nozzles"] = []
        for n in noz:
            e = exts.get(n.get("id")) or {}
            out["nozzles"].append({"side": _SIDE.get(n.get("id"), n.get("id")), "diameter": n.get("diameter"),
                                   "type": n.get("type"), **_packed_temp(e.get("temp")),
                                   "loaded": _loaded(e.get("snow"))})
    lights = {l.get("node"): l.get("mode") for l in p.get("lights_report") or []}
    if lights:
        out["lights"] = lights
    ip = p.get("ipcam") or {}
    out["camera"] = {"lan_liveview": ip.get("rtsp_url") not in (None, "disable"), "timelapse": ip.get("timelapse"),
                     "recording": ip.get("ipcam_record")}
    out["skipped_objects"] = p.get("s_obj") or []
    return out


def status(raw=False, name=None, cloud_fallback=True):
    """LAN status; if the printer is not reachable on this network (away from home, work PC) or this PC has no
    LAN credentials, falls back to the Bambu cloud when cloud_login was done on this PC. 'via' says which."""
    try:
        c, p = report(name)
        res = p if raw else summarize(c, p)
        if not raw:
            res["via"] = "lan"
        return res
    except env.ToolError as lan_err:
        if not cloud_fallback:
            raise
        from . import cloud
        try:
            serial = _creds(name)["serial"]
        except env.ToolError:
            serial = None
        try:
            res = cloud.cloud_status(serial=serial, raw=raw)
        except env.ToolError as cloud_err:
            raise env.ToolError(f"LAN: {lan_err} | cloud fallback: {cloud_err}")
        if not raw:
            res["via"] = "cloud"
            res["lan_unreachable"] = str(lan_err)[:200]
        return res


def _packed_temp(v):
    """H2D firmware packs two temperatures in one int: (target << 16) | current, in deg C.
    Verified 2026-12-20: device.bed.info.temp 4587590 = 70/70 = bed_temper/bed_target_temper; left extruder
    1638448 -> current 48, target 25 = nozzle_temper/nozzle_target_temper."""
    if not isinstance(v, int) or v < 0:
        return {"temp": v, "target": None}
    return {"temp": v & 0xFFFF, "target": (v >> 16) & 0xFFFF}
