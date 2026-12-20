"""Chamber camera snapshot, read-only.

H2D / X1 / P2S stream RTSPS on port 322 (rtsps://bblp:<access code>@<ip>:322/streaming/live/1) only when
"LAN Mode Liveview" is enabled on the printer (printer_status camera.lan_liveview; raw ipcam.rtsp_url != 'disable').
A1 / P1 send JPEG frames over TLS on port 6000 (16-byte header + 80-byte auth). Both from the community notes
collected by DMontgomery40 / JacobJBurrell / Wixely. PyAV (bundled ffmpeg) is used so the access code never
appears in a process list (ffmpeg on the command line would show it).
"""
import os, socket, ssl, struct, time
from . import env, printer

JPEG_MODELS = ("030", "039", "01P", "01S", "00M", "03W", "039")      # serial prefixes of P1/A1 families (best effort)


def _rtsps(c, out):
    try:
        import av
    except ImportError:
        raise env.ToolError("PyAV not installed: run tools\\bambu_mcp\\start.cmd setup")
    url = f"rtsps://bblp:{c['access_code']}@{c['ip']}:322/streaming/live/1"
    try:
        cont = av.open(url, options={"rtsp_transport": "tcp", "tls_verify": "0", "timeout": "8000000",
                                     "stimeout": "8000000"}, timeout=12)
    except Exception as e:
        msg = str(e).replace(c["access_code"], "***")
        raise env.ToolError(f"camera stream not reachable ({msg}). On the printer enable Settings > Network > "
                            f"'LAN Mode Liveview' (printer_status camera.lan_liveview must be true).")
    try:
        t0 = time.time()
        for frame in cont.decode(video=0):
            if frame.key_frame or time.time() - t0 > 3:
                frame.to_image().save(out, quality=88)
                return {"transport": "rtsps-322", "size": [frame.width, frame.height]}
        raise env.ToolError("no video frame received")
    finally:
        cont.close()


def _jpeg6000(c, out):
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with socket.create_connection((c["ip"], 6000), timeout=10) as raw, ctx.wrap_socket(raw) as s:
        auth = struct.pack("<IIII", 0x40, 0x3000, 0, 0) + b"bblp".ljust(32, b"\0") + \
            c["access_code"].encode().ljust(32, b"\0")
        s.sendall(auth)
        hdr = s.recv(16)
        size = struct.unpack("<I", hdr[:4])[0]
        buf = b""
        while len(buf) < size:
            chunk = s.recv(size - len(buf))
            if not chunk:
                break
            buf += chunk
    if not buf.startswith(b"\xff\xd8"):
        raise env.ToolError("camera answered with no JPEG")
    open(out, "wb").write(buf)
    return {"transport": "tls-6000"}


def snapshot(name=None, out=None):
    c, p = printer.report(name)
    out = out or os.path.join(env.new_work_dir("camera"), "camera.jpg")
    ip = p.get("ipcam") or {}
    if c["serial"][:3] in JPEG_MODELS:
        info = _jpeg6000(c, out)
    else:
        if ip.get("rtsp_url") in (None, "disable"):
            raise env.ToolError("LAN Mode Liveview is OFF on the printer: enable it on the printer screen "
                                "(Settings > Network > LAN Mode Liveview), then retry. Nothing else changes.")
        info = _rtsps(c, out)
    png = out[:-4] + ".png"
    try:
        from PIL import Image
        im = Image.open(out)
        im.thumbnail((1280, 1280))
        im.save(png)
    except Exception:
        png = None
    return dict(info, jpg=out, png=png, state=p.get("gcode_state"), job=p.get("subtask_name"),
                layer=[p.get("layer_num"), p.get("total_layer_num")])
