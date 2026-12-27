"""Independent point weights for the material bevel layer. No edge mark changes."""
import math

import bmesh
import bpy

from . import bake_edges, edit_scope

NAME = "hs_bevel_influence"


def _weight(value):
    if type(value) not in (int, float) or not 0 <= value <= 1 or not math.isfinite(value):
        raise ValueError("倒角影响权重必须是 0 到 1 之间的有限数值。")
    return float(value)


def values(obj):
    """Read in mesh vertex order, including unsaved edits. Absence means full influence."""
    if getattr(obj, "type", None) != "MESH" or obj.data is None:
        raise ValueError("请选择网格对象。")
    mesh = obj.data
    attr = mesh.attributes.get(NAME)
    if attr is None:
        return None
    if attr.domain != "POINT" or attr.data_type != "FLOAT":
        raise ValueError(f"{NAME} 应为 POINT/FLOAT，已保留同名的 {attr.domain}/{attr.data_type} 属性。")
    if mesh.is_editmode:
        # RNA attribute.data is empty in Edit Mode. BMesh iteration follows
        # the serialized vertex order even if BMVert.index is dirty.
        bm = bmesh.from_edit_mesh(mesh)
        layer = bm.verts.layers.float.get(NAME)
        if layer is None:
            raise ValueError(f"无法读取编辑网格中的 {NAME}。")
        return [_weight(v[layer]) for v in bm.verts]
    if len(attr.data) != len(mesh.vertices):
        raise ValueError(f"{NAME} 数量与顶点数不一致。")
    return [_weight(item.value) for item in attr.data]


def summary(obj):
    """Report effective weights without creating the optional layer."""
    weights = values(obj)
    if weights is None:
        mesh = obj.data
        n = len(bmesh.from_edit_mesh(mesh).verts) if mesh.is_editmode else len(mesh.vertices)
        lo = hi = 1.0 if n else None
        protected, full = 0, n
    else:
        n = len(weights)
        lo, hi = min(weights, default=None), max(weights, default=None)
        protected, full = weights.count(0.0), weights.count(1.0)
    return dict(name=NAME, exists=weights is not None, vertex_count=n, min=lo, max=hi,
                protected_count=protected, full_count=full, partial_count=n - protected - full)


def _editable(obj):
    if getattr(obj, "type", None) != "MESH":
        raise ValueError("请选择网格对象。")
    if any(id_.library or id_.override_library or not id_.is_editable for id_ in (obj, obj.data)):
        raise ValueError("不能编辑链接库或库覆盖数据。")
    if (bpy.context.edit_object != obj or obj.mode != "EDIT"
            or len(bpy.context.objects_in_mode) != 1):
        raise ValueError("请仅在目标网格的编辑模式下设置权重。")
    edit_scope.require_owner(obj)
    bake_edges.require_static(obj)
    return bmesh.from_edit_mesh(obj.data)


def remove(obj):
    """Remove this layer only, after the caller confirms a full-mesh reset."""
    bm = _editable(obj)
    if values(obj) is None:
        raise ValueError("目标网格没有倒角权重层。")
    layers = bm.verts.layers.float
    attrs = obj.data.attributes
    active = attrs.active.name if attrs.active else None
    layers.remove(layers[NAME])
    if active and active != NAME:
        attrs.active = attrs[active]
    bmesh.update_edit_mesh(obj.data, loop_triangles=False, destructive=False)


def set_selected(obj, weight):
    """Write only the active edit mesh's visible selection, inside an undo operator."""
    weight = _weight(weight)
    bm = _editable(obj)
    # Adding a custom data layer invalidates BMVert wrappers. Snapshot only
    # ordinal positions, without rewriting the user's vertex indices.
    endpoints = {v for e in bm.edges if e.select and not e.hide for v in e.verts}
    selected = {i for i, v in enumerate(bm.verts) if not v.hide and (v.select or v in endpoints)}
    if not selected:
        raise ValueError("请先在视口选择顶点或边。")
    # Validate the *whole* layer before mutation, including unselected vertices.
    before = values(obj)
    layers = bm.verts.layers.float
    attrs = obj.data.attributes
    active = attrs.active.name if attrs.active else None
    layer = layers.new(NAME) if before is None else layers[NAME]
    try:
        if layer.name != NAME:
            raise ValueError(f"无法创建 {NAME}，请检查同名属性。")
        if before is None and active:
            # Blender keeps a numeric active index, displaced by layer insertion.
            attrs.active = attrs[active]
        for i, v in enumerate(bm.verts):
            if i in selected:
                v[layer] = weight
            elif before is None:
                v[layer] = 1.0
        bmesh.update_edit_mesh(obj.data, loop_triangles=False, destructive=False)
    except Exception:
        if before is None:
            layers.remove(layer)
            if active:
                attrs.active = attrs[active]
        else:
            for v, original in zip(bm.verts, before, strict=True):
                v[layer] = original
        bmesh.update_edit_mesh(obj.data, loop_triangles=False, destructive=False)
        raise
    return len(selected)
