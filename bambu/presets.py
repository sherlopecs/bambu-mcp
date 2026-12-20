"""Bambu Studio presets: index, flatten (inherits + include, as Studio does), list, save user presets.

Flatten order (PresetBundle::load_vendor_configs_from_json): parent (flattened) -> each `include` template
(flattened) -> the preset's own keys. User presets store only keys that differ from their parent.
Saving a user preset (only with Studio closed): JSON + .info for cloud sync. New preset: sync_info=create,
empty setting_id, base_id = setting_id of the system ancestor. Changed preset: sync_info=update and an
updated_time later than the old one (otherwise the cloud copy wins at the next start).
"""
import difflib, glob, json, os, shutil, time
from . import env, catalog

KIND_DIRS = {"process": "process", "filament": "filament", "printer": "machine"}
SETTINGS_ID_KEY = {"process": "print_settings_id", "filament": "filament_settings_id", "printer": "printer_settings_id"}
META = {"name", "inherits", "include", "from", "instantiation", "setting_id", "description", "base_id",
        "renamed_from", "type", "is_custom_defined", "update_time", "user_id"}
COMPARE_IGNORE = META | {"version", "compatible_printers", "compatible_printers_condition", "compatible_prints",
                         "compatible_prints_condition", "print_settings_id", "filament_settings_id",
                         "printer_settings_id", "filament_id", "inherits_group", "different_settings_to_system"}


class Index:
    def __init__(self):
        self.root, self.version = env.system_root()
        self.udir = env.user_dir()
        self.by_name = {}
        for kind, sub in KIND_DIRS.items():
            for path in glob.glob(os.path.join(self.root, sub, "**", "*.json"), recursive=True):
                self._add(path, kind, True)
            for path in glob.glob(os.path.join(self.udir, sub, "*.json")):
                self._add(path, kind, False)
        self._flat = {}

    def _add(self, path, kind, system):
        try:
            data = json.load(open(path, encoding="utf-8"))
        except (OSError, ValueError):
            return
        name = data.get("name") or os.path.splitext(os.path.basename(path))[0]
        if not system or name not in self.by_name:          # a user preset may shadow nothing; keep first system
            self.by_name[name] = {"name": name, "kind": kind, "path": path, "data": data, "system": system}

    # ------------------------------------------------------------------ lookup
    def get(self, name, kind=None):
        e = self.by_name.get(name)
        if e is None or (kind and e["kind"] != kind):
            pool = [n for n, v in self.by_name.items() if (kind is None or v["kind"] == kind)]
            sugg = difflib.get_close_matches(name, pool, n=5, cutoff=0.5)
            raise env.ToolError(f"{kind or 'preset'} '{name}' not found." + (f" Did you mean: {sugg}?" if sugg else
                                " Use preset_list to see the names."))
        return e

    def flatten(self, name, _depth=0):
        if name in self._flat:
            return self._flat[name]
        if _depth > 20:
            raise env.ToolError(f"inheritance too deep at '{name}'")
        e = self.get(name)
        d = e["data"]
        out = {}
        if d.get("inherits"):
            out.update(self.flatten(d["inherits"], _depth + 1))
        inc = d.get("include") or []
        if isinstance(inc, str):
            inc = [inc]
        for i in inc:
            if i in self.by_name:
                out.update({k: v for k, v in self.flatten(i, _depth + 1).items() if k not in META})
        out.update({k: v for k, v in d.items() if k not in ("include",)})
        out["inherits"] = d.get("inherits", "")
        self._flat[name] = out
        return out

    def chain(self, name):
        out, n = [], name
        while n:
            e = self.get(n)
            out.append({"name": n, "system": e["system"]})
            n = e["data"].get("inherits")
        return out

    def system_ancestor(self, name):
        """Closest system preset in the chain (the preset itself if it is a system one)."""
        for c in self.chain(name):
            e = self.by_name[c["name"]]
            if e["system"] and e["data"].get("instantiation", "true") != "false":
                return c["name"]
        return None

    # ------------------------------------------------------------------ listing
    def compatible(self, name, printer):
        if not printer:
            return True
        f = self.flatten(name)
        cp = f.get("compatible_printers") or []
        return (not cp) or printer in cp

    def list(self, kind, query="", printer="", source="all", limit=200):
        res = []
        for n, e in self.by_name.items():
            if e["kind"] != kind or e["data"].get("instantiation") == "false":
                continue
            if source == "user" and e["system"] or source == "system" and not e["system"]:
                continue
            if query and query.lower() not in n.lower():
                continue
            try:
                if not self.compatible(n, printer):
                    continue
            except env.ToolError:
                continue
            res.append({"name": n, "source": "system" if e["system"] else "user",
                        "inherits": e["data"].get("inherits", "")})
        res.sort(key=lambda r: (r["source"] != "user", r["name"]))
        return res[:limit]


_index = None
_index_stamp = None


def index():
    """Cached index, rebuilt when the user preset folders or the system profile version change."""
    global _index, _index_stamp
    udir = env.user_dir()
    stamp = tuple(os.path.getmtime(os.path.join(udir, s)) if os.path.isdir(os.path.join(udir, s)) else 0
                  for s in KIND_DIRS.values()) + (env.system_root()[1],)
    if _index is None or stamp != _index_stamp:
        _index, _index_stamp = Index(), stamp
    return _index


# ---------------------------------------------------------------------- value helpers
def norm(v):
    """Comparable form of a preset/project value (strings, lists of strings; '0.20' == '0.2')."""
    if isinstance(v, list):
        return tuple(norm(x) for x in v)
    s = str(v).strip()
    try:
        f = float(s.rstrip("%"))
        return ("%" if s.endswith("%") else "") + repr(round(f, 6))
    except ValueError:
        return s


def to_preset_value(v):
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (int, float)):
        return repr(v) if isinstance(v, float) else str(v)
    if isinstance(v, list):
        return [to_preset_value(x) for x in v]
    return str(v)


def diff_keys(a, b):
    """Keys whose values differ between two flattened configs (ignoring metadata)."""
    keys = (set(a) | set(b)) - COMPARE_IGNORE
    return sorted(k for k in keys if norm(a.get(k)) != norm(b.get(k)))


# ---------------------------------------------------------------------- saving
def _read_info(path):
    info = {}
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            if "=" in line:
                k, v = line.split("=", 1)
                info[k.strip()] = v.strip()
    return info


def save_user_preset(kind, name, values, inherits=None, replace=False):
    """Create or update a user preset (Studio must be closed). Returns a report dict."""
    env.ensure_studio_closed("Saving a user preset")
    idx = index()
    sub = KIND_DIRS[kind]
    udir = os.path.join(idx.udir, sub)
    os.makedirs(udir, exist_ok=True)
    jpath, ipath = os.path.join(udir, name + ".json"), os.path.join(udir, name + ".info")
    existing = None
    if os.path.exists(jpath):
        if not replace:
            raise env.ToolError(f"user preset '{name}' exists; pass replace=true to update it")
        existing = json.load(open(jpath, encoding="utf-8"))
    elif name in idx.by_name and idx.by_name[name]["system"]:
        raise env.ToolError(f"'{name}' is a system preset name; choose another name")
    parent = inherits or (existing or {}).get("inherits")
    if not parent:
        raise env.ToolError("inherits (parent preset) is required for a new user preset")
    pflat = idx.flatten(parent)
    norm_values, problems = catalog.normalize_values(kind, values, pflat)
    if problems:
        raise env.ToolError("invalid values: " + "; ".join(problems))

    data = dict(existing or {})
    data.update({"from": "User", "inherits": parent, "name": name})
    if not data.get("version"):
        v = pflat.get("version") or idx.version                       # e.g. profiles 02.09.00.83 -> "2.9.0.83"
        try:
            v = ".".join(str(int(x)) for x in str(v).split("."))
        except ValueError:
            pass
        data["version"] = v
    if kind == "process":
        for k in ("print_extruder_id", "print_extruder_variant"):
            if k in pflat:
                data[k] = pflat[k]
        data["print_settings_id"] = name
    elif kind == "filament":
        data["filament_settings_id"] = [name]
    else:
        data["printer_settings_id"] = name
    data.update(norm_values)
    # keep only keys that differ from the parent (plus the identity fields), as Studio does
    keep = {"from", "inherits", "name", "version", SETTINGS_ID_KEY[kind], "print_extruder_id",
            "print_extruder_variant", "filament_id"}
    data = {k: v for k, v in data.items() if k in keep or norm(v) != norm(pflat.get(k))}
    data = dict(sorted(data.items()))

    backup = None
    if existing is not None:
        backup = os.path.join(env.DATA, "backups", "presets", time.strftime("%Y%m%d_%H%M%S"))
        os.makedirs(backup, exist_ok=True)
        for p in (jpath, ipath):
            if os.path.exists(p):
                shutil.copy2(p, backup)
    info = _read_info(ipath)
    now = int(time.time())
    if info:
        info["sync_info"] = "update" if info.get("setting_id") else "create"
        try:
            info["updated_time"] = str(max(now, int(info.get("updated_time", "0")) + 1))
        except ValueError:
            info["updated_time"] = str(now)
    else:
        anc = idx.system_ancestor(parent)
        base_id = idx.by_name[anc]["data"].get("setting_id", "") if anc else ""
        info = {"sync_info": "create", "user_id": env.user_id(), "setting_id": "", "base_id": base_id,
                "updated_time": str(now)}
    with open(jpath, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)
    with open(ipath, "w", encoding="utf-8", newline="\n") as f:
        for k in ("sync_info", "user_id", "setting_id", "base_id", "updated_time"):
            f.write(f"{k} = {info.get(k, '')}\n")
    global _index
    _index = None
    return {"saved": jpath, "info": info, "backup": backup, "keys_differing_from_parent":
            sorted(k for k in data if k not in keep),
            "note": "Studio reads presets at start: open Studio now; the preset syncs to the cloud on start."}
