"""Mesh loading, printability analysis and images (numpy + matplotlib; manifold3d optional for checks)."""
import math, os, re, struct
import numpy as np
from . import env


def load_mesh(path):
    """(V float64 (n,3), F int64 (m,3)) from .stl (binary/ascii), .obj or .3mf (all build items merged)."""
    if not os.path.exists(path):
        raise env.ToolError(f"file not found: {path}")
    ext = os.path.splitext(path)[1].lower()
    if ext == ".stl":
        d = open(path, "rb").read()
        n = struct.unpack("<I", d[80:84])[0] if len(d) >= 84 else 0
        if len(d) == 84 + 50 * n and n > 0:
            tri = np.frombuffer(d[84:], dtype=np.dtype([("n", "<3f4"), ("v", "<9f4"), ("a", "<u2")]))["v"]
            tri = tri.reshape(-1, 3).astype(np.float64)
        else:
            nums = re.findall(rb"vertex\s+(\S+)\s+(\S+)\s+(\S+)", d)
            if not nums:
                raise env.ToolError(f"cannot parse STL {path}")
            tri = np.array(nums, dtype=np.float64)
        V, inv = np.unique(np.round(tri, 6), axis=0, return_inverse=True)
        return V, inv.reshape(-1, 3).astype(np.int64)
    if ext == ".obj":
        V, F = [], []
        for line in open(path, encoding="utf-8", errors="replace"):
            if line.startswith("v "):
                V.append([float(x) for x in line.split()[1:4]])
            elif line.startswith("f "):
                idx = [int(t.split("/")[0]) for t in line.split()[1:]]
                idx = [i - 1 if i > 0 else len(V) + i for i in idx]
                for k in range(1, len(idx) - 1):
                    F.append([idx[0], idx[k], idx[k + 1]])
        return np.array(V, float), np.array(F, np.int64)
    if ext == ".3mf":
        from .projects import Project, _transform, Q
        pr = Project(path)
        Vs, Fs, off = [], [], 0
        build = pr.model_root.find(Q("build"))
        for it in (build.findall(Q("item")) if build is not None else []):
            V, F = _object_mesh(pr, it.get("objectid"))
            R, t = _transform(it.get("transform"))
            Vs.append(V @ R + t); Fs.append(F + off); off += len(V)
        if not Vs:
            raise env.ToolError(f"no objects in {path}")
        return np.vstack(Vs), np.vstack(Fs)
    raise env.ToolError(f"unsupported mesh format {ext} (stl, obj, 3mf)")


def _object_mesh(pr, objid, fname="3D/3dmodel.model", depth=0):
    from .projects import Q, P_PATH, _transform
    import xml.etree.ElementTree as ET
    o = pr._file_objects(fname).get(str(objid))
    if o is None or depth > 8:
        return np.zeros((0, 3)), np.zeros((0, 3), np.int64)
    mesh = o.find(Q("mesh"))
    if mesh is not None:
        V = np.array([[float(v.get("x")), float(v.get("y")), float(v.get("z"))]
                      for v in mesh.find(Q("vertices")).findall(Q("vertex"))])
        F = np.array([[int(t.get("v1")), int(t.get("v2")), int(t.get("v3"))]
                      for t in mesh.find(Q("triangles")).findall(Q("triangle"))], np.int64)
        return V, F
    Vs, Fs, off = [], [], 0
    comps = o.find(Q("components"))
    for c in (comps.findall(Q("component")) if comps is not None else []):
        sub = (c.get(P_PATH) or "").lstrip("/") or fname
        V, F = _object_mesh(pr, c.get("objectid"), sub, depth + 1)
        R, t = _transform(c.get("transform"))
        Vs.append(V @ R + t); Fs.append(F + off); off += len(V)
    return (np.vstack(Vs), np.vstack(Fs)) if Vs else (np.zeros((0, 3)), np.zeros((0, 3), np.int64))


def rotate(V, rot_deg):
    rx, ry, rz = [math.radians(a) for a in rot_deg]
    Rx = np.array([[1, 0, 0], [0, math.cos(rx), -math.sin(rx)], [0, math.sin(rx), math.cos(rx)]])
    Ry = np.array([[math.cos(ry), 0, math.sin(ry)], [0, 1, 0], [-math.sin(ry), 0, math.cos(ry)]])
    Rz = np.array([[math.cos(rz), -math.sin(rz), 0], [math.sin(rz), math.cos(rz), 0], [0, 0, 1]])
    return V @ (Rz @ Ry @ Rx).T


ORIENTS = {"as_is (+Z up)": [0, 0, 0], "upside down (-Z up)": [180, 0, 0], "+Y up": [-90, 0, 0],
           "-Y up": [90, 0, 0], "+X up": [0, 90, 0], "-X up": [0, -90, 0]}


def analyze(path, threshold_angle=30.0, layer_height=0.2):
    """Size, volume, mesh health and, for 6 orientations, the area needing support (faces whose slope from
    horizontal is below `threshold_angle`, Bambu's support_threshold_angle) and the area on the bed."""
    V, F = load_mesh(path)
    T = V[F]
    N = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    A2 = np.linalg.norm(N, axis=1)
    area = A2 / 2
    Nn = N / (A2[:, None] + 1e-12)
    vol = float(np.sum(np.einsum("ij,ij->i", T[:, 0], np.cross(T[:, 1], T[:, 2]))) / 6)
    # mesh health: edges used exactly twice
    e = np.sort(np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1)
    _, cnt = np.unique(e, axis=0, return_counts=True)
    health = {"triangles": int(len(F)), "open_edges": int((cnt == 1).sum()), "non_manifold_edges": int((cnt > 2).sum()),
              "degenerate_faces": int((area < 1e-10).sum()), "inverted": bool(vol < 0)}
    try:
        import manifold3d as m3d
        m = m3d.Manifold(m3d.Mesh(vert_properties=V.astype(np.float32), tri_verts=F.astype(np.uint32)))
        health["manifold_ok"] = m.status() == m3d.Error.NoError
        if health["manifold_ok"]:
            health["parts"] = len(m.decompose())
            health["genus"] = m.genus()
    except Exception:
        pass
    mn, mx = V.min(0), V.max(0)
    res = {"file": path, "size_mm": [round(float(x), 2) for x in mx - mn], "volume_cm3": round(abs(vol) / 1000, 3),
           "surface_cm2": round(float(area.sum()) / 100, 2), "mesh": health, "orientations": []}
    cos_t = math.cos(math.radians(threshold_angle))
    for name, rot in ORIENTS.items():
        Vr = rotate(V, rot)
        Nr = rotate(Nn, rot)
        zc = Vr[F][:, :, 2].mean(1) - Vr[:, 2].min()
        down = -Nr[:, 2]
        on_bed = (down > 0.999) & (zc < layer_height * 0.6)
        over = (down > cos_t) & ~on_bed & (zc > layer_height)
        size = Vr.max(0) - Vr.min(0)
        res["orientations"].append({"orientation": name, "rotate_deg": rot,
                                    "bed_contact_mm2": round(float(area[on_bed].sum()), 1),
                                    "needs_support_mm2": round(float(area[over].sum()), 1),
                                    "overhang_heights_mm": sorted({round(float(h), 1) for h in zc[over]})[:12],
                                    "height_mm": round(float(size[2]), 2),
                                    "footprint_mm": [round(float(size[0]), 2), round(float(size[1]), 2)]})
    res["orientations"].sort(key=lambda o: (o["needs_support_mm2"], -o["bed_contact_mm2"]))
    res["note"] = ("needs_support = faces whose slope from horizontal is below threshold_angle (Bambu "
                   "support_threshold_angle), above the first layer. Tall/narrow orientations with small bed "
                   "contact may need a brim.")
    return res


def render(path, views=None, sections=None, out_png=None, size=6.0):
    """Shaded views (list of [elev, azim]) and/or cross sections ([{axis:'x'|'y'|'z', at:[...]}]) in one PNG."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from mpl_toolkits.mplot3d.art3d import Poly3DCollection
    V, F = load_mesh(path)
    views = views if views is not None else ([] if sections else [[30, -60], [30, 30], [-30, -60], [90, -90]])
    secs = []
    for s in (sections or []):
        for at in s.get("at", []):
            secs.append((s.get("axis", "z"), float(at)))
    n = len(views) + len(secs)
    if n == 0:
        raise env.ToolError("nothing to render")
    cols = min(4, n)
    rows = int(math.ceil(n / cols))
    fig = plt.figure(figsize=(size * cols * 0.75, size * rows * 0.75))
    T = V[F]
    N = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    N /= np.linalg.norm(N, axis=1)[:, None] + 1e-12
    L = np.array([0.3, -0.5, 0.8]); L /= np.linalg.norm(L)
    shade = np.clip(N @ L, 0, 1) * 0.7 + 0.3
    c = V.mean(0); r = (V.max(0) - V.min(0)).max() / 2
    k = 0
    for (el, az) in views:
        k += 1
        ax = fig.add_subplot(rows, cols, k, projection="3d")
        ax.add_collection3d(Poly3DCollection(T, facecolors=plt.cm.Greys(1 - shade * 0.8), edgecolor="none"))
        ax.set_xlim(c[0] - r, c[0] + r); ax.set_ylim(c[1] - r, c[1] + r); ax.set_zlim(c[2] - r, c[2] + r)
        ax.view_init(el, az); ax.set_title(f"elev {el} azim {az}", fontsize=9)
        ax.set_xlabel("x"); ax.set_ylabel("y"); ax.set_zlabel("z")
    for axis, at in secs:
        k += 1
        ax = fig.add_subplot(rows, cols, k)
        a = "xyz".index(axis)
        u, v = [i for i in range(3) if i != a]
        segs = _section_segments(T, a, at)
        for s in segs:
            ax.plot([s[0][u], s[1][u]], [s[0][v], s[1][v]], "k-", lw=1)
        ax.set_aspect("equal"); ax.grid(alpha=0.3)
        ax.set_title(f"section {axis}={at}", fontsize=9)
        ax.set_xlabel("xyz"[u]); ax.set_ylabel("xyz"[v])
    plt.tight_layout()
    out_png = out_png or os.path.join(env.new_work_dir("render"), "render.png")
    fig.savefig(out_png, dpi=70)
    plt.close(fig)
    return out_png


def _section_segments(T, a, at):
    d = T[:, :, a] - at
    segs = []
    for tri, dd in zip(T, d):
        pts = []
        for i in range(3):
            j = (i + 1) % 3
            if (dd[i] < 0) != (dd[j] < 0):
                t = dd[i] / (dd[i] - dd[j])
                pts.append(tri[i] + t * (tri[j] - tri[i]))
        if len(pts) == 2:
            segs.append(pts)
    return segs
