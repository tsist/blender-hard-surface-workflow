"""Native operator panels for hard-surface modifiers."""

from array import array
import json
from math import copysign, tau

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
_UI_FIELDS = {
    "BEVEL": [("width", "distance", "宽度"), ("segments", "segments", "段数"),
              ("limit_method", "limit_method", "限制方式"), ("affect", "affect", "影响元素"),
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
    "SCREW": [("axis", "axis", "轴向"), ("angle", "angle", "角度"), ("steps", "steps", "步数")],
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
    distance: FloatProperty(name="距离", default=0.01, subtype="DISTANCE", unit="LENGTH")
    positive_distance: FloatProperty(name="阈值", default=0.001, min=0, subtype="DISTANCE", unit="LENGTH")
    offset: FloatProperty(name="偏移", default=-1, min=-1, max=1)
    angle: FloatProperty(name="角度", default=tau, unit="ROTATION", subtype="ANGLE")
    segments: IntProperty(name="段数", default=3, min=1, max=32)
    count: IntProperty(name="数量", default=3, min=1, max=1000)
    steps: IntProperty(name="步数", default=32, min=3, max=512)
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
                setattr(self, ui, value)
                fields[ui] = (stack_tools._value(value), stack_tools._value(getattr(self, ui)))
            self.dialog_state = json.dumps([[context.object.session_uid, mod.persistent_uid], fields])
        return context.window_manager.invoke_props_dialog(self)

    def _fields(self):
        fields = _UI_FIELDS[self.modifier_type]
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
        for _, ui, label in self._fields():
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
            if ui in initial and initial[ui][0] != initial[ui][1]:
                layout.label(text=f"{label}原值为 {initial[ui][0]}，未调整时保留原值", icon="INFO")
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
        kind = self.modifier_type
        values = {}
        owner, initial = self._read_dialog()
        if initial:
            mod = context.object.modifiers.get(self.modifier_name)
            if not mod or mod.type != kind or owner != [context.object.session_uid, mod.persistent_uid]:
                self.report({"ERROR"}, "活动物体或修改器已变更，请重新打开参数面板")
                return {"CANCELLED"}
        for rna, ui, _ in self._fields():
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
        if initial and not values:
            self.report({"INFO"}, "没有修改参数")
            return {"CANCELLED"}
        if kind == "ARRAY":
            mod = context.object.modifiers.get(self.modifier_name) if self.action == "UPDATE" else None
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
            values["render_steps"] = values["steps"]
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

    tool: EnumProperty(items=[("array_linear", "线性阵列", ""), ("array_radial", "环形阵列", ""),
                             ("revolve", "截面回转", "")], options={"HIDDEN"})
    modifier_name: StringProperty(name="名称")
    count: IntProperty(name="数量", min=2, max=1000, default=4)
    vector: FloatVectorProperty(name="局部坐标", size=3, default=(0, 0, 0),
                               subtype="TRANSLATION", unit="LENGTH")
    axis: EnumProperty(name="轴向", items=AXES, default="Z")
    angle: FloatProperty(name="角度", default=tau, unit="ROTATION", subtype="ANGLE")
    steps: IntProperty(name="步数", min=3, max=512, default=32)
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
        if not self.modifier_name:
            self.modifier_name = dict(array_linear="线性阵列", array_radial="环形阵列",
                                      revolve="截面回转")[self.tool]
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

    def execute(self, context):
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
            params.update(axis=self.axis, angle=_preset_angle(self.angle), steps=self.steps)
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
        for tool, label in (("array_linear", "线性阵列"), ("array_radial", "环形阵列"), ("revolve", "截面回转")):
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
