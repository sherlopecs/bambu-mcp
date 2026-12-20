"""Compare variants of one project (layer height, walls, supports, filament map...): each variant is a copy of the
project changed with project_set, sliced headless (GUI-equivalent numbers) and measured: time, grams, filament
changes, purge/prime-tower waste, cost. Ideas from JohanRouyer (compare_slices), fatia-mcp (scenarios) and
jeff-roche/orca-mcp (parameter sweep)."""
import os, shutil
from . import env, projects, slicer, preflight


def compare(path, variants, plate=1):
    if not os.path.exists(path):
        raise env.ToolError(f"file not found: {path}")
    if not variants or len(variants) > 8:
        raise env.ToolError("give 1-8 variants: [{name, process?, process_preset?, filaments?, plate?, objects?}]")
    work = env.new_work_dir("compare")
    rows = []
    for i, v in enumerate([{"name": "as is"}] + list(variants)):
        name = v.get("name") or f"variant {i}"
        dst = os.path.join(work, f"v{i}.3mf")
        try:
            if i == 0:
                shutil.copy2(path, dst)
            else:
                projects.modify(path, dst, v.get("process_preset"), v.get("process"), v.get("filaments"),
                                v.get("printer"), v.get("project"), v.get("plate"), v.get("objects"), True)
            s = slicer.slice_project(dst, int(plate), "gui", analyze=False)
            if s.get("error") or not s.get("sliced_3mf"):
                rows.append({"variant": name, "error": str(s.get("error"))[:300]})
                continue
            job = preflight.job_info(s["sliced_3mf"], plate)
            w = preflight.waste(job["sliced"], job["plate_gcode"])
            c = preflight.cost(job, w)
            p = next((x for x in s["plates"] if x.get("plate") == job["plate"]), s["plates"][0])
            rows.append({"variant": name, "changes": {k: v.get(k) for k in ("process_preset", "process", "filaments",
                                                                            "plate", "objects") if v.get(k)},
                         "time_min": round(p["predicted_s"] / 60, 1), "grams": round(job["weight_g"], 2),
                         "grams_per_filament": p.get("filaments_g"), "filament_changes": w["filament_changes"],
                         "waste_g": c.get("waste_g"), "cost_eur": c["total_eur"], "warning": p.get("warning"),
                         "sliced": s["sliced_3mf"]})
        except env.ToolError as e:
            rows.append({"variant": name, "error": str(e)[:300]})
    base = rows[0] if "time_min" in rows[0] else None
    if base:
        for r in rows[1:]:
            if "time_min" in r:
                r["vs_as_is"] = {"time_min": round(r["time_min"] - base["time_min"], 1),
                                 "grams": round(r["grams"] - base["grams"], 2),
                                 "cost_eur": round(r["cost_eur"] - base["cost_eur"], 2)}
    return {"project": path, "plate": plate, "variants": rows, "work_dir": work}
