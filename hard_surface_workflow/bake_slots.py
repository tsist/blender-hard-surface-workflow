"""Read-only slot ownership for handoff and the Edit Mode overlay."""
from math import hypot

from . import selection


def summarize(obj, groups):
    """Use every SET, even hidden ones. Keep ambiguous edges out of all slots."""
    with selection._mesh_access(obj) as (bm, _):
        held = {v.index for group in groups if group["mode"] == "HOLD_SHARP"
                for i in group["indices"] for v in bm.edges[i].verts}
        rows, ambiguous = {}, []
        for group in groups:
            if group["mode"] != "SET":
                continue
            for i in group["indices"]:
                edge = bm.edges[i]
                owners = {face.material_index for face in edge.link_faces}
                if not edge.is_manifold or not edge.is_contiguous or len(owners) != 1:
                    ambiguous.append(i)
                    continue
                slot, = owners
                row = rows.setdefault(slot, dict(slot=slot, edges=[], held_endpoints=set(), endpoint_marks=[]))
                row["edges"].append(i)
                for v in edge.verts:
                    if v.index not in held:
                        continue
                    row["held_endpoints"].add(v.index)
                    length = hypot(*(a-b for a,b in zip(edge.verts[0].co, edge.verts[1].co)))
                    row["endpoint_marks"].append(dict(edge=i, vertex=v.index, width_mm=group["width_mm"],
                                                      length_mm=length*1000))
    for row in rows.values():
        row["edges"].sort()
        row["held_endpoints"] = sorted(row["held_endpoints"])
        row["endpoint_marks"].sort(key=lambda r: (r["edge"], r["vertex"]))
    return dict(slots=[rows[k] for k in sorted(rows)], unassigned_edges=sorted(ambiguous))
