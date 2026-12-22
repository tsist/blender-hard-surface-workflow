"""Localize shading discontinuities on a single evaluated viewport mesh."""
import numpy as np


COVERAGE = (
    "Angles in degrees between actual triangle normals and their three corner normals. "
    "World space, corrected for mirrored transforms. Regions select triangle centroids "
    "in closed world-millimetre spheres. Regions can overlap. Counts and areas above the "
    "angle use each tested triangle once. Negative dots count individual corners. "
    "Indices are zero-based on this evaluated mesh. Diagnostic only, not a quality gate."
)


def validate(options):
    if not isinstance(options, dict) or options.keys() - {"angle_deg", "regions"}:
        raise ValueError("corner_normals requires angle_deg and optional regions")
    angle = options.get("angle_deg")
    if type(angle) not in (int, float) or not 0 <= angle <= 180:
        raise ValueError("Expected corner_normals.angle_deg in the range 0 to 180")
    regions = options.get("regions", [])
    if not isinstance(regions, list) or len(regions) > 8:
        raise ValueError("Expected at most eight corner normal regions")
    for region in regions:
        if not isinstance(region, dict) or region.keys() != {"point_mm", "radius_mm"}:
            raise ValueError("A corner normal region needs a centre and radius")
        point, radius = region["point_mm"], region["radius_mm"]
        if (not isinstance(point, list) or len(point) != 3
                or not all(type(x) in (float, int) and -1e9 <= x <= 1e9 for x in point)
                or type(radius) not in (int, float) or not 1e-5 <= radius <= 1e9):
            raise ValueError("Invalid corner normal region point_mm or radius_mm")


def measure(mesh, vertices, triangles, owners, vectors, matrix, scale, options, editing):
    """Read loop IDs before to_mesh_clear. Never use polygon or vertex normals as fallback."""
    angle = options["angle_deg"]
    regions = options.get("regions", [])

    def unavailable(status):
        return {"angle_deg": angle, "status": status, "tested_triangles": 0,
                "peak_deg": None, "witness": None,
                "regions": [dict(r, status=status) for r in regions]}

    if editing:
        return unavailable("unverified_edit_mode")
    linear = matrix[:3, :3]
    try:
        inverse = np.linalg.inv(linear)
    except np.linalg.LinAlgError:
        return unavailable("unverified_transform")
    if not np.isfinite(inverse).all():
        return unavailable("unverified_transform")
    mirrored = bool(np.linalg.slogdet(linear)[0] < 0)
    normals = mesh.corner_normals
    if not len(normals) or len(normals) != len(mesh.loops):
        return unavailable("unverified_corner_normals")
    raw = np.empty(len(normals)*3, dtype=np.float32)
    normals.foreach_get("vector", raw)
    # Row-vector form of the inverse transpose. Normalize AFTER the transform.
    corners = raw.reshape(-1, 3) @ inverse
    lengths = np.linalg.norm(corners, axis=1)
    good = np.isfinite(lengths) & (lengths > 0)
    corners[~good] = np.nan
    corners[good] /= lengths[good, None]
    ids = np.empty(triangles.size, dtype=np.int32)
    mesh.loop_triangles.foreach_get("loops", ids)
    ids = ids.reshape(-1, 3)
    area = np.linalg.norm(vectors, axis=1)
    # Winding changes sign under reflection, transported shading normals do not.
    face = vectors / np.where(area > 0., -area if mirrored else area, 1.)[:, None]
    # atan2 keeps the zero- and 180-degree endpoints stable, even on oblique faces.
    angles = np.empty((len(triangles), 3))
    negative = np.zeros(len(triangles), dtype=np.uint8)
    for i in range(3):
        corner = corners[ids[:, i]]
        dot = np.einsum("ij,ij->i", face, corner)
        negative += dot < 0.
        angles[:, i] = np.arctan2(np.linalg.norm(np.cross(face, corner), axis=1), dot)
    peak = np.degrees(angles.max(axis=1))
    valid = (area > 0) & np.isfinite(peak)
    centers = vertices[triangles].mean(axis=1, dtype=np.float64) @ linear.T * scale
    offset = matrix[:3, 3] * scale

    def summary(mask):
        selected = np.flatnonzero(mask & valid)
        count = len(selected)
        total = int(np.count_nonzero(mask))
        status = "measured" if count == total else "partial"
        result = {"status": status, "triangles": total, "tested_triangles": count,
                  "excluded_triangles": total - count, "peak_deg": None, "witness": None}
        if not count:
            result["status"] = "unverified_triangles" if total else "empty_region"
            return result
        tri = int(selected[peak[selected].argmax()])
        corner = int(angles[tri].argmax())
        vertex = int(triangles[tri, corner])
        over = selected[peak[selected] > angle]
        witness = {"face": int(owners[tri]), "loop_triangle": tri, "corner": corner,
                   "loop": int(ids[tri, corner]), "vertex": vertex,
                   "center_mm": (centers[tri] + offset).tolist(),
                   "world_mm": ((vertices[vertex] @ linear.T) * scale + offset).tolist()}
        result.update(above_triangles=len(over), above_mm2=float(area[over].sum()),
                      negative_corners=int(negative[selected].sum()),
                      peak_deg=float(peak[tri]), witness=witness)
        return result

    report = summary(np.ones(len(triangles), dtype=bool))
    report.update(angle_deg=angle, mirrored=mirrored, regions=[])
    for region in regions:
        relative = centers + (offset - region["point_mm"])
        inside = np.einsum("ij,ij->i", relative, relative) <= region["radius_mm"] ** 2
        report["regions"].append({**region, **summary(inside)})
    return report
