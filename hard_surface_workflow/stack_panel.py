"""Native operator panels for hard-surface modifiers."""

from array import array
import json
from math import copysign, pi, tau

import bpy
from bpy.props import BoolProperty, BoolVectorProperty, EnumProperty, FloatProperty, FloatVectorProperty
from bpy.props import IntProperty, StringProperty

from . import stack_tools


_MODIFIER_LABELS = {
    "BEVEL": "倒角", "SOLIDIFY": "实体化", "MIRROR": "镜像", "SUBSURF": "细分曲面",
    "ARRAY": "阵列", "SCREW": "螺旋回转", "WELD": "焊接", "WEIGHTED_NORMAL": "加权法线",
    "SHRINKWRAP": "收缩包裹", "LATTICE": "晶格", "SIMPLE_DEFORM": "简易变形", "CURVE": "曲线变形",
    "DECIMATE": "减面", "TRIANGULATE": "三角化", "DATA_TRANSFER": "传递数据",
}
NATIVE_ITEMS = [(kind, _MODIFIER_LABELS.get(kind, kind), "") for kind in stack_tools.NATIVE if kind != "BOOLEAN"]
AXES = [(axis, axis, "") for axis in "XYZ"]
CURVE_AXES = [(f"{sign}_{x}", f"{'+' if sign == 'POS' else '−'}{x}", "")
              for sign in ("POS", "NEG") for x in "XYZ"]
BOOL_MODES = [("DIFFERENCE", "差集", ""), ("UNION", "并集", ""), ("INTERSECT", "交集", "")]
_BEVEL_AMOUNTS = {
    "OFFSET": ("沿面偏移", "原棱到新边的面内距离"),
    "WIDTH": ("倒角宽度", "倒角两侧新边之间的直线距离"),
    "DEPTH": ("垂直深度", "原棱到倒角平面的垂直距离"),
    "PERCENT": ("邻边百分比", "沿相邻边退让的百分数，输入 10 表示 10%"),
    "ABSOLUTE": ("沿邻边距离", "沿相邻边量取，斜交时与沿面偏移不同"),
}
_REVOLVE_LABEL = "整件回转（修改器）"
_UI_FIELDS = {
    "BEVEL": [("offset_type", "offset_type", "宽度类型"),
              ("width", "distance", "局部长度"), ("width_pct", "width_pct", "邻边百分比"),
              ("segments", "segments", "段数"), ("profile", "profile", "轮廓"),
              ("use_clamp_overlap", "use_clamp_overlap", "限制重叠"), ("loop_slide", "loop_slide", "环切滑移"),
              ("harden_normals", "harden_normals", "硬化法线"),
              ("limit_method", "limit_method", "限制方式"), ("angle_limit", "bevel_angle", "角度限制"),
              ("affect", "affect", "影响元素"),
              ("edge_weight", "edge_weight", "边权重属性"),
              ("vertex_weight", "vertex_weight", "点权重属性"),
              ("vertex_group", "bevel_group", "顶点组"),
              ("miter_outer", "miter_outer", "外角斜接"), ("miter_inner", "miter_inner", "内角斜接")],
    "SOLIDIFY": [("thickness", "distance", "局部壁厚"), ("offset", "offset", "偏移"),
                 ("use_even_offset", "even_offset", "均匀厚度")],
    "MIRROR": [("use_axis", "axes", "轴向"), ("use_clip", "flag", "裁剪约束"),
               ("mirror_object", "reference_name", "镜像平面物体"), ("use_mirror_merge", "merge", "合并"),
               ("merge_threshold", "positive_distance", "合并阈值")],
    "SUBSURF": [("levels", "subdivision", "视口级别"), ("render_levels", "render_levels", "渲染级别")],
    "ARRAY": [("count", "count", "数量"), ("use_constant_offset", "constant", "恒定偏移"),
              ("constant_offset_displace", "vector", "局部偏移"),
              ("use_relative_offset", "relative", "相对偏移"),
              ("relative_offset_displace", "relative_vector", "相对偏移系数")],
    "SCREW": [("axis", "axis", "轴向"), ("angle", "angle", "角度"),
              ("steps", "steps", "视口步数"), ("render_steps", "render_steps", "渲染步数"),
              ("screw_offset", "screw_offset", "每次轴向位移"),
              ("use_normal_flip", "use_normal_flip", "翻转法线"),
              ("use_merge_vertices", "merge_axis", "合并轴心顶点"),
              ("merge_threshold", "axis_distance", "距轴阈值")],
    "WELD": [("merge_threshold", "positive_distance", "合并阈值"), ("mode", "weld_mode", "模式")],
    "WEIGHTED_NORMAL": [("weight", "weight", "权重"), ("keep_sharp", "flag", "保留锐边")],
    "SHRINKWRAP": [("target", "reference_name", "贴合表面"), ("offset", "distance", "偏移")],
    "LATTICE": [("object", "reference_name", "晶格"), ("strength", "strength", "强度")],
    "SIMPLE_DEFORM": [("deform_method", "method", "方法"), ("deform_axis", "axis", "轴向"),
                      ("factor", "factor", "系数或弧度")],
    "CURVE": [("object", "reference_name", "路径曲线"), ("deform_axis", "curve_axis", "轴向")],
    "DECIMATE": [("decimate_type", "decimate_mode", "模式"), ("ratio", "ratio", "比例"),
                 ("angle_limit", "limit_angle", "角度限制"), ("iterations", "iterations", "迭代次数")],
    "TRIANGULATE": [("quad_method", "quad_method", "四边面方法"), ("ngon_method", "ngon_method", "多边面方法"),
                    ("min_vertices", "min_vertices", "最少顶点数"),
                    ("keep_custom_normals", "keep_custom_normals", "保留自定义法线")],
    "DATA_TRANSFER": [("object", "reference_name", "源网格"), ("mix_factor", "ratio", "混合系数")],
}
_TRANSFER_DATA = {
    "GROUPS": ("vert", "verts", "VGROUP_WEIGHTS"),
    "UV": ("loop", "loops", "UV"),
    "NORMAL": ("loop", "loops", "CUSTOM_NORMAL"),
    "SHARP": ("edge", "edges", "SHARP_EDGE"),
}


def _mesh_active(context):
    obj = context.object
    return obj is not None and obj.type == "MESH" and obj.mode == "OBJECT"


def _dialog_target(context):
    if not _mesh_active(context):
        return ""
    obj = context.object
    return f"{obj.session_uid}/{obj.data.session_uid}"


def _same_target(operator, context):
    if operator.invoke_target and operator.invoke_target != _dialog_target(context):
        operator.report({"ERROR"}, "活动物体或网格已变更，请重新打开参数面板")
        return False
    return True


def _explicit_request(operator):
    # Hidden RNA properties can also be supplied by Python. Only the window
    # manager's read-only flags identify a dialog or its interactive redo.
    options = operator.options
    return not (options.is_invoke or options.is_repeat or options.is_repeat_last)


def _call(operator, context, tool, params, message=None, *, hide_cutter_render=False):
    try:
        outcome = stack_tools.execute(context.object, tool, params, hide_cutter_render=hide_cutter_render)
    except (ValueError, TypeError, RuntimeError) as error:
        operator.report({"ERROR"}, str(error))
        return {"CANCELLED"}
    if outcome.get("warning"):
        operator.report({"WARNING"}, outcome["warning"])
    if message:
        operator.report({"INFO"}, message(outcome) if callable(message) else message)
    elif "array_step" in outcome:
        step = outcome["array_step"]
        if step["status"] == "computed_input_step":
            operator.report({"INFO"}, "Array step (local BU): " + ", ".join(f"{x:.6g}" for x in step["local_step_bu"]))
        else:
            operator.report({"INFO"}, step["reason"] + ". Measure evaluated copy positions.")
    return {"FINISHED"}


class HSW_OT_stack_params(bpy.types.Operator):
    bl_idname = "hard_surface.stack_params"
    bl_label = "原生修改器"
    bl_options = {"REGISTER", "UNDO"}

    action: EnumProperty(items=[("ADD", "添加", ""), ("UPDATE", "Update", "")], options={"HIDDEN"})
    modifier_name: StringProperty(name="名称")
    modifier_type: EnumProperty(name="类型", items=NATIVE_ITEMS)
    distance: FloatProperty(name="距离", default=0.01, subtype="DISTANCE", unit="LENGTH", precision=6,
                            options={"SKIP_SAVE"})
    offset_type: EnumProperty(name="宽度类型", options={"SKIP_SAVE"},
                              items=[(key, title, tip) for key, (title, tip) in _BEVEL_AMOUNTS.items()])
    width_pct: FloatProperty(name="邻边百分比", default=10, min=0, soft_max=100,
                             subtype="PERCENTAGE", precision=3, options={"SKIP_SAVE"})
    profile: FloatProperty(name="轮廓", default=0.5, min=0, max=1, options={"SKIP_SAVE"})
    bevel_angle: FloatProperty(name="角度限制", default=pi / 6, min=0, max=pi,
                               unit="ROTATION", subtype="ANGLE", options={"SKIP_SAVE"})
    use_clamp_overlap: BoolProperty(name="限制重叠", default=True, options={"SKIP_SAVE"},
                                   description="短边可能让同一修改器远处的倒角也变窄，请复看成形截面")
    loop_slide: BoolProperty(name="环切滑移", default=True, options={"SKIP_SAVE"},
                             description="在可行时沿邻接的未倒角边滑动，转角处对比开关后的宽度")
    harden_normals: BoolProperty(name="硬化法线", default=False, options={"SKIP_SAVE"},
                                description="调整倒角面的法线以衔接邻面，结果中可能增加锐边标记。复查后续依赖锐边或法线的工序")
    positive_distance: FloatProperty(name="阈值", default=0.001, min=0, subtype="DISTANCE", unit="LENGTH")
    offset: FloatProperty(name="偏移", default=-1, min=-1, max=1)
    angle: FloatProperty(name="角度", default=tau, unit="ROTATION", subtype="ANGLE")
    segments: IntProperty(name="段数", default=3, min=1, max=32)
    count: IntProperty(name="数量", default=3, min=1, max=1000)
    steps: IntProperty(name="步数", default=32, min=3, max=512)
    render_steps: IntProperty(name="渲染步数", default=32, min=1, max=512, options={"SKIP_SAVE"})
    screw_offset: FloatProperty(name="每次轴向位移", subtype="DISTANCE", unit="LENGTH", precision=6,
                                options={"SKIP_SAVE"})
    use_normal_flip: BoolProperty(name="翻转法线", default=False, options={"SKIP_SAVE"},
                                  description="反转回转生成面的朝向。先查看面朝向，检查外壁、内孔和端面")
    merge_axis: BoolProperty(name="合并轴心顶点", options={"SKIP_SAVE"})
    axis_distance: FloatProperty(name="距轴阈值", default=0.00001, min=0, unit="LENGTH",
                                 subtype="DISTANCE", precision=6, options={"SKIP_SAVE"})
    subdivision: IntProperty(name="细分级别", default=2, min=0, max=5)
    render_levels: IntProperty(name="渲染级别", default=2, min=0, max=5)
    flag: BoolProperty(name="启用", default=True)
    even_offset: BoolProperty(name="均匀厚度")
    merge: BoolProperty(name="合并", default=True)
    constant: BoolProperty(name="恒定偏移", default=True)
    relative: BoolProperty(name="相对偏移", default=False)
    relative_vector: FloatVectorProperty(size=3, default=(1, 0, 0))
    limit_method: EnumProperty(items=[(x, x.title(), "") for x in ("NONE", "ANGLE", "WEIGHT", "VGROUP")], default="ANGLE")
    affect: EnumProperty(items=[(x, x.title(), "") for x in ("EDGES", "VERTICES")])
    edge_weight: StringProperty(default="bevel_weight_edge")
    vertex_weight: StringProperty(default="bevel_weight_vert")
    bevel_group: StringProperty(name="顶点组")
    miter_outer: EnumProperty(items=[("MITER_" + x, x.title(), "") for x in ("SHARP", "PATCH", "ARC")])
    miter_inner: EnumProperty(items=[("MITER_" + x, x.title(), "") for x in ("SHARP", "ARC")])
    axes: BoolVectorProperty(name="轴向", size=3, default=(True, False, False), subtype="XYZ")
    vector: FloatVectorProperty(name="局部偏移", size=3, default=(1, 0, 0), subtype="TRANSLATION", unit="LENGTH")
    axis: EnumProperty(name="轴向", items=AXES, default="Z")
    curve_axis: EnumProperty(name="曲线轴向", items=CURVE_AXES, default="POS_X")
    method: EnumProperty(name="方法", items=[(item, item.title(), "") for item in ("TWIST", "BEND", "TAPER", "STRETCH")])
    weld_mode: EnumProperty(name="模式", items=[("ALL", "全部", ""), ("CONNECTED", "Connected", "")])
    reference_name: StringProperty(name="引用物体")
    strength: FloatProperty(name="强度", default=1, soft_min=0, soft_max=1)
    factor: FloatProperty(name="系数", default=0.25)
    weight: IntProperty(name="权重", min=1, max=100, default=50)
    expected_index: IntProperty(options={"HIDDEN"}, default=-1)
    dialog_state: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    invoke_target: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    ratio: FloatProperty(name="系数", min=0, max=1, default=0.5)
    limit_angle: FloatProperty(name="角度限制", min=0, max=tau, default=0.0873, unit="ROTATION", subtype="ANGLE")
    iterations: IntProperty(name="迭代次数", min=0, max=32, default=1)
    min_vertices: IntProperty(name="最少顶点数", min=3, max=1000, default=4)
    keep_custom_normals: BoolProperty(name="保留自定义法线", default=False, options={"SKIP_SAVE"})
    decimate_mode: EnumProperty(name="模式", items=[(x, x.title(), "") for x in ("COLLAPSE", "UNSUBDIV", "DISSOLVE")])
    quad_method: EnumProperty(name="四边面方法", items=[(x, x.replace("_", " ").title(), "") for x in (
        "BEAUTY", "FIXED", "FIXED_ALTERNATE", "SHORTEST_DIAGONAL", "LONGEST_DIAGONAL")])
    ngon_method: EnumProperty(name="多边面方法", items=[("BEAUTY", "优化", ""), ("CLIP", "Clip", "")])
    transfer_data: EnumProperty(name="数据", items=[("GROUPS", "顶点组", ""), ("UV", "UVs", ""),
                                                    ("NORMAL", "自定义法线", ""), ("SHARP", "Sharp Edges", "")])

    @classmethod
    def poll(cls, context):
        return _mesh_active(context)

    def _read_dialog(self):
        if self.action != "UPDATE" or not self.dialog_state:
            return None, {}
        return json.loads(self.dialog_state)

    def invoke(self, context, event):
        self.invoke_target = _dialog_target(context)
        if self.action == "UPDATE":
            mod = context.object.modifiers.get(self.modifier_name)
            if mod is None or mod.type not in _UI_FIELDS:
                self.report({"ERROR"}, "请选择可编辑的修改器")
                return {"CANCELLED"}
            self.modifier_type = mod.type
            self.expected_index = context.object.modifiers.find(mod.name)
            # Assignment marks every property as set and can clamp native values.
            # Keep both the source and the displayed value, including for redo.
            fields = {}
            for rna, ui, _ in _UI_FIELDS[mod.type]:
                value = getattr(mod, rna)
                if ui == "reference_name":
                    value = value.name if value else ""
                # These two RNA names share ONE float. Never prefill the other
                # unit with that float (12.5% must not become 12.5 metres).
                inactive = mod.type == "BEVEL" and ui in {"distance", "width_pct"} and (
                    (ui == "width_pct") != (mod.offset_type == "PERCENT"))
                setattr(self, ui, 0.0 if inactive else value)
                fields[ui] = (stack_tools._value(value), stack_tools._value(getattr(self, ui)))
            if mod.type == "BEVEL":
                fields["_profile_type"] = mod.profile_type
            if mod.type == "SCREW":
                fields["_axis_source"] = [mod.object.session_uid if mod.object else None, mod.use_object_screw_offset]
            self.dialog_state = json.dumps([[context.object.session_uid, mod.persistent_uid], fields])
        return context.window_manager.invoke_props_dialog(self)

    def _setting(self, mod, ui, rna):
        # EXEC_DEFAULT can update one field without first opening the dialog.
        if mod and mod.type == self.modifier_type and not self.properties.is_property_set(ui):
            return getattr(mod, rna)
        return getattr(self, ui)

    def _fields(self, mod=None):
        fields = _UI_FIELDS[self.modifier_type]
        if self.modifier_type == "BEVEL":
            mode = self._setting(mod, "offset_type", "offset_type")
            hidden = {"distance" if mode == "PERCENT" else "width_pct"}
            if self._setting(mod, "limit_method", "limit_method") != "ANGLE":
                hidden.add("bevel_angle")
            if mod and mod.type == "BEVEL" and mod.profile_type == "CUSTOM":
                hidden.add("profile")
            return [(rna, ui, _BEVEL_AMOUNTS[mode][0] if ui == "distance" else label)
                    for rna, ui, label in fields if ui not in hidden]
        if self.modifier_type == "SCREW":
            hidden = set()
            if self.action == "ADD":
                hidden.add("render_steps")
            if not self._setting(mod, "merge_axis", "use_merge_vertices"):
                hidden.add("axis_distance")
            if mod and mod.type == "SCREW" and mod.object and mod.use_object_screw_offset:
                hidden.add("screw_offset")
            return [field for field in fields if field[1] not in hidden]
        if self.modifier_type != "DECIMATE":
            return fields
        setting = {"COLLAPSE": "ratio", "DISSOLVE": "limit_angle", "UNSUBDIV": "iterations"}[self.decimate_mode]
        return [field for field in fields if field[1] in ("decimate_mode", setting)]

    def draw(self, context):
        layout = self.layout
        if self.action == "ADD":
            layout.prop(self, "modifier_name")
            layout.prop(self, "modifier_type")
        else:
            layout.label(text=self.modifier_name)
        _, initial = self._read_dialog()
        mod = context.object.modifiers.get(self.modifier_name) if self.action == "UPDATE" else None
        for _, ui, label in self._fields(mod):
            if (ui == "vector" and not self.constant) or (ui == "relative_vector" and not self.relative):
                continue
            if ui in {"edge_weight", "vertex_weight"} and (
                self.limit_method != "WEIGHT" or (ui == "edge_weight") != (self.affect == "EDGES")
            ):
                continue
            if ui == "bevel_group" and self.limit_method != "VGROUP":
                continue
            if ui == "reference_name":
                layout.prop_search(self, ui, context.scene, "objects", text=label)
            elif ui == "bevel_group":
                layout.prop_search(self, ui, context.object, "vertex_groups", text=label)
            elif ui in {"edge_weight", "vertex_weight"}:
                layout.prop_search(self, ui, context.object.data, "attributes", text=label)
            else:
                layout.prop(self, ui, text=label)
            if ui == "offset_type":
                layout.label(text=_BEVEL_AMOUNTS[self.offset_type][1], icon="INFO")
            if (initial and self.modifier_type == "BEVEL" and ui in {"distance", "width_pct"} and
                    (initial["offset_type"][0] == "PERCENT") != (self.offset_type == "PERCENT")):
                layout.label(text="单位已改变，请输入新的量值。", icon="INFO")
            elif ui in initial and initial[ui][0] != initial[ui][1]:
                layout.label(text=f"{label}原值为 {initial[ui][0]}，未调整时保留原值", icon="INFO")
        if self.modifier_type == "BEVEL":
            if mod and mod.type == "BEVEL" and mod.profile_type == "CUSTOM":
                layout.label(text="自定义轮廓请在修改器属性中编辑。", icon="INFO")
            if self.offset_type != "PERCENT":
                layout.label(text="长度按物体局部空间计算。", icon="INFO")
        if self.modifier_type == "SCREW":
            if mod and mod.type == "SCREW" and mod.object and mod.use_object_screw_offset:
                layout.label(text="位移由轴物体决定。", icon="INFO")
            if self.action == "ADD":
                layout.label(text="添加时渲染步数跟随视口步数。", icon="INFO")
            layout.label(text="检查面朝向，闭合也可能朝内。", icon="INFO")
            if self.merge_axis and self.screw_offset:
                layout.label(text="轴移通常阻止合并，极小值请查轴心。", icon="INFO")
        if self.modifier_type == "SOLIDIFY":
            from .dimensions import local_scale_report
            if local_scale_report(context.object)["nonuniform"]:
                layout.label(text="物体世界缩放不均匀，请沿表面法线测量厚度。", icon="INFO")
        if self.modifier_type == "ARRAY" and self.action == "UPDATE":
            modifier = context.object.modifiers.get(self.modifier_name)
            if modifier and modifier.type == "ARRAY" and modifier.use_object_offset:
                layout.label(text="每个阵列实例同时使用对象偏移。", icon="INFO")
        if self.action == "ADD" and self.modifier_type == "DATA_TRANSFER":
            layout.prop(self, "transfer_data")

    def execute(self, context):
        if not _same_target(self, context):
            return {"CANCELLED"}
        kind = self.modifier_type
        values = {}
        owner, initial = self._read_dialog()
        mod = context.object.modifiers.get(self.modifier_name) if self.action == "UPDATE" else None
        if initial:
            if not mod or mod.type != kind or owner != [context.object.session_uid, mod.persistent_uid]:
                self.report({"ERROR"}, "活动物体或修改器已变更，请重新打开参数面板")
                return {"CANCELLED"}
            if kind in {"BEVEL", "SCREW"}:
                stale = any(ui not in initial or stack_tools._value(getattr(mod, rna)) != initial[ui][0]
                            for rna, ui, _ in _UI_FIELDS[kind])
                if kind == "BEVEL":
                    stale |= mod.profile_type != initial.get("_profile_type")
                else:
                    stale |= [mod.object.session_uid if mod.object else None,
                              mod.use_object_screw_offset] != initial.get("_axis_source")
                if stale:
                    self.report({"ERROR"}, "修改器参数已变更，请重新打开参数面板")
                    return {"CANCELLED"}
        fields = self._fields(mod)
        if kind in {"BEVEL", "SCREW"} and not initial and _explicit_request(self):
            # Interactive dialogs retain hidden values while switching modes.
            # An explicit EXEC request must not silently apply a subset.
            active = {ui for _, ui, _ in fields}
            if kind == "SCREW" and self.action == "ADD":
                active.add("render_steps")
            for _, ui, _ in _UI_FIELDS[kind]:
                if ui in active or not self.properties.is_property_set(ui):
                    continue
                if ui in {"distance", "width_pct"}:
                    self.report({"ERROR"}, "百分比使用 width_pct，局部长度使用 distance，请仅传当前量值")
                else:
                    self.report({"ERROR"}, f"当前模式不能设置 {ui}，请检查限制方式、轮廓或轴心设置")
                return {"CANCELLED"}
        for rna, ui, _ in fields:
            if self.action == "UPDATE" and not self.properties.is_property_set(ui):
                continue
            value = getattr(self, ui)
            if initial:
                source, displayed = initial[ui]
                if stack_tools._value(value) == displayed:
                    continue
                current = stack_tools._value(getattr(mod, rna))
                if current is None and ui == "reference_name":
                    current = ""
                if current != source:
                    self.report({"ERROR"}, f"{self.modifier_name}.{rna} 已变更，请重新打开参数面板")
                    return {"CANCELLED"}
            if ui == "reference_name" and not value:
                if kind == "MIRROR":
                    value = None
                else:
                    self.report({"ERROR"}, "请选择引用物体")
                    return {"CANCELLED"}
            if ui in {"axes", "vector", "relative_vector"}:
                value = list(value)
            values[rna] = value
        if kind == "BEVEL" and mod and mod.type == kind:
            percent = values.get("offset_type", mod.offset_type) == "PERCENT"
            if percent != (mod.offset_type == "PERCENT") and not values.get("width_pct" if percent else "width"):
                self.report({"ERROR"}, "百分比和长度不能直接换算，请输入新的正量值")
                return {"CANCELLED"}
        if initial and not values:
            self.report({"INFO"}, "没有修改参数")
            return {"CANCELLED"}
        if kind == "ARRAY":
            for switch, vector in (("use_constant_offset", "constant_offset_displace"),
                                   ("use_relative_offset", "relative_offset_displace")):
                enabled = values.get(switch, getattr(mod, switch, False))
                if not enabled and vector in values:
                    ui = "vector" if vector == "constant_offset_displace" else "relative_vector"
                    changed = values[vector] != list(getattr(mod, vector)) if mod and mod.type == "ARRAY" else self.properties.is_property_set(ui)
                    if changed:
                        self.report({"ERROR"}, f"Enable {switch} before changing {vector}")
                        return {"CANCELLED"}
                    del values[vector]
        if kind == "SCREW" and self.action == "ADD":
            values["render_steps"] = self.render_steps if self.properties.is_property_set("render_steps") else values["steps"]
        if kind == "DATA_TRANSFER" and self.action == "ADD":
            data, flags, transfer = _TRANSFER_DATA[self.transfer_data]
            values.update({f"use_{data}_data": True, f"data_types_{flags}": [transfer], f"{data}_mapping": "TOPOLOGY",
                           "mix_mode": "REPLACE"})
        if self.action == "UPDATE":
            params = {"name": self.modifier_name, "expected_type": kind, "settings": values}
            if self.expected_index >= 0:
                params["expected_index"] = self.expected_index
            return _call(self, context, "stack_update", params)
        return _call(self, context, "stack_add", {"name": self.modifier_name or kind.replace("_", " ").title(),
                                                 "type": kind, "settings": values})


def _boolean_targets(context):
    return sorted([obj.session_uid, obj.data.session_uid] for obj in context.selected_objects
                  if obj.type == "MESH")


class HSW_OT_stack_boolean(bpy.types.Operator):
    bl_idname = "hard_surface.stack_boolean"
    bl_label = "可编辑布尔"
    bl_options = {"REGISTER", "UNDO"}

    action: EnumProperty(items=[(item, item.title(), "") for item in ("BATCH", "REBIND", "SLICE", "CONSUMERS")],
                         options={"HIDDEN"})
    cutter_name: StringProperty(name="切刀")
    modifier_name: StringProperty(name="修改器", default="Hard Surface Boolean")
    operation: EnumProperty(name="布尔运算", items=BOOL_MODES, default="DIFFERENCE")
    use_selection: BoolProperty(name="使用所选目标网格", default=False)
    use_self: BoolProperty(name="处理自相交", default=False, options={"SKIP_SAVE"},
                           description="同一切刀内的料体彼此穿过时启用。计算较慢，完成后仍需检查内腔和壁厚")
    hide_cutter_render: BoolProperty(name="切刀不参与渲染", default=False)
    difference_name: StringProperty(name="差集副本名称")
    intersection_name: StringProperty(name="交集副本名称")
    collection_name: StringProperty(name="输出集合")
    expected_cutter: StringProperty(options={"HIDDEN"})
    dialog_targets: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    expected_index: IntProperty(options={"HIDDEN"}, default=-1)

    @classmethod
    def poll(cls, context):
        return _mesh_active(context)

    def invoke(self, context, event):
        if self.action == "REBIND":
            mod = context.object.modifiers.get(self.modifier_name)
            if mod is None or mod.type != "BOOLEAN" or mod.operand_type != "OBJECT":
                self.report({"ERROR"}, "请选择使用网格物体作为切刀的布尔修改器")
                return {"CANCELLED"}
            self.cutter_name = mod.object.name if mod.object else ""
            self.expected_cutter = mod.object.name if mod.object else ""
            self.expected_index = context.object.modifiers.find(mod.name)
        if self.action == "SLICE":
            self.difference_name = context.object.name[:40] + " Difference"
            self.intersection_name = context.object.name[:40] + " Intersection"
            self.modifier_name = "Hard Surface Slice"
        if self.action == "CONSUMERS":
            return self.execute(context)
        obj = context.object
        self.dialog_targets = json.dumps([[obj.session_uid, obj.data.session_uid],
                                          _boolean_targets(context) if self.action == "BATCH" else []])
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        layout = self.layout
        layout.prop_search(self, "cutter_name", context.scene, "objects")
        if self.action == "REBIND":
            layout.label(text=f"{self.modifier_name} · 原切刀 {self.expected_cutter or '未指定'}")
        if self.action == "BATCH":
            layout.prop(self, "modifier_name")
            layout.prop(self, "operation")
            layout.prop(self, "use_selection")
        if self.action == "SLICE":
            layout.prop(self, "difference_name")
            layout.prop(self, "intersection_name")
            layout.prop_search(self, "collection_name", bpy.data, "collections")
        if self.action in {"BATCH", "SLICE"}:
            layout.prop(self, "use_self")
        layout.prop(self, "hide_cutter_render")

    def _cut(self, context, tool, params, message=None):
        return _call(self, context, tool, params, message, hide_cutter_render=self.hide_cutter_render)

    def execute(self, context):
        if self.action == "CONSUMERS":
            def describe(result):
                names = [f"{row['object']} / {row['modifier']}" for row in result["consumers"]]
                return ", ".join(names) if names else "没有引用此切刀的布尔修改器"
            return _call(self, context, "boolean_consumers", {}, describe)
        if self.dialog_targets:
            active, targets = json.loads(self.dialog_targets)
            obj = context.object
            if (active != [obj.session_uid, obj.data.session_uid] or
                    self.action == "BATCH" and self.use_selection and targets != _boolean_targets(context)):
                self.report({"ERROR"}, "布尔目标或所选网格已变化，请重新核对并打开布尔面板")
                return {"CANCELLED"}
        if not self.cutter_name:
            self.report({"ERROR"}, "请选择切刀物体")
            return {"CANCELLED"}
        params = {"cutter": self.cutter_name, "name": self.modifier_name}
        if self.action == "REBIND":
            params["expected_cutter"] = self.expected_cutter or None
            if self.expected_index >= 0:
                params["expected_index"] = self.expected_index
            return self._cut(context, "boolean_rebind", params)
        params["use_self"] = self.use_self
        if self.action == "SLICE":
            params.update(difference_name=self.difference_name, intersection_name=self.intersection_name)
            if self.collection_name:
                params["collection"] = self.collection_name
            return self._cut(context, "boolean_slice", params, "已创建两个可编辑的切片副本")
        params["operation"] = self.operation
        if self.use_selection:
            params["targets"] = sorted({context.object.name} | {obj.name for obj in context.selected_objects
                                                                if obj.type == "MESH" and obj.name != self.cutter_name})
        return self._cut(context, "boolean_batch", params)


_RNA_TAU = array("f", [tau])[0]


def _preset_angle(angle):
    # FloatProperty rounds tau just above the preset limit. Match only that
    # float32 value so both neighboring values still reach validation unchanged.
    return copysign(tau, angle) if abs(angle) == _RNA_TAU else angle


class HSW_OT_stack_preset(bpy.types.Operator):
    bl_idname = "hard_surface.stack_preset"
    bl_label = "阵列与回转"
    bl_options = {"REGISTER", "UNDO"}

    invoke_target: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    tool: EnumProperty(items=[("array_linear", "线性阵列", ""), ("array_radial", "环形阵列", ""),
                             ("revolve", _REVOLVE_LABEL, "让整个截面物体绕局部轴生成可编辑的螺旋修改器")],
                       options={"HIDDEN"})
    modifier_name: StringProperty(name="名称")
    count: IntProperty(name="数量", min=2, max=1000, default=4)
    vector: FloatVectorProperty(name="局部坐标", size=3, default=(0, 0, 0),
                               subtype="TRANSLATION", unit="LENGTH")
    axis: EnumProperty(name="轴向", items=AXES, default="Z")
    angle: FloatProperty(name="角度", default=tau, unit="ROTATION", subtype="ANGLE")
    steps: IntProperty(name="步数", min=3, max=512, default=32)
    screw_offset: FloatProperty(name="轴向位移", unit="LENGTH", subtype="DISTANCE", precision=6,
                                options={"SKIP_SAVE"}, description="沿局部轴移动的总距离，平面回转填零")
    use_normal_flip: BoolProperty(name="翻转法线", default=False, options={"SKIP_SAVE"},
                                  description="反转回转生成面的朝向。先查看面朝向，检查外壁、内孔和端面")
    merge_axis: BoolProperty(name="合并轴心顶点", options={"SKIP_SAVE"},
                             description="仅合并距轴阈值内的顶点，空心剖面注意保留内孔")
    axis_distance: FloatProperty(name="距轴阈值", default=0.00001, min=0,
                                 unit="LENGTH", subtype="DISTANCE", precision=6, options={"SKIP_SAVE"})
    merge_neighbors: BoolProperty(name="合并相邻副本", default=False,
                                  description="按局部距离合并相邻扇区的边界点。独立零件请关闭")
    merge_threshold: FloatProperty(name="合并距离", default=0.00001, min=0.000001, unit="LENGTH",
                                   subtype="DISTANCE", precision=6)
    use_merge_vertices_cap: BoolProperty(name="合并首尾", default=False,
                                         description="整圈时同时合并第一段和最后一段。请检查求值网格开边")

    @classmethod
    def poll(cls, context):
        return _mesh_active(context)

    def invoke(self, context, event):
        self.invoke_target = _dialog_target(context)
        if not self.modifier_name:
            self.modifier_name = dict(array_linear="线性阵列", array_radial="环形阵列",
                                      revolve="整件回转")[self.tool]
        if self.tool == "array_linear":
            self.vector = (1, 0, 0)
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "modifier_name")
        if self.tool in {"array_linear", "array_radial"}:
            layout.prop(self, "count")
            layout.prop(self, "vector", text="局部偏移" if self.tool == "array_linear" else "局部轴心")
        if self.tool != "array_linear":
            layout.prop(self, "axis")
            layout.prop(self, "angle")
        if self.tool == "array_radial":
            layout.prop(self, "merge_neighbors")
            if self.merge_neighbors:
                layout.prop(self, "merge_threshold")
                if abs(_preset_angle(self.angle)) == tau:
                    layout.prop(self, "use_merge_vertices_cap")
                elif self.use_merge_vertices_cap:
                    layout.label(text="非整圈仅合并相邻副本", icon="INFO")
        if self.tool == "revolve":
            layout.prop(self, "steps")
            layout.prop(self, "screw_offset")
            layout.prop(self, "use_normal_flip")
            layout.label(text="整个物体绕局部原点回转。", icon="INFO")
            layout.label(text="检查面朝向，闭合也可能朝内。", icon="INFO")
            if self.screw_offset:
                layout.label(text="有轴向位移时本预设关闭轴心合并。", icon="INFO")
            else:
                layout.prop(self, "merge_axis")
                if self.merge_axis:
                    layout.prop(self, "axis_distance")

    def execute(self, context):
        if not _same_target(self, context):
            return {"CANCELLED"}
        params = {"name": self.modifier_name}
        if self.tool == "array_linear":
            params.update(count=self.count, offset=list(self.vector))
        elif self.tool == "array_radial":
            angle = _preset_angle(self.angle)
            params.update(count=self.count, axis=self.axis, pivot=list(self.vector), angle=angle)
            if self.merge_neighbors:
                params["merge_threshold"] = self.merge_threshold
                # A hidden option from the last dialog must never weld a partial arc.
                if abs(angle) == tau and self.use_merge_vertices_cap:
                    params["use_merge_vertices_cap"] = True
        else:
            if _explicit_request(self):
                if self.screw_offset and self.merge_axis:
                    self.report({"ERROR"}, "有轴向位移时不能合并轴心")
                    return {"CANCELLED"}
                if not self.merge_axis and self.properties.is_property_set("axis_distance"):
                    self.report({"ERROR"}, "先启用 merge_axis 再指定 axis_distance")
                    return {"CANCELLED"}
            params.update(axis=self.axis, angle=_preset_angle(self.angle), steps=self.steps)
            if self.use_normal_flip:
                params["use_normal_flip"] = True
            if self.screw_offset:
                params["screw_offset"] = self.screw_offset
            elif self.merge_axis:
                if self.axis_distance <= 0:
                    self.report({"ERROR"}, "合并轴心时请输入正的距轴阈值")
                    return {"CANCELLED"}
                params["merge_threshold"] = self.axis_distance
        return _call(self, context, self.tool, params)


class HSW_OT_stack_quick(bpy.types.Operator):
    bl_idname = "hard_surface.stack_quick"
    bl_label = "排序和切换修改器"
    bl_options = {"REGISTER", "UNDO"}

    action: EnumProperty(items=[(item, item.title(), "") for item in ("UP", "DOWN", "VIEWPORT", "RENDER")])
    modifier_name: StringProperty()

    @classmethod
    def poll(cls, context):
        return _mesh_active(context)

    def execute(self, context):
        stack = context.object.modifiers
        index = stack.find(self.modifier_name)
        if index < 0:
            return {"CANCELLED"}
        if self.action in {"UP", "DOWN"}:
            destination = index + (-1 if self.action == "UP" else 1)
            return _call(self, context, "stack_reorder",
                         {"name": self.modifier_name, "index": destination, "expected_order": list(stack.keys())})
        flag = self.action.lower()
        return _call(self, context, "stack_toggle",
                     {"name": self.modifier_name, flag: not getattr(stack[index], "show_" + flag), "expected_index": index})


class VIEW3D_PT_hard_surface_stack(bpy.types.Panel):
    bl_idname = "VIEW3D_PT_hard_surface_stack"
    bl_label = "可编辑修改器栈"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Hard Surface"
    bl_options = {"DEFAULT_CLOSED"}

    @classmethod
    def poll(cls, context):
        return _mesh_active(context)

    def draw(self, context):
        layout = self.layout
        layout.operator("hard_surface.stack_params", text="添加修改器", icon="ADD").action = "ADD"
        layout.operator("hard_surface.shell_extract", text="提取所选面")
        boolean = layout.box()
        boolean.label(text="布尔")
        for action, label in (("BATCH", "添加布尔修改器"), ("SLICE", "生成两个切片副本"),
                              ("CONSUMERS", "查找引用当前切刀的修改器")):
            boolean.operator("hard_surface.stack_boolean", text=label).action = action
        array = layout.box()
        for tool, label in (("array_linear", "线性阵列"), ("array_radial", "环形阵列"), ("revolve", _REVOLVE_LABEL)):
            array.operator("hard_surface.stack_preset", text=label).tool = tool
        for index, modifier in enumerate(context.object.modifiers):
            entry = layout.box()
            row = entry.row(align=True)
            row.label(text=modifier.name)
            if modifier.type in _UI_FIELDS:
                options = row.operator("hard_surface.stack_params", text="", icon="PREFERENCES")
                options.action, options.modifier_name = "UPDATE", modifier.name
            if modifier.type == "BOOLEAN" and modifier.operand_type == "OBJECT":
                options = entry.operator("hard_surface.stack_boolean", text="替换切刀")
                options.action, options.modifier_name = "REBIND", modifier.name
            for action, icon in (("VIEWPORT", "HIDE_OFF" if modifier.show_viewport else "HIDE_ON"),
                                 ("RENDER", "RESTRICT_RENDER_OFF" if modifier.show_render else "RESTRICT_RENDER_ON"),
                                 ("UP", "TRIA_UP"), ("DOWN", "TRIA_DOWN")):
                button = row.row(align=True)
                button.enabled = (action != "UP" or index > 0) and (action != "DOWN" or index < len(context.object.modifiers)-1)
                options = button.operator("hard_surface.stack_quick", text="", icon=icon)
                options.action, options.modifier_name = action, modifier.name


_CLASSES = (HSW_OT_stack_params, HSW_OT_stack_boolean, HSW_OT_stack_preset,
            HSW_OT_stack_quick, VIEW3D_PT_hard_surface_stack)


def register(*, include_panels=True):
    added = []
    try:
        for cls in _CLASSES:
            if not include_panels and issubclass(cls, bpy.types.Panel):
                continue
            bpy.utils.register_class(cls)
            added.append(cls)
    except Exception:
        for cls in reversed(added):
            bpy.utils.unregister_class(cls)
        raise


def unregister():
    for cls in reversed(_CLASSES):
        if cls.is_registered:
            bpy.utils.unregister_class(cls)
