"""Printer storage over the LAN (implicit FTPS, port 990, user bblp + LAN access code), stdlib only.

What it does: list, download, delete (confirm=true) the files on the printer storage and UPLOAD a sliced .gcode.3mf
there - the same thing Bambu Studio's "Send" does. Uploading never starts a print: the user starts it from the
printer screen or Bambu Handy (decided 2026-12-01), or asks for print_start (control.py, added 2026-12-20).

Prepared upload (prepare_upload):
- a project .3mf without G-code is sliced first with slice_project mode='strict' (the checks and prime volume Studio
  uses when sending/printing);
- the file must hold exactly one plate's G-code (one print job), with its md5 matching;
- the Studio CLI leaves slice_info printer_model_id empty: it is filled from the system machine profile
  (H2D -> "O1D") as Studio does;
- an existing file with the same name on the printer is never overwritten unless overwrite=true.
"""
import ftplib, hashlib, io, json, os, re, shutil, socket, ssl, zipfile
from . import env, printer, slicer

FTP_PORT = 990


class _ImplicitFTPS(ftplib.FTP_TLS):
    """FTP over implicit TLS. Bambu printers want the data channel to reuse the control channel's TLS session.
    After an upload the H2D needs the TLS close_notify (else '426 Failure reading network stream', verified
    2026-12-01); unwrap() gets a timeout in case a firmware never answers it."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._sock = None

    @property
    def sock(self):
        return self._sock

    @sock.setter
    def sock(self, value):
        if value is not None and not isinstance(value, ssl.SSLSocket):
            value = self.context.wrap_socket(value, server_hostname=self.host)
        self._sock = value

    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            conn = self.context.wrap_socket(conn, server_hostname=self.host, session=self.sock.session)
        return conn, size

    def store_file(self, name, fp, blocksize=65536):
        self.voidcmd("TYPE I")
        conn = self.transfercmd("STOR " + name)
        try:
            while True:
                buf = fp.read(blocksize)
                if not buf:
                    break
                conn.sendall(buf)
            # the H2D needs the TLS close_notify, otherwise it answers 426 and drops the file; a short timeout
            # covers firmwares that never answer the shutdown
            conn.settimeout(10)
            try:
                conn.unwrap()
            except (OSError, ssl.SSLError):
                pass
        finally:
            conn.close()
        return self.voidresp()


def _connect(name=None):
    c = printer._creds(name)
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE           # self-signed printer certificate
    ftp = _ImplicitFTPS(context=ctx, timeout=30)
    try:
        ftp.connect(c["ip"], FTP_PORT)
    except (socket.timeout, OSError) as e:
        raise env.ToolError(f"cannot reach the printer storage at {c['ip']}:{FTP_PORT} ({e}). Run printer_status "
                            f"first (it finds a changed IP) and check the PC is on the home network.")
    try:
        ftp.login("bblp", c["access_code"])
        ftp.prot_p()
    except ftplib.error_perm as e:
        ftp.close()
        raise env.ToolError(f"printer refused the FTPS login ({e}): wrong access code or LAN access disabled?")
    return ftp


def _entries(ftp, path):
    lines = []
    try:
        ftp.retrlines("LIST " + path, lines.append)
    except ftplib.error_perm:
        return []
    out = []
    for ln in lines:
        parts = ln.split(None, 8)
        if len(parts) < 9:
            continue
        out.append({"name": parts[8], "dir": ln.startswith("d"),
                    "size": int(parts[4]) if parts[4].isdigit() else None,
                    "date": " ".join(parts[5:8])})
    return out


def list_files(path="/", name=None):
    ftp = _connect(name)
    try:
        items = _entries(ftp, path)
    finally:
        _quit(ftp)
    jobs = [i for i in items if not i["dir"] and i["name"].lower().endswith((".gcode.3mf", ".gcode"))]
    return {"path": path, "print_files": jobs, "folders": [i["name"] for i in items if i["dir"]],
            "other_files": len(items) - len(jobs) - sum(1 for i in items if i["dir"])}


def _quit(ftp):
    try:
        ftp.quit()
    except Exception:
        ftp.close()


def _model_id(printer_model):
    root, _ = env.system_root()
    p = os.path.join(root, "machine", printer_model + ".json")
    try:
        return json.load(open(p, encoding="utf-8")).get("model_id") or ""
    except (OSError, ValueError):
        return ""


def prepare_upload(path, plate=1):
    """Return (sliced .gcode.3mf ready for the printer, report)."""
    if not os.path.exists(path):
        raise env.ToolError(f"file not found: {path}")
    rep = {"source": path}
    with zipfile.ZipFile(path) as z:
        has_gcode = any(re.fullmatch(r"Metadata/plate_\d+\.gcode", n) for n in z.namelist())
    if not has_gcode:
        s = slicer.slice_project(path, int(plate or 1), "strict", analyze=False)
        rep["slice"] = {k: s.get(k) for k in ("mode", "seconds", "cli_result", "return_code", "error")}
        rep["slice"]["plates"] = [{k: p.get(k) for k in ("plate", "predicted_s", "filaments_g", "warning", "objects")}
                                  for p in s.get("plates", [])]
        if s.get("error") or not s.get("sliced_3mf"):
            raise env.ToolError("slicing failed, nothing uploaded: " + json.dumps(rep["slice"], default=str))
        path = s["sliced_3mf"]
    work = env.new_work_dir("upload")
    out = os.path.join(work, "job.gcode.3mf")
    fixes = []
    with zipfile.ZipFile(path) as zi:
        names = zi.namelist()
        gcodes = [n for n in names if re.fullmatch(r"Metadata/plate_\d+\.gcode", n)]
        if len(gcodes) != 1:
            raise env.ToolError(f"{len(gcodes)} plates with G-code in the file: one job must hold exactly one plate "
                                f"(slice a single plate)")
        g = gcodes[0]
        md5 = hashlib.md5(zi.read(g)).hexdigest().upper()
        stored = zi.read(g + ".md5").decode().strip().upper() if g + ".md5" in names else None
        if stored and stored != md5:
            raise env.ToolError("G-code md5 does not match the stored one: file corrupt, nothing uploaded")
        cfg = json.loads(zi.read("Metadata/project_settings.config")) if \
            "Metadata/project_settings.config" in names else {}
        info = zi.read("Metadata/slice_info.config").decode("utf-8") if "Metadata/slice_info.config" in names else ""
        if not info:
            raise env.ToolError("no Metadata/slice_info.config: not a sliced Bambu file")
        model = cfg.get("printer_model") or ""
        if re.search(r'key="printer_model_id" value=""', info):
            mid = _model_id(model)
            if not mid:
                raise env.ToolError(f"printer_model_id empty and no model_id found for '{model}'")
            info = info.replace('key="printer_model_id" value=""', f'key="printer_model_id" value="{mid}"')
            fixes.append(f"printer_model_id={mid} (the CLI leaves it empty)")
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zo:
            for it in zi.infolist():
                data = info.encode("utf-8") if it.filename == "Metadata/slice_info.config" else zi.read(it.filename)
                zo.writestr(it, data)
    pred = re.search(r'key="prediction" value="(\d+)"', info)
    rep.update({"file": out, "plate_gcode": g, "printer_model": model,
                "printer_model_id": (re.search(r'key="printer_model_id" value="([^"]*)"', info) or [0, ""])[1],
                "predicted_min": round(int(pred[1]) / 60) if pred else None,
                "filaments": re.findall(r'<filament id="(\d+)"[^>]*type="([^"]+)" color="([^"]+)"[^>]*used_g="([^"]+)"',
                                        info),
                "fixes": fixes})
    if model and "H2D" not in model:
        rep["warning"] = f"file sliced for '{model}', the printer is an H2D"
    return out, rep


def upload(path, name=None, plate=1, overwrite=False, printer_name=None):
    job, rep = prepare_upload(path, plate)
    if rep.get("warning"):
        raise env.ToolError(rep["warning"] + ": nothing uploaded")
    base = name or os.path.basename(rep["source"])
    base = re.sub(r"(\.gcode)?\.3mf$", "", base, flags=re.I)
    base = re.sub(r'[\\/:*?"<>|]+', "_", base).strip() or "job"
    remote = base + ".gcode.3mf"
    st = printer.status(name=printer_name)            # also refreshes a changed IP
    rep["printer_state"] = st.get("state")
    ftp = _connect(printer_name)
    try:
        existing = {e["name"] for e in _entries(ftp, "/")}
        if remote in existing and not overwrite:
            raise env.ToolError(f"'{remote}' already exists on the printer: pass overwrite=true or another name")
        size = os.path.getsize(job)
        with open(job, "rb") as fp:
            resp = ftp.store_file("/" + remote, fp)
        check = {e["name"]: e["size"] for e in _entries(ftp, "/")}
    finally:
        _quit(ftp)
    if check.get(remote) != size:
        raise env.ToolError(f"upload incomplete: printer has {check.get(remote)} bytes of {size}")
    rep.update({"uploaded_as": "/" + remote, "bytes": size, "ftp_reply": resp,
                "next": "Start it from the printer screen or Bambu Handy (printer files). Not started by this tool."})
    return rep


def download(remote, out_dir=None, name=None):
    """Copy a file from the printer storage to this PC (default: a temp work folder)."""
    out_dir = out_dir or env.new_work_dir("printer_dl")
    os.makedirs(out_dir, exist_ok=True)
    local = os.path.join(out_dir, os.path.basename(remote))
    ftp = _connect(name)
    try:
        with open(local, "wb") as fh:
            ftp.retrbinary("RETR " + ("/" + remote.lstrip("/")), fh.write)
    except ftplib.error_perm as e:
        raise env.ToolError(f"cannot download {remote}: {e}")
    finally:
        _quit(ftp)
    return {"remote": remote, "local": local, "bytes": os.path.getsize(local)}


def delete(remote, confirm=False, name=None):
    if not confirm:
        raise env.ToolError("delete: pass confirm=true, and only because the user asked for it in this message")
    ftp = _connect(name)
    try:
        ftp.delete("/" + remote.lstrip("/"))
        left = {e["name"] for e in _entries(ftp, "/" + os.path.dirname(remote.lstrip("/")))}
    except ftplib.error_perm as e:
        raise env.ToolError(f"cannot delete {remote}: {e}")
    finally:
        _quit(ftp)
    return {"deleted": remote, "still_there": os.path.basename(remote) in left}


def current_job_objects(name=None):
    """Objects of the job the printer is running (ids for skip_objects), read from its file on the storage."""
    c, p = printer.report(name)
    sub = p.get("subtask_name")
    if not sub:
        raise env.ToolError("no current job")
    files = list_files("/", name)["print_files"]
    cand = [f["name"] for f in files if f["name"].startswith(sub)]
    if not cand:
        raise env.ToolError(f"job '{sub}' not found on the printer storage (started from the cloud?)")
    dl = download(cand[0], name=name)
    with zipfile.ZipFile(dl["local"]) as z:
        info = z.read("Metadata/slice_info.config").decode("utf-8")
    objs = [{"id": int(i), "name": n} for i, n in re.findall(r'<object identify_id="(\d+)" name="([^"]*)"', info)]
    return {"job": sub, "file": cand[0], "objects": objs, "already_skipped": p.get("s_obj") or [],
            "state": p.get("gcode_state")}
