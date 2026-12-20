"""Job preflight: what a sliced plate needs vs what the printer has loaded, plus cost and waste.

- Filaments per plate come from Metadata/slice_info.config (tray_info_idx = Bambu filament id, colour, used_g) and
  filament_maps (1 = left nozzle, 2 = right on H2D).
- The live AMS comes from printer_status: tray filament id, colour, remaining grams, the nozzle each AMS feeds.
- A tray is acceptable only on the AMS feeding the nozzle the slicer assigned (H2D: AMS 0 -> left, AMS 1 -> right).
- The resulting ams_mapping (one entry per PROJECT filament: global tray ams*4+slot-1, -1 unused) is what
  project_file needs to start the job.
- Waste: G-code between '; VFLUSH_START' and '; VFLUSH_END' (purge into the chute) and the 'Prime tower' feature.
- Cost: filament_cost (EUR/kg, from the filament presets) unless config/filament_prices.json overrides it
  ({"GFG03": 22.99, "PETG": 19.99, ...}: by filament id first, then by type).
Ideas from DMontgomery40, abdel-darwish-27, FireBall1725 (AMS checks) and fatia-mcp / bambu-sentinel (cost, waste).
"""
import io, json, math, os, re, zipfile
from collections import defaultdict
from . import env, printer, slicer

PRICES = os.path.join(printer.PROJECT_DIR, "config", "filament_prices.json")
NOZZLE = {"1": "left", "2": "right"}


def _hex(c):
    c = (c or "").lstrip("#")[:6]
    try:
        return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return None


def colour_distance(a, b):
    a, b = _hex(a), _hex(b)
    if not a or not b:
        return 999
    return round(math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b))), 1)


def _cfg_list(v):
    if isinstance(v, list):
        return v
    return [x.strip() for x in str(v or "").split(",")] if v not in (None, "") else []


def sliced_file(path, plate=1):
    """Return a sliced .gcode.3mf for `path` (slicing a project first, GUI mode, that plate only)."""
    if not os.path.exists(path):
        raise env.ToolError(f"file not found: {path}")
    with zipfile.ZipFile(path) as z:
        if any(re.fullmatch(r"Metadata/plate_\d+\.gcode", n) for n in z.namelist()):
            return path, None
    s = slicer.slice_project(path, int(plate or 1), "gui", analyze=False)
    if s.get("error") or not s.get("sliced_3mf"):
        raise env.ToolError("slicing failed: " + str(s.get("error")))
    return s["sliced_3mf"], s


def job_info(path, plate=1):
    sliced, s = sliced_file(path, plate)
    with zipfile.ZipFile(sliced) as z:
        names = z.namelist()
        gcs = sorted(n for n in names if re.fullmatch(r"Metadata/plate_\d+\.gcode", n))
        g = f"Metadata/plate_{plate}.gcode" if f"Metadata/plate_{plate}.gcode" in gcs else gcs[0]
        pidx = int(re.search(r"plate_(\d+)", g).group(1))
        info = z.read("Metadata/slice_info.config").decode("utf-8")
        cfg = json.loads(z.read("Metadata/project_settings.config")) if \
            "Metadata/project_settings.config" in names else {}
    blocks = re.findall(r"<plate>(.*?)</plate>", info, re.S)
    blk = next((b for b in blocks if re.search(rf'key="index" value="{pidx}"', b)), blocks[0] if blocks else "")
    meta = dict(re.findall(r'<metadata key="([^"]+)" value="([^"]*)"', blk))
    fmaps = meta.get("filament_maps", "").split()
    fils = []
    for m in re.finditer(r"<filament ([^>]*)/>", blk):
        a = dict(re.findall(r'(\w+)="([^"]*)"', m.group(1)))
        fid = int(a["id"])
        fils.append({"filament": fid, "filament_id": a.get("tray_info_idx"), "type": a.get("type"),
                     "color": a.get("color"), "used_g": float(a.get("used_g") or 0),
                     "nozzle": NOZZLE.get(fmaps[fid - 1]) if fid - 1 < len(fmaps) else None,
                     "preset": (_cfg_list(cfg.get("filament_settings_id")) or [None] * fid)[fid - 1]
                     if fid - 1 < len(_cfg_list(cfg.get("filament_settings_id"))) else None})
    objs = [{"id": int(i), "name": n, "skipped": sk == "true"} for i, n, sk in
            re.findall(r'<object identify_id="(\d+)" name="([^"]*)" skipped="(\w+)"', blk)]
    return {"source": path, "sliced": sliced, "plate": pidx, "plate_gcode": g,
            "predicted_min": round(int(meta.get("prediction", 0)) / 60) if meta.get("prediction") else None,
            "weight_g": float(meta.get("weight", 0) or 0), "filaments": fils, "objects": objs,
            "project_filaments": len(_cfg_list(cfg.get("filament_settings_id"))) or len(fmaps),
            "cfg": {k: cfg.get(k) for k in ("filament_cost", "filament_density", "filament_diameter",
                                            "filament_type", "printer_model", "filament_settings_id")}}


def waste(sliced, gcode_name):
    """Grams purged (VFLUSH blocks) and printed as prime tower, per filament, and tool changes."""
    with zipfile.ZipFile(sliced) as z, io.TextIOWrapper(z.open(gcode_name), encoding="utf-8", errors="replace") as fh:
        flush, tower, changes = defaultdict(float), defaultdict(float), 0
        tool, in_flush, feat, last_m620 = None, False, None, None
        dens, diam = [], []
        for line in fh:
            if line.startswith(";"):
                s = line[1:].strip()
                if s.startswith("VFLUSH_START"):
                    in_flush = True
                elif s.startswith("VFLUSH_END"):
                    in_flush = False
                elif s.startswith("FEATURE:"):
                    feat = s.split(":", 1)[1].strip()
                elif s.startswith("filament_density ="):
                    dens = [float(x) for x in s.split("=", 1)[1].split(",") if x.strip()]
                elif s.startswith("filament_diameter ="):
                    diam = [float(x) for x in s.split("=", 1)[1].split(",") if x.strip()]
                continue
            c = line.split(";", 1)[0].strip()
            if not c:
                continue
            h = c.split(" ", 1)[0]
            if h == "M620.10" and " A1" in c:
                # H2D: the firmware purges L mm of the NEW filament into the chute (L0 = nozzle switch, no purge)
                m = re.search(r"\bL(\d*\.?\d+)", c)
                nxt = re.search(r"\bM620 S(\d+)", last_m620 or "")
                if m and nxt:
                    flush[int(nxt.group(1))] += float(m.group(1))
                continue
            if h == "M620" and c.startswith("M620 S"):
                last_m620 = c
            if h[0] == "T" and h[1:].isdigit() and int(h[1:]) < 64:
                t = int(h[1:])
                if tool is not None and t != tool:
                    changes += 1
                tool = t
            elif h in ("G1", "G0", "G2", "G3") and "E" in c:
                m = re.search(r"E(-?\d*\.?\d+)", c)
                e = float(m.group(1)) if m else 0
                if e > 0 and tool is not None:
                    if in_flush:
                        flush[tool] += e
                    elif feat == "Prime tower":
                        tower[tool] += e

    def grams(mm, t):
        d = diam[t] if t < len(diam) else 1.75
        rho = dens[t] if t < len(dens) else 1.25
        return mm * math.pi * (d / 2) ** 2 * rho / 1000

    tools = sorted(set(flush) | set(tower))
    per = {f"F{t + 1}": {"flush_g": round(grams(flush[t], t), 2), "prime_tower_g": round(grams(tower[t], t), 2)}
           for t in tools}
    return {"filament_changes": changes, "per_filament": per,
            "flush_g": round(sum(grams(flush[t], t) for t in flush), 2),
            "prime_tower_g": round(sum(grams(tower[t], t) for t in tower), 2)}


def _prices():
    try:
        return json.load(open(PRICES, encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def cost(job, w=None):
    over = _prices()
    costs = [float(x) for x in _cfg_list(job["cfg"].get("filament_cost")) if x]
    rows, total = [], 0.0
    for f in job["filaments"]:
        i = f["filament"] - 1
        eur_kg = over.get(f.get("filament_id") or "") or over.get(f.get("type") or "") or \
            (costs[i] if i < len(costs) else None)
        c = round(f["used_g"] / 1000 * eur_kg, 2) if eur_kg else None
        total += c or 0
        rows.append({"filament": f["filament"], "used_g": f["used_g"], "eur_per_kg": eur_kg, "eur": c})
    out = {"per_filament": rows, "total_eur": round(total, 2),
           "price_source": "config/filament_prices.json" if over else "filament_cost of the presets (Studio default "
                                                                       "13.99 unless set): edit config/filament_prices.json"}
    if w:
        wg = w["flush_g"] + w["prime_tower_g"]
        out["waste_g"] = round(wg, 2)
        out["waste_pct_of_weight"] = round(100 * wg / job["weight_g"], 1) if job["weight_g"] else None
    return out


def match_ams(job, status):
    """Best tray for each used filament on the AMS feeding its nozzle. Returns (rows, ams_mapping, problems)."""
    trays = []
    for u in status.get("ams") or []:
        for t in u["trays"]:
            if not t.get("empty"):
                trays.append(dict(t, ams=int(u["id"]), nozzle_feed=u.get("nozzle")))
    rows, problems = [], []
    mapping = [-1] * max(job["project_filaments"], max((f["filament"] for f in job["filaments"]), default=0))
    used_trays = {}
    for f in job["filaments"]:
        cands = []
        for t in trays:
            if t["nozzle_feed"] not in (f["nozzle"], "both", None):
                continue
            score = (0 if t.get("filament_id") == f.get("filament_id") else
                     1 if (t.get("type") or "").upper() == (f.get("type") or "").upper() else 9,
                     colour_distance(t.get("color"), f.get("color")))
            cands.append((score, t))
        cands.sort(key=lambda x: x[0])
        row = {"filament": f["filament"], "needs": {k: f.get(k) for k in ("type", "filament_id", "color", "used_g",
                                                                          "nozzle")}}
        if not cands or cands[0][0][0] == 9:
            elsewhere = [t for t in trays if t.get("filament_id") == f.get("filament_id") and
                         colour_distance(t.get("color"), f.get("color")) < 40]
            msg = f"F{f['filament']} ({f.get('type')} {f.get('color')}) needs the {f['nozzle']} nozzle: no matching " \
                  f"spool on the AMS feeding it"
            if elsewhere:
                msg += f" (it is in AMS {elsewhere[0]['ams']} slot {elsewhere[0]['slot']}, which feeds the " \
                       f"{elsewhere[0]['nozzle_feed']} nozzle: move the spool or change the filament map)"
            problems.append(msg)
            row["tray"] = None
        else:
            (kind, dist), t = cands[0]
            gidx = t["ams"] * 4 + t["slot"] - 1
            mapping[f["filament"] - 1] = gidx
            row["tray"] = {"ams": t["ams"], "slot": t["slot"], "name": t.get("name"), "color": t.get("color"),
                           "remain_g": t.get("remain_g"), "colour_distance": dist}
            if kind == 1:
                problems.append(f"F{f['filament']}: same type but different filament ({t.get('name')} instead of "
                                f"{f.get('preset') or f.get('filament_id')})")
            if dist >= 40:
                problems.append(f"F{f['filament']}: colour differs ({t.get('color')} loaded, {f.get('color')} "
                                f"sliced)")
            need = f["used_g"] + used_trays.get(gidx, 0)
            used_trays[gidx] = need
            if t.get("remain_g") is not None and t["remain_g"] < need * 1.05 + 5:
                problems.append(f"F{f['filament']}: AMS {t['ams']} slot {t['slot']} has ~{t['remain_g']} g, the job "
                                f"needs {round(need, 1)} g (+5% margin): it will run out")
        rows.append(row)
    return rows, mapping, problems


def preflight(path, plate=1, name=None):
    job = job_info(path, plate)
    w = waste(job["sliced"], job["plate_gcode"])
    st = printer.status(name=name)
    rows, mapping, problems = match_ams(job, st)
    notes = []
    by_noz = defaultdict(list)
    for f in job["filaments"]:
        by_noz[f["nozzle"]].append(f["filament"])
    for noz, fl in by_noz.items():
        if len(fl) > 1 and w["filament_changes"] > 20:
            notes.append(f"filaments {fl} share the {noz} nozzle and the job has {w['filament_changes']} filament "
                         f"changes: consider feeding them to different nozzles")
    if st.get("state") not in ("IDLE", "FINISH", "FAILED"):
        notes.append(f"printer is {st.get('state')} (job {st.get('job')})")
    if st.get("errors"):
        notes.append("printer reports errors: " + json.dumps(st["errors"], ensure_ascii=False))
    return {"file": job["source"], "sliced": job["sliced"], "plate": job["plate"], "predicted_min": job["predicted_min"],
            "weight_g": job["weight_g"], "objects": job["objects"], "filaments": rows, "ams_mapping": mapping,
            "waste": w, "cost": cost(job, w), "printer_state": st.get("state"),
            "verdict": "OK" if not problems else "PROBLEMS", "problems": problems, "notes": notes}
