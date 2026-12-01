"""Stage-based H·硬面 workspace backed by the existing modeling operators."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import bpy
from bpy.app.handlers import persistent
from bpy.props import (
    BoolProperty, CollectionProperty, EnumProperty, FloatProperty, FloatVectorProperty,
    IntProperty, IntVectorProperty, PointerProperty, StringProperty,
)
from bpy_extras.io_utils import ExportHelper

from . import (
    draw_tools, face_flow_panel, face_flow_reference_panel, loop_cut_modal, profiles, recipe_panel,
    reference_contour, review_grid, stack_panel, surface_sweep, surface_sweep_panel,
    workbench_worker,
)
from .panel import ui as mesh_panel
from ._ui_kit import (
    BackgroundJobRunner, HUDManager, IconPack, SidebarDock,
    draw_heavy_workspace_header, ensure_object_mode, get_theme, primary_button,
    progress_card, prop_column, section_panel, status_banner,
)


DOMAIN = "hard-surface"
THEME = get_theme(DOMAIN)
_ICONS = IconPack(DOMAIN)
_RUNNER = BackgroundJobRunner(DOMAIN)
SETTINGS = "hsw_workbench"
_TEMP = None
_JOB_SCENE = None

_STAGES = (
    ("FORM", "构型", "轮廓、切刀与布尔切片"),
    ("FLOW", "面流", "贴面扫掠、控制笼与面流"),
    ("STACK", "堆栈", "修改器叠放、造型配方与参数"),
    ("REVIEW", "审核", "拓扑、几何和多视角检查"),
)
_LEVELS = (
    ("DAILY", "日常", "显示当前工序的高频动作"),
    ("ADVANCED", "进阶", "展开当前工序的完整选项"),
)


class HSW_PG_sweep_station(bpy.types.PropertyGroup):
    name: StringProperty(name="站位名称")
    position_mm: FloatVectorProperty(name="世界坐标（毫米）", size=3, precision=3)
    locked: BoolProperty(name="锁定")
    corner: EnumProperty(name="转角", items=(
        ("STRAIGHT", "直行", "保持直线"), ("ROUND", "圆角", "按半径过渡"),
        ("MITER", "斜接", "按夹角限制过渡"),
    ))
    radius_mm: FloatProperty(name="弯曲半径（毫米）", default=5, min=0.01, max=1000)
    miter_limit_deg: FloatProperty(name="斜接上限（度）", default=120, min=1, max=175)


class HSW_PG_workbench(bpy.types.PropertyGroup):
    stage: EnumProperty(name="工序", items=_STAGES, default="FORM")
    level: EnumProperty(name="操作档位", items=_LEVELS, default="DAILY")
    last_report: StringProperty()
    last_report_kind: StringProperty(default="INFO")
    reference_path: StringProperty(name="参考图文件", subtype="FILE_PATH")
    reference_pixel: IntVectorProperty(name="左上原点像素", size=2, min=0)
    sweep_name: StringProperty(name="扫掠件名称", default="贴面扫掠")
    sweep_stations: CollectionProperty(type=HSW_PG_sweep_station)
    sweep_profile: EnumProperty(name="截面", items=(
        ("RECTANGLE", "矩形", "矩形实心截面"), ("PIPE", "空心管", "圆形空心截面"),
    ))
    sweep_width: FloatProperty(name="宽度（毫米）", default=4, min=0.01, max=200)
    sweep_height: FloatProperty(name="高度（毫米）", default=2, min=0.01, max=200)
    sweep_diameter: FloatProperty(name="外径（毫米）", default=6, min=0.04, max=200)
    sweep_wall: FloatProperty(name="壁厚（毫米）", default=1, min=0.01, max=100)
    sweep_gap: FloatProperty(name="表面间隙（毫米）", default=0.1, min=0, max=100)
    sweep_sample: FloatProperty(name="站间采样（毫米）", default=1.5, min=0.025, max=20)
    sweep_ray: FloatVectorProperty(name="投射方向", default=(0, 0, -1), size=3)
    sweep_normal: FloatVectorProperty(name="母壳外法线", default=(0, 0, 1), size=3)
    sweep_max_distance: FloatProperty(name="投射距离（毫米）", default=80, min=0.001, max=10000)
    sweep_max_normal_angle: FloatProperty(name="允许法线偏角（度）", default=45, min=1, max=89)
    sweep_closed: BoolProperty(name="首尾闭合")
    sweep_uv: BoolProperty(name="生成纵向 UV")


def _settings(scene):
    return getattr(scene, SETTINGS)


def _status(scene, message, kind="INFO"):
    settings = _settings(scene)
    settings.last_report = message
    settings.last_report_kind = kind


def sweep_parameters(context):
    state = _settings(context.scene)
    stations = []
    count = len(state.sweep_stations)
    for index, station in enumerate(state.sweep_stations):
        endpoint = not state.sweep_closed and index in {0, count - 1}
        record = {"name": station.name, "position_mm": list(station.position_mm),
                  "locked": endpoint or station.locked, "corner": "STRAIGHT" if endpoint else station.corner}
        if record["corner"] == "ROUND":
            record["radius_mm"] = station.radius_mm
        elif record["corner"] == "MITER":
            record["miter_limit_deg"] = station.miter_limit_deg
        stations.append(record)
    minimum = 3 if state.sweep_closed else 2
    if not minimum <= count <= 64:
        raise ValueError(f"请使用三维游标添加 {minimum} 至 64 个扫掠站位")
    profile = {"type": state.sweep_profile}
    if state.sweep_profile == "RECTANGLE":
        profile.update(width_mm=state.sweep_width, height_mm=state.sweep_height)
    else:
        profile.update(outer_diameter_mm=state.sweep_diameter, wall_mm=state.sweep_wall)
    return {"name": state.sweep_name, "stations": stations, "profile": profile,
            "ray_direction": list(state.sweep_ray), "outward_normal": list(state.sweep_normal),
            "max_distance_mm": state.sweep_max_distance, "max_jump_mm": max(4, 2 * state.sweep_sample),
            "max_normal_angle_deg": state.sweep_max_normal_angle,
            "sampling_mm": state.sweep_sample, "gap_mm": state.sweep_gap,
            "min_clearance_mm": 0, "gap_tolerance_mm": 0.04,
            "dimensional_tolerance_mm": 0.1, "closed_loop": state.sweep_closed, "orthogonal_uv": state.sweep_uv}


class HSW_OT_sweep_station(bpy.types.Operator):
    bl_idname = "hard_surface.workbench_sweep_station"
    bl_label = "设置扫掠站位"
    bl_options = {"REGISTER", "UNDO"}
    remove_index: IntProperty(default=-1, min=-1)

    def execute(self, context):
        stations = _settings(context.scene).sweep_stations
        if self.remove_index >= 0:
            if self.remove_index >= len(stations):
                return {"CANCELLED"}
            stations.remove(self.remove_index)
        else:
            index = len(stations) + 1
            while stations.get(f"站位 {index}") is not None:
                index += 1
            station = stations.add()
            station.name = f"站位 {index}"
            station.position_mm = tuple(context.scene.cursor.location / surface_sweep.MM)
        return {"FINISHED"}


class HSW_OT_bind_reference_pixel(bpy.types.Operator):
    bl_idname = "hard_surface.workbench_bind_reference"
    bl_label = "绑定参考像素"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        settings = _settings(context.scene)
        image = None
        try:
            if not settings.reference_path:
                raise ValueError("请先选择参考图文件")
            path = bpy.path.abspath(settings.reference_path)
            image = bpy.data.images.load(path, check_existing=True)
            face_flow_reference_panel.bind_pixel(context, image, settings.reference_pixel)
            image.use_fake_user = True
        except (ValueError, OSError, RuntimeError) as error:
            _status(context.scene, f"无法绑定参考图：{error}", "ERROR")
            return {"CANCELLED"}
        _status(context.scene, f"已绑定参考地标 {image.name}", "OK")
        return {"FINISHED"}


def _cleanup_job():
    global _TEMP, _JOB_SCENE
    if _TEMP is not None:
        _TEMP.cleanup()
        _TEMP = None
    _JOB_SCENE = None


@persistent
def _stop_on_load(_unused):
    _RUNNER.cleanup()
    _cleanup_job()


class HSW_OT_background_review(bpy.types.Operator, ExportHelper):
    bl_idname = "hard_surface.workbench_review_grid"
    bl_label = "后台生成多视角检查图"
    bl_description = "用 Blender 后台进程渲染检查图，当前视口可继续编辑"
    filename_ext = ".png"
    filter_glob: StringProperty(default="*.png", options={"HIDDEN"})

    def execute(self, context):
        global _TEMP, _JOB_SCENE
        scene = context.scene
        if _RUNNER.running:
            return {"CANCELLED"}
        try:
            if not self.filepath:
                raise ValueError("请选择检查图输出位置")
            params = review_grid.ui_request(context, self.filepath)
            output = Path(params["output"]).resolve()
            if output.suffix.lower() != ".png":
                output = output.with_suffix(".png")
            if not output.parent.is_dir() or output.exists():
                raise ValueError("请在现有目录中为检查图选择新文件名")
            params["output"] = str(output)
            _TEMP = TemporaryDirectory(prefix="hsw_review_", dir=output.parent, ignore_cleanup_errors=True)
            directory = Path(_TEMP.name)
            source, req, status, result, log = [
                directory / name for name in ("snapshot.blend", "request.json", "status.json", "result.json", "worker.log")
            ]
            with ensure_object_mode(context):
                if bpy.ops.wm.save_as_mainfile(filepath=str(source), copy=True, check_existing=False) != {"FINISHED"}:
                    raise RuntimeError("无法为检查图保存工程快照")
            workbench_worker.write_json(req, {
                "scene": scene.name, "view_layer": context.view_layer.name, "params": params,
            })
            scene_uid = scene.session_uid
            _JOB_SCENE = scene

            def complete(ok, payload):
                try:
                    live = next((item for item in bpy.data.scenes if item.session_uid == scene_uid), None)
                    if live is None:
                        return
                    if ok and output.is_file():
                        _status(live, f"多视角检查图已保存至 {output}", "OK")
                    else:
                        _status(live, f"检查图生成失败：{payload.get('error') or '后台进程未完成'}", "ERROR")
                finally:
                    _cleanup_job()

            _RUNNER.start([
                bpy.app.binary_path, "--background", "--factory-startup", "--offline-mode", "--disable-autoexec",
                str(source), "--python-exit-code", "1", "--python", str(Path(workbench_worker.__file__)),
                "--", str(req), str(status), str(result), str(log),
            ], label="生成多视角检查图", status_file=status, result_file=result, on_complete=complete)
            _status(scene, "正在后台生成多视角检查图", "RUNNING")
        except (ValueError, RuntimeError, OSError) as error:
            _cleanup_job()
            _status(scene, str(error), "ERROR")
            return {"CANCELLED"}
        return {"FINISHED"}


class HSW_OT_cancel_review(bpy.types.Operator):
    bl_idname = "hard_surface.workbench_cancel_review"
    bl_label = "取消生成检查图"

    def execute(self, context):
        scene = _JOB_SCENE or context.scene
        if _RUNNER.cancel():
            _RUNNER.cleanup()
            _cleanup_job()
            _status(scene, "已取消生成多视角检查图", "WARN")
        return {"FINISHED"}


def _section(layout, key, title, icon, *, closed=True):
    return section_panel(layout, f"HSW_{key}", title, icon_value=_ICONS.action_id(icon),
                         default_closed=closed)[1]


def _legacy(layout, context, panel):
    if "poll" not in panel.__dict__ or panel.poll(context):
        panel.draw(SimpleNamespace(layout=layout), context)
    else:
        layout.label(text="请在物体模式下选择可编辑网格", icon="INFO")


def _surface_path(layout, settings, *, advanced):
    controls = prop_column(layout)
    controls.prop(settings, "operation", text="切割方式")
    if advanced:
        for name in ("direction_mode", "margin", "cutter_name"):
            controls.prop(settings, name)
        if settings.direction_mode == "CUSTOM":
            controls.prop(settings, "direction")
    operator = primary_button(layout, draw_tools.TOOL_OPERATOR, "绘制轮廓并创建切刀",
                              icon_value=_ICONS.action_id("cutter_bool"))
    operator.mode, operator.operation = "CUTTER", settings.operation
    operator.direction_mode, operator.direction = settings.direction_mode, settings.direction
    operator.margin, operator.cutter_name = settings.margin, settings.cutter_name
    row = layout.row(align=True)
    operator = row.operator(draw_tools.TOOL_OPERATOR, text="只绘制轮廓")
    operator.mode, operator.direction_mode, operator.direction = "PATH", settings.direction_mode, settings.direction
    row.operator(draw_tools.TOOL_UPDATE_OPERATOR, text="更新现有切刀")


def _draw_form(layout, context, _state, advanced):
    _surface_path(layout, context.scene.hsw_surface_path, advanced=advanced)
    row = layout.row(align=True)
    row.operator("hard_surface.reference_contour", text="从参考图取轮廓", icon="IMAGE_REFERENCE")
    boolean = row.operator("hard_surface.stack_boolean", text="精确切片")
    boolean.action, boolean.hide_cutter_render = "SLICE", True
    if advanced and (body := _section(layout, "profiles", "工作平面与尺寸刀体", "cutter_bool")) is not None:
        _legacy(body, context, profiles.VIEW3D_PT_hsw_profiles)
    if advanced and (body := _section(layout, "bool", "布尔绑定与切刀引用", "cutter_bool")) is not None:
        boolean = body.operator("hard_surface.stack_boolean", text="添加布尔修改器")
        boolean.action, boolean.hide_cutter_render = "BATCH", True
        body.operator("hard_surface.stack_boolean", text="查找切刀使用者").action = "CONSUMERS"
        body.operator("hard_surface.shell_extract", text="提取所选面")


def _draw_sweep(layout, context, state, *, advanced):
    active = context.active_object
    if active is not None and surface_sweep.find_output(active) is None and active.type == "MESH":
        controls = prop_column(layout)
        controls.prop(state, "sweep_name")
        controls.prop(state, "sweep_profile")
        profile_fields = ("sweep_width", "sweep_height") if state.sweep_profile == "RECTANGLE" else (
            "sweep_diameter", "sweep_wall")
        for name in (*profile_fields, "sweep_gap"):
            controls.prop(state, name)
        layout.operator("hard_surface.workbench_sweep_station", text="从三维游标添加站位", icon="ADD")
        for index, station in enumerate(state.sweep_stations):
            endpoint = not state.sweep_closed and index in {0, len(state.sweep_stations) - 1}
            row = layout.row(align=True)
            row.prop(station, "name", text="")
            if endpoint:
                row.label(text="", icon="LOCKED")
            else:
                row.prop(station, "locked", text="", icon="LOCKED" if station.locked else "UNLOCKED")
            row.operator("hard_surface.workbench_sweep_station", text="", icon="X").remove_index = index
            group = prop_column(layout)
            group.prop(station, "position_mm")
            if endpoint:
                continue
            group.prop(station, "corner")
            if station.corner == "ROUND":
                group.prop(station, "radius_mm")
            elif station.corner == "MITER":
                group.prop(station, "miter_limit_deg")
        if advanced:
            for field in ("sweep_closed", "sweep_uv", "sweep_sample", "sweep_ray", "sweep_normal",
                          "sweep_max_distance", "sweep_max_normal_angle"):
                prop_column(layout).prop(state, field)
            layout.prop_search(context.window_manager, surface_sweep_panel._TEXT, bpy.data, "texts",
                               text="外部配方文本")
    surface_sweep_panel.draw_controls(layout, context)


def _draw_flow(layout, context, state, advanced):
    primary_button(layout, "hsw.face_flow_run", "扫描面流与高价极点",
                   icon_value=_ICONS.action_id("face_flow")).operation = "SCAN"
    row = layout.row(align=True)
    row.operator("hsw.face_flow_wire", text="启用线框叠加")
    row.operator("hsw.face_flow_clear", text="清除检查标记")
    if context.mode == "EDIT_MESH":
        row = layout.row()
        row.operator_context = "INVOKE_DEFAULT"
        row.operator(loop_cut_modal.OPERATOR, icon="EDGESEL")
    sweep = _section(layout, "sweep", "贴面扫掠", "surface_sweep", closed=False)
    if sweep is not None:
        _draw_sweep(sweep, context, state, advanced=advanced)
    if advanced and (body := _section(layout, "trace", "面流追踪与扫描阈值", "face_flow")) is not None:
        _legacy(body, context, face_flow_panel.HSW_PT_face_flow)
    if advanced and (body := _section(layout, "image", "参考图地标", "face_flow")) is not None:
        controls = prop_column(body)
        controls.prop(state, "reference_path")
        controls.prop(state, "reference_pixel")
        row = body.row(align=True)
        row.operator("hard_surface.workbench_bind_reference", icon="IMAGE_DATA")
        row.operator("hsw.reference_image_clear", text="", icon="X")
    if advanced and (body := _section(layout, "edit", "网格工具与选区", "face_flow")) is not None:
        for panel in (mesh_panel.VIEW3D_PT_hard_surface, mesh_panel.VIEW3D_PT_hard_surface_parameters,
                      mesh_panel.VIEW3D_PT_hard_surface_selection, mesh_panel.VIEW3D_PT_hard_surface_run):
            _legacy(body, context, panel)


def _draw_stack(layout, context, _state, advanced):
    for names in ((("BEVEL", "添加倒角"), ("WEIGHTED_NORMAL", "添加加权法线")),
                  (("MIRROR", "添加镜像"), ("SOLIDIFY", "添加实体化"))):
        row = layout.row(align=True)
        for kind, title in names:
            operator = row.operator("hard_surface.stack_params", text=title,
                                    icon_value=_ICONS.action_id("modifier_stack"))
            operator.action, operator.modifier_type = "ADD", kind
    layout.operator("hard_surface.reset_params", text="重置当前工具参数")
    if advanced and (body := _section(layout, "modifiers", "修改器顺序与预设", "modifier_stack")) is not None:
        _legacy(body, context, stack_panel.VIEW3D_PT_hard_surface_stack)
    if advanced and (body := _section(layout, "recipes", "产品曲面与装配配方", "modifier_stack")) is not None:
        _legacy(body, context, recipe_panel.HSW_PT_product_modeling)


def _draw_review(layout, context, _state, advanced):
    settings = getattr(context.scene, review_grid.SETTINGS_NAME)
    controls = prop_column(layout)
    for field in ("display", "layout", "target"):
        controls.prop(settings, field)
    if settings.target == "COLLECTION":
        controls.prop(settings, "collection")
    primary_button(layout, "hard_surface.workbench_review_grid", "后台生成多视角检查图",
                   icon_value=_ICONS.action_id("review_grid"), enabled=not _RUNNER.running)
    row = layout.row(align=True)
    row.operator("hard_surface.geometry_audit", text="几何与装配检查", icon="VIEWZOOM")
    row.operator("hsw.face_flow_run", text="面流体检").operation = "SCAN"
    if advanced and (body := _section(layout, "review_options", "机位、细分和输出设置", "review_grid")) is not None:
        review_grid.draw_settings(body, settings)


_DRAW = {"FORM": _draw_form, "FLOW": _draw_flow, "STACK": _draw_stack, "REVIEW": _draw_review}


class HSW_PT_workbench(bpy.types.Panel):
    bl_idname = "VIEW3D_PT_hsw_workbench"
    bl_label = "硬表面工作台"
    bl_space_type = THEME.editor_space
    bl_region_type = "UI"
    bl_category = THEME.tab_label
    bl_options = {"HIDE_HEADER"}

    def draw(self, context):
        layout = self.layout
        settings = _settings(context.scene)
        draw_heavy_workspace_header(layout, DOMAIN, _ICONS, settings, stage_prop="stage", level_prop="level")
        if _RUNNER.running:
            progress_card(layout, DOMAIN, _ICONS, text=_RUNNER.detail or _RUNNER.label,
                          factor=_RUNNER.progress, cancel_operator="hard_surface.workbench_cancel_review")
        _DRAW[settings.stage](layout, context, settings, settings.level == "ADVANCED")
        status_banner(layout, context, settings.last_report, kind=settings.last_report_kind, icon_pack=_ICONS)


_CLASSES = (
    HSW_PG_sweep_station, HSW_PG_workbench, HSW_OT_sweep_station, HSW_OT_bind_reference_pixel,
    HSW_OT_background_review, HSW_OT_cancel_review, HSW_PT_workbench,
)


def register():
    _ICONS.register()
    try:
        for cls in _CLASSES:
            bpy.utils.register_class(cls)
        setattr(bpy.types.Scene, SETTINGS, PointerProperty(type=HSW_PG_workbench))
        SidebarDock.register_plugin(DOMAIN, _ICONS.icons_dir)
        bpy.app.handlers.load_pre.append(_stop_on_load)
    except Exception:
        unregister()
        raise


def unregister():
    if _stop_on_load in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(_stop_on_load)
    _stop_on_load(None)
    SidebarDock.unregister_plugin(DOMAIN)
    HUDManager.clear(DOMAIN)
    if hasattr(bpy.types.Scene, SETTINGS):
        delattr(bpy.types.Scene, SETTINGS)
    for cls in reversed(_CLASSES):
        if cls.is_registered:
            bpy.utils.unregister_class(cls)
    _ICONS.unregister()
