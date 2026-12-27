"""Per-slot point overrides on the bound control mesh. -1 inherits the base weight."""
from array import array
import hashlib
import struct

import bmesh

from . import bake_edges, bake_layer_mask, bake_slot_scope, core, selection

PREFIX = "hs_bevel_override_"
OWNER_PREFIX = "hs_bevel_owner_v1_"
INHERIT = -1.0


def name(slot):
    if type(slot) is not int or not 0 <= slot <= 32766:
        raise ValueError("材质槽编号无效。")
    return PREFIX + str(slot)


def owner_name(slot):
    return OWNER_PREFIX + name(slot)[len(PREFIX):]


def _ownership(mesh, slot, values):
    # Edit Mode undo restores BMesh layers together, but leaves mesh ID properties
    # untouched. Bind each companion to its exact float32 data and white source.
    digest = hashlib.sha256((owner_name(slot) + ":" + mesh[bake_edges.BINDING]).encode("ascii"))
    digest.update(array("f", values))
    return struct.unpack("<8i", digest.digest())


def _checked(obj, bm):
    bake_edges.require_static(obj)
    created, _, source, _ = bake_edges._read(obj, bm)
    if not created or not source:
        raise ValueError("请先在已保存白模的标记副本上设置本槽覆盖。")
    count = max(1, len(obj.material_slots))
    if any(not 0 <= f.material_index < count for f in bm.faces):
        raise ValueError("网格上有面引用了不存在的材质槽。")
    result, owners = {}, set()
    for attr in obj.data.attributes:
        if not attr.name.startswith((PREFIX, OWNER_PREFIX)):
            continue
        owner = attr.name.startswith(OWNER_PREFIX)
        suffix = attr.name[len(OWNER_PREFIX if owner else PREFIX):]
        if (not suffix.isascii() or not suffix.isdecimal() or int(suffix) >= count
                or str(int(suffix)) != suffix):
            raise ValueError(f"无效的槽覆盖属性名 {attr.name}。")
        slot = int(suffix)
        if owner:
            if attr.domain != "POINT" or attr.data_type != "INT" or bm.verts.layers.int.get(attr.name) is None:
                raise ValueError(f"{attr.name} 应为 POINT/INT，已保留同名属性。")
            owners.add(slot)
            continue
        layer = bm.verts.layers.float.get(attr.name)
        if attr.domain != "POINT" or attr.data_type != "FLOAT" or layer is None:
            raise ValueError(f"{attr.name} 应为 POINT/FLOAT，已保留同名属性。")
        values = [v[layer] for v in bm.verts]
        for v, value in zip(bm.verts, values, strict=True):
            if value == INHERIT:
                continue
            if not 0 <= value <= 1:
                raise ValueError(f"槽 {slot} 顶点 {v.index} 的覆盖权重须为 -1 或 0 到 1 的有限数值。")
            if not any(f.material_index == slot for f in v.link_faces):
                raise ValueError(f"槽 {slot} 的覆盖属性包含槽外顶点 {v.index}。")
        result[slot] = values
    if owners != result.keys():
        raise ValueError("槽覆盖与归属记录不配对，已保留同名属性。请检查标记副本。")
    for slot, values in result.items():
        layer = bm.verts.layers.int[owner_name(slot)]
        signature = _ownership(obj.data, slot, values)
        if (not any(w != INHERIT for w in values)
                or any(v[layer] != signature[i % 8] for i, v in enumerate(bm.verts))):
            raise ValueError(f"槽 {slot} 的覆盖归属记录不匹配，已保留原属性。")
    return result


def read(obj):
    """Return raw POINT arrays in vertex order, also for pending Edit Mode changes."""
    if getattr(obj, "type", None) != "MESH" or obj.data is None:
        raise ValueError("请选择网格对象。")
    if not any(a.name.startswith((PREFIX, OWNER_PREFIX)) for a in obj.data.attributes):
        return {}
    with selection._mesh_access(obj) as (bm, _):
        return _checked(obj, bm)


def inspect(obj, slot=-1):
    """Summarize the slot on request. Prefer selected points when showing examples."""
    index, material = bake_slot_scope.resolve_slot(obj, slot)
    core._available(obj)
    with selection._mesh_access(obj) as (bm, editing):
        values = _checked(obj, bm).get(index)
        base = bake_layer_mask.values(obj)
        points = {v.index for f in bm.faces if f.material_index == index for v in f.verts}
        covered = {i for i in points if values is not None and values[i] != INHERIT}
        selected = {i for i in points if editing and bm.verts[i].select}
        examples = []
        for i in sorted(selected or covered)[:10]:
            examples.append(dict(vertex=i, base=base[i] if base is not None else 1.,
                                 override=values[i] if i in covered else None))
        return dict(slot=index, material=material, points=len(points), overrides=len(covered),
                    selected=len(selected), examples=examples)


def _selection(bm, slot):
    points = {v for v in bm.verts if v.select}
    # Vertex selection can implicitly select complete edges and faces on the
    # adjacent slot. Only require ownership of explicitly selected domains.
    for edge in bm.edges:
        if not edge.select:
            continue
        if edge.hide:
            raise ValueError("选区包含隐藏边，请先取消隐藏。")
        if "EDGE" in bm.select_mode and not any(f.material_index == slot for f in edge.link_faces):
            raise ValueError(f"选区含槽外边，请只选择槽 {slot} 使用的边。")
        points.update(edge.verts)
    for face in bm.faces:
        if not face.select:
            continue
        if face.hide:
            raise ValueError("选区包含隐藏面，请先取消隐藏。")
        if "FACE" in bm.select_mode and face.material_index != slot:
            raise ValueError(f"选区含槽外面，请只选择槽 {slot} 使用的面。")
        points.update(face.verts)
    if not points:
        raise ValueError("请先选择本槽的顶点或边。")
    for v in points:
        if v.hide or any(f.hide for f in v.link_faces) or any(e.hide for e in v.link_edges):
            raise ValueError("选区或关联面、边包含隐藏元素，请先取消隐藏。")
        if not any(f.material_index == slot for f in v.link_faces):
            raise ValueError(f"选区含槽外顶点，请只选择槽 {slot} 使用的顶点。")
    return {v.index for v in points}


def _replace(mesh, bm, slot, values, active):
    """Commit or restore the pair together. Never remove a Blender-renamed layer."""
    layers = bm.verts.layers
    target, owner = name(slot), owner_name(slot)
    for group, key in ((layers.float, target), (layers.int, owner)):
        layer = group.get(key)
        if values is None:
            if layer is not None:
                group.remove(layer)
        elif layer is None:
            layer = group.new(key)
            if layer.name != key:
                group.remove(layer)
                raise ValueError(f"无法创建 {key}，请检查同名属性。")
    if values is not None:
        data, marker = layers.float[target], layers.int[owner]
        signature = _ownership(mesh, slot, values)
        for i, v in enumerate(bm.verts):
            v[data], v[marker] = values[i], signature[i % 8]
    if active and active in mesh.attributes:
        mesh.attributes.active = mesh.attributes[active]
    bmesh.update_edit_mesh(mesh, loop_triangles=False, destructive=False)


def set_selected(obj, slot, weight):
    """Assign the current selection, or release it to the base layer with None."""
    index, _ = bake_slot_scope.resolve_slot(obj, slot)
    value = INHERIT if weight is None else array("f", [bake_layer_mask._weight(weight)])[0]
    bake_layer_mask._editable(obj)
    core._available(obj)
    with selection._mesh_access(obj) as (bm, _):
        before = _checked(obj, bm).get(index)
        bake_layer_mask.values(obj)  # Validate the fallback, including unselected points.
        selected = _selection(bm, index)
        if weight is None:
            selected = {i for i in selected if before is not None and before[i] != INHERIT}
            if not selected:
                raise ValueError("选区没有本槽覆盖，已沿用基础权重。")
        # Inserting or removing a layer invalidates BMVert wrappers.
        after = before.copy() if before is not None else [INHERIT] * len(bm.verts)
        for i in selected:
            after[i] = value
        attrs = obj.data.attributes
        active = attrs.active.name if attrs.active else None
        if all(w == INHERIT for w in after):
            after = None
        try:
            _replace(obj.data, bm, index, after, active)
        except Exception:
            _replace(obj.data, bm, index, before, active)
            raise
    return len(selected)
