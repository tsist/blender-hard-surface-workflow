"""Placement for the viewport preview and committed cuts on a traced quad strip."""

import hashlib
import json
import math
import struct


def preview_digest(obj, settings, strip, stations, samples):
    """Bind a preview to its object, ordered source rails and planned positions."""
    header = {"schema_version": 1, "placement_version": 2, "object": obj.name,
              "object_to_world": [list(row) for row in obj.matrix_world],
              "settings": {name: value for name, value in settings.items() if name != "expected_preview_sha256"}}
    digest = hashlib.sha256(json.dumps(header, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8"))
    for face, (incoming, outgoing) in strip.items():
        digest.update(struct.pack("<3i", face.index, incoming.index, outgoing.index))
    for edge, (first, last) in stations.items():
        digest.update(struct.pack("<3i6d", edge.index, first.index, last.index, *first.co, *last.co))
        for factor, point in samples[edge]:
            digest.update(struct.pack("<4d", factor, *point))
    return digest.hexdigest()


def _seed_factors(settings):
    count = settings.get("cuts", 1)
    if settings.get("center", False):
        return [index / (count + 1) for index in range(1, count + 1)]
    anchor = settings["factor"]
    if settings.get("even", False):
        if settings.get("flip", False):
            return [anchor + (1 - anchor) * index / count for index in range(count)]
        return [anchor * index / count for index in range(1, count + 1)]
    factors = []
    for index in range(1, count + 1):
        unit = index / (count + 1)
        if unit <= 0.5:
            factors.append(2 * unit * anchor)
        else:
            factors.append(anchor + (2 * unit - 1) * (1 - anchor))
    return factors


def _continuation(crossed, endpoint, target, strip_faces):
    strip_edges = {edge for face in crossed.link_faces if face in strip_faces
                   for edge in face.edges if endpoint in edge.verts}
    candidates = [edge for edge in endpoint.link_edges if edge not in strip_edges
                  and not edge.hide and not edge.other_vert(endpoint).hide
                  and 1 <= len(edge.link_faces) <= 2
                  and all(not face.hide for face in edge.link_faces)]
    if len(candidates) != 1:
        return None
    span = target.co - endpoint.co
    outside = endpoint.co - candidates[0].other_vert(endpoint).co
    if outside.length <= span.length * 1e-7:
        return None
    # Reject a sharp turn or a branch in the wrong direction as curvature support.
    if outside.normalized().dot(span.normalized()) < 0.5:
        return None
    return (span + outside.normalized() * span.length) * 0.5


def _shape_offset(chord, factor, tangent_first, tangent_last, transform, world_chord):
    """Fit Hermite curvature while retaining the exact projection on the crossed rail."""
    t2 = factor * factor
    t3 = t2 * factor
    offset = ((3 * t2 - 2 * t3 - factor) * chord
              + (t3 - 2 * t2 + factor) * tangent_first
              + (t3 - t2) * tangent_last)
    along_rail = (transform @ offset).dot(world_chord) / world_chord.length_squared
    return offset - along_rail * chord


def _quad_crosses(points, edges, turns, normal, tolerance):
    clockwise = [turn < -tolerance for turn in turns]
    counterclockwise = [turn > tolerance for turn in turns]
    for a, b, c, d in ((0, 3, 2, 1), (1, 0, 3, 2)):
        if ((clockwise[a] and counterclockwise[b] or counterclockwise[a] and clockwise[b])
                and (clockwise[c] and counterclockwise[d] or counterclockwise[c] and clockwise[d])):
            return True
    for corner, turn in enumerate(turns):
        if abs(turn) > tolerance:
            continue
        edge = edges[corner]
        to_opposite = points[(corner + 2) % 4] - points[corner]
        height = edge.dot(normal)
        projected_length = edge.length_squared - height * height
        projected_distance = to_opposite.dot(edge) - to_opposite.dot(normal) * height
        if -tolerance <= projected_distance <= projected_length + tolerance:
            return True
    return False


def _valid_quad(points, area, normal, source_scale_squared, area_tolerance):
    edges = [points[(corner + 1) % 4] - point for corner, point in enumerate(points)]
    lengths = [edge.length_squared for edge in edges]
    scale_squared = max(lengths)
    tolerance = source_scale_squared * 1e-12
    if (min(lengths) <= scale_squared * 1e-14 or area.length * 0.5 <= scale_squared * area_tolerance
            or area.dot(normal) <= tolerance):
        return False
    turns = [edge.cross(edges[(corner + 1) % 4]).dot(normal) for corner, edge in enumerate(edges)]
    return min(turns) > tolerance or not _quad_crosses(points, edges, turns, normal, tolerance)


def _quad_area(points):
    first, second, third, last = points
    diagonal = third - first
    return (second - first).cross(diagonal) + diagonal.cross(last - first)


def _validate_quad_strip(strip, stations, samples, area_tolerance):
    for face, (incoming, outgoing) in strip.items():
        first, last = (vertex.co for vertex in stations[incoming])
        other_first, other_last = (vertex.co for vertex in stations[outgoing])
        side_a = [first, *(point for _, point in samples[incoming]), last]
        side_b = [other_first, *(point for _, point in samples[outgoing]), other_last]
        source = (first, last, other_last, other_first)
        area = _quad_area(source)
        normal = area.normalized()
        scale_squared = max((edge.verts[1].co - edge.verts[0].co).length_squared for edge in face.edges)
        if not _valid_quad(source, area, normal, scale_squared, area_tolerance):
            raise ValueError(f"Loop Cut source face {face.index} has a collapsed or crossed boundary")
        for index in range(len(side_a) - 1):
            quad = (side_a[index], side_a[index + 1], side_b[index + 1], side_b[index])
            if not _valid_quad(quad, _quad_area(quad), normal, scale_squared, area_tolerance):
                raise ValueError(f"Loop Cut would create a folded, crossed or collapsed quad on source face {face.index}")


def positions(obj, strip, stations, settings, area_tolerance):
    seed_factors = _seed_factors(settings)
    even = settings.get("even", False)
    flip = even and settings.get("flip", False)
    preserve = settings.get("preserve_shape", False)
    first, last = next(iter(stations.values()))
    transform = obj.matrix_world.to_3x3()
    seed_length = (transform @ (last.co - first.co)).length
    if not math.isfinite(seed_length) or seed_length <= 0.0:
        raise ValueError("Loop Cut seed edge has an invalid world length")
    offsets = [(1 - factor if flip else factor) * seed_length for factor in seed_factors]

    samples = {}
    fallbacks = []
    for edge, (first, last) in stations.items():
        chord = last.co - first.co
        if not math.isfinite(chord.length) or chord.length <= 0.0:
            raise ValueError(f"Loop Cut crossed edge {edge.index} has an invalid length")
        world_chord = transform @ chord
        length = world_chord.length
        if not math.isfinite(length) or length <= 0.0:
            raise ValueError(f"Loop Cut crossed edge {edge.index} has an invalid world length")
        factors = seed_factors
        if even:
            factors = [1 - offset / length if flip else offset / length for offset in offsets]
        if any(factor <= 1e-7 or factor >= 1 - 1e-7 for factor in factors):
            raise ValueError(f"Loop Cut offsets do not fit crossed edge {edge.index}; move the cut or reduce the count")

        tangent_first = tangent_last = None
        if preserve:
            tangent_first = _continuation(edge, first, last, strip)
            outward_last = _continuation(edge, last, first, strip)
            tangent_last = -outward_last if outward_last is not None else None
            missing = [vertex.index for vertex, tangent in ((first, tangent_first), (last, tangent_last))
                       if tangent is None]
            if missing:
                fallbacks.append({"source_vertices": [first.index, last.index],
                                  "linear_tangent_vertices": missing,
                                  "reason": "no_unambiguous_smooth_continuation"})

        points = [first.co.lerp(last.co, factor) for factor in factors]
        if tangent_first is not None or tangent_last is not None:
            points = [point + _shape_offset(chord, factor,
                                            chord if tangent_first is None else tangent_first,
                                            chord if tangent_last is None else tangent_last,
                                            transform, world_chord)
                      for point, factor in zip(points, factors)]
        if any(not all(map(math.isfinite, point)) for point in points):
            raise ValueError(f"Loop Cut produced a non-finite position on edge {edge.index}")
        progression = [0.0, *(((transform @ (point - first.co)).dot(world_chord) / world_chord.length_squared)
                              for point in points), 1.0]
        if any(last_pos - first_pos <= 1e-7 for first_pos, last_pos in zip(progression, progression[1:])):
            raise ValueError(f"Loop Cut positions overlap on crossed edge {edge.index}")
        samples[edge] = list(zip(factors, points))

    _validate_quad_strip(strip, stations, samples, area_tolerance)
    return samples, seed_factors, offsets, fallbacks
