"""Sidebar operators backed exclusively by the parent package's core API."""

import json
import re
import traceback
from array import array

import bmesh
import bpy

from . import settings as state
from ..selector_spec import DOMAINS, LOOP_KINDS, SELECT_MODES, TYPE_DOMAIN


_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_INDEX_SPLIT = re.compile(r"[\s,;]+")


def _core():
    try:
        from .. import core
    except Exception as exc:
        raise RuntimeError("无法在运行时导入父级 core：{}".format(exc)) from exc
    for name in ("preview", "execute", "select_region"):
        if not callable(getattr(core, name, None)):
            raise RuntimeError("父级 core 缺少 {}() 接口。".format(name))
    return core


def _settings(context):
    return state.get_settings(context)


def _redraw(context):
    state._tag_redraw(context)


def _set_status(settings, message, kind="INFO"):
    state.set_status(settings, message, kind)


def _view_layer_object(context, obj):
    view_layer = getattr(context, "view_layer", None)
    if view_layer is None or obj is None:
        return None
    try:
        return view_layer.objects.get(obj.name)
    except Exception:
        return None


def _target_object(context, settings):
    """Resolve the pinned target or the active mesh without switching modes."""
    obj = getattr(settings, "target_object", None) if settings is not None else None
    if obj is None:
        obj = getattr(context, "active_object", None)
    if obj is None:
        raise ValueError("请选择一个网格对象，或把目标网格固定到面板。")
    if getattr(obj, "type", None) != "MESH":
        raise ValueError("目标对象不是网格：{}".format(getattr(obj, "name", "?")))
    if _view_layer_object(context, obj) is None:
        raise ValueError("目标网格不在当前视图层：{}".format(obj.name))
    if (getattr(obj, "library", None) is not None
            or getattr(obj.data, "library", None) is not None
            or getattr(obj, "override_library", None) is not None
            or getattr(obj.data, "override_library", None) is not None):
        raise ValueError("目标网格来自链接库，不能在当前文件中编辑。")
    try:
        if obj.hide_viewport or obj.hide_get() or not obj.visible_get():
            raise ValueError("目标网格在视图中不可见，请先取消隐藏。")
    except ValueError:
        raise
    except Exception:
        pass
    if getattr(obj, "hide_select", False):
        raise ValueError("目标网格禁止选择，请先解除对象的可选状态。")
    return obj


def _poll_target(context):
    try:
        settings = _settings(context)
        if settings is None:
            return False
        _target_object(context, settings)
        return True
    except Exception:
        return False


def _capture_object_context(context):
    view_layer = context.view_layer
    active = view_layer.objects.active
    selected = []
    for obj in getattr(context, "selected_objects", ()):
        try:
            if _view_layer_object(context, obj) is not None:
                selected.append(obj.name)
        except Exception:
            continue
    return {
        "active": active.name if active is not None else None,
        "selected": selected,
    }


def _store_object_context(settings, context, target):
    if settings is None or target is None:
        return
    if getattr(target, "mode", "OBJECT") != "EDIT":
        settings.object_context = json.dumps(
            _capture_object_context(context), ensure_ascii=False, sort_keys=True
        )


def _restore_object_context(settings, context, target):
    if settings is None:
        return
    raw = settings.object_context
    settings.object_context = ""
    if not raw:
        return
    try:
        payload = json.loads(raw)
    except Exception:
        return
    if not isinstance(payload, dict):
        return
    view_layer = context.view_layer
    for obj in list(getattr(context, "selected_objects", ())):
        try:
            obj.select_set(False)
        except Exception:
            continue
    selected_names = payload.get("selected")
    selected_names = selected_names if isinstance(selected_names, list) else []
    restored = False
    for name in selected_names:
        obj = view_layer.objects.get(name) if isinstance(name, str) else None
        if obj is None:
            continue
        try:
            obj.select_set(True)
            restored = True
        except Exception:
            continue
    active_name = payload.get("active")
    active = view_layer.objects.get(active_name) if isinstance(active_name, str) else None
    if active is not None:
        try:
            view_layer.objects.active = active
        except Exception:
            pass
    elif target is not None and _view_layer_object(context, target) is not None:
        view_layer.objects.active = target
    if not restored and target is not None and _view_layer_object(context, target) is not None:
        try:
            target.select_set(True)
        except Exception:
            pass


def _ensure_edit_target(context, target):
    """Make ``target`` the only object in Edit Mode; return whether we entered."""
    context_mode = getattr(context, "mode", "OBJECT")
    if context_mode not in ("OBJECT", "EDIT_MESH"):
        raise ValueError("请先回到对象模式，再进入目标网格的 Edit。")
    view_layer = context.view_layer
    edit_objects = [obj for obj in view_layer.objects if getattr(obj, "mode", None) == "EDIT"]
    if target.mode == "EDIT" and len(edit_objects) == 1 and edit_objects[0] == target:
        if view_layer.objects.active != target:
            view_layer.objects.active = target
        return False

    if edit_objects:
        if target.mode == "EDIT":
            raise ValueError("只支持单对象编辑；请先结束多对象 Edit 后再执行。")
        raise ValueError("请先结束其他对象的编辑模式，再切换到目标网格。")

    for obj in list(getattr(context, "selected_objects", ())):
        try:
            obj.select_set(False)
        except Exception:
            continue
    try:
        target.select_set(True)
    except Exception as exc:
        raise RuntimeError("无法选中目标网格：{}".format(exc)) from exc
    view_layer.objects.active = target
    bpy.ops.object.mode_set(mode="EDIT")
    if target.mode != "EDIT":
        raise RuntimeError("无法进入目标网格的编辑模式。")
    return True


def _active_element(obj, element_type):
    bm = bmesh.from_edit_mesh(obj.data)
    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    bm.verts.index_update()
    bm.edges.index_update()
    bm.faces.index_update()
    history = getattr(bm, "select_history", None)
    active = getattr(history, "active", None) if history is not None else None
    if isinstance(active, element_type) and active.is_valid and active.select and not active.hide:
        return active.index
    sequence = bm.edges if element_type is bmesh.types.BMEdge else bm.faces
    selected = [element for element in sequence if element.select and not element.hide]
    if len(selected) == 1:
        return selected[0].index
    return None


def _parse_int_token(token):
    token = token.strip()
    if not token:
        raise ValueError("索引不能为空。")
    try:
        value = int(token, 10)
    except (TypeError, ValueError):
        raise ValueError("索引必须是整数：{!r}".format(token)) from None
    if value < 0:
        raise ValueError("索引不能为负数：{}".format(value))
    return value


def _parse_edge_seed(text, label):
    text = (text or "").strip()
    if not text:
        return None
    if text.startswith("["):
        try:
            value = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError("{} JSON 无效：{}".format(label, exc.msg)) from None
        if not isinstance(value, list) or len(value) != 2:
            raise ValueError("{} JSON 必须是两个端点索引的数组。".format(label))
        return [_parse_int_token(str(item)) for item in value]
    parts = [part for part in re.split(r"[\s,;]+", text) if part]
    if len(parts) == 1:
        return _parse_int_token(parts[0])
    if len(parts) == 2:
        return [_parse_int_token(parts[0]), _parse_int_token(parts[1])]
    raise ValueError("{}必须是边索引或两个端点索引。".format(label))


def _parse_indices(text):
    text = (text or "").strip()
    if not text:
        raise ValueError("请填写显式索引，例如 3,0,1 或 0-5；顺序会保留给 ACTIVE 操作。")
    values = []
    if text.startswith("["):
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError("索引 JSON 无效：第 {} 行第 {} 列：{}".format(
                exc.lineno, exc.colno, exc.msg
            )) from None
        if not isinstance(raw, list):
            raise ValueError("索引 JSON 必须是数组。")
        for item in raw:
            if type(item) is not int:
                raise ValueError("索引 JSON 只能包含整数。")
            if item < 0:
                raise ValueError("索引不能为负数：{}".format(item))
            values.append(item)
    else:
        for token in _INDEX_SPLIT.split(text):
            if not token:
                continue
            if "-" in token:
                start_text, end_text = token.split("-", 1)
                start = _parse_int_token(start_text)
                end = _parse_int_token(end_text)
                if end < start:
                    raise ValueError("索引区间终点小于起点：{}".format(token))
                if end - start > 1000000:
                    raise ValueError("索引区间过大：{}".format(token))
                values.extend(range(start, end + 1))
            else:
                values.append(_parse_int_token(token))
    if not values:
        raise ValueError("显式索引列表为空。")
    result = []
    seen = set()
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def _current_domain(context, settings):
    domain = getattr(settings, "current_domain", "AUTO")
    if domain in state.DOMAINS:
        return domain
    try:
        select_mode = context.tool_settings.mesh_select_mode
    except Exception:
        select_mode = (True, False, False)
    domains = [name for name, enabled in zip(state.DOMAINS, select_mode) if enabled]
    if len(domains) != 1:
        raise ValueError("请选择一个编辑域（顶点、边或面），或在面板明确指定域。")
    return domains[0]


def _build_selector(context, settings, obj, source=None):
    source = source or getattr(settings, "selector_source", "current")
    if source == "current":
        return {"kind": "current", "domain": _current_domain(context, settings)}
    if source == "indices":
        return {
            "kind": "indices",
            "domain": getattr(settings, "indices_domain", "EDGE"),
            "indices": _parse_indices(settings.explicit_indices),
        }
    if source == "box":
        return {"kind": "box", "domain": settings.box_domain, "space": settings.box_space,
                "minimum": list(settings.box_minimum), "maximum": list(settings.box_maximum)}
    if source in ("edge_loop", "edge_ring", "vertex_loop"):
        seed = _parse_edge_seed(settings.seed_edge, "种子边")
        if seed is None:
            active = _active_element(obj, bmesh.types.BMEdge)
            if active is None:
                raise ValueError(
                    "没有活动边：请在 Edit 模式点选一条边，或在面板填写种子边索引。"
                )
            seed = active
        selector = {"kind": source, "seed_edge": seed}
    elif source == "face_loop":
        direction = _parse_edge_seed(settings.direction_edge, "方向边")
        if direction is None:
            raise ValueError("面循环必须填写显式方向边索引。")
        seed_face = int(getattr(settings, "seed_face", -1))
        if seed_face < 0:
            seed_face = _active_element(obj, bmesh.types.BMFace)
            if seed_face is None:
                raise ValueError(
                    "没有活动面：请在 Edit 模式点选一个四边面，或填写种子面索引。"
                )
        selector = {"kind": source, "seed_face": seed_face, "direction_edge": direction}
    else:
        raise ValueError("未知选区来源：{!r}".format(source))
    if getattr(settings, "sample_path", False):
        if settings.sample_start < 0:
            raise ValueError("请填写取样起点索引，或在目标域点选起点与相邻下一站后读取。")
        sampling = {"start": settings.sample_start, "step": settings.sample_step, "phase": settings.sample_phase}
        if settings.sample_toward >= 0:
            sampling["toward"] = settings.sample_toward
        if settings.sample_limit:
            sampling["limit"] = settings.sample_limit
        selector["sampling"] = sampling
    return selector


def _validate_resolved(resolved):
    if not state.valid_resolved(resolved):
        raise RuntimeError("core 返回的选区缺少合法的 domain/indices/topology_sha256。")
    indices = list(resolved["indices"])
    if len(set(indices)) != len(indices):
        raise RuntimeError("core 返回的选区索引有重复。")
    if not _HEX64.match(resolved["topology_sha256"]):
        raise RuntimeError("core 返回的 topology_sha256 不是小写 SHA-256。")
    result = {
        "domain": resolved["domain"],
        "indices": indices,
        "topology_sha256": resolved["topology_sha256"],
    }
    if "selection_history" in resolved:
        result["selection_history"] = list(resolved["selection_history"])
    for key in ("region_sha256", "slide_rails_sha256"):
        if key in resolved:
            result[key] = resolved[key]
    if "sampling" in resolved:
        result["sampling"] = resolved["sampling"]
    return result


def _preview_then_select(context, core, obj, selector):
    preview = core.preview(obj, selector)
    resolved = _validate_resolved(preview)
    selected = core.select_region(obj, selector)
    resolved = _validate_resolved(selected)
    if obj.mode != "EDIT":
        _ensure_edit_target(context, obj)
    return resolved


def _object_identity(obj):
    return {
        "object_name": getattr(obj, "name", ""),
        "object_uid": int(getattr(obj, "session_uid", 0) or 0),
        "mesh_name": getattr(obj.data, "name", ""),
        "mesh_uid": int(getattr(obj.data, "session_uid", 0) or 0),
    }


def _bake_preview(settings, core, obj, resolved, *, info=None):
    """Freeze the actual mark version and signed protected regions before selecting."""
    from .. import bake_edges
    if resolved["domain"] != "EDGE" or not resolved["indices"]:
        raise ValueError("请先选出需要标记的边。")
    if settings.use_protect:
        raise ValueError("顶点组不保护边属性，请关闭顶点组保护并指定保护边或保护面。")
    if settings.repeat != 1 or settings.allow_expansion:
        raise ValueError("倒角标记只允许单次执行，请关闭扩大选区并将重复次数设为 1。")
    params = state.collect_params(settings, state.BAKE_EDGE)
    if params["mode"] == "SET" and not params["width_mm"] > 0:
        raise ValueError("指定宽度必须大于零毫米。")
    if info is None:
        info = bake_edges.summary(obj)
    if not info["created"] and params["mode"] == "CLEAR":
        raise ValueError("当前网格没有可清除的倒角标记。")
    if bool(params["create"]) == bool(info["created"]):
        raise ValueError("已有标记层，请取消首次创建。" if info["created"] else "尚无标记层，请勾选首次创建。")
    protections, blocked = [], set()
    for domain, text in (("EDGE", settings.bake_protect_edges), ("FACE", settings.bake_protect_faces)):
        if not text.strip():
            continue
        lock = core.preview(obj, {"kind": "indices", "domain": domain, "indices": _parse_indices(text)})
        protections.append(state.explicit_selector(lock))
        if domain == "EDGE":
            blocked.update(lock["indices"])
        else:
            bm = bmesh.from_edit_mesh(obj.data)
            blocked.update(e.index for i in lock["indices"] for e in bm.faces[i].edges)
    conflicts = sorted(blocked.intersection(resolved["indices"]))
    if conflicts:
        raise ValueError("选区包含受保护的边 {}，请调整范围。".format(state.format_indices(conflicts)))
    current, changes = bake_edges.selection_summary(obj, resolved, info, params=params)
    return {"mark_sha256": info["mark_sha256"], "set_count": info["set_count"],
            "hold_count": info["hold_count"], "protect": protections, "protected_count": len(blocked),
            "selection": current, "changes": changes}


def _store_preview_for_object(settings, resolved, source, obj, bake_preview=None):
    identity = _object_identity(obj)
    return state.store_preview(
        settings,
        resolved,
        source=source,
        object_name=identity["object_name"],
        object_uid=identity["object_uid"],
        mesh_name=identity["mesh_name"],
        mesh_uid=identity["mesh_uid"],
        bake_preview=bake_preview,
    )


def _preview_identity_matches(settings, obj):
    cached_object_uid = int(getattr(settings, "preview_object_uid", 0) or 0)
    cached_mesh_uid = int(getattr(settings, "preview_mesh_uid", 0) or 0)
    current_object_uid = int(getattr(obj, "session_uid", 0) or 0)
    current_mesh_uid = int(getattr(obj.data, "session_uid", 0) or 0)
    if cached_object_uid:
        if cached_object_uid != current_object_uid:
            return False
    elif settings.preview_object_name != getattr(obj, "name", ""):
        return False
    if cached_mesh_uid:
        if cached_mesh_uid != current_mesh_uid:
            return False
    elif settings.preview_mesh_name != getattr(obj.data, "name", ""):
        return False
    return True


def _locked_selection(context, core, obj, settings):
    """Reuse a displayed preview exactly, or preview once when none exists.

    A stale cache is never re-resolved and executed in the same click: that
    could silently change a loop.  The cache is cleared and the operator is
    cancelled so the user can inspect the new range first.
    """
    had_preview = bool(getattr(settings, "preview_json", ""))
    cached = state.cached_preview(settings)
    if had_preview and cached is None:
        state.invalidate_preview(settings, None, require_preview=True)
        raise ValueError("选区预览缓存无效，已取消执行；请重新预览选区。")
    if settings.tool == state.BAKE_EDGE and not (cached and isinstance(cached.get("bake_preview"), dict)):
        state.invalidate_preview(settings, require_preview=True)
        raise ValueError("写入倒角标记之前，请先预览并高亮选区。")
    # Reject drift before entering Edit Mode or refreshing the selected region.
    if cached is not None and "region_sha256" in cached and (
            not cached.get("execution_sha256")
            or cached["execution_sha256"] != state.execution_sha256(settings)):
        state.invalidate_preview(settings, None, require_preview=True)
        raise ValueError("预览未绑定当前工具、参数或执行设置，请重新预览。")
    _store_object_context(settings, context, obj)
    _ensure_edit_target(context, obj)
    if cached is not None:
        if not _preview_identity_matches(settings, obj):
            state.invalidate_preview(settings, None, require_preview=True)
            raise ValueError(
                "面板预览绑定的目标对象/网格已变化，已取消执行；请重新预览选区。"
            )
        try:
            explicit = core.selection.operation_selector(settings.tool, state.explicit_selector(cached))
            source = json.loads(settings.preview_source or "{}")
            if not isinstance(source, dict):
                raise ValueError("选区来源缓存损坏")
            if "region_sha256" not in cached:
                raise ValueError("旧预览没有记录点位，请在当前工程重新预览。")
            recheck_source = source.get("kind") in {"box", "vertex_group", "current"} or "sampling" in source
            _validate_resolved(core.preview(obj, explicit))
            core.selection.require_displayed_selection(obj, cached)
            if recheck_source:
                fresh = _validate_resolved(core.preview(obj, source))
                if core.selection.operation_selector(settings.tool, state.explicit_selector(fresh)) != explicit:
                    raise ValueError("实际选区、顶点组、坐标范围或路径取样已变化")
            if settings.tool == state.BAKE_EDGE:
                if _bake_preview(settings, core, obj, cached) != cached["bake_preview"]:
                    raise ValueError("倒角标记或保护范围已变化。")
                # Never re-sign a stale preview or replay a different selection.
                return explicit, cached
        except Exception as exc:
            state.invalidate_preview(settings, None, require_preview=True)
            raise ValueError(
                "选区预览已过期。请核对网格、手调点位和物体位置后重新预览。{}".format(exc)
            ) from exc
        try:
            applied = _validate_resolved(core.select_region(obj, explicit))
            if obj.mode != "EDIT":
                _ensure_edit_target(context, obj)
        except Exception as exc:
            state.invalidate_preview(settings, None, require_preview=True)
            raise ValueError(
                "无法恢复已预览的选区，已取消执行；请重新预览选区。"
            ) from exc
        checked = _store_preview_for_object(settings, applied, source if recheck_source else explicit, obj)
        if not _preview_identity_matches(settings, obj):
            state.invalidate_preview(settings, None, require_preview=True)
            raise ValueError(
                "选区预览的目标已变化，已取消执行；请重新预览选区。"
            )
        return state.explicit_selector(checked), checked

    selector = _build_selector(context, settings, obj)
    resolved = _preview_then_select(context, core, obj, selector)
    checked = _store_preview_for_object(settings, resolved, selector, obj)
    if not _preview_identity_matches(settings, obj):
        state.invalidate_preview(settings, None, require_preview=True)
        raise ValueError("目标身份在预览期间发生变化，已取消执行；请重新预览选区。")
    return state.explicit_selector(checked), checked


def _snapshot_mesh(obj):
    if obj.mode == "EDIT":
        bm = bmesh.from_edit_mesh(obj.data)
    else:
        bm = bmesh.new()
        bm.from_mesh(obj.data)
    try:
        return bm.copy()
    finally:
        if obj.mode != "EDIT":
            bm.free()


def _free_snapshot(snapshot):
    if snapshot is not None:
        try:
            snapshot.free()
        except Exception:
            pass


def _restore_snapshot(obj, snapshot):
    """Restore a BMesh snapshot and return (ok, error_message)."""
    error = ""
    try:
        if obj.mode == "EDIT":
            temporary = bpy.data.meshes.new("HSW_rollback")
            try:
                snapshot.to_mesh(temporary)
                bm = bmesh.from_edit_mesh(obj.data)
                bm.clear()
                bm.from_mesh(temporary)
                bmesh.update_edit_mesh(
                    obj.data, loop_triangles=False, destructive=True
                )
            finally:
                try:
                    bpy.data.meshes.remove(temporary)
                except Exception:
                    pass
        else:
            snapshot.to_mesh(obj.data)
            obj.data.update()
        return True, ""
    except Exception as exc:
        traceback.print_exc()
        error = "{}: {}".format(type(exc).__name__, exc)
        return False, error
    finally:
        _free_snapshot(snapshot)


def _result_error(result):
    if not isinstance(result, dict):
        return None
    if result.get("ok") is False or result.get("success") is False:
        error = result.get("error") or result.get("message")
        return _text_error(error) or "core.execute 报告失败。"
    error = result.get("error")
    if error not in (None, "", False):
        return _text_error(error)
    return None


def _text_error(value):
    if isinstance(value, dict):
        try:
            return json.dumps(value, ensure_ascii=False, default=str)
        except Exception:
            return str(value)
    return str(value) if value not in (None, "", False) else ""


def _result_message(result, fallback):
    if isinstance(result, dict) and result.get("passes"):
        last = result["passes"][-1]
        if last.get("clear_diameters_local"):
            sizes = last["clear_diameters_local"]
            return f"孔心基准 {last['center_mode']}，成孔净通径 {min(sizes):.6g} 至 {max(sizes):.6g}（局部单位）。"
        if "source_vertex_pairs" in last:
            pairs = last["source_vertex_pairs"]
            if pairs:
                sample = "，".join(f"{a}→{b}" for a, b in pairs[:8])
                return f"桥接已验证 {len(pairs)} 对原边界顶点。配对 {sample}。"
            return "桥接完成；该输入的角点配对需从新边流复查。"
        if "unmatched_indices" in last and "ambiguous_indices" in last:
            return (f"对称匹配 {last['matched_vertices']} 点，未配对 {len(last['unmatched_indices'])} 点，"
                    f"对应不唯一 {len(last['ambiguous_indices'])} 点。")
        if "source_faces" in last and "factor" in last:
            return f"定向环切经过 {len(last['source_faces'])} 面，滑动比例 {last['factor']:.4g}。"
    if isinstance(result, dict) and result.get("tool") == "form.recess" and result.get("passes"):
        last = result["passes"][-1]
        if all(key in last for key in ("requested_depth", "measured_depth_min", "measured_depth_max")):
            return ("沉台末次请求深度 {requested_depth:.6g}，内盘实测 "
                    "{measured_depth_min:.6g} 至 {measured_depth_max:.6g}（局部单位）。").format(**last)
    for key in ("message", "summary", "detail"):
        value = result.get(key) if isinstance(result, dict) else None
        if isinstance(value, str) and value.strip():
            return value.strip()
    return fallback


def _result_warning(result):
    if isinstance(result, dict) and result.get("tool") == "vertex.connect":
        count = sum(row.get("wire_edges_across_faces", 0) for row in result.get("passes", []))
        if count:
            return f"已在已有面上建了 {count} 条独立边，原面完整。切开原面可用 J 或 K。"
    for key in ("warning", "warnings"):
        value = result.get(key) if isinstance(result, dict) else None
        if value not in (None, "", False, [], {}):
            return _text_error(value)
    return ""


def _result_text(result):
    try:
        text = json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True, default=str)
    except Exception:
        text = repr(result)
    if len(text) > 12000:
        text = text[:12000] + "\n…（结果已截断）"
    return text


def _selection_phrase(resolved):
    domain = state.DOMAIN_LABELS.get(resolved["domain"], resolved["domain"])
    return "{} 个{}元素".format(len(resolved["indices"]), domain)


def _report_error(operator, settings, context, message):
    _set_status(settings, message, "ERROR")
    _redraw(context)
    operator.report({"ERROR"}, message)


class HSW_OT_use_active_object(bpy.types.Operator):
    bl_idname = "hard_surface.use_active_object"
    bl_label = "使用活动网格"
    bl_description = "把当前活动网格固定为面板目标"
    bl_options = {"REGISTER"}

    @classmethod
    def poll(cls, context):
        obj = getattr(context, "active_object", None)
        return obj is not None and getattr(obj, "type", None) == "MESH"

    def execute(self, context):
        settings = _settings(context)
        if settings is None:
            self.report({"ERROR"}, "面板状态未初始化。")
            return {"CANCELLED"}
        obj = context.active_object
        settings.target_object = obj
        _set_status(settings, "目标网格已固定为 {}".format(obj.name), "SUCCESS")
        _redraw(context)
        return {"FINISHED"}


class HSW_OT_choose_tool(bpy.types.Operator):
    bl_idname = "hard_surface.choose_tool"
    bl_label = "选择工具"
    bl_description = "把工具下拉菜单的选择写入面板状态"
    bl_options = {"REGISTER"}

    tool_id: bpy.props.StringProperty()

    @classmethod
    def poll(cls, context):
        return _settings(context) is not None

    def execute(self, context):
        settings = _settings(context)
        if settings is None:
            self.report({"ERROR"}, "面板状态未初始化。")
            return {"CANCELLED"}
        descriptor = state.descriptor(self.tool_id)
        if descriptor is None:
            _report_error(
                self, settings, context,
                "工具不存在：{}".format(self.tool_id or "<empty>"),
            )
            return {"CANCELLED"}
        settings.tool = self.tool_id
        _redraw(context)
        return {"FINISHED"}


class HSW_OT_enter_edit(bpy.types.Operator):
    bl_idname = "hard_surface.enter_edit"
    bl_label = "进入编辑模式"
    bl_description = "选中目标网格并进入单对象 Edit Mode"
    bl_options = {"REGISTER"}

    @classmethod
    def poll(cls, context):
        return _poll_target(context)

    def execute(self, context):
        settings = _settings(context)
        if settings is None:
            self.report({"ERROR"}, "面板状态未初始化。")
            return {"CANCELLED"}
        try:
            target = _target_object(context, settings)
            _store_object_context(settings, context, target)
            _ensure_edit_target(context, target)
            _set_status(
                settings,
                "已进入 {} 的编辑模式。".format(target.name),
                "SUCCESS",
            )
            _redraw(context)
            return {"FINISHED"}
        except (ValueError, RuntimeError) as exc:
            _report_error(self, settings, context, "进入编辑模式失败：{}".format(exc))
            return {"CANCELLED"}
        except Exception as exc:
            traceback.print_exc()
            _report_error(
                self, settings, context,
                "进入编辑模式失败：{}: {}".format(type(exc).__name__, exc),
            )
            return {"CANCELLED"}


class HSW_OT_exit_edit(bpy.types.Operator):
    bl_idname = "hard_surface.exit_edit"
    bl_label = "返回对象模式"
    bl_description = "退出编辑模式，并恢复进入前记住的对象选择"
    bl_options = {"REGISTER"}

    @classmethod
    def poll(cls, context):
        try:
            settings = _settings(context)
            target = _target_object(context, settings)
            return target.mode == "EDIT"
        except Exception:
            return False

    def execute(self, context):
        settings = _settings(context)
        if settings is None:
            self.report({"ERROR"}, "面板状态未初始化。")
            return {"CANCELLED"}
        try:
            target = _target_object(context, settings)
            if getattr(context, "mode", "") == "EDIT_MESH":
                active = context.view_layer.objects.active
                if active is not None and active.mode == "EDIT":
                    bpy.ops.object.mode_set(mode="OBJECT")
            if target.mode == "EDIT":
                context.view_layer.objects.active = target
                bpy.ops.object.mode_set(mode="OBJECT")
            _restore_object_context(settings, context, target)
            _set_status(settings, "已返回对象模式。", "SUCCESS")
            _redraw(context)
            return {"FINISHED"}
        except (ValueError, RuntimeError) as exc:
            _report_error(self, settings, context, "返回对象模式失败：{}".format(exc))
            return {"CANCELLED"}
        except Exception as exc:
            traceback.print_exc()
            _report_error(
                self, settings, context,
                "返回对象模式失败：{}: {}".format(type(exc).__name__, exc),
            )
            return {"CANCELLED"}


class HSW_OT_preview_selection(bpy.types.Operator):
    bl_idname = "hard_surface.preview_selection"
    bl_label = "硬表面：预览并高亮选区"
    bl_description = "解析当前选区来源，真实选中并高亮范围"
    bl_options = {"REGISTER", "UNDO"}
    source: bpy.props.StringProperty(options={"HIDDEN", "SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        return _poll_target(context)

    def execute(self, context):
        settings = _settings(context)
        if settings is None:
            self.report({"ERROR"}, "面板状态未初始化。")
            return {"CANCELLED"}
        try:
            core = _core()
            target = _target_object(context, settings)
            if self.source and target != context.active_object:
                raise ValueError("快捷选取要求活动网格与面板目标一致。")
            core.edit_scope.require_owner(target)
            if settings.tool == state.BAKE_EDGE:
                from .. import bake_edges
                bake_edges.require_static(target)
            _store_object_context(settings, context, target)
            _ensure_edit_target(context, target)
            selector = _build_selector(context, settings, target, self.source)
            bake = None
            if settings.tool == state.BAKE_EDGE:
                resolved = _validate_resolved(core.preview(target, selector))
                bake = _bake_preview(settings, core, target, resolved)
                core.selection.apply(target, resolved)
            else:
                resolved = _preview_then_select(context, core, target, selector)
            if self.source and settings.selector_source != self.source:
                settings.selector_source = self.source
            stored = _store_preview_for_object(settings, resolved, selector, target, bake)
            count = len(stored["indices"])
            if count:
                message = "已选出 {}。".format(_selection_phrase(stored))
                if "sampling" in resolved:
                    path = resolved["sampling"]
                    shape = "闭环" if path["closed"] else "开链"
                    message += f" {shape} {path['path_length']} 站，{path['path_start']} → {path['path_end']}。"
                kind = "SUCCESS"
            else:
                guided = settings.tool == "looptools.gstretch" and core.converts_strokes(
                    settings.tool, state.collect_params(settings, settings.tool))
                message = "已确认空选区，执行将从指定描线生成边链。" if guided else "选区为空，请调整选区或提供 GStretch 描线。"
                kind = "SUCCESS" if guided else "WARNING"
            _set_status(settings, message, kind)
            _redraw(context)
            self.report({"INFO" if kind == "SUCCESS" else "WARNING"}, message)
            return {"FINISHED"}
        except (ValueError, RuntimeError) as exc:
            state.invalidate_preview(settings, None, require_preview=True)
            _report_error(self, settings, context, "选区预览失败：{}".format(exc))
            return {"CANCELLED"}
        except Exception as exc:
            traceback.print_exc()
            state.invalidate_preview(settings, None, require_preview=True)
            _report_error(
                self, settings, context,
                "选区预览失败：{}: {}".format(type(exc).__name__, exc),
            )
            return {"CANCELLED"}


class HSW_OT_inspect_bake_triangles(bpy.types.Operator):
    bl_idname = "hard_surface.inspect_bake_triangles"
    bl_label = "硬表面：查看交接三角面"
    bl_description = "只读原网格所有面，列出零面积三角面与面积相差悬殊的四边面。不会修改对角线或 UV"

    @classmethod
    def poll(cls, context):
        settings = _settings(context)
        return (context.mode == "OBJECT" and settings is not None
                and settings.tool == state.BAKE_EDGE and _poll_target(context))

    def execute(self, context):
        from .. import bake_edges
        settings = _settings(context)
        try:
            obj = _target_object(context, settings)
            result = bake_edges.control_triangles(obj)
            if not result["checked"]:
                raise ValueError("未检查原网格，请确认有面并处于物体模式。{}".format(result["reason"]))
            notes = []
            for count, rows, label in (("zero_area_count", "first_zero_area", "零面积三角"),
                                       ("thin_quad_count", "first_thin_quads", "一侧不足万分之一的四边面")):
                if result[count]:
                    faces = list(dict.fromkeys(str(r["face"]) for r in result[rows]))
                    notes.append("{} {} 个，面号 {}{}".format(
                        label, result[count], ",".join(faces), " 等" if result[count] > len(result[rows]) else ""))
            msg = "{} 原网格共 {} 个三角面。".format(obj.name, result["triangles"])
            msg += "。".join(notes) + "。" if notes else "未发现零面积三角或面积悬殊的四边面。"
            msg += "另查修改器结果、UV 和切线。"
            # A diagnostic is valid only for the geometry at the instant of
            # this click. Scene.hsw_settings is persisted in saved .blends.
            self.report({"WARNING" if notes else "INFO"}, msg)
            if notes and not bpy.app.background:
                def draw_notice(menu, _context):
                    for line in notes:
                        menu.layout.label(text=line, icon="ERROR")
                    menu.layout.label(text="只查原网格。另查修改器结果、UV 和切线。")
                context.window_manager.popup_menu(draw_notice, title=obj.name, icon="INFO")
            return {"FINISHED"}
        except (ValueError, RuntimeError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


def _poll_bake_influence_edit(context):
    settings = _settings(context)
    return (context.mode == "EDIT_MESH" and len(context.objects_in_mode) == 1
            and settings is not None and settings.tool == state.BAKE_EDGE
            and _poll_target(context) and _target_object(context, settings) == context.edit_object)


# Keep one explicit baseline outside the saved Scene settings. Loading a file
# or unregistering releases it. Never cache a comparison across user edits.
_revision = None


@bpy.app.handlers.persistent
def _clear_revision(*_args):
    global _revision
    _revision = None


def _revision_for(obj):
    if _revision is None:
        raise ValueError("请先记录返修前状态。")
    owner, mesh, before = _revision
    if (obj.session_uid, obj.data.session_uid) != (owner, mesh):
        raise ValueError(f"对照属于另一个网格（{before.object_name}）。请切回原网格或清除对照。")
    return before


class HSW_OT_bake_revision(bpy.types.Operator):
    bl_idname = "hard_surface.bake_revision"
    bl_label = "倒角返修对照"
    bl_description = "在本次打开的文件中临时对照边标记和点权重。只提示相邻面，不能据此跳过贴图检查"
    action: bpy.props.EnumProperty(items=[("CAPTURE", "记录返修前状态", ""),
                                         ("COMPARE", "查看返修范围", ""),
                                         ("CLEAR", "清除对照", "")], options={"SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        settings = _settings(context)
        return settings is not None and settings.tool == state.BAKE_EDGE

    def execute(self, context):
        global _revision
        from .. import bake_revision
        try:
            if self.action == "CLEAR":
                _clear_revision()
                _redraw(context)
                return {"FINISHED"}
            obj = _target_object(context, _settings(context))
            if self.action == "CAPTURE":
                if _revision is not None:
                    raise ValueError("请先清除已有对照，再记录新状态。")
                _revision = (obj.session_uid, obj.data.session_uid, bake_revision.capture(obj))
                self.report({"INFO"}, f"已临时记录 {obj.name} 的边标记和点权重。")
                _redraw(context)
                return {"FINISHED"}
            result = bake_revision.compare(obj, _revision_for(obj))
            if not result["changed_edges"] and not result["changed_vertices"]:
                self.report({"INFO"}, f"{obj.name} 的边标记和有效点权重没有变化。")
                return {"FINISHED"}
            notes = []
            for label, key in (("变化边", "changed_edges"), ("权重变化点", "changed_vertices"),
                               ("相邻面", "faces"), ("相邻材质槽", "slots")):
                ids = result[key]
                sample = ", ".join(map(str, ids[:10])) + ("…" if len(ids) > 10 else "")
                notes.append(f"{label} {len(ids)} 个  {sample}")
            notes.append("仅列出可能受影响的相邻面，贴图仍需检查。")
            self.report({"INFO"}, obj.name + "  " + "  ".join(notes))
            if not bpy.app.background:
                def draw_notice(menu, _context):
                    for line in notes:
                        menu.layout.label(text=line)
                context.window_manager.popup_menu(draw_notice, title=obj.name, icon="INFO")
            return {"FINISHED"}
        except (ValueError, RuntimeError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class HSW_OT_reselect_bake_revision(bpy.types.Operator):
    bl_idname = "hard_surface.reselect_bake_revision"
    bl_label = "回选倒角返修范围"
    bl_description = "按当前对照重新计算并替换编辑选区。包含隐藏元素时请先取消隐藏"
    bl_options = {"UNDO"}
    domain: bpy.props.EnumProperty(items=[("EDGE", "变化边", ""), ("VERT", "权重变化点", ""),
                                         ("FACE", "相邻面", "")], options={"SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        return _revision is not None and _poll_bake_influence_edit(context)

    def execute(self, context):
        from .. import bake_revision
        try:
            settings = _settings(context)
            obj = _target_object(context, settings)
            result = bake_revision.compare(obj, _revision_for(obj))
            key = {"EDGE": "changed_edges", "VERT": "changed_vertices", "FACE": "faces"}[self.domain]
            if not result[key]:
                raise ValueError("没有可回选的变化项。")
            _core().select_region(obj, dict(kind="indices", domain=self.domain, indices=result[key]))
            settings.selector_source = "current"
            settings.current_domain = self.domain
            state.invalidate_preview(settings, require_preview=True)
            _redraw(context)
            return {"FINISHED"}
        except (ValueError, RuntimeError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


def _slot_scope_lines(result):
    lines = [f"用面 {len(result['faces'])} · 指定边 {len(result['edges'])} · 共享点 {len(result['shared_vertices'])}"]
    if result["other_slots"]:
        slots = ", ".join(map(str, result["other_slots"][:10]))
        lines.append("共享点还连接槽 " + slots + ("…" if len(result["other_slots"]) > 10 else ""))
    if result["unassigned_edges"]:
        lines.append(f"另有 {len(result['unassigned_edges'])} 条归属不明的指定边，未计入本槽。")
    if result["hidden"]:
        lines.append("含隐藏元素，取消隐藏后重新查看才可回选。")
    return lines


def _draw_slot_scope(layout, result, editing):
    from .. import bake_slot_scope
    for line in _slot_scope_lines(result):
        layout.label(text=line)
    if not editing:
        layout.label(text="请在编辑模式下查看并回选。")
    elif not result["hidden"]:
        for domain, label in (("FACE", "本槽用面"), ("EDGE", "本槽指定边"), ("VERT", "跨槽共享点")):
            if result[bake_slot_scope.DOMAINS[domain]]:
                op = layout.operator("hard_surface.reselect_bake_slot_scope", text="回选" + label)
                op.domain, op.expected = domain, result["stamp"]


class HSW_OT_inspect_bake_slot_scope(bpy.types.Operator):
    bl_idname = "hard_surface.inspect_bake_slot_scope"
    bl_label = "查看本槽范围"
    bl_description = "按槽号检查面、归属明确的指定边和跨槽共享点。预览槽为 -1 时查活动槽，编辑模式可回选"

    @classmethod
    def poll(cls, context):
        settings = _settings(context)
        return settings is not None and settings.tool == state.BAKE_EDGE and _poll_target(context)

    def execute(self, context):
        from .. import bake_slot_scope
        settings = _settings(context)
        try:
            obj = _target_object(context, settings)
            result = bake_slot_scope.inspect(obj, settings.bake_overlay_slot)
            title = f"槽 {result['slot']} · {result['material']}"
            self.report({"INFO"}, title + "  " + "  ".join(_slot_scope_lines(result)))
            if not bpy.app.background:
                editing = obj.mode == "EDIT"
                def draw_scope(menu, _context):
                    _draw_slot_scope(menu.layout, result, editing)
                context.window_manager.popup_menu(draw_scope, title=title, icon="INFO")
            return {"FINISHED"}
        except (ValueError, RuntimeError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class HSW_OT_reselect_bake_slot_scope(bpy.types.Operator):
    bl_idname = "hard_surface.reselect_bake_slot_scope"
    bl_label = "回选倒角材质槽范围"
    bl_description = "替换编辑选区，保留现有标记与权重。共享点可使用本槽覆盖单独调节"
    bl_options = {"UNDO"}
    domain: bpy.props.EnumProperty(items=[("FACE", "本槽用面", ""), ("EDGE", "本槽指定边", ""),
                                         ("VERT", "跨槽共享点", "")], options={"SKIP_SAVE"})
    expected: bpy.props.StringProperty(options={"HIDDEN", "SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        return _poll_bake_influence_edit(context)

    def execute(self, context):
        from .. import bake_slot_scope
        settings = _settings(context)
        try:
            obj = _target_object(context, settings)
            bake_slot_scope.reselect(obj, settings.bake_overlay_slot, self.domain, self.expected)
            settings.selector_source = "current"
            settings.current_domain = self.domain
            state.invalidate_preview(settings, require_preview=True)
            _redraw(context)
            return {"FINISHED"}
        except (ValueError, RuntimeError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class HSW_OT_set_bake_slot_mask(bpy.types.Operator):
    bl_idname = "hard_surface.set_bake_slot_mask"
    bl_label = "设置本槽选区覆盖"
    bl_description = "只改变本槽使用的选区权重，清除后沿用当前基础权重。预览槽为 -1 时使用活动槽"
    bl_options = {"UNDO"}
    clear: bpy.props.BoolProperty(name="清除选区覆盖", default=False, options={"SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        return _poll_bake_influence_edit(context)

    def execute(self, context):
        from .. import bake_slot_mask, bake_slot_scope
        settings = _settings(context)
        try:
            obj = _target_object(context, settings)
            index, _ = bake_slot_scope.resolve_slot(obj, settings.bake_overlay_slot)
            weight = None if self.clear else settings.bake_influence
            count = bake_slot_mask.set_selected(obj, index, weight)
            result = "已恢复基础权重" if self.clear else f"已覆盖为 {weight:g}"
            self.report({"INFO"}, f"槽 {index} 的 {count} 个顶点{result}。")
            _redraw(context)
            return {"FINISHED"}
        except (ValueError, RuntimeError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class HSW_OT_inspect_bake_slot_mask(bpy.types.Operator):
    bl_idname = "hard_surface.inspect_bake_slot_mask"
    bl_label = "查看本槽覆盖"
    bl_description = "显示本槽覆盖点数和前十个点的基础值、覆盖值。编辑模式优先显示本槽选区"

    @classmethod
    def poll(cls, context):
        return HSW_OT_inspect_bake_slot_scope.poll(context)

    def execute(self, context):
        from .. import bake_slot_mask
        settings = _settings(context)
        try:
            data = bake_slot_mask.inspect(_target_object(context, settings), settings.bake_overlay_slot)
            title = f"槽 {data['slot']} · {data['material']}"
            notes = [f"本槽共 {data['points']} 点，独立覆盖 {data['overrides']} 点。"]
            if data["examples"]:
                prefix = "本槽选区" if data["selected"] else "覆盖点"
                notes.append(f"{prefix} · 显示前 {len(data['examples'])} 点")
                for point in data["examples"]:
                    value = point["override"]
                    text = "沿用基础" if value is None else f"覆盖 {value:g}"
                    notes.append(f"点 {point['vertex']}   基础 {point['base']:g}   {text}")
            self.report({"INFO"}, title + "  " + "  ".join(notes))
            if not bpy.app.background:
                def draw_notice(menu, _context):
                    for line in notes:
                        menu.layout.label(text=line)
                context.window_manager.popup_menu(draw_notice, title=title, icon="INFO")
            return {"FINISHED"}
        except (ValueError, RuntimeError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class HSW_OT_set_bake_influence(bpy.types.Operator):
    bl_idname = "hard_surface.set_bake_influence"
    bl_label = "设置选区倒角影响权重"
    bl_description = "写入选中顶点和边端点的基础权重，影响沿用它的所有槽。首次创建时其余顶点为 1"
    bl_options = {"UNDO"}
    restore: bpy.props.BoolProperty(name="恢复为 1", default=False, options={"SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        return _poll_bake_influence_edit(context)

    def execute(self, context):
        from .. import bake_layer_mask
        settings = _settings(context)
        try:
            weight = 1.0 if self.restore else settings.bake_influence
            count = bake_layer_mask.set_selected(_target_object(context, settings), weight)
            self.report({"INFO"}, f"已将 {count} 个顶点的倒角影响权重设为 {weight:g}。")
            _redraw(context)
            return {"FINISHED"}
        except (ValueError, RuntimeError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class HSW_OT_remove_bake_influence(bpy.types.Operator):
    bl_idname = "hard_surface.remove_bake_influence"
    bl_label = "移除基础权重层"
    bl_description = "移除整个网格的基础权重，保留各槽覆盖和边标记"
    bl_options = {"UNDO"}
    confirm: bpy.props.BoolProperty(default=False, options={"HIDDEN", "SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        return _poll_bake_influence_edit(context)

    def invoke(self, context, event):
        self.confirm = True
        return context.window_manager.invoke_confirm(
            self, event, title=self.bl_label, confirm_text="移除",
            message=f"将清除“{context.edit_object.name}”所有顶点的基础权重，保留各槽覆盖和边标记。")

    def execute(self, context):
        from .. import bake_layer_mask
        try:
            if not self.confirm:
                raise ValueError("请先确认移除整个网格的倒角权重层。")
            bake_layer_mask.remove(_target_object(context, _settings(context)))
            self.report({"INFO"}, "已移除基础权重层，保留各槽覆盖和边标记。")
            _redraw(context)
            return {"FINISHED"}
        except (ValueError, RuntimeError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class HSW_OT_inspect_bake_influence(bpy.types.Operator):
    bl_idname = "hard_surface.inspect_bake_influence"
    bl_label = "查看倒角影响权重"
    bl_description = "只读全网格基础权重范围和保护点数，未建层时按全 1 计算。各槽覆盖另查"

    @classmethod
    def poll(cls, context):
        settings = _settings(context)
        return settings is not None and settings.tool == state.BAKE_EDGE and _poll_target(context)

    def execute(self, context):
        from .. import bake_layer_mask
        try:
            obj = _target_object(context, _settings(context))
            data = bake_layer_mask.summary(obj)
            if not data["exists"]:
                msg = "未创建基础权重层，基础权重默认为 1。"
            elif not data["vertex_count"]:
                msg = "倒角影响层没有顶点。"
            else:
                msg = (f"基础权重 {data['min']:g} 至 {data['max']:g}，保护 {data['protected_count']} 点，"
                       f"部分影响 {data['partial_count']} 点，完整影响 {data['full_count']} 点。")
            self.report({"INFO"}, f"{obj.name}  {msg}")
            return {"FINISHED"}
        except (ValueError, RuntimeError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class HSW_OT_inspect_bake_weight_map(bpy.types.Operator):
    bl_idname = "hard_surface.inspect_bake_weight_map"
    bl_label = "检查各槽权重像素"
    bl_description = "只读已标记材质槽的所有面。按指定 UV 和边长检查像素中心，不检查间距或模拟倒角亮度"

    @classmethod
    def poll(cls, context):
        settings = _settings(context)
        return (context.mode == "OBJECT" and settings is not None
                and settings.tool == state.BAKE_EDGE and _poll_target(context))

    def execute(self, context):
        from .. import bake_edges, bake_slots, bake_weight_map
        settings = _settings(context)
        try:
            obj = _target_object(context, settings)
            marks = bake_edges.summary(obj)
            owners = bake_slots.summarize(obj, marks["groups"])
            focus = settings.bake_overlay_slot
            slots = [s["slot"] for s in owners["slots"] if focus in (-1, s["slot"])]
            active = obj.data.uv_layers.active
            uv = settings.bake_overlay_uv or (active.name if active else "")
            size = settings.bake_overlay_resolution
            result = bake_weight_map.report(obj, slots, uv, size)
            if "error" in result:
                raise ValueError(result["error"])
            title = f"{obj.name} · {uv} · {size} px"
            labels = dict(ZERO="全零保护", FULL="完整影响", PARTIAL="均匀部分影响",
                          VARIED="权重变化", NO_PIXELS="未采到像素")
            notes = []
            if owners["unassigned_edges"]:
                notes.append("已跳过归属不明确的标记边。")
            for row in result["slots"]:
                prefix = f"槽 {row['slot']}  "
                if "error" in row:
                    notes.append(prefix + row["error"])
                    continue
                line = prefix + labels[row["status"]]
                if row["covered_pixels"]:
                    line += (f"  {row['min']:.4g} 至 {row['max']:.4g}，覆盖 {row['covered_pixels']} 像素，"
                             f"部分影响 {row['partial_pixels']} 像素")
                notes.append(line)
                if row["missed_triangles"]:
                    issue = "局部权重未采到" if row["missed_weight"] else "像素不足"
                    notes.append(f"  {issue}，{row['missed_triangles']} 个三角面未覆盖像素中心。")
                if row["single_sample_gradients"]:
                    notes.append(f"  像素不足，{row['single_sample_gradients']} 个渐变三角面只覆盖一个像素中心。")
            self.report({"INFO"}, title + "  " + "  ".join(notes))
            if not bpy.app.background:
                def draw_notice(menu, _context):
                    for note in notes:
                        menu.layout.label(text=note)
                context.window_manager.popup_menu(draw_notice, title=title, icon="INFO")
            return {"FINISHED"}
        except (ValueError, RuntimeError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class HSW_OT_reselect_bake_edges(bpy.types.Operator):
    bl_idname = "hard_surface.reselect_bake_edges"
    bl_label = "按已写入的倒角标记回选"
    bl_description = "从当前网格读取标记，仅改变选择。写入前仍需预览"
    bl_options = {"REGISTER", "UNDO"}
    mode: bpy.props.EnumProperty(items=[("SET", "同宽", ""), ("HOLD_SHARP", "保持锐利", "")])

    @classmethod
    def poll(cls, context):
        settings = _settings(context)
        return settings is not None and settings.tool == state.BAKE_EDGE and _poll_target(context)

    def execute(self, context):
        from .. import bake_edges
        settings = _settings(context)
        state.invalidate_preview(settings, require_preview=True)
        try:
            core = _core()
            obj = _target_object(context, settings)
            core.edit_scope.require_owner(obj)
            bake_edges.require_static(obj)
            width_prop = next(b.prop for b in state.iter_bindings(state.BAKE_EDGE) if b.name == "width_mm")
            width = getattr(settings.params, width_prop)
            info = bake_edges.summary(obj)
            indices = [i for group in info["groups"] if group["mode"] == self.mode
                       and (self.mode != "SET" or array("f", [group["width_mm"]])[0] == width)
                       for i in group["indices"]]
            if not indices:
                raise ValueError("没有匹配的已写入标记。")
            selector = {"kind": "indices", "domain": "EDGE", "indices": sorted(indices)}
            core.preview(obj, selector)
            _store_object_context(settings, context, obj)
            _ensure_edit_target(context, obj)
            core.select_region(obj, selector)
            settings.selector_source = "current"
            settings.current_domain = "EDGE"
            _set_status(settings, f"已从网格回选 {len(indices)} 条边，写入前请先预览。", "SUCCESS")
            _redraw(context)
            return {"FINISHED"}
        except (ValueError, RuntimeError) as exc:
            _report_error(self, settings, context, str(exc))
            return {"CANCELLED"}


class HSW_OT_pick_path_direction(bpy.types.Operator):
    bl_idname = "hard_surface.pick_path_direction"
    bl_label = "硬表面：读取路径起点与下一站"
    bl_description = "在目标域依次点选起点和下一站，再读取两者的真实索引"
    bl_options = {"UNDO"}

    @classmethod
    def poll(cls, context):
        settings = _settings(context)
        return (context.mode == "EDIT_MESH" and len(context.objects_in_mode) == 1
                and settings is not None and settings.selector_source in LOOP_KINDS)

    def execute(self, context):
        settings = _settings(context)
        try:
            obj = _target_object(context, settings)
            domain = TYPE_DOMAIN[settings.selector_source]
            if obj != context.active_object or tuple(context.tool_settings.mesh_select_mode) != SELECT_MODES[domain]:
                raise ValueError("请在目标活动网格中切换到该路径的单一选取域。")
            mesh = bmesh.from_edit_mesh(obj.data)
            elements = getattr(mesh, DOMAINS[domain])
            elements.index_update()
            picked = {item for item in elements if item.select and not item.hide}
            ordered = [item.index for item in mesh.select_history if item in picked]
            if not 1 <= len(picked) <= 2 or len(ordered) != len(picked):
                raise ValueError("请先清除选择，再用鼠标依次点选一个端点，或起点与相邻的下一站。")
            settings.sample_start = ordered[0]
            settings.sample_toward = ordered[1] if len(ordered) == 2 else -1
            self.report({"INFO"}, f"已读取路径索引 {', '.join(map(str, ordered))}")
            return {"FINISHED"}
        except ValueError as exc:
            _report_error(self, settings, context, str(exc))
            return {"CANCELLED"}


class HSW_OT_execute(bpy.types.Operator):
    bl_idname = "hard_surface.execute"
    bl_label = "执行工具"
    bl_description = "先锁定/高亮选区，再调用 core.execute"
    # One successful execute is one undo step.  The panel does not split the
    # selection lock, the core call and the post-execute highlight into
    # separate undoable operations.
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return _poll_target(context)

    def execute(self, context):
        settings = _settings(context)
        if settings is None:
            self.report({"ERROR"}, "面板状态未初始化。")
            return {"CANCELLED"}
        settings.last_result = ""
        if (getattr(settings, "needs_preview", False)
                and not getattr(settings, "preview_json", "")):
            message = "需要先预览并确认选区；已取消执行。"
            _report_error(self, settings, context, message)
            return {"CANCELLED"}
        desc = state.descriptor(getattr(settings, "tool", ""))
        if desc is None:
            message = "请选择一个可用工具。"
            if state.CATALOG_ERROR:
                message += " {}".format(state.CATALOG_ERROR)
            _report_error(self, settings, context, message)
            return {"CANCELLED"}

        label = desc.get("label") or desc.get("tool")
        core = None
        target = None
        snapshot = None
        committed = False
        try:
            core = _core()
            target = _target_object(context, settings)
            core.edit_scope.require_owner(target)
            if settings.tool == state.BAKE_EDGE:
                from .. import bake_edges
                bake_edges.require_static(target)
            if target.data.users - int(target.data.use_fake_user) > 1:
                raise ValueError(
                    "目标网格数据被多个对象共享；请先设为单用户，避免影响其他对象。"
                )
            if target.data.shape_keys or target.data.animation_data or target.animation_data:
                raise ValueError(
                    "目标网格含形态键或动画；core 需要无变形的静态编辑网格。"
                )
            if (getattr(settings, "preview_json", "")
                    and not _preview_identity_matches(settings, target)):
                state.invalidate_preview(settings, None, require_preview=True)
                raise ValueError(
                    "面板预览绑定的目标对象/网格已变化，已取消执行；请重新预览选区。"
                )
            explicit, resolved = _locked_selection(context, core, target, settings)
            if not _preview_identity_matches(settings, target):
                state.invalidate_preview(settings, None, require_preview=True)
                raise ValueError(
                    "面板预览绑定的目标对象/网格已变化，已取消执行；请重新预览选区。"
                )
            params = state.collect_params(settings, settings.tool)
            if not resolved["indices"] and not core.converts_strokes(settings.tool, params):
                raise ValueError("选区为空，无法执行工具。")
            domains = list(desc.get("domains") or ())
            if domains and resolved["domain"] not in domains:
                raise ValueError(
                    "工具 {} 只接受 {} 选区，当前解析为 {}。".format(
                        label,
                        "/".join(domains),
                        state.DOMAIN_LABELS.get(resolved["domain"], resolved["domain"]),
                    )
                )

            protect = None
            if settings.tool == state.BAKE_EDGE:
                params["expected_mark_sha256"] = resolved["bake_preview"]["mark_sha256"]
                protect = resolved["bake_preview"]["protect"]
            elif getattr(settings, "use_protect", False):
                protect_name = (settings.protect_group or "").strip()
                if not protect_name:
                    raise ValueError("已启用保护顶点组，但未填写顶点组名称。")
                if target.vertex_groups.get(protect_name) is None:
                    raise ValueError(
                        "目标对象不存在保护顶点组：{}".format(protect_name)
                    )
                protect = {"kind": "vertex_group", "group": protect_name}
            repeat = max(1, int(getattr(settings, "repeat", 1)))
            allow_expansion = bool(getattr(settings, "allow_expansion", False))

            # The mark transaction only commits its own layers and restores them
            # on failure. A generic BMesh rollback would rewrite unrelated data.
            if settings.tool != state.BAKE_EDGE:
                snapshot = _snapshot_mesh(target)
            result = core.execute(
                target,
                settings.tool,
                explicit,
                params=params,
                repeat=repeat,
                protect=protect,
                allow_expansion=allow_expansion,
            )
            if result is None:
                result = {}
            if not isinstance(result, dict):
                raise RuntimeError(
                    "core.execute 必须返回 dict，实际为 {}。".format(type(result).__name__)
                )
            result_error = _result_error(result)
            if result_error:
                raise RuntimeError(result_error)

            committed = True
            _free_snapshot(snapshot)
            snapshot = None
            settings.last_result = _result_text(result)

            changed = bool(desc.get("topology_changes"))
            changed = changed or bool(result.get("topology_changed"))
            changed = changed or bool(result.get("topology_changes"))
            result_hash = result.get("result_topology_sha256")
            if isinstance(result_hash, str) and result_hash != resolved["topology_sha256"]:
                changed = True
            warning = _result_warning(result)
            message = _result_message(
                result,
                "{} 执行完成，选区为 {}。".format(label, _selection_phrase(resolved)),
            )
            kind = "SUCCESS"

            if settings.tool == state.BAKE_EDGE:
                state.invalidate_preview(settings, require_preview=True)
                for binding in state.iter_bindings(state.BAKE_EDGE):
                    if binding.name == "create":
                        setattr(settings.params, binding.prop, False)
                count = result["passes"][0]["changed"]
                message = f"已处理 {len(resolved['indices'])} 条边，改动 {count} 条标记。再改前先预览，交接前切回物体模式另存副本。"
            elif changed:
                state.invalidate_preview(
                    settings, None, require_preview=True
                )
                message += " 拓扑已改变，请重新预览选区。"
            else:
                try:
                    # Selection tools produce a new region. Restoring the old seed
                    # here would discard the loop selected by the mesh operator.
                    if desc.get("effect") == "selection":
                        source = {"kind": "current", "domain": resolved["domain"]}
                        final = core.preview(target, source)
                        message = "{} 执行完成，选区为 {}。".format(label, _selection_phrase(final))
                    else:
                        # We just changed the coordinates ourselves. Bind the next
                        # preview to the committed result, not the pre-edit digest.
                        source = {k:v for k,v in explicit.items()
                                  if k not in ("region_sha256", "slide_rails_sha256")}
                        final = core.select_region(target, source)
                    _store_preview_for_object(settings, final, source, target)
                    if target.mode != "EDIT":
                        _ensure_edit_target(context, target)
                except Exception as exc:
                    state.invalidate_preview(settings, None, require_preview=True)
                    message += " 选区无法保持高亮：{}".format(exc)
                    kind = "WARNING"
            if warning:
                message += " 警告：{}".format(warning)
                kind = "WARNING"
            _set_status(settings, message, kind)
            _redraw(context)
            self.report({"WARNING" if kind == "WARNING" else "INFO"}, message)
            return {"FINISHED"}
        except (ValueError, RuntimeError) as exc:
            if settings.tool == state.BAKE_EDGE:
                state.invalidate_preview(settings, require_preview=True)
            if committed:
                message = "{} 已执行，但结果后处理失败：{}".format(label, exc)
                _set_status(settings, message, "WARNING")
                _redraw(context)
                self.report({"WARNING"}, message)
                return {"FINISHED"}
            rollback_note = ""
            if snapshot is not None:
                try:
                    if target is not None:
                        if target.mode != "EDIT":
                            _ensure_edit_target(context, target)
                        ok, restore_error = _restore_snapshot(target, snapshot)
                        snapshot = None
                        rollback_note = (
                            " 已回滚到执行前网格状态。"
                            if ok else " 回滚失败：{}".format(restore_error)
                        )
                except Exception as restore_exc:
                    traceback.print_exc()
                    rollback_note = " 回滚失败：{}: {}".format(
                        type(restore_exc).__name__, restore_exc
                    )
                    _free_snapshot(snapshot)
                    snapshot = None
            message = "{} 执行失败：{}{}".format(label, exc, rollback_note)
            _report_error(self, settings, context, message)
            return {"CANCELLED"}
        except Exception as exc:
            traceback.print_exc()
            if settings.tool == state.BAKE_EDGE:
                state.invalidate_preview(settings, require_preview=True)
            if committed:
                message = "{} 已执行，但结果后处理失败：{}: {}".format(
                    label, type(exc).__name__, exc
                )
                _set_status(settings, message, "WARNING")
                _redraw(context)
                self.report({"WARNING"}, message)
                return {"FINISHED"}
            rollback_note = ""
            if snapshot is not None:
                try:
                    if target is not None:
                        if target.mode != "EDIT":
                            _ensure_edit_target(context, target)
                        ok, restore_error = _restore_snapshot(target, snapshot)
                        snapshot = None
                        rollback_note = (
                            " 已回滚到执行前网格状态。"
                            if ok else " 回滚失败：{}".format(restore_error)
                        )
                except Exception as restore_exc:
                    traceback.print_exc()
                    rollback_note = " 回滚失败：{}: {}".format(
                        type(restore_exc).__name__, restore_exc
                    )
                    _free_snapshot(snapshot)
                    snapshot = None
            _report_error(
                self, settings, context,
                "{} 执行失败：{}: {}{}".format(
                    label, type(exc).__name__, exc, rollback_note
                ),
            )
            return {"CANCELLED"}
        finally:
            if snapshot is not None:
                _free_snapshot(snapshot)


class HSW_OT_reset_params(bpy.types.Operator):
    bl_idname = "hard_surface.reset_params"
    bl_label = "重置工具参数"
    bl_description = "把当前工具的所有参数恢复为 descriptor 默认值"
    bl_options = {"REGISTER"}

    @classmethod
    def poll(cls, context):
        settings = _settings(context)
        return settings is not None and state.descriptor(getattr(settings, "tool", "")) is not None

    def execute(self, context):
        settings = _settings(context)
        if settings is None:
            self.report({"ERROR"}, "面板状态未初始化。")
            return {"CANCELLED"}
        descriptor = state.descriptor(settings.tool)
        if descriptor is None:
            _report_error(self, settings, context, "当前没有可重置的工具。")
            return {"CANCELLED"}
        try:
            state.reset_tool_params(settings, settings.tool)
            settings.last_result = ""
            _set_status(
                settings,
                "已重置 {} 的参数。".format(descriptor.get("label") or settings.tool),
                "SUCCESS",
            )
            _redraw(context)
            return {"FINISHED"}
        except Exception as exc:
            _report_error(self, settings, context, "重置参数失败：{}".format(exc))
            return {"CANCELLED"}


class HSW_OT_clear_preview(bpy.types.Operator):
    bl_idname = "hard_surface.clear_preview"
    bl_label = "清除预览"
    bl_description = "丢弃锁定的选区范围；下次执行前必须重新预览确认"
    bl_options = {"REGISTER"}

    @classmethod
    def poll(cls, context):
        return _settings(context) is not None

    def execute(self, context):
        settings = _settings(context)
        if settings is None:
            self.report({"ERROR"}, "面板状态未初始化。")
            return {"CANCELLED"}
        had_preview = bool(getattr(settings, "preview_json", ""))
        if had_preview:
            state.invalidate_preview(
                settings,
                "预览已清除；请先重新预览并确认选区再执行。",
                require_preview=True,
            )
        else:
            state.set_status(settings, "当前没有可清除的预览。", "INFO")
        _redraw(context)
        return {"FINISHED"}


CLASSES = (
    HSW_OT_use_active_object,
    HSW_OT_choose_tool,
    HSW_OT_enter_edit,
    HSW_OT_exit_edit,
    HSW_OT_preview_selection,
    HSW_OT_inspect_bake_triangles,
    HSW_OT_bake_revision,
    HSW_OT_reselect_bake_revision,
    HSW_OT_inspect_bake_slot_scope,
    HSW_OT_reselect_bake_slot_scope,
    HSW_OT_set_bake_slot_mask,
    HSW_OT_inspect_bake_slot_mask,
    HSW_OT_set_bake_influence,
    HSW_OT_remove_bake_influence,
    HSW_OT_inspect_bake_influence,
    HSW_OT_inspect_bake_weight_map,
    HSW_OT_reselect_bake_edges,
    HSW_OT_pick_path_direction,
    HSW_OT_execute,
    HSW_OT_reset_params,
    HSW_OT_clear_preview,
)


def register():
    for cls in CLASSES:
        existing = getattr(bpy.types, cls.__name__, None)
        if existing is not None:
            state._unregister_class(existing)
        bpy.utils.register_class(cls)
    if _clear_revision not in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.append(_clear_revision)


def unregister():
    _clear_revision()
    if _clear_revision in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(_clear_revision)
    for cls in reversed(CLASSES):
        state._unregister_class(cls)
