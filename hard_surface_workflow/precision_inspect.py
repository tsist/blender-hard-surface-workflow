"""Local bore sections, bounded through tests and wall-normal measurements in world millimetres."""

import math

import numpy as np
from mathutils.bvhtree import BVHTree


EPS = 1e-5
MAX_TRIANGLE_RAY_TESTS = 24_000_000


def _scalar(value, label, *, positive=False):
    if type(value) not in (float, int) or not -1e9 <= value <= 1e9 or (positive and value <= EPS):
        raise ValueError(f"{label} must be a finite millimetre value in range")
    return float(value)


def _vector(value, label):
    if not isinstance(value, list) or len(value) != 3:
        raise ValueError(f"{label} must be an xyz vector")
    return [_scalar(axis, label) for axis in value]


def parse(measurements, names):
    if not isinstance(measurements, list) or len(measurements) > 32:
        raise ValueError("measurements must be an array of at most 32 bore or wall requests")
    result = []
    for item in measurements:
        keys = {"kind", "object", "point_mm"}
        if not isinstance(item, dict) or not keys <= item.keys() or item["object"] not in names:
            raise ValueError("Each measurement needs a kind, a listed object and point_mm")
        normalized = {**item, "point_mm": _vector(item["point_mm"], "point_mm"), "representations": {}}
        if item["kind"] == "BORE":
            keys |= {"direction", "stations_mm", "max_radius_mm", "axial_window_mm"}
            if not keys <= item.keys() or item.keys() - keys - {"angular_samples", "through_radius_mm"}:
                raise ValueError("BORE needs direction, stations_mm, max_radius_mm and axial_window_mm")
            direction = np.array(_vector(item["direction"], "direction"))
            length = np.linalg.norm(direction)
            if length <= 1e-12:
                raise ValueError("BORE direction must be nonzero")
            maximum = _scalar(item["max_radius_mm"], "max_radius_mm", positive=True)
            width = item.get("angular_samples", 16)
            radius = _scalar(item.get("through_radius_mm", 0), "through_radius_mm")
            stations, window = item["stations_mm"], item["axial_window_mm"]
            if (not isinstance(stations, list) or not 1 <= len(stations) <= 16
                    or not isinstance(window, list) or len(window) != 2):
                raise ValueError("BORE needs 1–16 stations and a two-value axial window")
            stations = [_scalar(value, "stations_mm") for value in stations]
            start, end = (_scalar(value, "axial_window_mm") for value in window)
            if (stations != sorted(set(stations)) or start >= end or not all(start < s < end for s in stations)
                    or type(width) is not int or not 8 <= width <= 64 or width % 2 or not 0 <= radius < maximum):
                raise ValueError("BORE requires ordered interior stations, 8–64 even angular samples and a bounded radius")
            normalized.update(direction=(direction / length).tolist(), stations_mm=stations,
                              max_radius_mm=maximum, axial_window_mm=[start, end],
                              angular_samples=width, through_radius_mm=radius)
        elif item["kind"] == "WALL":
            if item.keys() != keys | {"max_search_mm", "max_thickness_mm"}:
                raise ValueError("WALL needs max_search_mm and max_thickness_mm")
            for field in ("max_search_mm", "max_thickness_mm"):
                normalized[field] = _scalar(item[field], field, positive=True)
        else:
            raise ValueError("Unknown measurement kind (expected BORE or WALL)")
        result.append(normalized)
    return result


class _Solid:
    def __init__(self, points, triangles):
        self.points = points
        self.triangles = triangles
        self.faces = points[triangles]
        self.first = self.faces[:, 0]
        self.edge_a = self.faces[:, 1] - self.first
        self.edge_b = self.faces[:, 2] - self.first
        raw_normals = np.cross(self.edge_a, self.edge_b)
        self.area2 = np.linalg.norm(raw_normals, axis=1)
        self.normals = raw_normals / np.where(self.area2 > 0, self.area2, 1)[:, None]
        self.tree = None
        self.tree_origin = points[0]

    def line(self, origin, direction):
        """Get oriented surface hits, collapsing coincident hits on triangulation seams."""
        det = -np.einsum("ij,j->i", self.normals, direction)
        transversal = np.abs(det) > 1e-12
        offset = origin - self.first
        coplanar = ~transversal & (np.abs(np.einsum("ij,ij->i", offset, self.normals)) <= EPS)
        if coplanar.any():
            side = np.cross(self.normals[coplanar], direction)
            distances = np.einsum("ijk,ik->ij", self.faces[coplanar] - origin, side)
            if np.any((distances.min(axis=1) <= EPS) & (distances.max(axis=1) >= -EPS)):
                return None
        h = np.cross(direction, self.edge_b)
        inv = 1 / np.where(transversal, det * self.area2, 1.)
        # One barycentric coordinate rejects most faces on a dense surface. Keep
        # the full signed line, the original face order and the coplanar test above.
        u = inv * np.einsum("ij,ij->i", offset, h)
        # With v and 1-u-v both >= -1e-9, u cannot exceed 1+2e-9. Leave slack
        # here and let the original three-coordinate test decide ties.
        ids = np.flatnonzero(transversal & (u >= -1e-9) & (u <= 1 + 3e-9))
        if not len(ids):
            return []
        cross = np.cross(offset[ids], self.edge_a[ids])
        u = u[ids]
        v = inv[ids] * np.einsum("ij,j->i", cross, direction)
        inside = np.minimum(v, 1 - u - v) >= -1e-9
        indices = ids[inside]
        if not len(indices):
            return []
        values = inv[indices] * np.einsum("ij,ij->i", self.edge_b[indices], cross[inside])
        order = values.argsort()
        distances = values[order]
        signs = np.sign(det[indices[order]])
        grouped = []
        split = np.flatnonzero(np.diff(distances) > EPS) + 1
        for group in np.split(np.arange(len(order)), split):
            if np.any(signs[group] != (1 if len(grouped) % 2 == 0 else -1)):
                return None
            grouped.append(float(distances[group].mean()))
        return np.reshape(grouped, (-1, 2)).tolist() if len(grouped) % 2 == 0 else None

    def nearest(self, point, maximum):
        if self.tree is None:
            relative = self.points - self.tree_origin
            self.tree = BVHTree.FromPolygons(relative.tolist(), self.triangles.tolist(), all_triangles=True)
        query = tuple(point - self.tree_origin)
        anchor, _, index, distance = self.tree.find_nearest(query, maximum)
        if anchor is None or distance > maximum:
            return None, "surface_not_found"
        neighbors = self.tree.find_nearest_range(query, distance + EPS)
        normal = self.normals[index]
        if any(np.dot(normal, self.normals[other]) < 1 - 1e-6
               or (np.linalg.norm(np.asarray(other_point) - np.asarray(anchor)) > 2 * EPS)
               for other_point, _, other, other_distance in neighbors if abs(other_distance - distance) <= EPS):
            return None, "ambiguous_surface_normal"
        return (np.asarray(anchor) + self.tree_origin, normal, index, distance), "ok"


def _radial_distances(solid, seed, bearings, maximum):
    distances = []
    for bearing in bearings:
        intervals = solid.line(seed, bearing)
        if intervals is None:
            return None, "ambiguous_radial_boundary"
        if any(start <= EPS and end >= -EPS for start, end in intervals):
            return None, "seed_in_material_or_on_boundary"
        entries = [start for start, _ in intervals if EPS < start <= maximum + EPS]
        if not entries:
            return None, "radial_boundary_outside_search"
        distances.append(entries[0])
    return np.asarray(distances), "measured"


def _section(solid, seed, bearings, maximum):
    distances, status = _radial_distances(solid, seed, bearings, maximum)
    result = {"seed_mm": seed.tolist()}
    if distances is None:
        return {**result, "status": status}
    half = len(bearings) // 2
    forward, reverse = np.split(distances, 2)
    offset, _, _, _ = np.linalg.lstsq(bearings[:half], (forward - reverse) / 2, rcond=None)
    center = seed + offset
    result.update(center_estimate_mm=center.tolist(), sampled_min_seed_clearance_diameter_mm=2 * float(distances.min()),
                  seed_radial_distances_mm=distances.tolist())
    if np.linalg.norm(offset) > EPS:
        distances, status = _radial_distances(solid, center, bearings, maximum)
        if distances is None:
            return {**result, "status": "estimated_center_unverified", "reason": status}
    forward, reverse = np.split(distances, 2)
    return {**result, "status": "measured", "sampled_min_opposed_chord_mm": float(np.min(forward + reverse)),
            "sampled_min_center_clearance_diameter_mm": 2 * float(distances.min()),
            "center_radial_distances_mm": distances.tolist()}


def _axis_paths(solid, point, normal, bearings, radius, window):
    start, end = window
    offsets = [np.zeros(3)]
    if radius:
        offsets.extend(bearings * radius)
    observations = []
    for offset in offsets:
        hits = solid.line(point + offset, normal)
        if hits is None:
            observations.append({"offset_mm": offset.tolist(), "status": "ambiguous_boundary"})
            continue
        walls = [[max(a, start), min(b, end)] for a, b in hits if min(b, end) - max(a, start) > EPS]
        observations.append({"offset_mm": offset.tolist(), "status": "blocked" if walls else "clear",
                             "remaining_material_intervals_mm": walls,
                             "remaining_material_mm": sum(b - a for a, b in walls)})
    blocked = [row for row in observations if row["status"] == "blocked"]
    unknown = [row for row in observations if row["status"] == "ambiguous_boundary"]
    status = "blocked_in_samples" if blocked else "unverified_boundary" if unknown else "clear_on_samples"
    return {"status": status, "ray_count": len(observations), "blocked_rays": len(blocked),
            "ambiguous_rays": len(unknown), "center_ray": observations[0],
            "maximum_sampled_remaining_material_mm": max((row["remaining_material_mm"] for row in observations
                                                          if row["status"] != "ambiguous_boundary"), default=None),
            "other_blocked_or_ambiguous_rays": [row for row in observations[1:] if row["status"] != "clear"]}


def _polygon_edges(vertices, counts):
    """Successors in each packed convex polygon, including a segment or a single point."""
    columns = np.arange(vertices.shape[1])
    edges = columns < counts[:, None]
    nxt = np.where(columns + 1 < counts[:, None], columns + 1, 0)
    return edges, vertices[np.arange(len(vertices))[:, None], nxt]


def _clip_axial(vertices, counts, plane, keep_above):
    """Clip a batch of convex polygons at one station, retaining newly cut edges."""
    active, end = _polygon_edges(vertices, counts)
    a, b = vertices[:, :, 2] - plane, end[:, :, 2] - plane
    keep = active & ((a >= 0) if keep_above else (a <= 0))
    if np.array_equal(active, keep):
        return vertices, counts
    cut = active & (((a < 0) & (b > 0)) | ((a > 0) & (b < 0)))
    # Emit each retained vertex before the intersection on its outgoing edge.
    total = (keep + cut.astype(np.int32)).cumsum(axis=1)
    out = np.zeros((len(vertices), vertices.shape[1] + 1, 3))
    row = np.nonzero(keep)[0]
    out[row, total[keep] - 1 - cut[keep]] = vertices[keep]
    row = np.nonzero(cut)[0]
    fractions = a[cut] / (a[cut] - b[cut])
    out[row, total[cut] - 1] = vertices[cut] + fractions[:, None] * (end[cut] - vertices[cut])
    out[row, total[cut] - 1, 2] = plane
    return out, total[:, -1]


def _window_surface(solid, point, basis, window, radius, center):
    """Inspect the triangulated wall at the specified axis, not the fitted section centres."""
    if center["status"] == "blocked":
        return {"status": "center_blocked"}
    if center["status"] != "clear":
        return {"status": "unverified_center"}
    start, end = window
    # EPS is a numerical band, not a tolerance assigned to a physical fit.
    magnitude = max(np.max(np.abs(solid.points)), np.max(np.abs(point)), abs(start), abs(end), radius)
    roundoff = 64 * np.finfo(float).eps * float(magnitude)
    tol = max(EPS, roundoff)
    if end - start <= max(EPS, 2 * roundoff):
        return {"status": "unverified_window", "tolerance_mm": tol}

    best, witness = math.inf, None
    # Each triangle is visited once, in addition to the existing ray budget. At most five
    # vertices survive clipping. Work on small batches even on a dense evaluated surface.
    for offset in range(0, len(solid.faces), 4096):
        faces = (solid.faces[offset:offset + 4096] - point) @ basis.T
        z = faces[:, :, 2]
        # Use the same closed bounds during filtering and clipping. Matrix multiplication
        # may move a tip exactly on an oblique end plane a few ulps outside the window.
        # Only pull *outside* tips in. Snapping a valid interior point to the end
        # can erase a long chord when an edge is almost parallel to the plane.
        z[(z < start) & (start - z <= roundoff)] = start
        z[(z > end) & (z - end <= roundoff)] = end
        ids = np.flatnonzero((z.max(axis=1) >= start) & (z.min(axis=1) <= end))
        if not len(ids):
            continue
        q, n = _clip_axial(faces[ids], np.full(len(ids), 3), start, True)
        q, n = _clip_axial(q, n, end, False)
        active, nxt = _polygon_edges(q, n)
        # If the axis is inside a projected polygon, its distance to the surface is zero.
        # This includes hits at a window end which a positive-length occupancy test can miss.
        cross = q[:, :, 0] * nxt[:, :, 1] - q[:, :, 1] * nxt[:, :, 0]
        edge = active & np.any(q[:, :, :2] != nxt[:, :, :2], axis=2)
        inside = ((edge.sum(axis=1) >= 3) &
                  (np.all(~edge | (cross > 0), axis=1) | np.all(~edge | (cross < 0), axis=1)))
        if np.any(inside):
            return {"status": "axis_on_surface", "triangle": int(offset + ids[inside][0]),
                    "min_axis_distance_mm": 0., "radial_margin_mm": -radius, "tolerance_mm": tol}

        # Otherwise the closest point is on an edge, including either slab cut. A projected
        # point needs no division. Interpolate z as well to report the 3D witness.
        step = nxt - q
        xy, vector = q[:, :, :2], step[:, :, :2]
        squared = np.einsum("ijk,ijk->ij", vector, vector)
        along = -np.einsum("ijk,ijk->ij", xy, vector)
        fraction = np.divide(along, squared, out=np.zeros_like(along), where=squared > 0)
        closest = q + np.clip(fraction, 0, 1)[:, :, None] * step
        dist = np.where(active, np.hypot(closest[:, :, 0], closest[:, :, 1]), np.inf)
        row, col = np.unravel_index(np.argmin(dist), dist.shape)
        if dist[row, col] < best:
            best = float(dist[row, col])
            local = closest[row, col]
            witness = {"triangle": int(offset + ids[row]), "station_mm": float(local[2]),
                       "point_mm": (point + local @ basis).tolist()}

    if witness is None:
        return {"status": "no_surface_in_window"}
    margin = best - radius
    status = ("surface_inside_radius" if margin < -tol else
              "surface_outside_radius" if margin > tol else "within_tolerance")
    return {**witness, "status": status, "min_axis_distance_mm": best,
            "radial_margin_mm": margin, "tolerance_mm": tol}


def _bore(solid, item):
    normal = np.array(item["direction"])
    guide = np.eye(3)[np.argmin(np.abs(normal))]
    first = np.cross(normal, guide)
    first /= np.linalg.norm(first)
    second = np.cross(normal, first)
    theta = math.tau * np.arange(item["angular_samples"]) / item["angular_samples"]
    bearings = np.cos(theta)[:, None] * first + np.sin(theta)[:, None] * second
    point = np.array(item["point_mm"])
    sections = [{"station_mm": station, **_section(solid, point + station * normal, bearings, item["max_radius_mm"])}
                for station in item["stations_mm"]]
    path = _axis_paths(solid, point, normal, bearings, item["through_radius_mm"], item["axial_window_mm"])
    if item["through_radius_mm"] > 0:
        path["surface_limit"] = _window_surface(
            solid, point, np.array([first, second, normal]), item["axial_window_mm"],
            item["through_radius_mm"], path["center_ray"])
        path["surface_limit"]["scope"] = (
            "One mesh and pose. Minimum axis distance on the triangulated surface in the closed axial "
            "window. Margin is distance minus requested radius. Endpoints within floating-point "
            "roundoff count as on the window. Sampled rays are reported separately. "
            "Not a solid certification, fit tolerance or motion check.")
    bounded = [row for row in sections if row["status"] == "measured"]
    status = "measured" if len(bounded) == len(sections) else "section_unverified"
    if status != "measured" and path["status"] == "clear_on_samples":
        path["status"] = "clear_rays_bore_unverified"
    return {"status": status, "sections": sections, "axial_clearance": path,
            "angular_zero_direction": first.tolist(), "angular_quarter_turn_direction": second.tolist()}


def _wall(solid, item):
    nearest, status = solid.nearest(np.array(item["point_mm"]), item["max_search_mm"])
    if nearest is None:
        return {"status": status}
    surface, normal, index, offset = nearest
    result = {"surface_point_mm": surface.tolist(), "outward_normal": normal.tolist(),
              "triangle": index, "snap_distance_mm": offset}
    intervals = solid.line(surface, -normal)
    if intervals is None:
        return {**result, "status": "ambiguous_normal_ray"}
    local = [end for start, end in intervals if abs(start) <= 4 * EPS and end > EPS]
    if len(local) != 1:
        return {**result, "status": "inward_ray_not_anchored"}
    if local[0] > item["max_thickness_mm"] + EPS:
        return {**result, "status": "opposite_wall_outside_search"}
    return {**result, "status": "measured", "thickness_mm": local[0],
            "opposite_point_mm": (surface - local[0] * normal).tolist()}


def measure(points, triangles, closed, items):
    if not closed:
        return [{"status": "open_or_nonmanifold"} for _ in items]
    solid = _Solid(points, triangles)
    if np.any(solid.area2 <= 1e-14):
        return [{"status": "degenerate_triangles"} for _ in items]
    results = []
    budget = MAX_TRIANGLE_RAY_TESTS
    for item in items:
        if item["kind"] == "WALL":
            rays = 1
        else:
            angular = item["angular_samples"]
            rays = 2 * len(item["stations_mm"]) * angular + 1 + (angular if item["through_radius_mm"] else 0)
        cost = rays * len(triangles)
        if cost > budget:
            results.append({"status": "unverified_measurement_budget", "requested_triangle_ray_tests": cost})
            continue
        budget -= cost
        results.append(_wall(solid, item) if item["kind"] == "WALL" else _bore(solid, item))
    return results
