"""Print log: real results of prints (what worked, what failed, measured limits), stored on Drive so every PC and
every session can consult it before designing. One JSON object per line in <project>/logs/print_log.jsonl.
Ideas from pizzasuprema (log_print_outcome), Hustilin-Y (print passport), netuneed (layer review)."""
import datetime, json, os
from . import env, printer

LOG = os.path.join(printer.PROJECT_DIR, "logs", "print_log.jsonl")
RESULTS = ("ok", "partial", "failed", "test")


def add(project, result, notes, plate=None, material=None, settings=None, tags=None, date=None):
    if result not in RESULTS:
        raise env.ToolError(f"result: {' | '.join(RESULTS)}")
    rec = {"date": date or datetime.date.today().isoformat(), "project": project, "plate": plate,
           "material": material, "result": result, "notes": notes, "settings": settings or {},
           "tags": tags or []}
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return {"saved": rec, "file": LOG}


def search(text=None, tag=None, result=None, limit=50):
    if not os.path.exists(LOG):
        return {"file": LOG, "entries": []}
    out = []
    for line in open(LOG, encoding="utf-8"):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        blob = json.dumps(r, ensure_ascii=False).lower()
        if text and text.lower() not in blob:
            continue
        if tag and tag.lower() not in [t.lower() for t in r.get("tags") or []]:
            continue
        if result and r.get("result") != result:
            continue
        out.append(r)
    return {"file": LOG, "count": len(out), "entries": out[-int(limit):]}
