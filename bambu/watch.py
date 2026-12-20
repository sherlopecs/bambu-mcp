"""Watch a print (read-only): poll the status until something worth telling happens - finished, failed, paused,
a new HMS error, a layer / percentage reached - or the time is up. Ideas from jasoncronje (monitor events) and
tommasobbianchi (watch_print)."""
import time
from . import env, printer


def watch(minutes=10, interval_s=30, until_layer=None, until_pct=None, name=None):
    minutes = max(0.5, min(float(minutes), 55))
    interval_s = max(10, int(interval_s))
    t0 = time.time()
    first = printer.status(name=name)
    last_state, last_err = first.get("state"), {e["code"] for e in ((first.get("errors") or {}).get("hms") or [])}
    events, polls, st = [], 1, first
    while time.time() - t0 < minutes * 60:
        time.sleep(min(interval_s, max(1, minutes * 60 - (time.time() - t0))))
        try:
            st = printer.status(name=name)
        except env.ToolError as e:
            events.append({"t_min": round((time.time() - t0) / 60, 1), "event": f"printer unreachable: {e}"})
            break
        polls += 1
        now = round((time.time() - t0) / 60, 1)
        if st.get("state") != last_state:
            events.append({"t_min": now, "event": f"state {last_state} -> {st.get('state')}"})
            last_state = st.get("state")
        errs = (st.get("errors") or {}).get("hms") or []
        new = [e for e in errs if e["code"] not in last_err]
        if new:
            events.append({"t_min": now, "event": "new HMS error", "errors": new})
            last_err |= {e["code"] for e in new}
        if until_layer and (st.get("layer") or [0])[0] and st["layer"][0] >= int(until_layer):
            events.append({"t_min": now, "event": f"layer {st['layer'][0]} reached"})
        if until_pct and (st.get("progress_pct") or 0) >= float(until_pct):
            events.append({"t_min": now, "event": f"{st.get('progress_pct')}% reached"})
        if events and (st.get("state") in ("FINISH", "FAILED", "PAUSE", "IDLE") or new or until_layer or until_pct):
            break
    return {"watched_min": round((time.time() - t0) / 60, 1), "polls": polls, "events": events,
            "stopped_because": "event" if events else "time up",
            "now": {k: st.get(k) for k in ("state", "job", "progress_pct", "remaining_min", "layer", "errors")}}
