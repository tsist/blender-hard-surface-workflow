"""Analytic reflection hints for the straight portion of a planned SET strip.

All coordinates returned here are in world metres. These samples precede
UV filtering, endpoint protection and material or lighting evaluation.
"""
import math

from mathutils import Vector

from . import bake_bands, bake_edges

LIMIT = 8
FRACTIONS = (.3, .5, .7)


def _unit(value):
    v = Vector(value)
    if len(v) != 3 or not math.isfinite(v.length) or not v.length > 0:
        raise ValueError("需要有限的非零三维向量")
    return v / v.length


def reflection(sample, view):
    """Unit direction from the surface toward a light. View points to the eye."""
    n, v = _unit(sample["normal"]), _unit(view)
    return list(_unit(2 * n.dot(v) * n - v))


def _side(bands, edge, face):
    matches = [b for b in bands if b["edge"] == edge and b["face"] == face]
    if len(matches) != 1:
        raise ValueError(f"边 {edge} · 面 {face} 需有唯一的指定宽度")
    return matches[0]


def samples(obj, bands, edge, face):
    """Use the complete, unmodified bake_bands.plan from this mesh snapshot."""
    if type(edge) is not int or type(face) is not int or min(edge, face) < 0:
        raise ValueError("边和面编号须为非负整数")
    band = _side(bands, edge, face)
    bake_edges.require_static(obj)
    matrix = obj.matrix_world
    rotation = matrix.to_3x3()
    a, b = Vector(band["a"]), Vector(band["b"])
    delta = b - a
    width = band["width"]
    if not math.isfinite(width) or not delta.length > 2 * width > 0:
        raise ValueError(f"边 {edge} · 长度或宽度无效")
    axis = _unit(rotation @ delta)
    inward = _unit(band["inward"])
    n, other = _unit(band["normal"]), _unit(band["other"])
    # Spherical interpolation preserves the quarter turn on oblique bevels.
    if not inward.dot(other) < 0 or n.cross(other).length < 1e-6:
        raise ValueError(f"边 {edge} · 面 {face} 外法线无效")
    normal = _unit(rotation @ n.slerp(other, .25))
    face_normal = _unit(rotation @ n)
    offset = inward * (.5 * width)
    for key, direction in (("a", delta), ("b", -delta)):
        join = band.get("joins", {}).get(key)
        # The closest sample is sufficient as the peer's signed depth
        # increases along the edge. Check at half width, not on the ridge.
        if join:
            peer = _side(bands, join["peer"], face)
            depth = (direction * FRACTIONS[0] + offset).dot(_unit(peer["inward"]))
            if not depth > peer["width"] * (1 + 1e-6):
                raise ValueError(f"边 {edge} · 面 {face} 样点落入盒角")
        elif delta.length * FRACTIONS[0] < width:
            raise ValueError(f"边 {edge} · 样点落入端头渐弱区")
    results = []
    for fraction in FRACTIONS:
        point = matrix @ (a + delta * fraction + offset)
        if not all(map(math.isfinite, point)):
            raise ValueError(f"边 {edge} · 世界坐标无效")
        results.append(dict(edge=edge, face=face, slot=band["slot"], fraction=fraction,
                            point=list(point), normal=list(normal), face_normal=list(face_normal),
                            axis=list(axis), width_mm=float(width * 1000)))
    return results


def selection_report(obj, indices, marks, convex):
    """Bound the extra work. The usual selection and mark digests are untouched."""
    data = dict(ready=False, scope="analytic_half_width", units="world_m", limit=LIMIT, sides=[])
    if len(indices) > LIMIT:
        return dict(data, reason=f"查看反射方向时请最多选择 {LIMIT} 条边")
    if not convex["ready"]:
        return dict(data, reason=convex["reason"])
    try:
        # A truncated example may lack the selected edge or its corner peer.
        bands = (bake_bands.plan(obj, marks["groups"], extended=True)
                 if convex["truncated"] else convex["examples"])
        for band in bands:
            edge, face = band["edge"], band["face"]
            if edge not in indices:
                continue
            side = dict(edge=edge, face=face, slot=band["slot"], width_mm=band["width"] * 1000)
            try:
                side["samples"] = samples(obj, bands, edge, face)
            except ValueError as exc:
                side["reason"] = str(exc)
            data["sides"].append(side)
        data["ready"] = bool(data["sides"]) and all("samples" in s for s in data["sides"])
    except (RuntimeError, ValueError) as exc:
        data["reason"] = str(exc)
    return data
