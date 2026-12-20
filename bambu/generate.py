"""AI model generation through public Hugging Face Spaces (gradio_client), then a printable STL.

Text -> image: black-forest-labs/FLUX.1-schnell '/infer' (the public Hunyuan Space has text->3D disabled, checked
2026-12-20). Image -> 3D: tencent/Hunyuan3D-2.1 '/shape_generation' (default, finer shapes) or
stabilityai/stable-fast-3d '/run_button' (engine='fast').
Endpoints checked 2026-12-20 with view_api. Free Spaces have daily GPU quotas: set HF_TOKEN (environment variable)
for a larger quota. The prompt / image is sent to Hugging Face: say so to the user for anything private.
The GLB is converted to STL here (minimal glTF reader), scaled to the requested size and put on the bed; the result
is checked with mesh_analyze and should be repaired (mesh_repair) if it is not closed.
Ideas from pizzasuprema (generate_model_ai), nicholas-papachriston (generation_create_mesh), figurine-forge.
"""
import json, os, shutil, struct, time
import numpy as np
from . import env, mesh
from .meshtools import write_stl, repair

TEXT3D = ("tencent/Hunyuan3D-2.1", "/shape_generation")   # 2.1 since 2026-12-20: the 2.0 Space had 0 replicas
IMG3D_FAST = ("stabilityai/stable-fast-3d", "/run_button")
TEXT2IMG = ("black-forest-labs/FLUX.1-schnell", "/infer")
HF_TOKEN_FILE = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "bambu_mcp", "hf_token.txt")


def _client(space):
    try:
        from gradio_client import Client
    except ImportError:
        raise env.ToolError("gradio_client not installed: run tools\\bambu_mcp\\start.cmd setup")
    tok = os.environ.get("HF_TOKEN")
    if not tok and os.path.exists(HF_TOKEN_FILE):            # per-PC file, never on Drive
        tok = open(HF_TOKEN_FILE, encoding="utf-8-sig").read().strip() or None
    last = None
    for attempt in range(3):                                   # Spaces sometimes time out on the first config read
        try:
            return Client(space, token=tok, verbose=False) if tok else Client(space, verbose=False)
        except Exception as e:
            last = e
            time.sleep(5 * (attempt + 1))
    raise env.ToolError(f"Hugging Face Space {space} not available: {str(last)[:300]}")


def _path(x):
    """gradio returns a path, or {'path'|'value'|'name': path}."""
    if isinstance(x, dict):
        x = x.get("path") or x.get("value") or x.get("name")
    if isinstance(x, (list, tuple)):
        x = x[0]
    if not isinstance(x, str) or not os.path.exists(x):
        raise env.ToolError(f"the Space returned no file: {str(x)[:200]}")
    return x


def _gltf_mesh(path):
    """Positions + triangles of every mesh primitive in a .glb (node transforms applied)."""
    d = open(path, "rb").read()
    if d[:4] != b"glTF":
        raise env.ToolError("not a GLB file")
    off, js, binc = 12, None, b""
    while off < len(d):
        ln, typ = struct.unpack("<II", d[off:off + 8])
        chunk = d[off + 8:off + 8 + ln]
        if typ == 0x4E4F534A:
            js = json.loads(chunk)
        elif typ == 0x004E4942:
            binc = chunk
        off += 8 + ln
    CT = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
    NC = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}

    def acc(i):
        a = js["accessors"][i]
        bv = js["bufferViews"][a["bufferView"]]
        dt = np.dtype(CT[a["componentType"]])
        n = NC[a["type"]]
        start = bv.get("byteOffset", 0) + a.get("byteOffset", 0)
        stride = bv.get("byteStride") or dt.itemsize * n
        raw = np.frombuffer(binc, dtype=np.uint8, count=stride * (a["count"] - 1) + dt.itemsize * n, offset=start)
        out = np.lib.stride_tricks.as_strided(raw, shape=(a["count"], dt.itemsize * n), strides=(stride, 1))
        return np.frombuffer(np.ascontiguousarray(out).tobytes(), dtype=dt).reshape(a["count"], n)

    def mat(node):
        if "matrix" in node:
            return np.array(node["matrix"], float).reshape(4, 4).T
        M = np.eye(4)
        t = node.get("translation", [0, 0, 0])
        q = node.get("rotation", [0, 0, 0, 1])
        s = node.get("scale", [1, 1, 1])
        x, y, z, w = q
        R = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                      [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                      [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])
        M[:3, :3] = R * np.array(s)
        M[:3, 3] = t
        return M
    Vs, Fs, base = [], [], 0

    def walk(ni, parent):
        node = js["nodes"][ni]
        M = parent @ mat(node)
        nonlocal base
        if "mesh" in node:
            for pr in js["meshes"][node["mesh"]]["primitives"]:
                if pr.get("mode", 4) != 4:
                    continue
                P = acc(pr["attributes"]["POSITION"]).astype(float)
                I = acc(pr["indices"]).reshape(-1, 3).astype(np.int64) if "indices" in pr else \
                    np.arange(len(P)).reshape(-1, 3)
                P = (np.c_[P, np.ones(len(P))] @ M.T)[:, :3]
                Vs.append(P)
                Fs.append(I + base)
                base += len(P)
        for ch in node.get("children", []):
            walk(ch, M)
    scene = js.get("scenes", [{}])[js.get("scene", 0)] if js.get("scenes") else {"nodes": list(range(len(js["nodes"])))}
    for ni in scene.get("nodes", []):
        walk(ni, np.eye(4))
    if not Vs:
        raise env.ToolError("GLB has no triangle mesh")
    return np.vstack(Vs), np.vstack(Fs)


_TO_Z = {0: [1, 2, 0], 1: [2, 0, 1], 2: [0, 1, 2]}     # cyclic (keeps face winding): put axis a on Z
_FROM_Z = {0: [2, 0, 1], 1: [1, 2, 0], 2: [0, 1, 2]}


def remove_backdrop(V, F):
    """Image->3D models of light objects on light backgrounds sometimes include the background as a thin flat panel
    through the object (desk owl test 2026-12-20: 0.5 mm plane at y=0 spanning the whole bbox). Detect an axis-aligned
    slab holding many vertices and covering >= 90 % of the other two extents, then remove it: keep both sides of
    it and fill the slab with the object's own cross-section just outside it. Returns (V, F, info or None)."""
    from .meshtools import _manifold, _from_manifold
    import manifold3d as m3
    ext = V.max(0) - V.min(0)
    last = None
    for a in (1, 0, 2):
        c = V[:, a]
        bw = ext[a] / 200.0
        if bw <= 0:
            continue
        h, edges = np.histogram(c, bins=200)
        i = int(h.argmax())
        c0 = (edges[i] + edges[i + 1]) / 2
        S = V[np.abs(c - c0) < 3 * bw]
        if len(S) < 0.08 * len(V):
            continue
        o = [k for k in range(3) if k != a]
        cover = [(S[:, k].max() - S[:, k].min()) / ext[k] for k in o]
        if min(cover) < 0.9:
            continue
        lo, hi = S[:, a].min(), S[:, a].max()
        if hi - lo > 0.03 * ext[a]:
            continue
        c0, t = (lo + hi) / 2, (hi - lo) / 2 + 0.01 * ext[a]   # margin: slice clear of the panel faces
        try:
            M = _manifold(V[:, _TO_Z[a]], F)
            front = M.trim_by_plane([0, 0, 1], c0 + t)
            back = M.trim_by_plane([0, 0, -1], -(c0 - t))
            mid = m3.Manifold.extrude(M.slice(c0 + t), 2 * t).translate([0, 0, c0 - t])
            V2, F2 = _from_manifold(front + back + mid)
        except Exception as e:                 # not a valid solid: leave it, say so
            last = {"backdrop_found_axis": "xyz"[a], "removed": False, "why": str(e)[:120]}
            continue
        if len(F2) == 0:
            continue
        V2 = V2[:, _FROM_Z[a]]
        ext2 = V2.max(0) - V2.min(0)
        if all(ext2[k] >= 0.9 * ext[k] for k in o):          # panel still there: do not claim success
            last = {"backdrop_found_axis": "xyz"[a], "removed": False, "why": "panel still present after cut"}
            continue
        return V2, F2, {"backdrop_found_axis": "xyz"[a], "removed": True, "at": round(float(c0), 4),
                        "thickness": round(float(hi - lo), 4), "vertices_in_panel_pct": round(100 * len(S) / len(V))}
    return V, F, last


def glb_to_stl(glb, out_stl, size_mm=60.0, y_up=True, drop_backdrop=True, info=None):
    V, F = _gltf_mesh(glb)
    if y_up:                                  # glTF is Y-up; printers are Z-up
        V = V[:, [0, 2, 1]] * [1, -1, 1]
    if drop_backdrop:
        V, F, bd = remove_backdrop(V, F)
        if info is not None and bd:
            info["backdrop"] = bd
    ext = V.max(0) - V.min(0)
    k = float(size_mm) / float(ext.max())
    V = (V - V.min(0)) * k
    V[:, :2] -= (V[:, :2].max(0)) / 2         # centre on XY, base at z=0
    V, inv = np.unique(np.round(V, 5), axis=0, return_inverse=True)
    F = inv.reshape(-1)[F]
    write_stl(out_stl, V, F)
    return out_stl


def generate(prompt=None, image=None, size_mm=60.0, engine="hunyuan", seed=None, out_dir=None):
    if not prompt and not image:
        raise env.ToolError("give a prompt (text -> 3D) or an image path (image -> 3D)")
    out_dir = out_dir or env.new_work_dir("generate")
    os.makedirs(out_dir, exist_ok=True)
    steps = []
    try:
        if prompt and not image:          # the public Hunyuan Space has text->3D disabled: text -> image -> 3D
            c = _client(TEXT2IMG[0])
            r = c.predict(prompt=prompt + ", single object, full view, isolated on a plain solid medium grey background, product photo",
                          seed=float(seed or 0), randomize_seed=seed is None, width=1024, height=1024,
                          num_inference_steps=4, api_name=TEXT2IMG[1])
            img = _path(r[0])
            image = shutil.copy(img, os.path.join(out_dir, "concept.webp" if img.endswith(".webp") else "concept.png"))
            steps.append(f"image by {TEXT2IMG[0]}")
        hy = None
        if engine != "fast":
            try:
                hy = _client(TEXT3D[0])
            except env.ToolError as e:   # Hunyuan Space hangs at times (2026-12-20: RUNNING but no reply in 90 s)
                steps.append(f"{TEXT3D[0]} not answering, used {IMG3D_FAST[0]} instead ({str(e)[:80]})")
        if hy is None:
            from gradio_client import handle_file
            c = _client(IMG3D_FAST[0])
            r = c.predict(input_image=handle_file(image), foreground_ratio=0.85, remesh_option="None",
                          vertex_count=-1, texture_size=1024, api_name=IMG3D_FAST[1])
            glb = _path(r[1])
            steps.append(f"3D by {IMG3D_FAST[0]}")
        else:
            from gradio_client import handle_file
            r = hy.predict(image=handle_file(image), mv_image_front=None,
                          mv_image_back=None, mv_image_left=None, mv_image_right=None, steps=30, guidance_scale=5.0,
                          seed=float(seed or 1234), octree_resolution=256, check_box_rembg=True, num_chunks=8000,
                          randomize_seed=seed is None, api_name=TEXT3D[1])
            glb = _path(r[0])
            steps.append(f"3D by {TEXT3D[0]}")
    except env.ToolError:
        raise
    except Exception as e:
        msg = str(e)
        if "quota" in msg.lower() or "gpu" in msg.lower():
            msg += (" - free Hugging Face GPU quota reached: retry later or set HF_TOKEN (free account, "
                    "huggingface.co/settings/tokens) for a larger quota")
        raise env.ToolError(f"generation failed: {msg[:400]}")
    glb_local = shutil.copy(glb, os.path.join(out_dir, "model.glb"))
    info = {}
    stl = glb_to_stl(glb_local, os.path.join(out_dir, "model.stl"), size_mm, info=info)
    if info.get("backdrop", {}).get("removed"):
        steps.append("background panel removed from the 3D model")
    a = mesh.analyze(stl)
    res = {"prompt": prompt, "image": image, "steps": steps, "glb": glb_local, "stl": stl, **info,
           "size_mm": a["size_mm"], "mesh": a["mesh"], "best_orientations": a["orientations"][:2]}
    if not a["mesh"].get("manifold_ok"):
        rp = repair(stl, os.path.join(out_dir, "model_repaired.stl"))
        res["repaired"] = {"stl": rp["out"], "manifold_ok": rp.get("manifold_ok"), "holes_filled": rp.get("holes_filled")}
    res["next"] = "mesh_render to look at it, mesh_bridges / mesh_analyze for supports, then project_build"
    return res
