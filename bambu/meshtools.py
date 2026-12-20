"""Mesh tools: bridge/overhang check against our measured limits, repair, cut with dowel holes, lay flat, scale,
colour text inlay. numpy + manifold3d + Pillow + matplotlib (fonts) from the project venv.
Ideas from brs077/3dp-mcp-server, slicewise, printable-mcp (bridges/overhangs), catesworks/bambu-cli-mcp and
laltaffer/bambu-print-prep-mcp (repair, cut, dowels, lay flat, scale), danielefinocchiaro (text relief).
"""
import math, os, struct
import numpy as np
from . import env
from .mesh import load_mesh, rotate

# Measured on real prints (CLAUDE.md "Bridge limits"): keep in sync when new results arrive.
BRIDGE_LIMITS = {"PETG": {"ok_mm": 10, "bad_mm": 29,
                          "note": "PETG Basic 0.20 mm: 29 mm printed badly (2026-12-04); design for <= 10 mm; "
                                  "10-29 mm untested"},
                 "PLA": {"ok_mm": None, "bad_mm": None, "note": "PLA: no measurement yet"}}


# ----------------------------------------------------------------------------- helpers
def write_stl(path, V, F):
    T = V[F].astype(np.float32)
    N = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    N /= np.linalg.norm(N, axis=1)[:, None] + 1e-12
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"bambu-mcp".ljust(80, b" ") + struct.pack("<I", len(F)))
        rec = np.zeros(len(F), dtype=np.dtype([("n", "<3f4"), ("v", "<9f4"), ("a", "<u2")]))
        rec["n"] = N
        rec["v"] = T.reshape(-1, 9)
        fh.write(rec.tobytes())
    return path


def _out(path, src, suffix):
    if path:
        return path
    base = os.path.splitext(os.path.basename(src))[0]
    return os.path.join(env.new_work_dir("mesh"), f"{base}_{suffix}.stl")


def _manifold(V, F):
    import manifold3d as m3d
    m = m3d.Manifold(m3d.Mesh(vert_properties=V.astype(np.float32), tri_verts=F.astype(np.uint32)))
    if m.status() != m3d.Error.NoError:
        raise env.ToolError(f"mesh is not a closed solid ({m.status()}): run mesh_repair first")
    return m


def _from_manifold(m):
    mesh = m.to_mesh()
    return np.asarray(mesh.vert_properties)[:, :3].astype(np.float64), np.asarray(mesh.tri_verts).astype(np.int64)


def _raster(polys, res):
    """polys: list of (k,2) arrays (filled, even-odd). -> mask, origin."""
    from PIL import Image, ImageDraw
    allp = np.vstack(polys)
    mn = allp.min(0) - 2 * res
    mx = allp.max(0) + 2 * res
    w, h = [int(math.ceil(v)) + 1 for v in (mx - mn) / res]
    if w * h > 6_000_000:
        res *= math.sqrt(w * h / 6_000_000)
        w, h = [int(math.ceil(v)) + 1 for v in (mx - mn) / res]
    img = Image.new("1", (w, h), 0)
    d = ImageDraw.Draw(img)
    for p in polys:
        q = [tuple(x) for x in ((p - mn) / res)]
        if len(q) >= 3:
            d.polygon(q, fill=1, outline=1)
    return np.array(img, dtype=bool), mn, res


def _inscribed(mask):
    """Exact Euclidean distance (pixels) from each inside pixel to the region edge. The filled polygon covers
    pixel centres ON its outline too (one extra pixel), so 1 px is taken off to measure to the edge itself."""
    from scipy.ndimage import distance_transform_edt
    d = distance_transform_edt(mask).astype(np.float32)
    return np.where(mask, np.maximum(d - 1.0, 0), 0)


# ----------------------------------------------------------------------------- bridges / overhangs
def bridges(path, rotate_deg=(0, 0, 0), material="PETG", flat_angle=15.0, layer_height=0.2, res=0.25):
    """Downward-facing (near) flat areas above the bed in the given orientation, grouped into regions, with the
    unsupported span = 2 x largest inscribed radius of the region (the shortest way across it)."""
    V, F = load_mesh(path)
    V = rotate(V, rotate_deg)
    V[:, 2] -= V[:, 2].min()
    T = V[F]
    N = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    A = np.linalg.norm(N, axis=1)
    Nn = N / (A[:, None] + 1e-12)
    zc = T[:, :, 2].mean(1)
    down = (-Nn[:, 2] > math.cos(math.radians(flat_angle))) & (zc > layer_height * 0.75) & (A > 1e-9)
    idx = np.nonzero(down)[0]
    # connected components over shared vertices among the selected faces
    parent = {int(i): int(i) for i in idx}

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a
    by_vert = {}
    for i in idx:
        for v in F[i]:
            j = by_vert.setdefault(int(v), int(i))
            if j != i:
                ra, rb = find(int(i)), find(j)
                if ra != rb:
                    parent[ra] = rb
    groups = {}
    for i in idx:
        groups.setdefault(find(int(i)), []).append(int(i))
    lim = BRIDGE_LIMITS.get(material.upper().split()[0], BRIDGE_LIMITS["PLA"])
    regions = []
    for faces in groups.values():
        area = float(A[faces].sum() / 2)
        if area < 1.0:
            continue
        polys = [T[f][:, :2] for f in faces]
        mask, mn, r = _raster(polys, res)
        dist = _inscribed(mask)
        span = float(2 * dist.max() * r)
        iy, ix = np.unravel_index(np.argmax(dist), dist.shape)
        if lim["ok_mm"] is None:
            verdict = "no measured limit for this material: print a small test"
        elif span <= lim["ok_mm"]:
            verdict = "OK (within the measured limit)"
        elif span < lim["bad_mm"]:
            verdict = "UNTESTED span: print a small test, or reshape (45 deg chamfer / roof) or add supports"
        else:
            verdict = "TOO LONG: measured to print badly - reshape or use supports"
        bb = np.vstack(polys)
        regions.append({"z_mm": round(float(zc[faces].mean()), 2), "area_mm2": round(area, 1),
                        "span_mm": round(span, 1), "widest_point_xy": [round(float(mn[0] + ix * r), 1),
                                                                        round(float(mn[1] + iy * r), 1)],
                        "bbox_xy": [round(float(x), 1) for x in (*bb.min(0), *bb.max(0))], "verdict": verdict})
    regions.sort(key=lambda g: -g["span_mm"])
    return {"file": path, "rotate_deg": list(rotate_deg), "material": material, "limits": lim,
            "regions": regions[:40], "regions_total": len(regions),
            "worst_span_mm": regions[0]["span_mm"] if regions else 0,
            "note": "span = shortest way across each downward flat area (where the bridge has to reach); "
                    "Studio bridges between walls, so an area that is also supported from below by the model "
                    "itself is shown too - check its z."}


# ----------------------------------------------------------------------------- repair
def repair(path, out=None):
    V, F = load_mesh(path)
    rep = {"before": {"triangles": int(len(F))}}
    try:
        import manifold3d as m3d
        if m3d.Manifold(m3d.Mesh(vert_properties=V.astype(np.float32),
                                 tri_verts=F.astype(np.uint32))).status() == m3d.Error.NoError:
            out = _out(out, path, "repaired")
            write_stl(out, V, F)
            return dict(rep, out=out, manifold_ok=True, note="already a closed solid: copied unchanged")
    except ImportError:
        pass
    T = V[F]
    A = np.linalg.norm(np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]), axis=1)
    keep = (A > 1e-10) & (F[:, 0] != F[:, 1]) & (F[:, 1] != F[:, 2]) & (F[:, 0] != F[:, 2])
    F = F[keep]
    key = np.sort(F, axis=1)
    _, first = np.unique(key, axis=0, return_index=True)
    rep["removed_degenerate"] = int((~keep).sum())
    rep["removed_duplicates"] = int(len(F) - len(first))
    F = F[np.sort(first)]
    # consistent winding by BFS over shared edges
    from collections import defaultdict, deque
    emap = defaultdict(list)
    for i, f in enumerate(F):
        for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
            emap[(min(a, b), max(a, b))].append(i)
    seen = np.zeros(len(F), bool)
    flips = 0
    for s in range(len(F)):
        if seen[s]:
            continue
        seen[s] = True
        dq = deque([s])
        while dq:
            i = dq.popleft()
            f = F[i]
            for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
                for j in emap[(min(a, b), max(a, b))]:
                    if j == i or seen[j]:
                        continue
                    g = F[j]
                    same_dir = any((g[k] == a and g[(k + 1) % 3] == b) for k in range(3))
                    if same_dir:
                        F[j] = g[[0, 2, 1]]
                        flips += 1
                    seen[j] = True
                    dq.append(j)
    rep["faces_flipped_for_consistency"] = flips
    # fill holes: boundary edge loops -> fan around their centroid
    e = np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    k = np.sort(e, axis=1)
    _, inv, cnt = np.unique(k, axis=0, return_inverse=True, return_counts=True)
    bnd = e[cnt[inv] == 1]
    # reversed direction (b -> a) closes the hole with the right winding; walk EDGES, since two holes may share
    # a vertex
    out_edges = defaultdict(list)
    for a, b in bnd:
        out_edges[int(b)].append(int(a))
    holes, newV, newF = 0, [V], [F]
    nv = len(V)
    for start in list(out_edges):
        while out_edges[start]:
            loop, cur = [start], out_edges[start].pop()
            while cur != start and out_edges.get(cur) and len(loop) < 100000:
                loop.append(cur)
                cur = out_edges[cur].pop()
            if cur != start:
                continue
            c = V[loop].mean(0)
            newV.append(c[None])
            for i in range(len(loop)):
                newF.append(np.array([[loop[i], loop[(i + 1) % len(loop)], nv]]))
            nv += 1
            holes += 1
    V = np.vstack(newV)
    F = np.vstack(newF)
    vol = float(np.sum(np.einsum("ij,ij->i", V[F][:, 0], np.cross(V[F][:, 1], V[F][:, 2]))) / 6)
    if vol < 0:
        F = F[:, [0, 2, 1]]
        rep["inverted_fixed"] = True
    rep["holes_filled"] = holes
    try:
        import manifold3d as m3d
        m = m3d.Manifold(m3d.Mesh(vert_properties=V.astype(np.float32), tri_verts=F.astype(np.uint32)))
        rep["manifold_ok"] = m.status() == m3d.Error.NoError
    except Exception as ex:
        rep["manifold_ok"] = f"check failed: {ex}"
    out = _out(out, path, "repaired")
    write_stl(out, V, F)
    rep.update({"out": out, "after": {"triangles": int(len(F)), "volume_cm3": round(abs(vol) / 1000, 3)}})
    return rep


# ----------------------------------------------------------------------------- transforms
def scale(path, factor=None, size=None, out=None):
    """factor: number or [fx,fy,fz]; size: {x|y|z: mm} uniform scale to reach that dimension."""
    V, F = load_mesh(path)
    ext = V.max(0) - V.min(0)
    if size:
        ax, mm = next(iter(size.items()))
        f = np.array([float(mm) / ext["xyz".index(ax)]] * 3)
    elif isinstance(factor, (list, tuple)):
        f = np.array([float(x) for x in factor])
    elif factor:
        f = np.array([float(factor)] * 3)
    else:
        raise env.ToolError("give factor or size")
    V2 = (V - V.min(0)) * f
    out = _out(out, path, "scaled")
    write_stl(out, V2, F)
    return {"out": out, "factor": [round(float(x), 5) for x in f], "size_mm": [round(float(x), 2) for x in V2.max(0)]}


def lay_flat(path, out=None):
    """Rotate so the largest flat face of the convex hull lies on the bed."""
    V, F = load_mesh(path)
    m = _manifold(V, F)
    hv, hf = _from_manifold(m.hull())
    T = hv[hf]
    N = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    A = np.linalg.norm(N, axis=1)
    Nn = N / (A[:, None] + 1e-12)
    keys = np.round(Nn, 3)
    uniq, inv = np.unique(keys, axis=0, return_inverse=True)
    area = np.bincount(inv.ravel(), weights=A / 2)
    n = uniq[np.argmax(area)]
    n = n / np.linalg.norm(n)
    target = np.array([0, 0, -1.0])
    v = np.cross(n, target)
    c = float(np.dot(n, target))
    if np.linalg.norm(v) < 1e-9:
        R = np.eye(3) if c > 0 else np.diag([1, -1, -1.0])
    else:
        vx = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
        R = np.eye(3) + vx + vx @ vx * (1 / (1 + c))
    V2 = V @ R.T
    V2 -= [V2[:, 0].min(), V2[:, 1].min(), V2[:, 2].min()]
    out = _out(out, path, "flat")
    write_stl(out, V2, F)
    return {"out": out, "bed_contact_mm2": round(float(area.max()), 1), "size_mm": [round(float(x), 2) for x in V2.max(0)]}


# ----------------------------------------------------------------------------- cut with dowels
def _to_z(axis):
    """Rotation taking `axis` (x|y|z) to +z, and back."""
    R = {"z": np.eye(3), "x": np.array([[0, 0, -1], [0, 1, 0], [1, 0, 0.0]]),
         "y": np.array([[1, 0, 0], [0, 0, -1], [0, 1, 0.0]])}[axis]
    return R, R.T


def cut(path, axis="z", at=None, dowels=2, dowel_d=5.0, dowel_len=10.0, clearance=0.2, out_dir=None):
    """Cut a solid with a plane normal to `axis` at coordinate `at` (default: middle). With dowels > 0, matching
    blind holes are made in both halves and pin STLs are written (print pins flat or upright; PLA/PETG)."""
    import manifold3d as m3d
    V, F = load_mesh(path)
    R, Rb = _to_z(axis)
    Vz = V @ R.T
    if at is None:
        a_z = float((Vz[:, 2].min() + Vz[:, 2].max()) / 2)
    else:
        # `at` is given in the ORIGINAL axis coordinate: map the point onto the rotated z
        p = np.zeros(3)
        p["xyz".index(axis)] = float(at)
        a_z = float((p @ R.T)[2])
    m = _manifold(Vz, F)
    top, bottom = m.split_by_plane([0, 0, 1], a_z)
    if top.is_empty() or bottom.is_empty():
        raise env.ToolError("the plane does not cross the model")
    holes = []
    if dowels:
        cs = m.slice(a_z)
        polys = [np.asarray(p) for p in cs.to_polygons()]
        mask, mn, r = _raster(polys, 0.25)
        dist = _inscribed(mask) * r
        need = dowel_d / 2 + clearance + 1.2                # keep >= 1.2 mm of wall around each hole
        pts = []
        cand = np.argwhere(dist >= need)
        if len(cand):
            ys, xs = cand[:, 0], cand[:, 1]
            P = np.c_[mn[0] + xs * r, mn[1] + ys * r]
            score = dist[ys, xs]
            pts.append(P[np.argmax(score)])
            while len(pts) < int(dowels):
                d = np.min(np.linalg.norm(P[:, None, :] - np.array(pts)[None], axis=2), axis=1)
                ok = d >= dowel_d * 2.5
                if not ok.any():
                    break
                pts.append(P[ok][np.argmax(d[ok])])
        depth = dowel_len / 2 + 0.5
        rad = dowel_d / 2 + clearance / 2
        for pnt in pts:
            hole = m3d.Manifold.cylinder(2 * depth, rad, rad, 48, True).translate([float(pnt[0]), float(pnt[1]), a_z])
            top = top - hole
            bottom = bottom - hole
            holes.append([round(float(x), 2) for x in (np.array([pnt[0], pnt[1], a_z]) @ R)])
    out_dir = out_dir or env.new_work_dir("cut")
    base = os.path.splitext(os.path.basename(path))[0]
    files = {}
    for nm, part in (("top", top), ("bottom", bottom)):
        Vp, Fp = _from_manifold(part)
        files[nm] = write_stl(os.path.join(out_dir, f"{base}_{nm}.stl"), Vp @ R, Fp)
    if holes:
        pin = m3d.Manifold.cylinder(dowel_len, dowel_d / 2, dowel_d / 2, 48, False)
        Vp, Fp = _from_manifold(pin)
        files["pin"] = write_stl(os.path.join(out_dir, f"{base}_pin_x{len(holes)}.stl"), Vp, Fp)
    res = {"files": files, "plane": {"axis": axis, "at": at if at is not None else round(a_z, 2)},
           "dowels": len(holes), "dowel_positions": holes, "dowel_d": dowel_d, "dowel_len": dowel_len,
           "hole_d": round(dowel_d + clearance, 2)}
    if dowels and len(holes) < int(dowels):
        res["warning"] = f"only {len(holes)} dowel(s) fit in the cut section with {dowel_d} mm pins"
    res["note"] = "Halves keep the original position; print each with the cut face on the bed (mesh_lay_flat helps)."
    return res


# ----------------------------------------------------------------------------- colour text inlay
def text_solid(text, height_mm, depth_mm, font="DejaVu Sans", bold=True, mirror=False):
    import manifold3d as m3d
    from matplotlib.textpath import TextPath
    from matplotlib.font_manager import FontProperties
    tp = TextPath((0, 0), text, size=10, prop=FontProperties(family=font, weight="bold" if bold else "normal"))
    polys = [np.asarray(p) for p in tp.to_polygons() if len(p) >= 3]
    if not polys:
        raise env.ToolError("empty text")
    allp = np.vstack(polys)
    mn, mx = allp.min(0), allp.max(0)
    k = height_mm / (mx[1] - mn[1])
    polys = [((p - mn) * k - (mx - mn) * k / 2) for p in polys]
    if mirror:
        polys = [p * [-1, 1] for p in polys]
    cs = m3d.CrossSection([p.tolist() for p in polys], m3d.FillRule.EvenOdd)
    return m3d.Manifold.extrude(cs, depth_mm), [round(float(x), 2) for x in (mx - mn) * k]


def text_inlay(path, text, face="bottom", center=None, height_mm=6.0, depth_mm=0.6, rotate_deg=0.0,
               font="DejaVu Sans", out_dir=None):
    """Body with a text-shaped recess + the text as a separate part, to print in two colours with project_build
    parts [{file: body, filament: A}, {file: text, filament: B}]. face 'bottom' (read from below: mirrored, first
    layers - the method chosen for the cutlery boxes) or 'top'. 0.6 mm = 3 layers of 0.2 mm."""
    V, F = load_mesh(path)
    body = _manifold(V, F)
    mn, mx = V.min(0), V.max(0)
    solid, size = text_solid(text, height_mm, depth_mm, font, True, mirror=(face == "bottom"))
    if rotate_deg:
        solid = solid.rotate([0, 0, float(rotate_deg)])
    cx, cy = center or ((mn[0] + mx[0]) / 2, (mn[1] + mx[1]) / 2)
    z0 = mn[2] if face == "bottom" else mx[2] - depth_mm
    solid = solid.translate([float(cx), float(cy), float(z0)])
    txt = solid ^ body
    if txt.is_empty():
        raise env.ToolError("the text does not overlap the chosen face")
    rest = body - txt
    out_dir = out_dir or env.new_work_dir("inlay")
    base = os.path.splitext(os.path.basename(path))[0]
    Vb, Fb = _from_manifold(rest)
    Vt, Ft = _from_manifold(txt)
    fb = write_stl(os.path.join(out_dir, f"{base}_body.stl"), Vb, Fb)
    ft = write_stl(os.path.join(out_dir, f"{base}_text.stl"), Vt, Ft)
    return {"body": fb, "text": ft, "text_size_mm": size, "depth_mm": depth_mm, "face": face,
            "text_volume_mm3": round(float(txt.volume()), 1),
            "next": "project_build objects=[{name, parts:[{file: body, filament: <body slot>}, {file: text, "
                    "filament: <text slot>}]}]; keep the two filaments on different nozzles (see CLAUDE.md)."}
