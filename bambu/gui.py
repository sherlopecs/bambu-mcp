"""Bambu Studio GUI: open/close safely, screenshots of the Studio window only, clicks by name or position.

Safety (enforced in ps/window.ps1): no clicks/keys while the Device tab is shown; no clicks on controls named
Print / Send / Stop / Pause / Resume / Load / Unload / Delete...; shortcuts that print are refused.
Exceptions (2026-12-20, user's request): click(name, job=<group>, confirm=True) lets ONLY that group's buttons
through: print (Print plate/Print all/Send; also plate_clear=True), send, control (Stop/Pause/Resume),
filament (Load/Unload), delete (Delete/Remove), device (Device tab, no blocked button). Any job also allows the
Device tab. Studio signs what it sends, so this works where MCP commands are refused, also away from home.
Studio has single_instance=false: launching a file while Studio runs opens a SECOND window with stale settings,
so studio_open refuses unless close_running=true.
"""
import json, os, time
from . import env


def _ps(*args, timeout=90):
    rc, out, err = env.run_ps("window.ps1", *args, timeout=timeout)
    try:
        data = json.loads(out) if out else {}
    except ValueError:
        raise env.ToolError(f"GUI helper failed (rc {rc}): {(err or out)[:400]}")
    if isinstance(data, dict) and data.get("error"):
        raise env.ToolError(data["error"])
    if rc not in (0,) and not data:
        raise env.ToolError(f"GUI helper failed (rc {rc}): {(err or out)[:400]}")
    return data


def status():
    wins = env.studio_windows()
    res = {"running": bool(wins), "windows": wins}
    if wins:
        res["info"] = _ps("-Action", "info", timeout=30)
        res["unsaved_changes"] = wins[0]["title"].startswith("*")
    return res


def screenshot(scale=0.6, crop=None):
    out = os.path.join(env.new_work_dir("shot"), "studio.png")
    args = ["-Action", "screenshot", "-Out", out, "-Scale", str(scale)]
    if crop:
        args += ["-Crop", ",".join(str(int(c)) for c in crop)]
    return _ps(*args)


def uia_list(name="", ocr=False):
    args = ["-Action", "uia_list"]
    if name:
        args += ["-Name", name]
    if ocr:
        args.append("-Ocr")
    return _ps(*args, timeout=120)


JOBS = ("print", "send", "control", "filament", "delete", "device")


def click(x=None, y=None, name=None, index=0, exact=False, double=False, right=False, wait_ms=1200,
          screenshot_after=True, scale=0.6, job=None, confirm=False, plate_clear=False):
    if job:
        if job not in JOBS:
            raise env.ToolError("job must be one of: " + ", ".join(JOBS))
        if not confirm:
            raise env.ToolError(f"Refused: job='{job}' needs confirm=true, only because the user asked for it "
                                "in this message.")
        if job == "print" and not plate_clear:
            raise env.ToolError("Refused: before pressing Print the user must say the build plate is clear "
                                "(plate_clear=true). Check the camera/cloud_status first.")
        if not name and job != "device":
            raise env.ToolError("job clicks must use the control name (e.g. 'Print plate', 'Send'), not x,y")
    out = os.path.join(env.new_work_dir("click"), "after.png") if screenshot_after else ""
    if name:
        args = ["-Action", "uia_click", "-Name", name, "-Index", str(index)]
        if exact:
            args.append("-Exact")
    else:
        if x is None or y is None:
            raise env.ToolError("give x,y (window-relative pixels, see studio_screenshot) or a control name")
        args = ["-Action", "click", "-X", str(int(x)), "-Y", str(int(y))]
    if job:
        args += ["-AllowJob", job]
    if double:
        args.append("-Double")
    if right:
        args.append("-Right")
    args += ["-WaitMs", str(int(wait_ms)), "-Scale", str(scale)]
    if out:
        args += ["-Out", out]
    return _ps(*args, timeout=120)


def _device_args(device, confirm):
    """device=True (+confirm, user's request in this message) allows scroll/keys on the Device tab."""
    if not device:
        return []
    if not confirm:
        raise env.ToolError("Refused: device=true needs confirm=true, only because the user asked for it in this "
                            "message.")
    return ["-AllowJob", "device"]


def scroll(x, y, clicks, wait_ms=800, scale=0.6, device=False, confirm=False):
    out = os.path.join(env.new_work_dir("scroll"), "after.png")
    return _ps("-Action", "scroll", "-X", str(int(x)), "-Y", str(int(y)), "-Clicks", str(int(clicks)),
               "-WaitMs", str(int(wait_ms)), "-Out", out, "-Scale", str(scale), *_device_args(device, confirm),
               timeout=120)


def keys(keys, wait_ms=1000, scale=0.6, device=False, confirm=False):
    out = os.path.join(env.new_work_dir("keys"), "after.png")
    return _ps("-Action", "keys", "-Keys", keys, "-WaitMs", str(int(wait_ms)), "-Out", out, "-Scale", str(scale),
               *_device_args(device, confirm), timeout=120)


def close(discard_unsaved=False):
    wins = env.studio_windows()
    if not wins:
        return {"closed": True, "note": "Studio was not running"}
    unsaved = [w for w in wins if w["title"].startswith("*")]
    if unsaved and not discard_unsaved:
        raise env.ToolError(f"unsaved changes in {[w['title'] for w in unsaved]}: ask the user to save, or pass "
                            f"discard_unsaved=true")
    res = _ps("-Action", "close", timeout=60)
    if not res.get("closed"):
        if discard_unsaved:
            try:
                _ps("-Action", "uia_click", "-Name", "No", "-Exact", "-WaitMs", "500", timeout=60)
            except env.ToolError:
                pass
            for _ in range(20):
                if not env.studio_windows():
                    return {"closed": True, "note": "answered 'No' to the save dialog"}
                time.sleep(0.5)
        res["screenshot"] = screenshot()
        res["note"] = "Studio did not close (a dialog is probably open): see screenshot"
    return res


def _wait_window(match, wait_s):
    t0 = time.time()
    while time.time() - t0 < wait_s:
        if any(match in w["title"] for w in env.studio_windows()):
            return True
        time.sleep(1.5)
    return False


def open_file(path=None, close_running=False, discard_unsaved=False, wait_s=60):
    """Open `path` in Studio, or just start Studio (empty project) when path is None."""
    if path:
        path = os.path.abspath(path)
        if not os.path.exists(path):
            raise env.ToolError(f"file not found: {path}")
    wins = env.studio_windows()
    if wins and not path:
        return {"opened": True, "note": "Studio was already running", "windows": wins, "screenshot": screenshot()}
    if wins:
        if not close_running:
            raise env.ToolError(
                f"Bambu Studio is open ({[w['title'] for w in wins]}). Launching a file now opens a SECOND window "
                f"(single_instance=false) that starts from stale settings. Either ask the user to drag the file "
                f"into the open window, or call again with close_running=true (Studio is closed first).")
        c = close(discard_unsaved=discard_unsaved)
        if not c.get("closed"):
            return {"opened": False, "close_result": c}
    if path:
        _ps("-Action", "launch", "-File", path, timeout=30)
        found = _wait_window(os.path.splitext(os.path.basename(path))[0], wait_s)
    else:
        _ps("-Action", "launch", timeout=30)
        found = _wait_window("BambuStudio", wait_s)  # the splash screen has a different title
    if not found:
        raise env.ToolError(f"Studio window did not appear within {wait_s}s: {env.studio_windows()}")
    time.sleep(4)
    shot = screenshot()
    return {"opened": True, "windows": env.studio_windows(), "screenshot": shot,
            "check": "look at the screenshot: no orange 'geometry only' warning, right process/filaments"}
