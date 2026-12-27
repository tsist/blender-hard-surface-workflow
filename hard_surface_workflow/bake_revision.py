"""Compare marks on two versions of one bound control mesh, without Blender ID references."""
from typing import NamedTuple

from . import bake_edges, bake_layer_mask, bake_slot_mask, selection


class Snapshot(NamedTuple):
    object_name: str
    source_sha256: str
    geometry_sha256: str
    edges: tuple
    weights: tuple
    has_weights: bool
    overrides: dict

    def effective(self, slot, index, enabled):
        if not enabled:
            return 1.
        override = self.overrides.get(slot)
        if override is not None and override[index] != bake_slot_mask.INHERIT:
            return override[index]
        return self.weights[index]


def _capture(obj, bm):
    bake_edges.require_static(obj)
    # _read recomputes the complete binding, including ordered topology, UVs,
    # face slots and world transform. Never trust the stored binding by itself.
    created, geometry, source, edges = bake_edges._read(obj, bm)
    if not created or not source:
        raise ValueError("请使用从已保存白模创建的倒角标记副本。")
    weights = bake_layer_mask.values(obj)
    return Snapshot(obj.name, source, geometry, tuple(edges),
                    (1.,) * len(bm.verts) if weights is None else tuple(weights), weights is not None,
                    {k:tuple(values) for k,values in bake_slot_mask.read(obj).items()})


def capture(obj):
    """Take an in-memory snapshot that survives opening another marked file."""
    with selection._mesh_access(obj) as (bm, _):
        return _capture(obj, bm)


def compare(obj, before, *, previous_mask=True, current_mask=True):
    """Report effective edits and incident faces. This cannot authorize pixel or tile reuse."""
    if not isinstance(before, Snapshot):
        raise ValueError("请先记录返修前状态。")
    with selection._mesh_access(obj) as (bm, _):
        after = _capture(obj, bm)
        if before.source_sha256 != after.source_sha256:
            raise ValueError("两版标记来自不同白模。")
        if before.object_name != after.object_name or before.geometry_sha256 != after.geometry_sha256:
            raise ValueError("对象、拓扑、几何、UV、材质槽或变换与记录不一致。")
        edges = [i for i, (a, b) in enumerate(zip(before.edges, after.edges, strict=True)) if a != b]
        # A saved marking file can contain weights that were deliberately
        # disabled in the author. Use effective values when comparing exports.
        changes = {}
        faces = set()
        for f in bm.faces:
            slot = f.material_index
            for v in f.verts:
                if before.effective(slot,v.index,previous_mask) != after.effective(slot,v.index,current_mask):
                    changes.setdefault(slot,set()).add(v.index)
                    faces.add(f)
        vertices = sorted(set().union(*changes.values()))
        # Both ends matter for HOLD_SHARP and corner transitions. Include
        # hidden faces and all material slots even for an ambiguous seam.
        faces.update(f for i in edges for v in bm.edges[i].verts for f in v.link_faces)
        return dict(source_sha256=after.source_sha256, geometry_sha256=after.geometry_sha256,
                    changed_edges=edges, changed_vertices=vertices,
                    vertices_by_slot={str(k):sorted(v) for k,v in changes.items()},
                    faces=sorted(f.index for f in faces), slots=sorted({f.material_index for f in faces}),
                    candidate_only=True)
