"""Read a material slot's control-mesh scope and guard a subsequent selection."""
from array import array
import hashlib

import bpy

from . import bake_edges, bake_layer_mask, bake_slots, core, selection


DOMAINS = {"FACE": "faces", "EDGE": "edges", "VERT": "shared_vertices"}


def resolve_slot(obj, slot=-1):
    """The overlay's 'all' setting follows the active slot for this single-slot query."""
    if getattr(obj, "type", None) != "MESH":
        raise ValueError("请选择网格对象。")
    if type(slot) is not int or not -1 <= slot < max(1, len(obj.material_slots)):
        raise ValueError("预览槽超出当前网格的材质槽范围。")
    if not obj.material_slots:
        return 0, "无材质槽"
    index = obj.active_material_index if slot == -1 else slot
    if not 0 <= index < len(obj.material_slots):
        raise ValueError("活动材质槽无效。")
    return index, obj.material_slots[index].name or "空槽"


def _stamp(obj, bm, slot, marks, weights):
    # A popup can outlive its originating edit selection. Keep no Blender
    # references or indices in the button, and never accept caller-supplied IDs.
    active = bm.faces.active
    state = (obj.session_uid, obj.data.session_uid, obj.mode, slot, obj.active_material_index,
             marks["mark_sha256"], tuple(bpy.context.tool_settings.mesh_select_mode),
             active.index if active else None,
             [(type(el).__name__, el.index) for el in bm.select_history])
    digest = hashlib.sha256(repr(state).encode("ascii"))
    for seq in (bm.verts, bm.edges, bm.faces):
        digest.update(bytes(el.select | (el.hide << 1) for el in seq))
    if weights is not None:
        digest.update(array("f", weights))
    from . import bake_slot_mask
    for index, values in sorted(bake_slot_mask.read(obj).items()):
        digest.update(index.to_bytes(4, "little"))
        digest.update(array("f", values))
    return digest.hexdigest()


def inspect(obj, slot=-1):
    """Report all faces, uniquely owned SET edges and shared points, including hidden data."""
    index, name = resolve_slot(obj, slot)
    core._available(obj)
    bake_edges.require_static(obj)
    marks = bake_edges.summary(obj)
    if not marks["created"]:
        raise ValueError("请先在目标网格上创建倒角标记。")
    owners = bake_slots.summarize(obj, marks["groups"])
    edges = next((row["edges"] for row in owners["slots"] if row["slot"] == index), [])
    weights = bake_layer_mask.values(obj)
    with selection._mesh_access(obj) as (bm, _):
        count = max(1, len(obj.material_slots))
        if any(not 0 <= face.material_index < count for face in bm.faces):
            raise ValueError("网格上有面引用了不存在的材质槽。")
        faces = [f for f in bm.faces if f.material_index == index]
        points = {v for f in faces for v in f.verts}
        shared, neighbors = [], set()
        hidden = any(f.hide or any(e.hide for e in f.edges) for f in faces)
        for v in points:
            other = {f.material_index for f in v.link_faces if f.material_index != index}
            if other:
                shared.append(v.index)
                neighbors.update(other)
            # An apparently visible shared point can also affect a hidden face.
            hidden |= v.hide or any(f.hide for f in v.link_faces)
        ambiguous = [i for i in owners["unassigned_edges"]
                     if any(f.material_index == index for f in bm.edges[i].link_faces)]
        return dict(slot=index, material=name, faces=[f.index for f in faces], edges=edges,
                    shared_vertices=sorted(shared), other_slots=sorted(neighbors),
                    unassigned_edges=ambiguous, hidden=hidden,
                    stamp=_stamp(obj, bm, slot, marks, weights))


def reselect(obj, slot, domain, expected):
    """Replace only the Edit Mode selection from a fresh, matching inspection."""
    if bpy.context.edit_object != obj or getattr(obj, "mode", None) != "EDIT":
        raise ValueError("请在目标网格的编辑模式下查看并回选。")
    if not isinstance(domain, str) or domain not in DOMAINS:
        raise ValueError("请选择本槽用面、指定边或跨槽共享点。")
    current = inspect(obj, slot)
    if current["hidden"]:
        raise ValueError("本槽或共享点关联的面有隐藏元素，请取消隐藏后重新查看。")
    if not isinstance(expected, str) or current["stamp"] != expected:
        raise ValueError("网格、槽、标记、权重或选区已变化，请重新查看本槽范围。")
    indices = current[DOMAINS[domain]]
    if not indices:
        raise ValueError("本槽没有可回选的对应元素。")
    return core.select_region(obj, dict(kind="indices", domain=domain, indices=indices))
