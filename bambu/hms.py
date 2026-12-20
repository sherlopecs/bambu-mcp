"""HMS / print_error decoding from the tables Bambu Studio caches on disk (no network).

Studio keeps per-model tables in %APPDATA%/BambuStudio/hms/{cloud,local}/hms_<lang>_<model>.json, where <model> is the
first 3 characters of the printer serial (H2D = '094'). Each file: {"data": {"device_hms": {"<lang>": [{ecode,intro}]},
"device_error": {"<lang>": [{ecode,intro}]}}}. 'cloud' is the newer download, 'local' the copy shipped with Studio.
HMS ecode = attr (8 hex) + code (8 hex); print_error ecode = 8 hex. Idea from Eyalm321/billford/jasoncronje's MCPs.
"""
import glob, json, os
from . import env

HMS_DIR = os.path.join(env.DATA_DIR, "hms")
_cache = {}
SEVERITY = {1: "fatal", 2: "serious", 3: "common", 4: "info"}


def _table(model, lang):
    key = (model, lang)
    if key in _cache:
        return _cache[key]
    hms, err = {}, {}
    for sub in ("local", "cloud"):                      # cloud last: newer texts win
        p = os.path.join(HMS_DIR, sub, f"hms_{lang}_{model}.json")
        if not os.path.exists(p):
            continue
        try:
            d = json.load(open(p, encoding="utf-8")).get("data") or {}
        except (OSError, ValueError):
            continue
        for src, dst in (("device_hms", hms), ("device_error", err)):
            block = d.get(src) or {}
            for row in block.get(lang) or block.get("en") or []:
                if row.get("ecode"):
                    dst[row["ecode"].upper()] = row.get("intro") or ""
    _cache[key] = (hms, err)
    return hms, err


def _lookup(model, code, kind):
    for lang in (os.environ.get("BAMBU_HMS_LANG", "en"), "en"):   # e.g. it, de, fr, es (Studio's hms files)
        hms, err = _table(model, lang)
        t = (hms if kind == "hms" else err).get(code)
        if t:
            return t, lang
    return None, None


def available_models():
    return sorted({os.path.basename(p).split("_")[-1][:-5] for p in glob.glob(os.path.join(HMS_DIR, "*", "hms_en_*.json"))})


def decode_hms(serial, hms_list):
    model = (serial or "")[:3]
    out = []
    for h in hms_list or []:
        attr, code = int(h.get("attr", 0)), int(h.get("code", 0))
        ecode = f"{attr:08X}{code:08X}"
        text, lang = _lookup(model, ecode, "hms")
        dashed = "-".join(ecode[i:i + 4] for i in range(0, 16, 4))
        out.append({"code": dashed, "severity": SEVERITY.get(code >> 16, str(code >> 16)),
                    "text": text or "codice non presente nella tabella di Studio",
                    "lang": lang, "wiki_code": dashed.replace("-", "_")})   # search this on the Bambu wiki
    return out


def decode_print_error(serial, value):
    try:
        v = int(value or 0)
    except (TypeError, ValueError):
        return None
    if not v:
        return None
    ecode = f"{v:08X}"
    text, lang = _lookup((serial or "")[:3], ecode, "err")
    return {"code": f"{ecode[:4]}-{ecode[4:]}", "text": text or "codice non presente nella tabella di Studio",
            "lang": lang}


def lookup(serial_or_model, code):
    """Free lookup: code like '0300-0100-0001-0001', '0300_0100_0001_0001', '03001234' (print error)."""
    model = (serial_or_model or "094")[:3]
    c = code.replace("-", "").replace("_", "").replace(" ", "").upper()
    if len(c) == 16:
        t, lang = _lookup(model, c, "hms")
    elif len(c) == 8:
        t, lang = _lookup(model, c, "err")
    else:
        raise env.ToolError("code must have 16 hex digits (HMS) or 8 (print error)")
    return {"code": code, "model": model, "text": t, "lang": lang,
            "found": bool(t), "tables": available_models()}
