"""Environment: Bambu Studio paths, versions, running instances, read-only access to BambuStudio.conf.

Facts (verified on Studio 02.09.01.70, Windows):
- System profiles: Studio uses %APPDATA%/BambuStudio/system/BBL when it is newer than <install>/resources/profiles/BBL.
- User presets live in %APPDATA%/BambuStudio/user/<app.preset_folder>/{process,filament,machine}.
- BambuStudio.conf is JSON followed by '# MD5 checksum ...'. It also holds the printer LAN access code:
  never return it (only whitelisted fields are exposed) and never write the conf.
"""
import csv, io, json, os, subprocess, time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))          # tools/bambu_mcp
DATA = os.path.join(HERE, "data")
PS_DIR = os.path.join(HERE, "ps")
STUDIO_EXE = os.environ.get("BAMBU_STUDIO_EXE", r"C:\Program Files\Bambu Studio\bambu-studio.exe")
STUDIO_DIR = os.path.dirname(STUDIO_EXE)
DATA_DIR = os.environ.get("BAMBU_STUDIO_DATA") or os.path.join(os.environ.get("APPDATA", ""), "BambuStudio")
CONF_PATH = os.path.join(DATA_DIR, "BambuStudio.conf")
VENDOR = "BBL"
TMP_ROOT = os.path.join(os.environ.get("TEMP", os.environ.get("TMP", r"C:\Temp")), "bambu_mcp")


class ToolError(Exception):
    """An expected error whose message is shown to the model (what went wrong and what to do)."""


def read_conf():
    try:
        text = open(CONF_PATH, encoding="utf-8").read()
    except OSError as e:
        raise ToolError(f"cannot read {CONF_PATH}: {e}")
    obj, _ = json.JSONDecoder().raw_decode(text)
    return obj


def user_id(conf=None):
    conf = conf if conf is not None else read_conf()
    uid = str(conf.get("app", {}).get("preset_folder") or "")
    if uid and os.path.isdir(os.path.join(DATA_DIR, "user", uid)):
        return uid
    return "default"


def user_dir(conf=None):
    return os.path.join(DATA_DIR, "user", user_id(conf))


def _version_tuple(v):
    try:
        return tuple(int(x) for x in str(v).split("."))
    except ValueError:
        return (0,)


def _vendor_version(profiles_dir):
    try:
        return json.load(open(os.path.join(profiles_dir, VENDOR + ".json"), encoding="utf-8")).get("version", "0")
    except (OSError, ValueError):
        return None


def system_root():
    """(path of the BBL profile folder Studio actually uses, its version)."""
    cands = []
    for d in (os.path.join(DATA_DIR, "system"), os.path.join(STUDIO_DIR, "resources", "profiles")):
        v = _vendor_version(d)
        if v is not None and os.path.isdir(os.path.join(d, VENDOR)):
            cands.append((_version_tuple(v), v, os.path.join(d, VENDOR)))
    if not cands:
        raise ToolError("Bambu Studio system profiles not found (is Bambu Studio installed and opened once?)")
    cands.sort(reverse=True)
    return cands[0][2], cands[0][1]


_exe_version = None


def studio_version():
    global _exe_version
    if _exe_version is None:
        try:
            r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                                f"(Get-Item '{STUDIO_EXE}').VersionInfo.FileVersion"],
                               capture_output=True, text=True, timeout=30)
            _exe_version = r.stdout.strip() or None
        except (OSError, subprocess.TimeoutExpired):
            _exe_version = None
        if not _exe_version:
            _exe_version = str(read_conf().get("app", {}).get("version", "unknown"))
    return _exe_version


def run_ps(script, *args, timeout=60):
    """Run tools/bambu_mcp/ps/<script> and return (returncode, stdout, stderr)."""
    path = os.path.join(PS_DIR, script)
    cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", path]
    cmd += [str(a) for a in args]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ToolError(f"{script} timed out after {timeout}s")
    dec = lambda b: b.decode("utf-8", errors="replace").strip()
    return r.returncode, dec(r.stdout), dec(r.stderr)


def studio_windows():
    """GUI instances only (processes with a main window): [{pid, title}]. CLI slicer processes have no window."""
    rc, out, err = run_ps("window.ps1", "-Action", "list", timeout=40)
    if rc != 0:
        raise ToolError("cannot list Bambu Studio windows: " + (err or out))
    try:
        data = json.loads(out) if out else []
    except ValueError:
        raise ToolError("unexpected window list output: " + out[:300])
    return data if isinstance(data, list) else [data]


def ensure_studio_closed(action):
    wins = studio_windows()
    if wins:
        titles = ", ".join(f"'{w['title']}'" for w in wins)
        raise ToolError(f"{action} needs Bambu Studio CLOSED (Studio rewrites/deletes its files on exit and reads "
                        f"presets only at start). Open windows: {titles}. Ask the user to close Studio, or use "
                        f"studio_close, then retry.")


def safe_conf_summary():
    """Whitelisted, non-sensitive fields of BambuStudio.conf (never access codes, serials or tokens)."""
    c = read_conf()
    app, pre = c.get("app", {}), c.get("presets", {})
    return {
        "studio_app_version": app.get("version"),
        "language": app.get("language"),
        "region": app.get("region"),
        "user_mode": app.get("user_mode"),
        "single_instance": app.get("single_instance"),
        "sync_user_preset": app.get("sync_user_preset"),
        "preset_folder": app.get("preset_folder"),
        "last_backup_path": app.get("last_backup_path"),
        "selected": {
            "printer": pre.get("machine"),
            "process": pre.get("process"),
            "filaments": pre.get("filaments"),
            "filament_colors": pre.get("filament_colors"),
        },
    }


def new_work_dir(tag):
    d = os.path.join(TMP_ROOT, time.strftime("%Y%m%d_%H%M%S_") + tag)
    if " " in d:
        raise ToolError(f"temporary folder '{d}' contains spaces; the Bambu Studio CLI cannot use it. "
                        f"Set TEMP to a path without spaces.")
    os.makedirs(d, exist_ok=True)
    return d
