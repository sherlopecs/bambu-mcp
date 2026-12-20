"""Settings catalog built from the Bambu Studio sources (data/settings_catalog.json, see build_catalog.py).

Each option: GUI label, where Studio shows it (tab > page > group), wiki link, type, unit, min/max, mode, enum
values + GUI labels, preset kind (process / filament / printer / project), per_nozzle_variant flag.
"""
import json, os, re
from . import env

_cat = None


def cat():
    global _cat
    if _cat is None:
        path = os.path.join(env.DATA, "settings_catalog.json")
        _cat = json.load(open(path, encoding="utf-8"))
    return _cat


def options():
    return cat()["options"]


def get(key):
    return options().get(key)


def _compact(key, o, full=False):
    r = {"key": key, "label": o.get("full_label") or o.get("label", "")}
    if o.get("label") and o.get("full_label") and o["label"] != o["full_label"]:
        r["gui_label"] = o["label"]
    for f in ("kind", "type", "sidetext", "min", "max", "mode"):
        if f in o:
            r["unit" if f == "sidetext" else f] = o[f]
    if "gui" in o:
        g = o["gui"]
        r["where"] = " > ".join(x for x in (g.get("tab"), g.get("page"), g.get("group")) if x)
        if g.get("wiki"):
            r["wiki"] = g["wiki"]
    if "enum_values" in o:
        labs = o.get("enum_labels") or []
        r["values"] = {v: (labs[i] if i < len(labs) else v) for i, v in enumerate(o["enum_values"])}
    if o.get("per_nozzle_variant"):
        r["per_nozzle_variant"] = True
    if full or "tooltip" in o:
        tip = o.get("tooltip", "")
        r["tooltip"] = tip if full else (tip[:220] + ("…" if len(tip) > 220 else ""))
    if full and "default_raw" in o:
        r["default"] = o["default_raw"]
    return r


def search(query, kind=None, limit=10):
    q = query.strip().lower()
    words = [w for w in re.split(r"[\s_/]+", q) if w]
    scored = []
    for key, o in options().items():
        if kind and o.get("kind") != kind and not (isinstance(o.get("kind"), list) and kind in o["kind"]):
            continue
        lab = (o.get("full_label") or o.get("label") or "").lower()
        lab2 = (o.get("label") or "").lower()
        tip = (o.get("tooltip") or "").lower()
        enum = " ".join(o.get("enum_labels") or []).lower() + " " + " ".join(o.get("enum_values") or []).lower()
        s = 0
        if q == key:
            s += 200
        if q == lab or q == lab2:
            s += 150
        if q in key:
            s += 60
        if q in lab or q in lab2:
            s += 50
        for w in words:
            if w in key:
                s += 12
            if w in lab or w in lab2:
                s += 12
            if w in tip:
                s += 3
            if w in enum:
                s += 4
        if s and "gui" in o:
            s += 5                      # prefer options the GUI actually shows
        if s:
            scored.append((s, key))
    scored.sort(key=lambda t: (-t[0], t[1]))
    return [_compact(k, options()[k]) for _, k in scored[:limit]]


def describe(key):
    o = get(key)
    if o is None:
        sugg = [r["key"] for r in search(key, limit=5)]
        raise env.ToolError(f"unknown setting '{key}'. Close matches: {sugg}")
    return _compact(key, o, full=True)


def _norm_scalar(key, o, v):
    """Return (string value, problem or None)."""
    typ = (o or {}).get("type", "")
    if isinstance(v, bool):
        return ("1" if v else "0"), None
    s = str(v).strip()
    if o and "enum_values" in o:
        if s in o["enum_values"]:
            return s, None
        labs = o.get("enum_labels") or []
        for i, lab in enumerate(labs):
            if i < len(o["enum_values"]) and s.lower() == lab.lower():
                return o["enum_values"][i], None
        return s, f"{key}: '{v}' is not one of {o['enum_values']} (GUI labels {labs})"
    if typ.startswith("Bool"):
        if s.lower() in ("1", "true", "yes", "on"):
            return "1", None
        if s.lower() in ("0", "false", "no", "off"):
            return "0", None
        return s, f"{key}: expected a boolean, got '{v}'"
    if typ.startswith(("Int", "Float", "Percent", "FloatOrPercent")):
        try:
            float(s.rstrip("%"))
        except ValueError:
            return s, f"{key}: expected a number, got '{v}'"
        if typ.startswith("Int") and "." in s:
            return s, f"{key}: expected an integer, got '{v}'"
    return s, None


def normalize_values(kind, values, reference=None):
    """Validate/normalize {key: value} for a preset/project of `kind`.
    Scalars given for list-valued keys are expanded to the reference list length (per nozzle variant / extruder).
    Returns (normalized dict, list of problems)."""
    out, problems = {}, []
    for key, v in (values or {}).items():
        o = get(key)
        if o is None:
            problems.append(f"unknown setting '{key}' (use settings_search)")
            continue
        k = o.get("kind")
        if kind and k and k != kind and not (isinstance(k, list) and kind in k):
            problems.append(f"'{key}' belongs to {k} settings, not {kind}")
            continue
        ref = (reference or {}).get(key)
        is_list = o.get("type", "").endswith("s") or isinstance(ref, list)       # Ints, Floats, Strings, Enums...
        if isinstance(v, list):
            vals = []
            for x in v:
                nv, p = _norm_scalar(key, o, x)
                vals.append(nv)
                if p:
                    problems.append(p)
            out[key] = vals
        else:
            nv, p = _norm_scalar(key, o, v)
            if p:
                problems.append(p)
            if is_list:
                n = len(ref) if isinstance(ref, list) and ref else 1
                out[key] = [nv] * n
            else:
                out[key] = nv
    return out, problems
