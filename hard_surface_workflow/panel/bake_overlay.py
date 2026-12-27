"""Optional display of edge annotations in Edit Mode. Never changes selection or materials."""
import json
import math
import bmesh
import bpy
from mathutils import Vector

from .. import bake_bands, bake_edges, bake_sampling, bake_slots, core
from . import operators, settings

_handle = None
_cache = None
_INVALID = (ValueError, RuntimeError, KeyError, TypeError, IndexError, ReferenceError, AttributeError)
# A continuous line for the target, short dashes for sharp, long dashes for
# temporary write protection. The overlay is not a normal-map preview.
STYLES = {
    "SET": ((.01, .91, .82, 1.), 1),
    "HOLD_SHARP": ((1., .23, .025, 1.), 14),
    "LOCK": ((.84, .48, 1., 1.), 5),
}


@bpy.app.handlers.persistent
def _invalidate(*_args):
    # Selection-only updates do not carry is_updated_geometry. Drop only our
    # detached display data; never restore a preview or edit RNA from a handler.
    global _cache
    _cache = None


_HANDLERS = (bpy.app.handlers.depsgraph_update_post, bpy.app.handlers.load_pre,
             bpy.app.handlers.undo_pre, bpy.app.handlers.redo_pre)


def _locks(obj, state, bm, info, execution):
    """None means an invalid preview. An empty set is a valid, unprotected one."""
    if not execution:
        return None
    # cached_preview() is intentionally avoided here: it clears bad records.
    record = json.loads(state.preview_json)
    if (not settings.valid_resolved(record) or record.get("execution_sha256") != execution
            or record.get("domain") != "EDGE" or not record.get("region_sha256")
            or not isinstance(record.get("bake_preview"), dict)
            or record["bake_preview"].get("mark_sha256") != info["mark_sha256"]):
        return None
    actual = core.preview(obj, {"kind": "current", "domain": "EDGE"})
    if any(actual.get(k) != record.get(k) for k in (
            "indices", "selection_history", "topology_sha256", "region_sha256", "slide_rails_sha256")):
        return None
    source = json.loads(state.preview_source or "{}")
    if source.get("kind") in {"box", "vertex_group"} or "sampling" in source:
        if settings.explicit_selector(core.preview(obj, source)) != settings.explicit_selector(record):
            return None
    current = operators._bake_preview(state, core, obj, record, info=info)
    if current != record["bake_preview"]:
        return None
    locked = set()
    for part in current["protect"]:
        for index in part["indices"]:
            if part["domain"] == "FACE":
                locked.update(edge.index for edge in bm.faces[index].edges)
            else:
                locked.add(index)
    return locked


def _inspect(obj, state, execution):
    if not execution and bake_edges.BINDING not in obj.data:
        return None
    try:
        info = bake_edges.summary(obj)
    except _INVALID:
        return None
    bm = bmesh.from_edit_mesh(obj.data)
    try:
        locked = _locks(obj, state, bm, info, execution)
    except _INVALID:
        # A stale or malformed lock never hides independently valid marks.
        locked = None
    slots = bake_slots.summarize(obj, info["groups"])
    focus = state.bake_overlay_slot
    visible = None
    if focus >= 0:
        # Cross-slot and open marks always remain visible for repair.
        visible = set(slots["unassigned_edges"])
        for row in slots["slots"]:
            if row["slot"] == focus:
                visible.update(row["edges"])
    return {"groups": info["groups"], "locked": locked, "lines": None, "footprint": None,
            "slots": slots, "visible_set": visible}


def _lines(obj, entry):
    lines = {key: [] for key in STYLES}
    bm = bmesh.from_edit_mesh(obj.data)
    marked = {index: group["mode"] for group in entry["groups"] for index in group["indices"]}
    marked.update((index, "LOCK") for index in entry["locked"] or ())
    matrix = obj.matrix_world
    for index, key in marked.items():
        if key == "SET" and entry["visible_set"] is not None and index not in entry["visible_set"]:
            continue
        edge = bm.edges[index]
        if edge.hide or any(v.hide for v in edge.verts):
            continue
        p,q = (matrix @ v.co for v in edge.verts)
        divisions = STYLES[key][1]
        if divisions == 1:
            lines[key].extend((p,q))
        else:
            for i in range(divisions):
                lines[key].extend((p.lerp(q,i/divisions), p.lerp(q,(i+.6)/divisions)))
    return lines


def _display_data(obj, state, *, redraw):
    """Share verified marks between panel and overlay, without caching mesh references."""
    global _cache
    context = bpy.context
    space = context.space_data
    viewport = space if getattr(space, "type", None) == "VIEW_3D" else None
    if (context.mode != "EDIT_MESH" or obj != context.edit_object or len(context.objects_in_mode) != 1
            or obj != (state.target_object or context.active_object)
            or not obj.visible_get(view_layer=context.view_layer, viewport=viewport)):
        return None
    execution = None
    if (state.preview_json and state.tool == settings.BAKE_EDGE and not state.needs_preview
            and not state.use_protect
            and obj.session_uid == state.preview_object_uid and obj.data.session_uid == state.preview_mesh_uid
            and tuple(context.tool_settings.mesh_select_mode) == (False, True, False)
            and not bake_edges.static_issues(obj)):
        execution = settings.execution_sha256(state)
    if not redraw:
        return _inspect(obj, state, execution)
    # One bounded entry, no references to data-blocks, BMesh or a GPU context.
    # Names, scene settings and panel edits may change without mesh updates.
    scene = context.scene
    binding = obj.data.get(bake_edges.BINDING, "")
    if not isinstance(binding, str):
        return None
    key = (scene.session_uid, scene.name, context.view_layer.name, scene.unit_settings.scale_length,
           obj.session_uid, obj.name, obj.data.session_uid, binding,
           tuple(tuple(row) for row in obj.matrix_world), tuple((s.link, s.name) for s in obj.material_slots),
           state.bake_overlay_extended, state.bake_overlay_slot, state.bake_overlay_uv,
           state.bake_overlay_resolution, state.bake_overlay_filter_resolution, state.bake_overlay_guard,
           state.bake_overlay_endpoints, state.bake_overlay_reflections,
           execution, state.preview_json if execution else "",
           state.preview_source if execution else "")
    if _cache is None or _cache[0] != key:
        _cache = key, _inspect(obj, state, execution)
    return _cache[1]


def preview_current(obj, state):
    """Read-only panel check. A restored selection or setting can validate again."""
    if not obj or not state.preview_json:
        return False
    try:
        entry = _display_data(obj, state, redraw=True)
        return entry is not None and entry["locked"] is not None
    except _INVALID:
        return False


def segments(obj, state, *, redraw=False):
    """Synchronous reads can precede depsgraph evaluation. Cache only viewport draws."""
    entry = _display_data(obj, state, redraw=redraw)
    if entry is None:
        return {key: [] for key in STYLES}
    if entry["lines"] is None:
        entry["lines"] = _lines(obj, entry)
    return entry["lines"]


def _visible_held_vertices(bm, groups, visible):
    return {v.index for group in groups if group["mode"] == "HOLD_SHARP"
            for i in group["indices"] if visible(bm.edges[i]) for v in bm.edges[i].verts}


def _filter_lines(bm, matrix, bands, sampling, groups, visible):
    """Outline visible SET edges only. A shared endpoint merits review at any width."""
    risks = {i for row in sampling for i in row["filtered_subtexel_edges"]}
    held = _visible_held_vertices(bm, groups, visible)
    narrow, contacts = [], []
    for index in sorted({b["edge"] for b in bands if not bm.faces[b["face"]].hide}):
        edge = bm.edges[index]
        if not visible(edge):
            continue
        a, b = edge.verts
        p, q = matrix @ a.co, matrix @ b.co
        if index in risks:
            narrow.extend((p, q))
        # These short marks identify endpoints, not the extent of any spill.
        if a.index in held:
            contacts.extend((p, p.lerp(q, .12)))
        if b.index in held:
            contacts.extend((q, q.lerp(p, .12)))
    return narrow, contacts


def _endpoint_lines(bm, matrix, groups, ranges, visible):
    """One interval pair per contact. Direction starts at the shared vertex."""
    held = _visible_held_vertices(bm, groups, visible)
    stops, ramps, shown = [], [], []
    for row in ranges:
        edge = bm.edges[row["edge"]]
        if (row["vertex"] not in held or not visible(edge)
                or all(f.hide for f in edge.link_faces)):
            continue
        shown.append(row)
        start = bm.verts[row["vertex"]]
        p, q = matrix @ start.co, matrix @ edge.other_vert(start).co
        stop, ramp, length = row["stop_mm"], row["ramp_mm"], row["length_mm"]
        split = p.lerp(q, stop / length)
        if stop > 0:
            stops.extend((p, split))
        if ramp > 0:
            ramps.extend((split, p.lerp(q, (stop + ramp) / length)))
    return stops, ramps, shown


def _direction_lines(ramps, projection, viewport):
    """Offset a short arrow beside each visible ramp, preserving depth testing.

    Only the ordered world-space ramps belong in the cache. Arrow size and
    placement depend on the current viewport, never on the normal strength.
    """
    lines = []
    width, height = viewport
    if not ramps or not width or not height:
        return lines
    inverse = projection.inverted_safe()
    for i in range(0, len(ramps), 2):
        p, q = ramps[i:i+2]
        a, b = projection @ p.to_4d(), projection @ q.to_4d()
        if min(a.w, b.w) <= 0:
            continue
        tangent = Vector(((b.x/b.w - a.x/a.w) * width/2, (b.y/b.w - a.y/a.w) * height/2))
        length = tangent.length
        if length < 10:
            continue  # End-on or too small to read reliably.
        tangent.normalize()
        # Both ends of the same edge use the same side of the line.
        side = Vector((-tangent.y, tangent.x))
        if (side.y if abs(side.y) >= abs(side.x) else side.x) < 0:
            side.negate()
        offset = (inverse @ Vector((2*side.x/width, 2*side.y/height, 0., 0.))).to_3d()

        def point(along, across=0.):
            # Convert screen fraction to edge fraction for perspective views.
            t = .5 + along / length
            u = t*a.w / ((1-t)*b.w + t*a.w)
            return p.lerp(q, u) + offset * ((17. + across) * ((1-u)*a.w + u*b.w))

        half = min(13., length * .4)
        wing = min(6., half * .65)
        tip = point(half)
        lines.extend((point(-half), tip, point(half-wing, wing), tip, point(half-wing, -wing), tip))
    return lines


def _endpoint_error(exc):
    reason, _, index = str(exc).partition(" edge=")
    prefix = f"边 {index} · " if index.isdecimal() else ""
    return prefix + {
        "EDGE_PROTECT_UV": "端头收束不可用，请核对交付 UV 是否在 0–1 内",
        "EDGE_PROTECT_BUDGET": "端头收束计算量过大，请分槽查看或检查标记",
        "EDGE_TAPER_SHORT": "端头收束空间不足，请减小宽度或提高缩图边长",
        "EDGE_TAPER_FOOTPRINT": "保护范围异常或延伸至边中部，请检查 UV 和缩图边长",
    }.get(reason, "无法估算端头收束，请核对交付 UV 和尺寸")


def _footprint(obj, groups, *, extended=False, slot=-1, uv="", resolution=512,
               filter_resolution=0, guard=False, endpoints=False, reflections=False):
    """Detached GPU inputs. Never display a valid-looking partial solution."""
    bm = bmesh.from_edit_mesh(obj.data)
    matrix = obj.matrix_world
    positions, colors, conflicts = [], [], []
    data = dict(pos=positions, color=colors, conflicts=conflicts, error="", count=0)

    def visible(edge):
        return not edge.hide and not any(v.hide for v in edge.verts)

    try:
        bands = bake_bands.plan(obj, groups, extended=extended)
    except ValueError as exc:
        data["error"] = str(exc)
        for index in getattr(exc, "edges", ()):
            edge = bm.edges[index]
            if visible(edge):
                conflicts.extend(matrix @ v.co for v in edge.verts)
        return data
    # Always validate the full plan before narrowing the preview.
    if slot >= 0:
        bands = [band for band in bands if band["slot"] == slot]
    data["count"] = len(bands) // 2
    if reflections:
        data["reflection_bands"] = bands
    if uv:
        error = bake_sampling.filter_error(resolution, filter_resolution)
        if error:
            data["filter_error"] = error
            filter_resolution = 0
    if endpoints and (not uv or not filter_resolution) and "filter_error" not in data:
        data["endpoint_error"] = "预览端头收束需选择交付 UV，并填写有效的缩图边长"
    if bands:
        if uv:
            try:
                data["sampling"] = bake_sampling.measure(bm, matrix, bands, uv, resolution,
                                                         filter_resolution=filter_resolution)
                if filter_resolution:
                    data["narrow"], data["contacts"] = _filter_lines(
                        bm, matrix, bands, data["sampling"], groups, visible)
            except ValueError as exc:
                data["sampling_error"] = str(exc)
            if guard and "narrow" in data:
                try:
                    ranges = bake_sampling.guard_ranges(bm, groups, bands, uv, resolution, filter_resolution)
                except ValueError as exc:
                    data["guard_error"] = {
                        "EDGE_PROTECT_UV": "保护范围不可用，请核对交付 UV 是否在 0–1 内",
                        "EDGE_PROTECT_BUDGET": "保护范围计算量过大，请分槽查看或检查标记",
                    }.get(str(exc), "无法估算保护范围，请核对交付 UV 和尺寸")
                else:
                    data["guard_ranges"] = ranges
                    data["guard_lines"] = []
                    for side in ranges:
                        edge = bm.edges[side["edge"]]
                        if visible(edge) and not bm.faces[side["face"]].hide:
                            p, q = (matrix @ v.co for v in edge.verts)
                            for start, end in side["intervals"]:
                                data["guard_lines"].extend((p.lerp(q, start), p.lerp(q, end)))
            if endpoints and "narrow" in data:
                try:
                    ranges = bake_sampling.endpoint_ranges(bm, groups, bands, uv, resolution,
                                                           filter_resolution)
                except ValueError as exc:
                    data["endpoint_error"] = _endpoint_error(exc)
                else:
                    data["endpoint_ranges"] = ranges
                    data["stop_lines"], data["ramp_lines"], data["shown_endpoints"] = _endpoint_lines(
                        bm, matrix, groups, ranges, visible)
        widths = [band["width"] * 1000. for band in bands]
        data["width_mm"] = (min(widths), max(widths))
        if extended:
            angles = [math.degrees(band["turn_rad"]) for band in bands]
            data["turn_deg"] = (min(angles), max(angles))
            data["corner_count"] = len({join["vertex"] for band in bands
                                        for join in band["joins"].values()})
    for band in bands:
        if not visible(bm.edges[band["edge"]]) or bm.faces[band["face"]].hide:
            continue
        # Lift the entire strip very slightly to avoid coplanar depth flicker.
        lift = Vector(band["normal"]) * (band["width"] * .002)
        ribs = []
        for key, (across, along, _) in zip("ab", bake_bands.end_offsets(bm, band)):
            p = Vector(band[key]) + lift
            end = [(matrix @ p, matrix @ (p + across)),
                   (matrix @ (p + along), matrix @ (p + (along + across)))]
            ribs.extend(end if key == "a" else reversed(end))
        # Draw each shared quadrilateral once, even when the lower-index owner
        # is hidden. Only free ends fade over one width.
        for i, key in enumerate(("a", None, "b")):
            join = band.get("joins", {}).get(key)
            if join and join["peer"] < band["edge"] and visible(bm.edges[join["peer"]]):
                continue
            for rib, side in ((i, 0), (i+1, 0), (i+1, 1), (i, 0), (i+1, 1), (i, 1)):
                positions.append(ribs[rib][side])
                colors.append((.4, 1., .05, .75) if join else
                              (.01, .74, .93, .0 if rib in (0, 3) else .55))
    return data


def footprint(obj, state, *, redraw=False):
    if not obj:
        return None
    entry = _display_data(obj, state, redraw=redraw)
    if entry is None:
        return None
    if entry["footprint"] is None:
        entry["footprint"] = _footprint(obj, entry["groups"], extended=state.bake_overlay_extended,
                                        slot=state.bake_overlay_slot, uv=state.bake_overlay_uv,
                                        resolution=state.bake_overlay_resolution,
                                        filter_resolution=state.bake_overlay_filter_resolution,
                                        guard=state.bake_overlay_guard,
                                        endpoints=state.bake_overlay_endpoints,
                                        reflections=state.bake_overlay_reflections)
        entry["footprint"].update(entry["slots"])
    return entry["footprint"]


def _texels(value):
    text = f"{value:.4g}"
    return "略低于 1" if value < 1 and text == "1" else "约 " + text


def _endpoint_feedback(box, data, directions):
    if not data["endpoint_ranges"]:
        box.label(text="没有与保持锐利边相接的指定边端头")
        return
    rows = data["shown_endpoints"]
    if not rows:
        box.label(text="端头已隐藏，取消隐藏后可查看收束范围")
        return
    box.label(text="白段两侧共同保留原法线，亮绿段渐收")
    if directions:
        box.label(text="品红箭头仅示意沿棱分量方向")
        box.label(text="由保护端指向亮带中段，放大查看")
    for row in rows[:3]:
        box.label(text=f"槽 {row['slot']} · 边 {row['edge']} · 端点 {row['vertex']}")
        box.label(text=f"保留 {row['stop_mm']:.4g} mm · 渐收 {row['ramp_mm']:.4g} mm")
    if len(rows) > 3:
        box.label(text=f"可见 {len(rows)} 个收束端头，仅列出前三个")
    box.label(text="仅预览，烘焙需在材质端另选沿棱渐收" if directions else
              "仅预览，烘焙需在材质端另启端头收束", icon="INFO")


def _reflection_feedback(box, obj, bands, view):
    """Selection and view can change without a new geometry cache entry."""
    from .. import bake_reflection

    bm = bmesh.from_edit_mesh(obj.data)
    selected = []
    for band in bands:
        edge = bm.edges[band["edge"]]
        if edge.select and not edge.hide and not any(v.hide for v in edge.verts):
            selected.append(band)
    if not selected:
        box.label(text="请在当前预览槽中选择已指定宽度的边")
        return
    box.label(text="棱中点 · 半带宽 · 指向光源的世界方向 XYZ")
    box.label(text="仅估算镜面方向，未计算遮挡或贴图过滤")
    if len(selected) > 6:
        box.label(text=f"已选 {len(selected)//2} 条指定边，仅列前三条")
    camera = view.view_matrix.inverted() if view else None
    for band in selected[:6]:
        edge, face = band["edge"], band["face"]
        box.label(text=f"边 {edge} · 面 {face} · {band['width'] * 1000:.5g} mm")
        try:
            sample = bake_reflection.samples(obj, bands, edge, face)[1]
            if camera is None:
                box.label(text="请在三维视图中查看反射方向")
                continue
            toward_eye = (camera.translation - Vector(sample["point"]) if view.is_perspective
                          else camera.to_3x3().col[2])
            if Vector(sample["face_normal"]).dot(toward_eye) <= 0:
                box.label(text="该面背向视点或侧对视点，请旋转视图")
                continue
            light = bake_reflection.reflection(sample, toward_eye)
            box.label(text="  ".join(f"{value:+.3f}" for value in light))
            if Vector(sample["face_normal"]).dot(Vector(light)) <= 0:
                box.label(text="方向指入面内，请旋转视图")
        except ValueError as exc:
            box.label(text=str(exc), icon="ERROR")


def draw_feedback(box, obj, state):
    if bpy.context.mode != "EDIT_MESH":
        box.label(text="进入编辑模式查看已标记的作用范围")
        return
    try:
        data = footprint(obj, state, redraw=True)
    except _INVALID:
        data = None
    if data is None:
        if obj and bake_edges.BINDING in obj.data:
            box.label(text="无法确认标记，请核对当前物体和标记版本", icon="ERROR")
        elif state.bake_overlay_endpoints:
            box.label(text="请先标记指定边和相接的保持锐利边")
    elif data["error"]:
        box.label(text="作用范围不可用，红色标出相关边", icon="ERROR")
        for part in data["error"].split(" · "):
            box.label(text=part)
        if state.bake_overlay_reflections and not state.bake_overlay_extended:
            box.label(text="斜棱或盒角请开启「凸棱与盒角」")
    elif state.bake_overlay_slot >= 0 and not data["count"]:
        box.label(text=f"槽 {state.bake_overlay_slot} 没有指定边，保护线仍全部显示")
    elif not data["count"] and state.bake_overlay_endpoints:
        box.label(text="没有指定边，无法预览端头收束")
    elif data["count"]:
        if "reflection_bands" in data:
            space = bpy.context.space_data
            view = bpy.context.region_data or getattr(space, "region_3d", None)
            _reflection_feedback(box, obj, data["reflection_bands"], view)
        focus = state.bake_overlay_slot
        rows = [row for row in data["slots"] if focus < 0 or row["slot"] == focus]
        for row in rows[:6]:
            count = len(row["held_endpoints"])
            box.label(text=f"槽 {row['slot']} · {len(row['edges'])} 条指定边 · {count} 个保护端点")
        if data.get("sampling_error"):
            box.label(text=data["sampling_error"], icon="ERROR")
        if "narrow" in data:
            box.label(text="黄边框表示缩图后单侧不足 1 px")
            if "endpoint_ranges" in data:
                _endpoint_feedback(box, data, state.bake_overlay_directions)
            else:
                box.label(text="粉色短段标出与保持锐利边的接点")
            if "guard_ranges" in data:
                affected = {s["edge"] for s in data["guard_ranges"]}
                box.label(text="蓝色外框标出可能受保护的指定边区段")
                if affected:
                    box.label(text=f"{len(affected)} 条指定边与保持锐利范围有冲突风险", icon="ERROR")
                    first = data["guard_ranges"][0]
                    box.label(text=f"先查槽 {first['slot']} · 边 {first['edge']} 面 {first['face']}")
                else:
                    box.label(text="未发现与保持锐利范围重合的区段")
                box.label(text="仅作几何预估，以材质端实际重烘为准", icon="INFO")
            else:
                box.label(text="仅估算几何宽度，请在材质端复核实际过滤", icon="INFO")
                if data.get("guard_error"):
                    box.label(text=data["guard_error"], icon="ERROR")
        for item in data.get("sampling", [])[:6]:
            box.label(text=f"槽 {item['slot']} 最窄{_texels(item['min_width_texels'])} px · "
                           f"边 {item['edge']} 面 {item['face']}")
            if item["subtexel_edges"]:
                box.label(text=f"该槽有 {item['subtexel_edges']} 条边单侧不足 1 px", icon="ERROR")
            if "filtered_width_texels" in item:
                n = len(item["filtered_subtexel_edges"])
                box.label(text=f"缩图最窄{_texels(item['filtered_width_texels'])} px · "
                               f"{n} 条单侧不足 1 px", icon="ERROR" if n else "INFO")
        if len(rows) > 6:
            box.label(text=f"共 {len(rows)} 个倒角槽，输入槽号单独查看")
        low, high = data["width_mm"]
        span = f"{low:.7g}" if low == high else f"{low:.7g} – {high:.7g}"
        box.label(text=f"已指定 {data['count']} 条，青色带每侧 {span} mm")
        if "turn_deg" in data:
            low, high = data["turn_deg"]
            span = f"{low:.4g}°" if abs(high-low) < 1e-5 else f"{low:.4g}° – {high:.4g}°"
            box.label(text=f"外法线转角 {span}，连接 {data['corner_count']} 个盒角")
            box.label(text="绿色接点连续，未收束的自由端在一个宽度内减弱"
                      if data.get("endpoint_ranges") else "绿色接点连续，未连接端在一个宽度内减弱")
        elif not data.get("endpoint_ranges"):
            box.label(text="两端各一个宽度内逐渐减弱")
    if data and data.get("filter_error"):
        box.label(text=data["filter_error"], icon="ERROR")
    if data and data.get("endpoint_error"):
        box.label(text=data["endpoint_error"], icon="ERROR")


def draw():
    context = bpy.context
    state = settings.get_settings(context)
    obj = context.edit_object
    if (not state or state.tool != settings.BAKE_EDGE or not state.bake_overlay or
            context.mode != "EDIT_MESH" or not obj or obj != (state.target_object or context.active_object)
            or not context.space_data.overlay.show_overlays or len(context.objects_in_mode)!=1):
        return
    try:
        lines = segments(obj, state, redraw=True)
        data = footprint(obj, state, redraw=True)
    except _INVALID:
        # An obsolete preview can outlive an undo or topology edit. The write
        # path always checks the signed preview again, irrespective of display.
        return
    if not any(lines.values()) and not (data and (data["conflicts"] or data["pos"])):
        return
    import gpu
    from gpu_extras.batch import batch_for_shader
    shader = gpu.shader.from_builtin("POLYLINE_UNIFORM_COLOR")
    previous = gpu.state.depth_test_get()
    mask, blend = gpu.state.depth_mask_get(), gpu.state.blend_get()
    try:
        gpu.state.depth_test_set("LESS_EQUAL")
        gpu.state.depth_mask_set(False)
        gpu.state.blend_set("ALPHA")
        if data and data["pos"]:
            fill = gpu.shader.from_builtin("SMOOTH_COLOR")
            fill.bind()
            batch_for_shader(fill, "TRIS", {"pos": data["pos"], "color": data["color"]}).draw(fill)
        shader.bind()
        shader.uniform_float("viewportSize",gpu.state.viewport_get()[2:])
        if data and data["conflicts"]:
            shader.uniform_float("lineWidth", 7.)
            shader.uniform_float("color", (1., .015, .03, 1.))
            batch_for_shader(shader, "LINES", {"pos": data["conflicts"]}).draw(shader)
        # Draw under the existing mark/lock styles so those remain legible.
        if data and data.get("guard_lines"):
            shader.uniform_float("lineWidth", 17.)
            shader.uniform_float("color", (.025, .23, 1., 1.))
            batch_for_shader(shader, "LINES", {"pos": data["guard_lines"]}).draw(shader)
        # Replace fixed-width contact hints with actual intervals. Leave the
        # blue outer border, yellow inner border and the mark itself visible.
        if data and "endpoint_ranges" in data:
            shader.uniform_float("lineWidth", 13.)
            for key, color in (("stop_lines", (1., 1., 1., 1.)), ("ramp_lines", (.05, 1., .08, 1.))):
                if data[key]:
                    shader.uniform_float("color", color)
                    batch_for_shader(shader, "LINES", {"pos": data[key]}).draw(shader)
        if data and data.get("narrow"):
            shader.uniform_float("lineWidth", 8.)
            shader.uniform_float("color", (1., .83, .01, 1.))
            batch_for_shader(shader, "LINES", {"pos": data["narrow"]}).draw(shader)
        if data and "endpoint_ranges" not in data and data.get("contacts"):
            shader.uniform_float("lineWidth", 11.)
            shader.uniform_float("color", (1., .06, .48, 1.))
            batch_for_shader(shader, "LINES", {"pos": data["contacts"]}).draw(shader)
        shader.uniform_float("lineWidth",3.)
        for key,points in lines.items():
            if points:
                shader.uniform_float("color",STYLES[key][0])
                batch_for_shader(shader,"LINES",{"pos":points}).draw(shader)
        if data and data.get("ramp_lines") and state.bake_overlay_directions:
            arrows = _direction_lines(data["ramp_lines"], context.region_data.perspective_matrix,
                                      gpu.state.viewport_get()[2:])
            if arrows:
                batch = batch_for_shader(shader, "LINES", {"pos": arrows})
                for width, color in ((5., (.025, .01, .05, 1.)), (2.5, (1., .025, .96, 1.))):
                    shader.uniform_float("lineWidth", width)
                    shader.uniform_float("color", color)
                    batch.draw(shader)
    finally:
        gpu.state.blend_set(blend)
        gpu.state.depth_mask_set(mask)
        gpu.state.depth_test_set(previous)


def register():
    global _handle
    if _handle is None and not bpy.app.background:
        _handle = bpy.types.SpaceView3D.draw_handler_add(draw, (), "WINDOW","POST_VIEW")
    for handlers in _HANDLERS:
        if _invalidate not in handlers:
            handlers.append(_invalidate)


def unregister():
    global _handle
    _invalidate()
    for handlers in _HANDLERS:
        if _invalidate in handlers:
            handlers.remove(_invalidate)
    if _handle is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_handle,"WINDOW")
        _handle = None
