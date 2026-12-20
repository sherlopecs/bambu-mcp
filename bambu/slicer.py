"""Headless slicing with the Bambu Studio CLI, matching the GUI's numbers.

Verified on 02.09.01.70 (fingertip project: CLI 37m34s / 3.47+0.53 g == GUI):
- The CLI needs paths WITHOUT spaces -> the project is copied to a temp folder.
- '--slice N' produces output only together with '--export-3mf'.
- Without --no-check the CLI uses the cloud-upload prime volume (filament_prime_volume=45 instead of the project's
  value) -> slightly different times/grams. mode='gui' uses --no-check (GUI-equivalent numbers, no G-code path
  conflict check); mode='strict' runs the upload checks (conflicts, unprintable areas) with the upload prime volume.
- The GUI normalizes at slice time (DynamicPrintConfig::normalize_fdm_2): with the prime tower in use,
  independent_support_layer_height is forced off. The CLI does not: we apply it to the temp copy.
- Runs fine while the GUI is open (separate process, no window).
"""
import json, os, shutil, subprocess, time, zipfile
from . import env, gcode
from .projects import Project, n_filaments, _used_filaments


def _gui_normalize(src, dst):
    pr = Project(src)
    cfg = pr.cfg
    changes = []
    if cfg is not None:
        used = _used_filaments(cfg, pr.objects())
        if str(cfg.get("enable_prime_tower", "0")) == "1" and len(used) > 1:
            if str(cfg.get("independent_support_layer_height", "0")) == "1":
                cfg["independent_support_layer_height"] = "0"
                changes.append("independent_support_layer_height=0 (prime tower in use, as the GUI does)")
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zo:
        for it in pr.z.infolist():
            data = pr.z.read(it.filename)
            if it.filename == "Metadata/project_settings.config" and changes:
                data = json.dumps(cfg, indent=4).encode("utf-8")
            zo.writestr(it, data)
    pr.z.close()
    return changes


def slice_project(path, plate=0, mode="gui", timeout=1200, analyze=True):
    if not os.path.exists(env.STUDIO_EXE):
        raise env.ToolError(f"Bambu Studio not found at {env.STUDIO_EXE}")
    work = env.new_work_dir("slice")
    src = os.path.join(work, "in.3mf")
    changes = _gui_normalize(path, src) if mode == "gui" else (shutil.copy2(path, src) and [])
    out_dir = os.path.join(work, "out")
    os.makedirs(out_dir, exist_ok=True)
    args = [env.STUDIO_EXE]
    if mode == "gui":
        args.append("--no-check")
    args += ["--slice", str(int(plate)), "--export-3mf", "sliced.gcode.3mf", "--outputdir", "out", "in.3mf"]
    t0 = time.time()
    try:
        r = subprocess.run(args, cwd=work, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise env.ToolError(f"slicing exceeded {timeout}s (work folder {work})")
    dt = round(time.time() - t0, 1)
    res_path = os.path.join(out_dir, "result.json")
    result = json.load(open(res_path, encoding="utf-8")) if os.path.exists(res_path) else {}
    rep = {"mode": mode, "seconds": dt, "work_dir": work, "gui_normalization": changes,
           "cli_result": result.get("error_string"), "return_code": result.get("return_code", r.returncode)}
    plates = []
    for sp in result.get("sliced_plates", []):
        pid = sp.get("id")
        info = {"plate": pid, "predicted_s": round(sp.get("main_predication", 0)),
                "warning": sp.get("warning_message") or None,
                "filaments_g": {f"F{f['id']}": round(f.get("total_used_g", 0), 2) for f in sp.get("filaments", [])},
                "objects": [o.get("name") for o in sp.get("objects", [])]}
        g = os.path.join(out_dir, f"plate_{pid}.gcode")
        if os.path.exists(g):
            info["gcode"] = g
            if analyze:
                info["analysis"] = gcode.summarize(g)
        plates.append(info)
    rep["plates"] = plates
    exported = os.path.join(out_dir, "sliced.gcode.3mf")
    rep["sliced_3mf"] = exported if os.path.exists(exported) else None
    if result.get("return_code", 0) != 0 or not plates:
        err = (r.stderr or b"").decode("utf-8", "replace")[-800:]
        rep["error"] = result.get("error_string") or err or "no output (see work_dir)"
    return rep
