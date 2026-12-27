"""Read-only, face-local support of the explicit edge-normal instructions.

Free ends are square. Joined ends follow the neighbouring edge on each face.
A contact on its zero-strength boundary does not affect a protected edge.
"""
import math

from mathutils import Vector

from . import bake_edges, selection


class BandError(ValueError):
    """Also expose the involved edge numbers for the non-destructive overlay."""

    def __init__(self, reason, *edges):
        self.edges = tuple(dict.fromkeys(edges))
        self.reason = reason
        prefix = "边 " + "、".join(map(str, self.edges)) + " · " if self.edges else ""
        super().__init__(prefix + reason)


def _instructions(groups, count):
    widths, hold = {}, set()
    for group in groups:
        mode, mm, indices = group["mode"], group["width_mm"], group["indices"]
        if (mode not in ("SET", "HOLD_SHARP") or type(mm) not in (int, float)
                or not math.isfinite(mm) or (mm <= 0 if mode == "SET" else mm != 0)):
            raise BandError("标记类型或宽度无效", *indices[:1])
        for index in indices:
            if type(index) is not int or not 0 <= index < count:
                raise BandError("边号超出范围", index)
            if index in widths or index in hold:
                raise BandError("同一条边有重复或冲突标记", index)
            if mode == "SET":
                widths[index] = mm / 1000.
            else:
                hold.add(index)
    return widths, hold


def _check_shells(bm, seed):
    """Check each component separately. An inverted small shell cannot hide
    behind the positive volume of a larger, unrelated component.
    """
    for edge in bm.edges:
        if not edge.is_manifold or not edge.is_contiguous:
            raise BandError("网格开口、非流形或绕向不一致", seed, edge.index)
    for vert in bm.verts:
        if not vert.is_manifold or not all(map(math.isfinite, vert.co)):
            raise BandError(f"顶点 {vert.index} 非流形或坐标无效", seed)
    visited = set()
    for face in bm.faces:
        if face in visited:
            continue
        origin = face.verts[0].co
        visited.add(face)
        stack = [face]
        volumes = []
        while stack:
            current = stack.pop()
            for edge in current.edges:
                for other in edge.link_faces:
                    if other not in visited:
                        visited.add(other)
                        stack.append(other)
            a, b, *tail = (v.co - origin for v in current.verts)
            for c in tail:
                volumes.append(a.dot(b.cross(c)))
                b = c
        if not math.fsum(volumes) > 0:
            raise BandError(f"面 {face.index} 所在壳体反向或体积为零", seed, face.edges[0].index)


def _frame(edge, face):
    """Derive from live loop coordinates, even before the edit normals refresh."""
    if len(face.verts) not in (3, 4):
        raise BandError(f"面 {face.index} 需为三角面或四边面", edge.index)
    loop = next(loop for loop in face.loops if loop.edge == edge)
    a = loop.vert.co
    ab = loop.link_loop_next.vert.co - a
    normal = ab.cross(loop.link_loop_prev.vert.co - a).normalized()
    if not normal.length_squared > .99:
        raise BandError(f"面 {face.index} 退化", edge.index)
    for corner in face.loops:
        v = corner.vert.co
        u = corner.link_loop_next.vert.co - v
        w = corner.link_loop_prev.vert.co - v
        if not u.cross(w).dot(normal) > 1e-6 * u.length * w.length:
            raise BandError(f"面 {face.index} 非凸或退化", edge.index)
        if abs(normal.dot(u)) > 1e-5 * u.length:
            raise BandError(f"面 {face.index} 不共面", edge.index)
    return normal, normal.cross(ab).normalized()


def end_offsets(bm, band):
    """Per end, return the two sides of the shared patch and its axial reach.

    From the vertex, travel across on the peer and along on the marked edge.
    Each trip is w/sin(theta), so their vector sum is the intersection of the
    parallel offsets. At a free end the patch represents the ordinary fade.
    """
    edge = bm.edges[band["edge"]]
    width = band["width"]
    for key, v in zip("ab", edge.verts):
        direction = (edge.other_vert(v).co - v.co).normalized()
        join = band.get("joins", {}).get(key)
        if not join:
            yield Vector(band["inward"]) * width, direction * width, width
            continue
        peer = bm.edges[join["peer"]]
        other = (peer.other_vert(v).co - v.co).normalized()
        cosine = direction.dot(other)
        step = width / direction.cross(other).length
        # On acute corners the offset intersection reaches further along the
        # edge. On obtuse ones the point on the edge reaches furthest.
        yield other * step, direction * step, step * (1. + max(0., cosine))


def _fit(bm, band, ends, hold):
    # In a convex face only the two offset corners need testing. Compare
    # relative distances before adding the offset to avoid losing small widths.
    edge, face = bm.edges[band["edge"]], bm.faces[band["face"]]
    normal, width = Vector(band["normal"]), band["width"]
    for loop in face.loops:
        if loop.edge == edge:
            continue
        p = loop.vert.co
        axis = normal.cross(loop.link_loop_next.vert.co - p).normalized()
        limit = math.inf
        for v, (across, _, _) in zip(edge.verts, ends):
            approach = -across.dot(axis) / width
            # Applied rotations can leave a small angular residual at contacts.
            if approach > 1e-5:
                distance = 0. if v in loop.edge.verts else (v.co - p).dot(axis)
                limit = min(limit, distance / approach)
        if width > limit + 1e-6 * width:
            reason = "侵入保持锐利边" if loop.edge.index in hold else "作用范围超出面界"
            hint = f" · 每侧最多 {limit*1000:.5g} mm" if limit > 0 else ""
            raise BandError(f"面 {face.index} {reason}{hint}", edge.index, loop.edge.index)


def _overlap(one, two, offsets):
    """Strict interior overlap on the same face, by separating axes."""
    origin = Vector(one["a"])

    def interval(band, axis):
        values = []
        for key, (across, _, _) in zip("ab", offsets[band["edge"]]):
            x = (Vector(band[key]) - origin).dot(axis)
            values.extend((x, x + across.dot(axis)))
        return min(values), max(values)

    for band in (one, two):
        normal = Vector(band["normal"])
        axes = [Vector(band["inward"])]
        axes.extend(normal.cross(across).normalized() for across, _, _ in offsets[band["edge"]])
        for axis in axes:
            a, b = interval(one, axis)
            c, d = interval(two, axis)
            if min(b, d) - max(a, c) <= 1e-6 * min(one["width"], two["width"]):
                return False
    return True


_MIN_TURN = math.radians(20.)
_MAX_TURN = math.radians(140.)
_TOL = 1e-5


def _turn(dot, index, extended):
    if abs(dot) <= _TOL:
        return math.pi / 2
    if not extended:
        raise BandError("两侧不是直角", index)
    angle = math.acos(max(-1., min(1., dot)))
    if not _MIN_TURN - _TOL <= angle <= _MAX_TURN + _TOL:
        raise BandError("两侧外法线转角须为 20° 至 140°", index)
    return max(_MIN_TURN, min(_MAX_TURN, angle))


def _join_corner(bm, v, pairs, widths, hold, turns):
    """Resolve all three incident faces together before fitting their strips."""
    incident = sorted(e.index for e in v.link_edges)
    location = f"顶点 {v.index} 作用范围重叠 · "
    if len(incident) != 3 or len(v.link_faces) != 3:
        raise BandError(location + "盒角必须恰有三条棱和三个面", *incident)
    if any(i in hold for i in incident):
        raise BandError(location + "盒角包含保持锐利边", *incident)
    if any(i not in widths for i in incident):
        raise BandError(location + "盒角三条棱须全部指定宽度", *incident)
    if len({widths[i] for i in incident}) != 1:
        raise BandError(location + "盒角三条棱须同宽", *incident)
    if any(not math.radians(60) - _TOL <= turns[i] <= math.radians(110) + _TOL
           for i in incident):
        raise BandError(location + "盒角外法线转角须为 60° 至 110°", *incident)
    normals = [Vector(one["normal"]) for one, _ in pairs]
    middle = sum(normals, Vector()).normalized()
    if len(pairs) != 3 or any(middle.dot(n) < .25 for n in normals):
        raise BandError(location + "盒角法线方向过于分散", *incident)
    for one, two in pairs:
        u, w = (bm.edges[row["edge"]].other_vert(v).co - v.co for row in (one, two))
        if not math.radians(60) - _TOL <= u.angle(w) <= math.radians(120) + _TOL:
            raise BandError(location + "盒角面内角须为 60° 至 120°", *incident)
        for row, peer in ((one, two), (two, one)):
            key = "a" if bm.edges[row["edge"]].verts[0] == v else "b"
            row["joins"][key] = dict(vertex=v.index, peer=peer["edge"])


def _check_support(bm, row, previous, offsets, reaches, hold):
    """Check a strip against its face and previously validated neighbours."""
    index, face = row["edge"], row["face"]
    ends = tuple(end_offsets(bm, row))
    offsets[index] = ends
    _fit(bm, row, ends, hold)
    # Reserve the larger reach of the two faces at each end.
    reach = reaches.setdefault(index, [0., 0.])
    for j, (_, _, distance) in enumerate(ends):
        reach[j] = max(reach[j], distance)
    if sum(reach) >= bm.edges[index].calc_length():
        raise BandError("边长不足，交汇区与另一端作用范围重叠", index)
    joined = {item["peer"] for item in row.get("joins", {}).values()}
    for peer in previous:
        if peer["edge"] not in joined and _overlap(row, peer, offsets):
            raise BandError(f"面 {face} 作用范围重叠", peer["edge"], index)


def plan(obj, groups, *, extended=False):
    """Return two JSON records per SET edge, in local metres, or fail as a unit.

    Supply groups from bake_edges.summary(obj) on the same snapshot. This is
    a geometry planner, not an identity check or a material / UV validator.
    Opting into extended adds the outward normal turn and face-local joins
    at complete equal-width trihedral corners. Free endpoints still fade.
    """
    result, by_face = [], {}
    turns, corners, reaches, offsets = {}, {}, {}, {}
    with selection._mesh_access(obj) as (bm, _):
        widths, hold = _instructions(groups, len(bm.edges))
        if not widths:
            return []
        seed = min(widths)
        try:
            bake_edges.require_static(obj)
        except ValueError as exc:
            raise BandError(str(exc), seed) from exc
        _check_shells(bm, seed)
        for index, width in sorted(widths.items()):
            edge = bm.edges[index]
            a, b = (v.co for v in edge.verts)
            length = (b - a).length
            if not length > 2 * width * (1 + 1e-7):
                raise BandError(f"边长须大于两倍宽度 · 每侧小于 {length*500:.5g} mm", index)
            faces = sorted(edge.link_faces, key=lambda face: face.index)
            if faces[0].material_index != faces[1].material_index:
                raise BandError("两侧材质槽不同", index)
            if edge.smooth and any(face.smooth for face in faces):
                raise BandError("需为硬边或两侧均为平面着色", index)
            frames = [_frame(edge, face) for face in faces]
            turn = _turn(frames[0][0].dot(frames[1][0]), index, extended)
            turns[index] = turn
            for side, face in enumerate(faces):
                normal, inward = frames[side]
                other = frames[1 - side][0]
                if not inward.dot(other) < (-.99999 if turn == math.pi / 2 else 0.):
                    raise BandError("需为外凸边", index)
                band = dict(edge=index, face=face.index, slot=face.material_index,
                            a=list(a), b=list(b), normal=list(normal), other=list(other),
                            inward=list(inward), width=width)
                if extended:
                    band.update(turn_rad=turn, joins={})
                previous = by_face.setdefault(face.index, [])
                if extended:
                    for peer in previous:
                        for v in edge.verts:
                            if v in bm.edges[peer["edge"]].verts:
                                corners.setdefault(v, []).append((peer, band))
                else:
                    # Keep strict mode's first-conflict order even for requests
                    # that also contain a later unsupported angled edge.
                    _check_support(bm, band, previous, offsets.setdefault(face.index, {}), reaches, hold)
                previous.append(band)
                result.append(band)
        for v, pairs in corners.items():
            _join_corner(bm, v, pairs, widths, hold, turns)
        if extended:
            for rows in by_face.values():
                local = {}
                for i, row in enumerate(rows):
                    _check_support(bm, row, rows[:i], local, reaches, hold)
    return result
