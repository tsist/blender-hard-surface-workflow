"""Shared, detached geometry hints for the selection panel and bake replay."""
from math import degrees, pi

from mathutils import Vector

from . import bake_bands


def describe(bands):
    """Return one angle per edge and one incident triplet per connected corner."""
    turns, corners, by_side = {}, {}, {}
    for band in bands:
        by_side[band["face"], band["edge"]] = band
        turns[band["edge"]] = degrees(band.get("turn_rad", pi / 2))
        for endpoint in band.get("joins", {}).values():
            corners.setdefault(endpoint["vertex"], set()).add(band["edge"])
    if not turns or any(len(edges) != 3 for edges in corners.values()):
        raise ValueError("EDGE_INCOMPLETE_JUNCTION")
    entries = {v: dict(vertex=v, edges=sorted(edges)) for v, edges in sorted(corners.items())}
    for band in bands:
        for k, join in band.get("joins", {}).items():
            entry = entries[join["vertex"]]
            if band["edge"] > join["peer"] or all(turns[i] == 90. for i in entry["edges"]):
                continue
            # Preserve the original compact record for all right-angle corners.
            peer = by_side[band["face"], join["peer"]]
            tip = Vector(band[k])
            opposite = "b" if k == "a" else "a"
            other = "b" if peer["joins"].get("a", {}).get("vertex") == join["vertex"] else "a"
            angle = (Vector(band[opposite]) - tip).angle(Vector(peer[other]) - tip)
            entry.setdefault("face_deg", []).append(degrees(angle))
            entry["width_mm"] = band["width"] * 1000
    for entry in entries.values():
        if "face_deg" in entry:
            entry["face_deg"].sort()
            entry["turn_deg"] = [turns[i] for i in entry["edges"]]
    return dict(edges=len(turns), turn_deg=[min(turns.values()), max(turns.values())],
                angled_edges=sum(abs(value - 90) > .001 for value in turns.values()),
                corners=list(entries.values()))


def report(obj, marks, *, extended):
    """Selection remains editable on a conflict. Sampling and UV checks happen later."""
    try:
        if extended and marks["set_count"] > 512:
            raise ValueError("凸棱与盒角每次最多处理 512 条指定边")
        bands = bake_bands.plan(obj, marks["groups"], extended=extended)
        data = dict(ready=True, sides=len(bands), units="local_m", scope="geometry_only",
                    endpoint_fade="unjoined_only" if extended else "one_width",
                    examples=bands[:16], truncated=len(bands) > 16)
        if extended:
            data["geometry"] = describe(bands)
        return data
    except (ValueError, RuntimeError) as exc:
        return dict(ready=False, scope="geometry_only", reason=str(exc),
                    edges=list(getattr(exc, "edges", ())))
