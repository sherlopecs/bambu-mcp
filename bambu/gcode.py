"""G-code analysis for Bambu Studio output (plain .gcode or .gcode.3mf with Metadata/plate_N.gcode).

Markers used by Bambu Studio: '; Z_HEIGHT: z', '; LAYER_HEIGHT: h', '; FEATURE: name', 'T<n>' tool (= filament
index, 0-based), relative extrusion (M83). The config block at the end has '; key = value' lines.
filament_map (1-based per filament): 1 = left nozzle, 2 = right nozzle on H2D.
"""
import io, math, os, re, zipfile
from collections import defaultdict
from . import env

NOZZLE_NAME = {1: "left", 2: "right"}


def _open_lines(path, plate=1):
    if path.lower().endswith(".3mf"):
        z = zipfile.ZipFile(path)
        name = f"Metadata/plate_{plate}.gcode"
        if name not in z.namelist():
            cands = [n for n in z.namelist() if n.endswith(".gcode")]
            if not cands:
                raise env.ToolError(f"{path} contains no G-code (not sliced?)")
            name = cands[0]
        return io.TextIOWrapper(z.open(name), encoding="utf-8", errors="replace")
    return open(path, encoding="utf-8", errors="replace")


_num = re.compile(r"([XYZEIJF])(-?\d*\.?\d+)")


class Parsed:
    pass


def parse(path, plate=1, box=None, keep_moves_z=None):
    """Single pass over the G-code. box=(x0,y0,x1,y1) restricts the per-layer region statistics;
    keep_moves_z=(z0,z1) keeps extrusion segments in that z range (for layer images)."""
    p = Parsed()
    p.header, p.config = {}, {}
    p.layers = []                       # (z, height)
    p.ext = defaultdict(float)          # (tool, feature) -> extruded filament mm
    p.layer_feat = defaultdict(lambda: defaultdict(float))   # z -> (tool, feature) -> mm of path
    p.region = defaultdict(lambda: defaultdict(float))       # z -> (tool, feature) -> path mm inside box
    p.tool_seq = []                     # (z, tool) at each change
    p.temps = defaultdict(set)          # 'M104 Tn' -> set of temps
    p.bed = set()
    p.moves = []                        # (z, tool, feature, x0, y0, x1, y1) if keep_moves_z
    x = y = z = 0.0
    tool, feat, cur_z = None, None, 0.0
    in_cfg = False
    with _open_lines(path, plate) as fh:
        for line in fh:
            if line.startswith(";"):
                s = line[1:].strip()
                if s.startswith("Z_HEIGHT:"):
                    cur_z = float(s.split(":", 1)[1])
                elif s.startswith("LAYER_HEIGHT:"):
                    p.layers.append((cur_z, float(s.split(":", 1)[1])))
                elif s.startswith("FEATURE:"):
                    feat = s.split(":", 1)[1].strip()
                elif s.startswith("CONFIG_BLOCK_START"):
                    in_cfg = True
                elif s.startswith("CONFIG_BLOCK_END"):
                    in_cfg = False
                elif " = " in s and (in_cfg or len(p.header) < 400):
                    k, v = s.split(" = ", 1)
                    if re.fullmatch(r"[a-z0-9_]+", k):
                        p.config[k] = v
                elif ":" in s and len(p.layers) == 0:
                    for part in s.split(";"):                       # 'model printing time: ..; total estimated time: ..'
                        if ":" in part:
                            a, b = part.split(":", 1)
                            if a.strip() in ("model printing time", "total estimated time", "total layer number",
                                             "total filament weight [g]", "total filament length [mm]",
                                             "max_z_height"):
                                p.header[a.strip()] = b.strip()
                continue
            c = line.split(";", 1)[0].strip()
            if not c:
                continue
            head = c.split(" ", 1)[0]
            if head[0] == "T" and head[1:].isdigit():
                t = int(head[1:])
                if t < 64:
                    if tool is not None and t != tool:
                        p.tool_seq.append((cur_z, t))
                    tool = t
                continue
            if head in ("G0", "G1", "G2", "G3"):
                vals = dict(_num.findall(c))
                nx = float(vals["X"]) if "X" in vals else x
                ny = float(vals["Y"]) if "Y" in vals else y
                if "Z" in vals:
                    z = float(vals["Z"])
                e = float(vals.get("E", 0) or 0)
                if e > 0 and head != "G0" and feat:
                    seg = math.hypot(nx - x, ny - y)
                    key = (tool, feat)
                    p.ext[key] += e
                    p.layer_feat[cur_z][key] += seg
                    if box and seg > 0:
                        mx, my = (x + nx) / 2, (y + ny) / 2
                        if box[0] <= mx <= box[2] and box[1] <= my <= box[3]:
                            p.region[cur_z][key] += seg
                    if keep_moves_z and keep_moves_z[0] - 1e-6 <= cur_z <= keep_moves_z[1] + 1e-6:
                        p.moves.append((cur_z, tool, feat, x, y, nx, ny))
                x, y = nx, ny
            elif head in ("M104", "M109"):
                m = re.search(r"S(\d+)", c)
                tm = re.search(r"\bT(\d+)", c)
                if m and int(m.group(1)) > 0:
                    p.temps[f"{head} T{tm.group(1)}" if tm else head].add(int(m.group(1)))
            elif head in ("M140", "M190"):
                m = re.search(r"S(\d+)", c)
                if m and int(m.group(1)) > 0:
                    p.bed.add(int(m.group(1)))
    return p


def _ranges(zs, step=0.13):
    """Compress a sorted list of z values into [z0, z1] ranges."""
    out = []
    for zz in zs:
        if out and zz - out[-1][1] <= step + 1e-6:
            out[-1][1] = zz
        else:
            out.append([zz, zz])
    return [[round(a, 3), round(b, 3)] for a, b in out]


def _cfg_list(cfg, key):
    v = cfg.get(key)
    if v is None:
        return []
    return [x.strip().strip('"') for x in re.split(r'[;,]', v)]


def summarize(path, plate=1):
    p = parse(path, plate)
    cfg = p.config
    names = _cfg_list(cfg, "filament_settings_id")
    types = _cfg_list(cfg, "filament_type")
    colours = _cfg_list(cfg, "filament_colour")
    fmap = _cfg_list(cfg, "filament_map")
    used = sorted({t for (t, f) in p.ext if t is not None})
    fil = []
    for t in used:
        i = t
        fil.append({"filament": i + 1, "preset": names[i] if i < len(names) else None,
                    "type": types[i] if i < len(types) else None, "colour": colours[i] if i < len(colours) else None,
                    "nozzle": NOZZLE_NAME.get(int(fmap[i]), fmap[i]) if i < len(fmap) and fmap[i].isdigit() else None,
                    "extruded_mm": round(sum(v for (tt, f), v in p.ext.items() if tt == t), 1)})
    feats = defaultdict(dict)
    for (t, f), v in sorted(p.ext.items(), key=lambda kv: (kv[0][0] or 0, kv[0][1])):
        feats[f"filament {t + 1 if t is not None else '?'}"][f] = round(v, 1)
    # supports per height
    sup = defaultdict(list)
    for zz in sorted(p.layer_feat):
        for (t, f), v in p.layer_feat[zz].items():
            if "Support" in f and v > 0.5:
                sup[(f, t)].append(zz)
    support = [{"feature": f, "filament": t + 1 if t is not None else None, "z_ranges": _ranges(zs)}
               for (f, t), zs in sorted(sup.items(), key=lambda kv: (kv[0][0], kv[0][1] or 0))]
    # nozzle temperatures: in H2D G-code 'M104 T<p>' uses the PHYSICAL extruder p; physical_extruder_map maps
    # logical extruder (0 = left, 1 = right, as filament_map 1/2) -> physical index.
    phys = [int(x) for x in _cfg_list(cfg, "physical_extruder_map") if x.isdigit()]
    def nozzle_of_physical(pi):
        if pi in phys:
            return NOZZLE_NAME.get(phys.index(pi) + 1, f"extruder {pi}")
        return f"extruder {pi}"
    temps = {}
    for k, v in p.temps.items():
        m = re.match(r"(M10[49]) T(\d+)", k)
        if m:
            noz = nozzle_of_physical(int(m.group(2)))
            fils = [f["filament"] for f in fil if f["nozzle"] == noz]
            temps[f"{m.group(1)} {noz} nozzle (filament {fils})"] = sorted(v)
        else:
            temps[k + " (current nozzle)"] = sorted(v)
    checks = []
    st = {s["filament"] for s in support if s["feature"] == "Support interface"}
    model_tools = {t + 1 for (t, f) in p.ext if t is not None and f in ("Outer wall", "Inner wall")}
    if st and st & model_tools:
        checks.append(f"support interface printed with the model filament {sorted(st & model_tools)}: "
                      f"interfaces will bond to the part (expected a different, non-bonding material)")
    if fmap and len(set(int(x) for x in fmap if x.isdigit())) > 0:
        pass
    res = {
        "file": path, "plate": plate,
        "times": {k: v for k, v in p.header.items() if "time" in k},
        "weights_g_per_filament": p.header.get("total filament weight [g]"),
        "layers": len({round(zz, 4) for zz, _ in p.layers}), "max_z": p.header.get("max_z_height"),
        "layer_height": cfg.get("layer_height"), "first_layer_height": cfg.get("initial_layer_print_height"),
        "process_preset": cfg.get("print_settings_id"), "printer_preset": cfg.get("printer_settings_id"),
        "bed_type": cfg.get("curr_bed_type"), "filament_map_mode": cfg.get("filament_map_mode"),
        "filaments_used": fil,
        "filament_changes": len(p.tool_seq),
        "features_mm_by_filament": feats,
        "supports": support,
        "nozzle_temp_commands": temps,
        "bed_temps": sorted(p.bed),
        "key_settings": {k: cfg.get(k) for k in (
            "enable_support", "support_type", "support_filament", "support_interface_filament",
            "support_top_z_distance", "support_bottom_z_distance", "support_interface_top_layers",
            "support_interface_spacing", "support_base_pattern", "support_interface_pattern",
            "independent_support_layer_height", "enable_prime_tower", "wall_loops", "sparse_infill_density",
            "sparse_infill_pattern", "brim_type", "nozzle_temperature", "nozzle_temperature_initial_layer",
            "textured_plate_temp", "filament_map") if k in cfg},
        "checks": checks,
    }
    return res


def region_query(path, box, z_min=None, z_max=None, plate=1):
    """Path length extruded inside box=(x0,y0,x1,y1) per layer, filament and feature."""
    p = parse(path, plate, box=tuple(box))
    rows = []
    for zz in sorted(p.region):
        if (z_min is not None and zz < z_min - 1e-6) or (z_max is not None and zz > z_max + 1e-6):
            continue
        d = {f"F{t + 1 if t is not None else '?'} {f}": round(v, 2) for (t, f), v in p.region[zz].items() if v > 0}
        if d:
            rows.append({"z": zz, "mm": d})
    return {"box": box, "layers_with_extrusion": len(rows), "rows": rows[:400]}


FEATURE_COLOURS = {"Outer wall": "#ff7f0e", "Inner wall": "#ffbf7f", "Overhang wall": "#d62728",
                   "Sparse infill": "#8c564b", "Internal solid infill": "#9467bd", "Top surface": "#e377c2",
                   "Bottom surface": "#7f7f7f", "Bridge": "#17becf", "Gap infill": "#bcbd22",
                   "Support": "#2ca02c", "Support interface": "#1f77b4", "Support transition": "#98df8a",
                   "Prime tower": "#555555", "Brim": "#000000", "Skirt": "#000000"}


def layer_image(path, z, box=None, colour_by="feature", plate=1, out_png=None):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    p = parse(path, plate, keep_moves_z=(z - 0.0005, z + 0.0005))
    if not p.moves:
        zs = sorted(p.layer_feat)
        near = min(zs, key=lambda q: abs(q - z)) if zs else None
        raise env.ToolError(f"no extrusion at z={z}. Nearest layer z: {near}")
    fig, ax = plt.subplots(figsize=(9, 9))
    seen = {}
    pal = ["#1f77b4", "#d62728", "#2ca02c", "#9467bd", "#ff7f0e", "#8c564b"]
    for (zz, t, f, x0, y0, x1, y1) in p.moves:
        if box and not (box[0] <= (x0 + x1) / 2 <= box[2] and box[1] <= (y0 + y1) / 2 <= box[3]):
            continue
        lab = f if colour_by == "feature" else f"filament {t + 1}"
        col = FEATURE_COLOURS.get(f, "#333333") if colour_by == "feature" else pal[(t or 0) % len(pal)]
        ax.plot([x0, x1], [y0, y1], color=col, lw=0.8, label=None if lab in seen else lab)
        seen[lab] = True
    ax.set_aspect("equal")
    if box:
        ax.set_xlim(box[0], box[2]); ax.set_ylim(box[1], box[3])
    ax.set_title(f"layer z={z} ({colour_by})")
    ax.legend(loc="upper right", fontsize=8)
    ax.grid(alpha=0.25)
    out_png = out_png or os.path.join(env.new_work_dir("layer"), f"layer_{z}.png")
    fig.savefig(out_png, dpi=90, bbox_inches="tight")
    plt.close(fig)
    return out_png
