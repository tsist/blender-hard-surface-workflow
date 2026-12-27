"""Read-only Edit Mode estimates for the named delivery normal grid."""
from math import hypot, isfinite


def filter_error(resolution, filter_resolution):
    if type(filter_resolution) is not int or not 0 <= filter_resolution <= resolution:
        return f"缩图边长请填 1–{resolution} 的整数，0 关闭"
    return ""


def measure(bm, matrix, bands, uv, resolution, *, filter_resolution=0):
    """Estimate each side at the triangle touching the edge, before filtering.

    The perpendicular UV distance is invariant to shear along the edge.
    A quad diagonal shares a starting loop with a real edge, so always check
    the next vertex as well. No active/render UV fallback or height scaling.
    A smaller square grid scales all widths equally, so its minimum lies on
    the same side. This does not sample the image or model the filter kernel.
    """
    error = filter_error(resolution, filter_resolution)
    if error:
        raise ValueError(error)
    layer = bm.loops.layers.uv.get(uv)
    if layer is None:
        raise ValueError("找不到指定的交付 UV")
    pending = {(band["edge"], band["face"]): band for band in bands}
    slots = {}
    # mathutils.Vector arithmetic rounds each product to float32. Near one
    # texel this changed which edges were outlined compared to the handoff.
    linear = tuple(tuple(row) for row in matrix.to_3x3())

    def delta(a, b):
        d = tuple(y - x for x, y in zip(a.vert.co, b.vert.co))
        return tuple(sum(x*y for x, y in zip(row, d)) for row in linear)

    for tri in bm.calc_loop_triangles():
        face = tri[0].face.index
        for i, a in enumerate(tri):
            key = a.edge.index, face
            if key not in pending:
                continue
            b, c = tri[(i + 1) % 3], tri[(i + 2) % 3]
            if a.link_loop_next != b:
                continue
            band = pending.pop(key)
            p, q, r = (loop[layer].uv for loop in (a, b, c))
            u, v = q.x - p.x, q.y - p.y
            area = u * (r.y - p.y) - v * (r.x - p.x)
            x, y, z = delta(a, b)
            r0, s0, t0 = delta(a, c)
            world = hypot(y*t0 - z*s0, z*r0 - x*t0, x*s0 - y*r0)
            if not (area > 1e-12 and world > 0):
                raise ValueError(f"边 {key[0]} 面 {face} 的 UV 反向或三角形退化")
            altitude_mm = 1000 * world / hypot(x, y, z)
            width = resolution * (area / hypot(u, v)) / altitude_mm * (band["width"] * 1000)
            if not isfinite(width) or width <= 0:
                raise ValueError(f"无法估算边 {key[0]} 面 {face} 的像素宽度")
            slots.setdefault(band["slot"], []).append((width, key[0], face))
    if pending:
        raise ValueError("无法确认每条指定边的两侧三角面")
    rows = []
    for slot, sides in sorted(slots.items()):
        width, edge, face = min(sides)
        row = dict(slot=slot, edge=edge, face=face, min_width_texels=width,
                   subtexel_edges=len({i for w, i, _ in sides if w < 1}))
        if filter_resolution:
            ratio = filter_resolution / resolution
            row["filtered_width_texels"] = width * ratio
            row["filtered_subtexel_edges"] = sorted({i for w, i, _ in sides if w * ratio < 1})
        rows.append(row)
    return rows


def _guard_intervals(mask, a, b):
    """Parameter ranges where any positive bilinear tap touches protected texels."""
    import numpy as np

    size = len(mask)
    if not all(0 <= value <= 1 for value in (*a, *b)):
        raise ValueError("EDGE_PROTECT_UV")
    p, q = np.asarray((a, b), dtype=float) * size - .5
    # Between consecutive crossings of texel centres the tap set is constant.
    # Testing each open interval also catches short, oblique crossings. When
    # the line runs on a grid centre, floor == ceil (no zero-weight neighbour).
    cuts = [[0., 1.]]
    for start, end in zip(p, q):
        if start != end:
            grid = np.arange(np.floor(min(start, end)) + 1, max(start, end))
            cuts.append((grid - start) / (end - start))
    cuts = np.unique(np.concatenate(cuts))
    mid = ((cuts[:-1] + cuts[1:]) * .5)[:, None]
    point = np.clip(p + (q - p) * mid, 0., size - 1.)
    x, y = point.astype(np.int32).T
    u, v = np.ceil(point).astype(np.int32).T
    hit = mask[y, x] | mask[y, u] | mask[v, x] | mask[v, u]
    limits = np.flatnonzero(np.diff(hit, prepend=False, append=False))
    return cuts[limits].reshape(-1, 2).tolist()


def guard_ranges(bm, groups, bands, uv, resolution, filter_resolution):
    """Return only affected sides, ordered along the mesh edge on both charts.

    Hidden geometry still participates. Only the drawing code filters it out.
    Collect protection on every incident face, even those with no SET edge.
    """
    from . import bake_guard

    layer = bm.loops.layers.uv.get(uv)
    if layer is None:
        raise ValueError("找不到指定的交付 UV")
    held = {i for group in groups if group["mode"] == "HOLD_SHARP" for i in group["indices"]}
    by_slot = {}
    for band in bands:
        by_slot.setdefault(band["slot"], []).append(band)
    segments = {slot: [] for slot in by_slot}
    for vertex in {v for i in held for v in bm.edges[i].verts}:
        for loop in vertex.link_loops:
            slot = loop.face.material_index
            if slot not in segments:
                continue
            if loop.edge.index in held:
                end = loop.link_loop_next
            elif loop.link_loop_prev.edge.index in held:
                continue  # already included as the end of that segment
            else:
                end = loop  # this UV chart touches only the protected vertex
            segments[slot].append((tuple(loop[layer].uv), tuple(end[layer].uv)))

    ranges = []
    for slot, sides in by_slot.items():
        if not segments[slot]:
            continue
        mask = bake_guard.support(resolution, filter_resolution, segments[slot])
        for side in sides:
            edge, face = side["edge"], side["face"]
            loop = next(l for l in bm.faces[face].loops if l.edge.index == edge)
            a, b = tuple(loop[layer].uv), tuple(loop.link_loop_next[layer].uv)
            if loop.vert != bm.edges[edge].verts[0]:
                a, b = b, a
            intervals = _guard_intervals(mask, a, b)
            if intervals:
                ranges.append(dict(slot=slot, edge=edge, face=face, intervals=intervals))
    return ranges


def endpoint_ranges(bm, groups, bands, uv, resolution, filter_resolution):
    """One object-space stop per held endpoint, shared by both UV charts.

    Measure along the actual mesh edge, including the positive bilinear taps
    of all requested levels. Keep the wider exclusion and reserve one band
    width for the taper. No UV-length averaging across differently scaled
    faces. Never shorten a join or a taper to force it onto a short edge.
    """
    from . import bake_bands

    touched = {v.index for g in groups if g["mode"] == "HOLD_SHARP"
               for i in g["indices"] for v in bm.edges[i].verts}
    sides = {}
    for band in bands:
        edge = bm.edges[band["edge"]]
        if any(v.index in touched for v in edge.verts):
            sides.setdefault(edge.index, []).append(band)
    if not sides:
        return []
    intervals = {(r["edge"],r["face"]):r["intervals"]
                 for r in guard_ranges(bm, groups, bands, uv, resolution, filter_resolution)}
    result = []
    for index, pair in sorted(sides.items()):
        edge = bm.edges[index]
        length = hypot(*(a-b for a,b in zip(edge.verts[0].co, edge.verts[1].co)))
        width = pair[0]["width"]
        if len(pair) != 2 or pair[0]["face"] == pair[1]["face"] or not 0 < 2 * width < length:
            raise ValueError(f"EDGE_TAPER_SHORT edge={index}")
        offsets = [tuple(bake_bands.end_offsets(bm, b)) for b in pair]
        reaches = [max(side[k][2] for side in offsets) for k in (0,1)]
        for k, vert in enumerate(edge.verts):
            if vert.index not in touched:
                continue
            stops = []
            for side in pair:
                spans = intervals.get((index,side["face"]), ())
                matches = [1-a if k else b for a,b in spans if (b == 1 if k else a == 0)]
                if len(matches) != 1 or any(a < .75 and b > .25 for a,b in spans):
                    raise ValueError(f"EDGE_TAPER_FOOTPRINT edge={index}")
                stops.append(matches[0] * length)
            stop = max(stops)
            reaches[k] = stop + width
            if reaches[k] > length * .25:
                raise ValueError(f"EDGE_TAPER_SHORT edge={index}")
            result.append(dict(slot=pair[0]["slot"], edge=index, vertex=vert.index, stop_mm=stop*1000,
                               ramp_mm=width*1000, length_mm=length*1000))
        if sum(reaches) >= length:
            raise ValueError(f"EDGE_TAPER_SHORT edge={index}")
    return result
