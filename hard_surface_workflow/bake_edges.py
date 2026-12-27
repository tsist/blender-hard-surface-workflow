"""Explicit millimetre edge instructions. No geometric bevel, shading or auto selection."""
import hashlib
import math
from pathlib import Path
import re
import struct

import bmesh
import bpy

from . import selection

MODE = "hs_bake_mode"
WIDTH = "hs_bake_width_mm"
BINDING = "hs_bake_binding_v1"
MODES = ("CLEAR", "SET", "HOLD_SHARP")


def control_triangles(obj):
    """Locate failed halves before handoff, even on a mesh ineligible for marks.

    Use Blender's persisted loop order, not the tessellation of an Edit Mode
    BMesh. Sum absolute triangle areas per quad. The ratio is a scale-free
    warning, never a replacement for the exchange's 3D/UV or tangent tests.
    """
    mesh = obj.data
    result = dict(scope="control_mesh_local", checked=False)
    if mesh.is_editmode or obj.mode != "OBJECT":
        return dict(result, reason="OBJECT_MODE_REQUIRED")
    if not mesh.polygons:
        return dict(result, reason="NO_FACES")
    import numpy as np

    def field(seq, name, width=1, dtype=np.int32):
        values = np.empty(len(seq) * width, dtype=dtype)
        seq.foreach_get(name, values)
        return values.reshape(-1, width) if width != 1 else values

    mesh.calc_loop_triangles()
    tris = mesh.loop_triangles
    if not tris:
        return dict(result, reason="NO_TRIANGLES")
    ids = field(tris, "vertices", 3)
    owners = field(tris, "polygon_index")
    co = field(mesh.vertices, "co", 3, np.float32)
    if not np.isfinite(co).all():
        return dict(result, reason="NONFINITE_COORDINATES")
    # Bound working memory on production meshes. Promote before subtracting,
    # just as in the assembly exporter. Check the actual diagonal Blender uses.
    area = np.empty(len(ids), dtype=np.float64)
    for offset in range(0, len(ids), 65536):
        block = slice(offset, offset + 65536)
        a, b, c = co[ids[block]].astype(np.float64).transpose(1, 0, 2)
        area[block] = np.linalg.norm(np.cross(b - a, c - a), axis=1)
    sizes = field(mesh.polygons, "loop_total")
    totals = np.bincount(owners, weights=area, minlength=len(sizes))
    cutoff = 1e-4
    zero = np.flatnonzero(area == 0.)
    small = np.flatnonzero((sizes[owners] == 4) & (area > 0.) & (area < cutoff * totals[owners]))

    def examples(indices):
        rows = []
        for index in indices[:8]:
            face = int(owners[index])
            poly = mesh.polygons[face]
            rows.append(dict(face=face, slot=poly.material_index, triangle=int(index),
                             corners=int(sizes[face]), vertices=ids[index].tolist(),
                             area_fraction=float(area[index] / totals[face]) if totals[face] else None))
        return rows

    result.update(checked=True, triangles=len(tris), zero_area_count=len(zero),
                  first_zero_area=examples(zero), quad_fraction_below=cutoff,
                  thin_quad_count=len(small), first_thin_quads=examples(small))
    return result


def _binding(obj, bm):
    # Separate from the generic selection lock: changing an unselected island,
    # UV, face assignment, sharpness or transform invalidates the handoff too.
    h = hashlib.sha256(b"hsw.bake.geometry.v1")
    h.update(selection._topology(bm).encode("ascii"))
    for name in (obj.name, bpy.context.scene.name, bpy.context.view_layer.name):
        h.update(name.encode("utf8") + b"\0")
    h.update(struct.pack("<I", len(obj.material_slots)))
    for slot in obj.material_slots:
        h.update(slot.link.encode("ascii") + b"\0")
        h.update(slot.name.encode("utf8") + b"\0")
    for row in obj.matrix_world:
        h.update(struct.pack("<4f", *row))
    h.update(struct.pack("<f", bpy.context.scene.unit_settings.scale_length))
    for v in bm.verts:
        h.update(struct.pack("<3f", *v.co))
    for e in bm.edges:
        h.update(bytes((e.smooth, e.seam)))
    for f in bm.faces:
        h.update(struct.pack("<?i", f.smooth, f.material_index))
    for name in bm.loops.layers.uv.keys():
        h.update(name.encode("utf8") + b"\0")
        layer = bm.loops.layers.uv[name]
        for f in bm.faces:
            for loop in f.loops:
                h.update(struct.pack("<2f", *loop[layer].uv))
    return h.hexdigest()


def _read(obj, bm):
    data = obj.data
    for name, kind in ((MODE, "INT"), (WIDTH, "FLOAT")):
        attr = data.attributes.get(name)
        if attr is not None and (attr.domain != "EDGE" or attr.data_type != kind):
            raise ValueError(f"Expected EDGE/{kind} for {name}, existing attribute preserved")
    mode = bm.edges.layers.int.get(MODE)
    width = bm.edges.layers.float.get(WIDTH)
    created = BINDING in data
    if (mode is not None) != created or (width is not None) != created:
        raise ValueError("Stale or incomplete bake edge layers or binding. Reopen the marked copy.")
    geometry = _binding(obj, bm)
    source = ""
    if created:
        value = data[BINDING]
        if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}:([a-f0-9]{64})?", value):
            raise ValueError("Invalid bake edge binding")
        bound, source = value.split(":")
        if bound != geometry:
            raise ValueError("Stale bake edges: geometry, UV, slots, scene or transform changed. Reselect on white.")
    rows = [(e[mode], e[width]) for e in bm.edges] if created else [(0, 0.)]*len(bm.edges)
    for i, (m, w) in enumerate(rows):
        if m not in (0, 1, 2) or not math.isfinite(w) or not (w > 0 if m == 1 else w == 0):
            raise ValueError(f"Invalid bake instruction on edge {i}")
    return created, geometry, source, rows


def _summary(bm, created, geometry, source, rows):
    h = hashlib.sha256(b"hsw.bake.edges.v1" + bytes([created]))
    h.update((geometry + ":" + source).encode("ascii"))
    groups = {}
    for edge, (m, w) in zip(bm.edges, rows, strict=True):
        h.update(struct.pack("<IIif", edge.verts[0].index, edge.verts[1].index, m, w))
        if m:
            groups.setdefault((m,w), []).append(edge.index)
    return dict(version=1, created=created, mark_sha256=h.hexdigest(), source_sha256=source,
                source_status="compare_with_white" if source else "unbound",
                geometry_sha256=geometry, set_count=sum(m == 1 for m,w in rows),
                hold_count=sum(m == 2 for m,w in rows),
                groups=[dict(mode=MODES[m], width_mm=w, indices=ids)
                        for (m,w),ids in sorted(groups.items())])


def summary(obj):
    with selection._mesh_access(obj) as (bm, _):
        return _summary(bm, *_read(obj, bm))


def _instruction(settings):
    m = MODES.index(settings["mode"])
    w, = struct.unpack("<f", struct.pack("<f", settings["width_mm"]))
    if not math.isfinite(w) or (m == 1 and w <= 0) or (m != 1 and settings["width_mm"] != 0):
        raise ValueError("SET needs a positive float32 width_mm, CLEAR and HOLD_SHARP need zero")
    return m, w


def selection_summary(obj, resolved, info, *, params=None):
    """Intersect a resolved EDGE region with the verified summary from this mesh.

    Never rescan the mesh or change its digest. Only a write preview has an
    instruction, and one-shot protection conflicts are rejected by the caller.
    """
    indices = resolved["indices"]
    edges = bmesh.from_edit_mesh(obj.data).edges if obj.mode == "EDIT" else obj.data.edges
    if resolved["domain"] != "EDGE" or any(type(i) is not int or not 0 <= i < len(edges) for i in indices):
        raise ValueError("Expected resolved edge indices")
    ids = set(indices)
    if len(ids) != len(indices):
        raise ValueError("Expected unique edge indices")
    widths = {}
    hold = 0
    for group in info["groups"]:
        n = sum(i in ids for i in group["indices"])
        if n and group["mode"] == "SET":
            widths[group["width_mm"]] = n
        elif n:
            hold += n
    assigned = sum(widths.values())
    blank = len(ids) - assigned - hold
    current = dict(set_count=assigned, hold_count=hold, unmarked_count=blank,
                   width_count=len(widths), min_width_mm=min(widths, default=None),
                   max_width_mm=max(widths, default=None))
    if params is None:
        return current, None
    mode, width = _instruction(params)
    replace_set = assigned - widths.get(width, 0)
    replace_hold = 0 if mode == 2 else hold
    changed = replace_set + replace_hold + (blank if mode else 0)
    return current, dict(mode=MODES[mode], width_mm=width, changed=changed,
                         replaced_set_count=replace_set, replaced_hold_count=replace_hold)


def static_issues(obj):
    """Cheap enough for panel redraw. Keep preview and write restrictions in sync."""
    matrix = obj.matrix_world.to_3x3()
    gram = matrix.transposed() @ matrix
    tests = (
        (len(bpy.data.scenes) != 1, "MULTIPLE_SCENES", "仅支持单场景副本"),
        (obj.modifiers, "MODIFIERS", "保留原修改器，沿用原建模流程"),
        (obj.constraints, "CONSTRAINTS", "目标带约束，保留原装配关系"),
        (obj.data.shape_keys or obj.animation_data or obj.data.animation_data,
         "ANIMATED_OR_SHAPE_KEYS", "有动画或形态键，保留原变形"),
        (obj.data.users-int(obj.data.use_fake_user) != 1, "SHARED_MESH", "请先核对共用网格"),
        (bpy.context.scene.unit_settings.scale_length != 1, "METRE_UNITS_REQUIRED",
         "仅支持每单位一米，不要改原工程单位"),
        (not matrix.determinant() > 0 or
         not all(abs(gram[i][j] - (i == j)) <= 1e-5 for i in range(3) for j in range(3)),
         "WORLD_TRANSFORM", "需正向单位世界缩放且无剪切"),
    )
    return {key: message for failed, key, message in tests if failed}


def handoff_issues():
    """File handoffs require Object Mode. Editing marks in the viewport does not."""
    if bpy.context.mode != "OBJECT":
        return {"OBJECT_MODE_REQUIRED": "交接前请切回物体模式，另存独立副本并重新核对来源。"}
    return {}


def require_static(obj):
    issues = static_issues(obj)
    if issues:
        raise ValueError(" / ".join(issues.values()))


def validate(obj, selector, params):
    require_static(obj)
    if not {"topology_sha256", "region_sha256"} <= selector.keys():
        raise ValueError("Preview first and pass the signed commit_selector")
    before = summary(obj)
    if params.get("expected_mark_sha256") != before["mark_sha256"]:
        raise ValueError("Stale bake edge preview. Inspect the edge marks again.")
    if params.get("create", False) == before["created"]:
        raise ValueError("Set create=true only to initialise a new pair of bake edge layers")
    if not before["created"] and params.get("mode") == "CLEAR":
        raise ValueError("No bake edge layers to clear")


def write(obj, bm, selected, settings):
    """Edit the private mesh only. Verify the complete ordered result before commit."""
    ids = {e.index for e in selected}
    created, geometry, source, rows = _read(obj, bm)
    before = _summary(bm, created, geometry, source, rows)
    if settings["expected_mark_sha256"] != before["mark_sha256"] or settings["create"] == created:
        raise ValueError("Stale bake edge selection or layer identity")
    m, w = _instruction(settings)
    if not created:
        if bpy.data.filepath:
            with Path(bpy.data.filepath).open("rb") as stream:
                source = hashlib.file_digest(stream, "sha256").hexdigest()
        bm.edges.layers.int.new(MODE)
        bm.edges.layers.float.new(WIDTH)
        obj.data[BINDING] = geometry + ":" + source
    mode = bm.edges.layers.int[MODE]
    width = bm.edges.layers.float[WIDTH]
    bm.edges.ensure_lookup_table()
    changed = 0
    for index in ids:
        changed += rows[index] != (m,w)
        rows[index] = (m,w)
        edge = bm.edges[index]
        edge[mode], edge[width] = m,w
    bmesh.update_edit_mesh(obj.data, loop_triangles=False, destructive=False)
    after = _summary(bm, True, geometry, source, rows)
    if after != summary(obj):
        raise ValueError("Bake mark readback mismatch on staged mesh")
    return dict(status="FINISHED", tool="native.bake_edge", changed=changed,
                before_sha256=before["mark_sha256"], after_sha256=after["mark_sha256"],
                source_sha256=source, mode=MODES[m], width_mm=w, set_count=after["set_count"],
                hold_count=after["hold_count"])


def commit(obj, source, stage, expected):
    """Only copy mark layers. A full BMesh roundtrip can reorder unrelated mesh data."""
    if summary(obj)["mark_sha256"] != expected:
        raise ValueError("Bake marks changed while leaving Edit Mode")
    old = {}
    active = source.attributes.active
    active_name = active.name if active else None
    try:
        for name, kind in ((MODE, "INT"), (WIDTH, "FLOAT")):
            attr = source.attributes.get(name)
            old[name] = [v.value for v in attr.data] if attr is not None else None
            if attr is None:
                attr = source.attributes.new(name, kind, "EDGE")
            values = [v.value for v in stage.attributes[name].data]
            attr.data.foreach_set("value", values)
            if [v.value for v in attr.data] != values:
                raise ValueError(f"Failed to persist {name}")
        source[BINDING] = stage[BINDING]
        source.update()
    except Exception:
        for name, previous in old.items():
            attr = source.attributes.get(name)
            if attr is not None:
                if previous is None:
                    source.attributes.remove(attr)
                else:
                    attr.data.foreach_set("value", previous)
        if old.get(MODE) is None and BINDING in source:
            del source[BINDING]
        raise
    finally:
        if active_name and active_name in source.attributes:
            source.attributes.active = source.attributes[active_name]
