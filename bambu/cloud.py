"""Bambu cloud account + MakerWorld (stdlib urllib).

Login without a password: Bambu sends a one-time code to the account e-mail (type 'codeLogin'); the user tells
Claude the code; the access token is saved ON THIS PC ONLY (%LOCALAPPDATA%\\bambu_mcp\\cloud.json, never on Drive,
never returned by a tool). Endpoints as used by the open-source ha-bambulab / bambu cloud clients:
  POST api.bambulab.com/v1/user-service/user/sendemail/code  {email, type: codeLogin}
  POST api.bambulab.com/v1/user-service/user/login           {account, code} -> accessToken | tfaKey
  POST bambulab.com/api/sign-in/tfa                          {tfaKey, tfaCode} -> token cookie
  GET  /v1/user-service/my/profile, /v1/iot-service/api/user/bind, /v1/user-service/my/tasks
Cloud MQTT (read-only status from anywhere): <region>.mqtt.bambulab.com:8883, user u_<uid>, password = token.
MakerWorld: search and model details are public (verified 2026-12-20); downloading a 3MF needs the token.
The client says what it is (User-Agent bambu-mcp); nothing is spoofed.
"""
import json, os, re, time, urllib.error, urllib.parse, urllib.request
from . import env, printer

TOKEN_FILE = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "bambu_mcp", "cloud.json")
API = "https://api.bambulab.com"
MW = "https://makerworld.com/api/v1"
UA = "bambu-mcp/1.0 (personal tool)"


def _http(method, url, body=None, token=None, raw=False, timeout=30):
    h = {"User-Agent": UA, "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    if token:
        h["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            payload = r.read()
            if raw:
                return payload, dict(r.headers)
            return json.loads(payload or b"{}"), dict(r.headers)
    except urllib.error.HTTPError as e:
        txt = e.read().decode("utf-8", "replace")[:400]
        raise env.ToolError(f"{method} {url.split('?')[0]} -> HTTP {e.code}: {txt}")
    except urllib.error.URLError as e:
        raise env.ToolError(f"{url.split('?')[0]} not reachable: {e.reason}")


def _load():
    try:
        return json.load(open(TOKEN_FILE, encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(d):
    os.makedirs(os.path.dirname(TOKEN_FILE), exist_ok=True)
    json.dump(d, open(TOKEN_FILE, "w", encoding="utf-8"), indent=1)


def _token():
    d = _load()
    if not d.get("token"):
        raise env.ToolError("not logged in to the Bambu cloud: use cloud_login (an e-mail code, no password)")
    if d.get("expires") and d["expires"] < time.time():
        raise env.ToolError("cloud token expired: cloud_login again")
    return d["token"]


def login(email, code=None, tfa_code=None):
    d = _load()
    if tfa_code:
        if not d.get("pending_tfa"):
            raise env.ToolError("no pending two-factor login: start with cloud_login(email)")
        body, hdr = _http("POST", "https://bambulab.com/api/sign-in/tfa",
                          {"tfaKey": d["pending_tfa"], "tfaCode": str(tfa_code)})
        tok = re.search(r"token=([^;]+)", hdr.get("Set-Cookie", "") or "")
        if not tok:
            raise env.ToolError("two-factor login did not return a token")
        return _store(email, tok.group(1), None)
    if not code:
        _http("POST", API + "/v1/user-service/user/sendemail/code", {"email": email, "type": "codeLogin"})
        return {"sent": True, "next": "Bambu sent a login code to the account e-mail: call cloud_login(email, code)."}
    body, _ = _http("POST", API + "/v1/user-service/user/login", {"account": email, "code": str(code)})
    if body.get("accessToken"):
        return _store(email, body["accessToken"], body.get("expiresIn"))
    if body.get("tfaKey"):
        d["pending_tfa"] = body["tfaKey"]
        _save(d)
        return {"two_factor": True, "next": "two-factor authentication is on: call cloud_login(email, tfa_code=...)"}
    raise env.ToolError(f"login refused: {json.dumps(body)[:300]}")


def _store(email, token, expires_in):
    prof, _ = _http("GET", API + "/v1/user-service/my/profile", token=token)
    d = {"email": email, "token": token, "uid": prof.get("uid") or prof.get("uidStr"),
         "name": prof.get("name"), "expires": time.time() + int(expires_in) if expires_in else None,
         "saved": time.strftime("%Y-%m-%d %H:%M")}
    _save(d)
    return {"logged_in": True, "account": prof.get("name"), "uid": d["uid"], "token_file": TOKEN_FILE,
            "note": "token kept on this PC only"}


def logout():
    if os.path.exists(TOKEN_FILE):
        os.remove(TOKEN_FILE)
    return {"logged_out": True}


def account():
    d = _load()
    return {"logged_in": bool(d.get("token")), "account": d.get("name"), "uid": d.get("uid"),
            "since": d.get("saved"), "token_file": TOKEN_FILE}


def devices():
    body, _ = _http("GET", API + "/v1/iot-service/api/user/bind", token=_token())
    out = []
    for dv in body.get("devices") or []:
        out.append({k: dv.get(k) for k in ("dev_id", "name", "online", "print_status", "dev_model_name",
                                           "dev_product_name", "nozzle_diameter", "dev_structure")})
    return {"devices": out}


def tasks(limit=20, device=None):
    q = {"limit": int(limit)}
    if device:
        q["deviceId"] = device
    body, _ = _http("GET", API + "/v1/user-service/my/tasks?" + urllib.parse.urlencode(q), token=_token())
    rows = []
    for t in body.get("hits") or []:
        rows.append({"title": t.get("title"), "status": t.get("status"), "device": t.get("deviceName"),
                     "start": t.get("startTime"), "end": t.get("endTime"),
                     "minutes": round((t.get("costTime") or 0) / 60) if t.get("costTime") else None,
                     "weight_g": t.get("weight"), "plate": t.get("plateIndex"), "design_id": t.get("designId"),
                     "filaments": [_task_filament(a) for a in t.get("amsDetailMapping") or []]})
    return {"total": body.get("total"), "tasks": rows}


def _task_filament(a: dict) -> dict:
    """amsDetailMapping 'ams' is the global tray index (ams*4 + slot-0, 254/255 = external); slotId = ams % 4."""
    idx = a.get("ams")
    out = {"type": a.get("filamentType"), "color": "#" + (a.get("sourceColor") or "")[:6], "grams": a.get("weight")}
    if isinstance(idx, int) and 0 <= idx < 128:
        out.update(ams=idx // 4, slot=idx % 4 + 1)
    elif idx is not None:
        out.update(external=idx)
    return out


def cloud_status(serial=None, region="us", raw=False):
    """Printer status through Bambu's cloud broker (works away from home). Read-only pushall."""
    d = _load()
    tok = _token()
    if not d.get("uid"):
        raise env.ToolError("uid unknown: cloud_login again")
    if not serial:
        try:
            serial = printer._creds()["serial"]
        except env.ToolError:  # PC without config/printer.json: first printer of the account
            devs = devices().get("devices") or []
            if not devs:
                raise env.ToolError("no printer bound to this Bambu account")
            serial = devs[0]["dev_id"]
    c = {"host": f"{region}.mqtt.bambulab.com", "user": f"u_{d['uid']}", "password": tok, "serial": serial,
         "ip": None, "access_code": None, "name": "cloud"}
    with printer.Session(c, timeout=20) as s:
        p = s.pushall()["print"]
    if raw:
        return p
    c["ip"] = "cloud"
    return printer.summarize(c, p)


# ----------------------------------------------------------------------------- MakerWorld
def mw_search(keyword, limit=10, offset=0):
    q = urllib.parse.urlencode({"keyword": keyword, "limit": int(limit), "offset": int(offset)})
    body, _ = _http("GET", f"{MW}/search-service/select/design2?{q}")
    hits = []
    for h in body.get("hits") or []:
        hits.append({"id": h.get("id"), "title": h.get("title"), "author": (h.get("designCreator") or {}).get("name"),
                     "likes": h.get("likeCount"), "downloads": h.get("downloadCount"), "prints": h.get("printCount"),
                     "license": h.get("license"), "cover": h.get("cover"),
                     "url": f"https://makerworld.com/en/models/{h.get('id')}"})
    return {"total": body.get("total"), "hits": hits}


def mw_model(design_id):
    d, _ = _http("GET", f"{MW}/design-service/design/{int(design_id)}")
    inst = []
    for i in d.get("instances") or []:
        inst.append({"instance_id": i.get("id"), "title": i.get("title"), "printer": (i.get("extention") or {}).get(
            "modelInfo", {}).get("compatibility", {}).get("devProductName") if isinstance(i.get("extention"), dict)
            else None, "prediction_min": round((i.get("prediction") or 0) / 60), "weight_g": i.get("weight"),
            "filaments": i.get("instanceFilaments"), "downloads": i.get("downloadCount"),
            "plates": len(((i.get("extention") or {}).get("modelInfo") or {}).get("plateInfos") or [])
            if isinstance(i.get("extention"), dict) else None})
    txt = re.sub(r"<[^>]+>", " ", d.get("summary") or "")
    return {"id": d.get("id"), "title": d.get("title"), "author": (d.get("designCreator") or {}).get("name"),
            "license": d.get("license"), "tags": d.get("tags"), "summary": re.sub(r"\s+", " ", txt)[:1500],
            "default_instance": d.get("defaultInstanceId"), "print_profiles": inst,
            "url": f"https://makerworld.com/en/models/{d.get('id')}"}


def mw_download(instance_id, out_dir=None):
    tok = _token()
    body, _ = _http("GET", f"{MW}/design-service/instance/{int(instance_id)}/f3mf?type=download", token=tok)
    url = body.get("url")
    if not url:
        raise env.ToolError(f"no download link: {json.dumps(body)[:300]}")
    data, _ = _http("GET", url, raw=True, timeout=120)
    out_dir = out_dir or env.new_work_dir("makerworld")
    os.makedirs(out_dir, exist_ok=True)
    name = re.sub(r'[\\/:*?"<>|]+', "_", body.get("name") or f"makerworld_{instance_id}.3mf")
    if not name.lower().endswith(".3mf"):
        name += ".3mf"
    path = os.path.join(out_dir, name)
    open(path, "wb").write(data)
    return {"file": path, "bytes": len(data),
            "next": "project_inspect it; to print it on the H2D keep its settings or rebuild with project_build"}
