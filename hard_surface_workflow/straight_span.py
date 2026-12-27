"""Resize one empty axial span, keeping rigid ends on a closed control mesh."""
import math

import bmesh
import numpy as np


def _component(seed, neighbours):
    pending, visited = [seed], {seed}
    while pending:
        for v in neighbours(pending.pop()):
            if v not in visited:
                visited.add(v)
                pending.append(v)
    return visited


def _check_band(mesh, axis, x, low, high):
    """Prove a single straight quad belt bridges the two rigid parts."""
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        bm.verts.index_update()
        if (not bm.faces or any(not v.is_manifold for v in bm.verts)
                or any(not e.is_manifold or not e.is_contiguous for e in bm.edges)
                or any(not f.calc_area() > 0 for f in bm.faces)):
            raise ValueError("Preserving ends requires a closed consistently wound mesh with nonzero faces")
        if len(_component(next(iter(bm.verts)), lambda v: (e.other_vert(v) for e in v.link_edges))) != len(bm.verts):
            raise ValueError("Preserving ends requires a single connected mesh")
        links = {}
        for e in bm.edges:
            a, b = e.verts
            if x[a.index] > x[b.index]:
                a, b = b, a
            if x[a.index] > low or x[b.index] < high:
                continue
            if (x[a.index] != low or x[b.index] != high
                    or any(a.co[j] != b.co[j] for j in range(3) if j != axis)):
                raise ValueError("Only parallel edges spanning the same two local section planes are supported")
            links[e] = set()
        if len(links) < 3:
            raise ValueError("No closed middle section found")
        for edge, adjacent in links.items():
            for face in edge.link_faces:
                if len(face.verts) != 4:
                    raise ValueError("The straight middle section must have quadrilateral sides")
                opposite = [e for e in face.edges if e != edge and e in links]
                if len(opposite) != 1 or any(v in opposite[0].verts for v in edge.verts):
                    raise ValueError("The straight middle section requires opposite parallel edges")
                adjacent.add(opposite[0])
            if len(adjacent) != 2:
                raise ValueError("The middle section must form one closed ring")
        if len(_component(next(iter(links)), links.__getitem__)) != len(links):
            raise ValueError("Multiple middle section rings require a part-specific edit")
        return len(links)
    finally:
        bm.free()


def resize_coordinates(item, points, axis, target):
    """Return coordinates and a measurement only. Never edit a rejected mesh."""
    if item.modifiers or item.data.users != 1 or item.mode != 'OBJECT':
        raise ValueError("Preserving ends requires one independent object-mode mesh without modifiers")
    linear = np.asarray(item.matrix_world.to_3x3(), dtype=np.float64)
    if (not np.isfinite(linear).all() or not np.allclose(linear.T @ linear, np.eye(3), rtol=0, atol=2e-6)
            or np.linalg.det(linear) <= 0):
        raise ValueError("Apply scale and remove reflection and shear before preserving ends")
    # The caller supplies all vertices in index order. Use double precision for
    # planning, then test the float32 coordinates that Blender actually stores.
    x = np.array([p[axis] for p in points], dtype=np.float64)
    extent = float(np.ptp(x))
    center = (float(x.max()) + float(x.min())) / 2
    if not extent or not math.isfinite(target) or target <= 0 or np.any(x == center):
        raise ValueError("A positive target and a vertex-free middle plane are required")
    left = x < center
    low, high = float(x[left].max()), float(x[~left].min())
    bridge = _check_band(item.data, axis, x, low, high)
    shift = (target - extent) * 0.5
    if high - low + 2 * shift <= 0:
        raise ValueError("The target would collapse or reverse the straight middle section")
    planned = x + np.where(left, -shift, shift)
    if np.max(np.abs(planned)) > np.finfo(np.float32).max:
        raise ValueError("Target exceeds mesh coordinate precision")
    actual = planned.astype(np.float32).astype(np.float64)
    # A width alone can be right when one end rounded to zero movement and
    # the other took the full change. A repeated float32 target is a no-op.
    if np.float32(target) == np.float32(extent):
        actual = x.copy()
    elif not np.allclose(actual - x, np.where(left, -shift, shift), rtol=1e-3, atol=0):
        raise ValueError("Mesh precision cannot move both ends equally. Recenter the mesh or increase the change")
    gap = float(actual[~left].min() - actual[left].max())
    # Do not let rounding collapse a narrow bevel, consume the gap or
    # appreciably reshape any axial interval on either rigid end.
    levels = np.unique(x)
    moved = np.unique(actual)
    same_side = (levels[1:] < center) == (levels[:-1] < center)
    new_center = (float(actual.min()) + float(actual.max())) / 2
    if (not actual[left].max() < new_center < actual[~left].min() or len(moved) != len(levels)
            or not math.isclose(gap, high - low + 2 * shift, rel_tol=1e-3)
            or not math.isclose(float(np.ptp(actual)), target, rel_tol=2e-6)
            or not np.allclose(np.diff(moved)[same_side], np.diff(levels)[same_side], rtol=1e-3, atol=0)):
        raise ValueError("Target would lose straight span or end detail at mesh precision")
    coords = [point.copy() for point in points]
    for p, value in zip(coords, actual):
        p[axis] = float(value)
    return coords, {
        "axis": "XYZ"[axis], "end_vertices": [int(left.sum()), int((~left).sum())],
        "bridge_edges": bridge, "before_bu": high - low, "after_bu": gap,
        "max_shift_error_bu": float(np.max(np.abs(actual - planned))),
    }
