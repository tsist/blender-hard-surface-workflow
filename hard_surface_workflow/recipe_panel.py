"""Run one named object operation from a Blender Text data-block."""

import json
import math

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, FloatVectorProperty, StringProperty

from . import fillet_tools, geometry_audit, object_tools, surface_tools


class HSW_OT_object_recipe(bpy.types.Operator):
    bl_idname = "hard_surface.object_recipe"
    bl_label = "Run Hard Surface Recipe"
    bl_options = {"REGISTER", "UNDO"}

    tool: StringProperty(options={"HIDDEN"})
    text_name: StringProperty(name="JSON Text")

    @classmethod
    def poll(cls, context):
        return context.mode == "OBJECT" and context.object is not None

    def invoke(self, context, _event):
        return context.window_manager.invoke_props_dialog(self, width=440)

    def draw(self, context):
        self.layout.label(text=context.object.name)
        self.layout.prop_search(self, "text_name", bpy.data, "texts")
        self.layout.label(text="Use a JSON parameters object or a single hard_surface.stack operation.")

    def execute(self, context):
        document = bpy.data.texts.get(self.text_name)
        if document is None:
            self.report({"ERROR"}, "Select a JSON Text from the blend file")
            return {"CANCELLED"}
        try:
            params = json.loads(document.as_string())
            if not isinstance(params, dict):
                raise ValueError("Expected a JSON object")
            if "op" in params:
                if (params.get("op"), params.get("tool"), params.get("object")) != (
                    "hard_surface.stack", self.tool, context.object.name
                ):
                    raise ValueError("Operation, tool or active object does not match this recipe")
                params = params["params"]
            result = object_tools.execute(context.object, self.tool, params)
        except (ValueError, KeyError, RuntimeError, TypeError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        self.report({"INFO"}, f"{self.tool} — {result.get('output', context.object.name)}")
        return {"FINISHED"}


class HSW_PT_product_modeling(bpy.types.Panel):
    bl_idname = "VIEW3D_PT_hsw_product_modeling"
    bl_label = "Product Surfaces and Fit"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Hard Surface"

    def draw(self, context):
        layout = self.layout
        layout.operator("hard_surface.shell_panel_seat", text="Create Cover and Fixed Seat")
        layout.operator("hard_surface.shell_panel_seat_resize", text="Resize Cover and Seat")
        for name, spec in {**surface_tools.catalog(), **fillet_tools.catalog()}.items():
            layout.operator("hard_surface.object_recipe", text=spec["label"]).tool = name
        layout.operator("hard_surface.geometry_audit")


def _corner_notice(rows):
    """A missing measurement must not be reported as zero over the threshold."""
    reasons = {
        "unverified_edit_mode": "请先退出编辑模式",
        "unverified_transform": "变换不可逆",
        "unverified_corner_normals": "面角法线不可用",
        "unverified_triangles": "没有有效三角面",
    }
    messages = []
    angle = rows[0]["angle_deg"]
    warning = False
    groups = [("面角法线", rows)]
    for index, group in enumerate(zip(*(row["regions"] for row in rows)), start=1):
        groups.append((f"区域 {index}", group))
    for label, group in groups:
        tested = sum(row.get("tested_triangles", 0) for row in group)
        excluded = sum(row.get("excluded_triangles", 0) for row in group)
        states = {row["status"] for row in group}
        parts = []
        if tested:
            hits = sum(row.get("above_triangles", 0) for row in group)
            parts.append(f"已测 {tested} 片，{hits} 片超过 {angle:g}°")
        if excluded:
            parts.append(f"排除 {excluded} 片")
        missing = [reason for state, reason in reasons.items() if state in states]
        if missing:
            parts.append("未核实（" + "、".join(missing) + "）")
        if not tested and "empty_region" in states:
            parts.append("取样范围内没有三角面中心")
        warning = warning or not tested or bool(missing) or bool(excluded)
        messages.append(f"{label} · " + "，".join(parts) + "。")
    return ("WARNING" if warning else "INFO"), "".join(messages)


def _closure_notice(row):
    """Point to the actual triangulation in the requested representation."""
    failure = row.get("closure_failure")
    if not failure:
        return ""
    kind = failure["stage"]
    cause = {"edge_incidence": "三角边使用次数异常", "edge_orientation": "三角边绕序异常",
             "vertex_fan": "顶点邻域异常", "empty": "缺少三角面"}.get(kind, "闭合检查失败")
    samples = failure["samples"]
    if not samples:
        return cause
    first = samples[0]
    if "vertices" in first:
        a, b = first["vertices"]
        location = f"顶点 {a}–{b}，使用 {first['uses']} 次"
        faces = list(dict.fromkeys(first.get("faces", [])))
        if faces:
            location += "，面 " + "、".join(map(str, faces[:4]))
    else:
        location = f"顶点 {first['vertex']}"
    return f"{cause} {failure['count']} 处，首例{location}"


def _geometry_notice(records):
    """Keep area, crossings and coplanar coverage distinct for each requested layer."""
    messages = []
    warning = False
    for layer, label in (("EVALUATED", "求值网格"), ("SOURCE", "原笼")):
        rows = [obj[layer] for obj in records.values() if layer in obj]
        if not rows:
            continue
        faces = sum(row["area_mm2"]["faces"]["at_or_below"] for row in rows)
        triangles = sum(row["area_mm2"]["triangles"]["at_or_below"] for row in rows)
        issues = []
        # The same face index can mean different things on different objects.
        failures = [(name, _closure_notice(obj[layer])) for name, obj in records.items()
                    if layer in obj and obj[layer].get("closure_failure")]
        if failures:
            issues.append(f"{failures[0][0]} · {failures[0][1]}")
        checks = [row["self_intersection"] for row in rows if "self_intersection" in row]
        if any(c.get("strict_hits", c.get("strict_hits_lower_bound", 0)) for c in checks):
            issues.append("有自交")
        if any(c.get("overlapping_pairs", c.get("overlapping_pairs_lower_bound", 0))
               for c in (item["coplanar"] for item in checks)):
            issues.append("共面重叠")
        if any(c["status"] not in {"clear", "found"} or c["coplanar"]["status"] not in {"clear", "found"}
               or c["degenerate_triangles_excluded"] for c in checks):
            issues.append("自交检查不完整")
        warning = warning or bool(issues)
        if len(checks) != len(rows):
            issues.append("未查自交")
        state = "、".join(issues) or "未检出自交或共面重叠"
        messages.append(f"{label} · 小面 {faces}，小三角 {triangles}，{state}。")
        corners = [row["corner_normals"] for row in rows if "corner_normals" in row]
        if corners:
            level, notice = _corner_notice(corners)
            warning = warning or level == "WARNING"
            messages.append(notice)
    return ("WARNING" if warning else "INFO"), "".join(messages)


def _bore_notice(measurement):
    path = measurement.get("axial_clearance", {})
    if not path:
        return "WARNING", f"孔检查未完成 ({measurement['status']}). "
    section = measurement["sections"][0]
    # A slot can pull the fitted center far from the requested probe axis.
    # Through tests and the window limit always use the seed, never that fit.
    width = section.get("sampled_min_seed_clearance_diameter_mm")
    intro = f"指定轴断面采样净径 {width:.6f} mm。 " if width is not None else ""
    if section["status"] != "measured":
        intro += f"断面未核实 ({section['status']})。 "
    elif math.dist(section["seed_mm"], section["center_estimate_mm"]) > 1e-5:
        other = section["sampled_min_center_clearance_diameter_mm"]
        intro += f"另按估算中心采样 {other:.6f} mm，未用于通孔检查。 "
    wall = path.get("surface_limit")
    message = f"轴向射线 {path['status']}。 "
    warn = path["status"] != "clear_on_samples" or measurement["status"] != "measured"
    if wall:
        status = wall["status"]
        if "min_axis_distance_mm" in wall:
            message += f"窗口内壁到指定轴最短距离 {wall['min_axis_distance_mm']:.6f} mm。 "
        if status == "surface_inside_radius":
            message += f"孔壁侵入指定半径 {-wall['radial_margin_mm']:.6f} mm。 "
        elif status == "surface_outside_radius":
            message += f"窗口内径向余量 {wall['radial_margin_mm']:.6f} mm。 "
        elif status == "within_tolerance":
            message += "接近相切，请查数值误差和见证点。 "
        else:
            message += f"检查指定轴与窗口 ({status})。 "
        warn |= status != "surface_outside_radius"
    return ("WARNING" if warn else "INFO"), intro + message


def _recipe_notice(result):
    """Include through tests from a JSON recipe, even when self-intersection is off."""
    level, summary = _geometry_notice(result["objects"])
    bores = [row for item in result.get("measurements", []) if item["kind"] == "BORE"
             for row in item["representations"].values()]
    if bores:
        warnings = sum(_bore_notice(row)[0] == "WARNING" for row in bores)
        inside = sum(row.get("axial_clearance", {}).get("surface_limit", {}).get("status")
                     == "surface_inside_radius" for row in bores)
        summary += f"孔检查 {len(bores)} 项，需复查 {warnings} 项，其中孔壁侵入 {inside} 项。"
        if warnings:
            level = "WARNING"
    return level, summary


class HSW_OT_geometry_audit(bpy.types.Operator):
    bl_idname = "hard_surface.geometry_audit"
    bl_label = "Inspect Geometry and Fit"
    bl_options = {"REGISTER", "UNDO"}

    text_name: StringProperty(name="Probe JSON Text")
    evaluated_only: BoolProperty(
        name="仅检查求值网格", default=False,
        description="检查当前帧的修改器结果。仅有轮廓线的旋转件等没有原笼面时可选。指定 JSON 文本后按文本执行",
    )
    mode: EnumProperty(name="Inspect", items=[
        ("OBJECTS", "Selected meshes / JSON recipe", "Inspect selected meshes, or use a saved probe recipe"),
        ("PAIR", "Crossings between two meshes", "Compare the two selected evaluated surfaces"),
        ("BORE", "Bore at 3D Cursor", "Place the cursor inside the hole at the section to measure"),
        ("WALL", "Wall thickness at 3D Cursor", "Place the cursor near the face whose normal defines thickness"),
        ("NORMALS", "面角法线偏角", "检查所选网格求值结果的面角法线与三角面方向，仅供定位"),
    ])
    corner_angle_deg: FloatProperty(name="统计大于此角度的三角面 (°)", default=40., min=0., max=180.)
    corner_region: BoolProperty(name="另查游标附近", default=False)
    corner_radius_mm: FloatProperty(name="范围半径 (mm)", default=3.5, min=1e-5, max=1e9, precision=5)
    bore_axis: FloatVectorProperty(name="Hole Axis (World XYZ)", size=3, default=(0, 0, 1))
    half_depth_mm: FloatProperty(name="Axial Half-Range (mm)", default=10, min=0.0001)
    search_mm: FloatProperty(name="Search Range (mm)", default=10, min=0.0001)
    through_radius_mm: FloatProperty(
        name="Through Test Radius (mm)", default=0, min=0, precision=6,
        description="正值另查轴向窗口内孔壁相对指定轴的最小径向余量。零只测中心射线",
    )
    wall_limit_mm: FloatProperty(name="Max Wall Thickness (mm)", default=10, min=0.0001)

    def invoke(self, context, _event):
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "mode")
        if self.mode == "OBJECTS":
            layout.prop_search(self, "text_name", bpy.data, "texts")
            if not self.text_name:
                layout.prop(self, "evaluated_only")
                layout.label(text="检查所选网格的相交情况与最小面积")
        elif self.mode == "NORMALS":
            layout.prop(self, "corner_angle_deg")
            layout.prop(self, "corner_region")
            if self.corner_region:
                layout.prop(self, "corner_radius_mm")
                layout.label(text="按三角面中心是否在游标球内取样")
            layout.label(text="仅查求值网格。偏角用于定位，请结合反光复核")
        elif self.mode == "PAIR":
            layout.label(text="Select exactly two meshes to compare at the current frame.")
        else:
            layout.label(text="Active mesh, evaluated geometry, world millimetres.")
            layout.prop(self, "search_mm")
            if self.mode == "WALL":
                layout.prop(self, "wall_limit_mm")
            else:
                layout.prop(self, "bore_axis")
                layout.prop(self, "half_depth_mm")
                layout.prop(self, "through_radius_mm")
                layout.label(text="沿指定轴查通孔，断面净径只代表采样方向")
                layout.label(text="正半径另查窗口内壁到指定轴的最短距离")

    def _request(self, context):
        names = sorted(o.name for o in context.selected_objects if o.type == "MESH")
        if self.mode == "OBJECTS":
            if self.text_name:
                return json.loads(bpy.data.texts[self.text_name].as_string())
            if self.evaluated_only:
                return {"objects": names, "representations": ["EVALUATED"]}
            return {"objects": names}
        if self.mode == "NORMALS":
            options = {"angle_deg": self.corner_angle_deg}
            if self.corner_region:
                scene = context.scene
                scale = scene.unit_settings.scale_length * 1000
                point = [float(v) * scale for v in scene.cursor.location]
                # The RNA float nearest to the schema minimum is very slightly smaller.
                radius = max(self.corner_radius_mm, 1e-5)
                options["regions"] = [{"point_mm": point, "radius_mm": radius}]
            return {"objects": names, "representations": ["EVALUATED"], "self_intersection": False,
                    "corner_normals": options}
        if self.mode == "PAIR":
            if len(names) != 2:
                raise ValueError("Select exactly two mesh objects")
            return {"objects": names, "representations": ["EVALUATED"], "self_intersection": False, "pairs": [names]}
        obj = context.object
        if not obj or obj.type != "MESH":
            raise ValueError("Choose the active mesh to measure")
        scene = context.scene
        point = list(scene.cursor.location * (scene.unit_settings.scale_length * 1000))
        measurement = {"kind": self.mode, "object": obj.name, "point_mm": point}
        if self.mode == "WALL":
            measurement.update(max_search_mm=self.search_mm, max_thickness_mm=self.wall_limit_mm)
        else:
            measurement.update(direction=list(self.bore_axis), stations_mm=[0], max_radius_mm=self.search_mm,
                               axial_window_mm=[-self.half_depth_mm, self.half_depth_mm],
                               through_radius_mm=self.through_radius_mm)
        return {"objects": [obj.name], "representations": ["EVALUATED"], "self_intersection": False,
                "measurements": [measurement]}

    def execute(self, context):
        try:
            result = geometry_audit.run(self._request(context))
        except (ValueError, KeyError, RuntimeError, TypeError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        report = bpy.data.texts.new("Hard Surface Geometry Audit.json")
        report.write(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        summary = ""
        level = "INFO"
        if self.mode == "OBJECTS":
            level, summary = _recipe_notice(result)
        elif self.mode == "NORMALS":
            level, summary = _corner_notice([v["EVALUATED"]["corner_normals"] for v in result["objects"].values()])
        elif self.mode == "PAIR":
            pair = result["pairs"][0]["representations"]["EVALUATED"]
            overlap = pair.get("coplanar", {})
            summary = (f"Crossings {pair.get('strict_hits', '?')} ({pair['status']}), "
                       f"coplanar pairs {overlap.get('overlapping_pairs', '?')} ({overlap.get('status', '?')}). ")
        elif self.mode in {"BORE", "WALL"}:
            measurement = result["measurements"][0]["representations"]["EVALUATED"]
            summary = measurement["status"] + ". "
            failure = _closure_notice(result["objects"][context.object.name]["EVALUATED"])
            if failure:
                level = "WARNING"
                summary = f"求值网格未通过闭合检查，无法测量。{failure}。"
            elif self.mode == "WALL" and "thickness_mm" in measurement:
                summary = f"Wall {measurement['thickness_mm']:.6g} mm. "
            elif self.mode == "BORE":
                level, summary = _bore_notice(measurement)
        self.report({level}, f"{summary}Text Editor: {report.name}")
        return {"FINISHED"}


def register(*, include_panels=True):
    bpy.utils.register_class(HSW_OT_object_recipe)
    bpy.utils.register_class(HSW_OT_geometry_audit)
    if include_panels:
        bpy.utils.register_class(HSW_PT_product_modeling)


def unregister():
    if HSW_PT_product_modeling.is_registered:
        bpy.utils.unregister_class(HSW_PT_product_modeling)
    bpy.utils.unregister_class(HSW_OT_geometry_audit)
    bpy.utils.unregister_class(HSW_OT_object_recipe)
