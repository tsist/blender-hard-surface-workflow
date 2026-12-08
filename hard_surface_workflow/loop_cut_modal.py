"""Cursor-driven preview and repeated commits for the shared loop-cut tool."""

import bmesh
import bpy
import gpu
from bpy.app.handlers import persistent
from bpy_extras import view3d_utils
from gpu_extras.batch import batch_for_shader
from mathutils import Vector
from mathutils.bvhtree import BVHTree

from . import core, mesh_precision_tools


OPERATOR = "hard_surface.loop_cut_interactive"
_TOOL = "native.loop_cut_slide"
_ACTIVE = {}
_KEYMAP_ITEMS = []
_DEFAULT_COLOR = (0.18, 0.85, 0.66, 1.0)
_SHAPE_COLOR = (0.37, 0.73, 1.0, 1.0)
_NAVIGATION = {
    "TRACKPADPAN", "TRACKPADZOOM", "MOUSEROTATE", "MOUSESMARTZOOM",
    "NUMPAD0", "NUMPAD1", "NUMPAD2", "NUMPAD3", "NUMPAD4", "NUMPAD5", "NUMPAD6",
    "NUMPAD7", "NUMPAD8", "NUMPAD9", "NUMPADPLUS", "NUMPADMINUS", "NUMPAD_PERIOD",
    "WHEELINMOUSE", "WHEELOUTMOUSE", "HOME",
}
_ALT_KEYS = {"LEFT_ALT", "RIGHT_ALT"}
_MODIFIER_KEYS = {"LEFT_CTRL", "RIGHT_CTRL", "LEFT_SHIFT", "RIGHT_SHIFT"} | _ALT_KEYS
_PICK_NEIGHBORS = ((0, 0), (5, 0), (-5, 0), (0, 5), (0, -5))
_OVERLAYS = {"UI", "TOOLS", "HEADER", "TOOL_HEADER", "HUD"}


def _project_edge(region, view, mouse, world_a, world_b):
    """Measure the screen-space distance and recover the point along the 3D edge."""
    screen_a = view3d_utils.location_3d_to_region_2d(region, view, world_a)
    screen_b = view3d_utils.location_3d_to_region_2d(region, view, world_b)
    if screen_a is None or screen_b is None:
        return None
    edge = screen_b - screen_a
    if edge.length_squared < 1e-8:
        return None
    projected = min(1.0, max(0.0, (mouse - screen_a).dot(edge) / edge.length_squared))
    projection = view.perspective_matrix
    weight_a = (projection @ world_a.to_4d()).w
    weight_b = (projection @ world_b.to_4d()).w
    factor = projected * weight_a / ((1.0 - projected) * weight_b + projected * weight_a)
    return (mouse - screen_a - projected * edge).length_squared, min(0.9999, max(0.0001, factor))


def _draw_preview(operator):
    if bpy.context.area != operator.area or bpy.context.region != operator.region or not operator.points:
        return
    if operator.batch is None:
        operator.shader = gpu.shader.from_builtin("POLYLINE_UNIFORM_COLOR")
        operator.batch = batch_for_shader(operator.shader, "LINES", {"pos": operator.points})
    shader = operator.shader
    previous_depth = gpu.state.depth_test_get()
    try:
        gpu.state.depth_test_set("NONE")
        shader.bind()
        shader.uniform_float("viewportSize", gpu.state.viewport_get()[2:])
        shader.uniform_float("lineWidth", 2.5)
        shader.uniform_float("color", _SHAPE_COLOR if operator.settings["preserve_shape"] else _DEFAULT_COLOR)
        operator.batch.draw(shader)
    finally:
        gpu.state.depth_test_set(previous_depth)


class HSW_OT_loop_cut_interactive(bpy.types.Operator):
    bl_idname = OPERATOR
    bl_label = "实时环切"
    bl_description = "预览鼠标位置并单击插入环线，可连续切线、等距或贴合曲面"
    # Each accepted click adds its own edit-mesh undo step.
    bl_options = {"BLOCKING"}

    @classmethod
    def poll(cls, context):
        return (context.mode == "EDIT_MESH" and context.area is not None and
                context.area.type == "VIEW_3D" and len(context.objects_in_mode) == 1)

    def invoke(self, context, event):
        window_id = context.window.as_pointer()
        if window_id in _ACTIVE:
            return {"CANCELLED"}
        if context.space_data.region_quadviews:
            self.report({"WARNING"}, "请在单视图中使用实时环切")
            return {"CANCELLED"}
        self.area, self.workspace = context.area, context.workspace
        self.region = next(region for region in self.area.regions if region.type == "WINDOW")
        self.view = context.space_data.region_3d
        self.window_id = window_id
        self.object_id = context.edit_object.session_uid
        self.handle = None
        self.cuts = 1
        self.flip = self.pin_shape = False
        self.ignore_launch_alt = event.type == "R" and event.alt
        self.settings = None
        self.seed = None
        self.preview_sha256 = None
        self.points = ()
        self.batch = None
        self.error = ""
        self.linear_fallbacks = 0
        try:
            core._available(context.edit_object)
            self._build_cage(context.edit_object)
            self._refresh(context, event)
            self.handle = bpy.types.SpaceView3D.draw_handler_add(_draw_preview, (self,), "WINDOW", "POST_VIEW")
            context.window_manager.modal_handler_add(self)
            _ACTIVE[window_id] = self
        except (ValueError, RuntimeError, ReferenceError) as error:
            self.cancel(context)
            self.report({"WARNING"}, str(error))
            return {"CANCELLED"}
        return {"RUNNING_MODAL"}

    def cancel(self, _context):
        if self.handle is not None:
            bpy.types.SpaceView3D.draw_handler_remove(self.handle, "WINDOW")
            self.handle = None
        if _ACTIVE.get(self.window_id) is self:
            del _ACTIVE[self.window_id]
        try:
            self.workspace.status_text_set(None)
            self.area.tag_redraw()
        except ReferenceError:
            pass

    def _build_cage(self, obj):
        mesh = bmesh.from_edit_mesh(obj.data)
        for sequence in (mesh.verts, mesh.edges, mesh.faces):
            sequence.ensure_lookup_table()
            sequence.index_update()
        coordinates = [vertex.co.copy() for vertex in mesh.verts]
        polygons, self.face_indices = [], []
        self.source_corners = 0
        for face in mesh.faces:
            self.source_corners += len(face.verts)
            if not face.hide:
                polygons.append(tuple(vertex.index for vertex in face.verts))
                self.face_indices.append(face.index)
        self.cage = BVHTree.FromPolygons(coordinates, polygons) if polygons else None

    def _within_view(self, event):
        x, y = event.mouse_x, event.mouse_y
        if not (self.region.x <= x < self.region.x + self.region.width and
                self.region.y <= y < self.region.y + self.region.height):
            return False
        return not any(region.type in _OVERLAYS and region.width > 1 and region.height > 1 and
                       region.x <= x < region.x + region.width and
                       region.y <= y < region.y + region.height for region in self.area.regions)

    def _target(self, context, event):
        if self.cage is None or not self._within_view(event):
            return None
        mouse = Vector((event.mouse_x - self.region.x, event.mouse_y - self.region.y))
        obj = context.edit_object
        mesh = bmesh.from_edit_mesh(obj.data)
        matrix = obj.matrix_world
        inverse = matrix.inverted()
        linear = inverse.to_3x3()
        for dx, dy in _PICK_NEIGHBORS:
            probe = mouse + Vector((dx, dy))
            ray_direction = view3d_utils.region_2d_to_vector_3d(self.region, self.view, probe)
            ray_origin = view3d_utils.region_2d_to_origin_3d(self.region, self.view, probe)
            _, _, hit_index, _ = self.cage.ray_cast(inverse @ ray_origin, linear @ ray_direction)
            if hit_index is not None:
                break
        else:
            return None
        face = mesh.faces[self.face_indices[hit_index]]
        if face.hide or len(face.verts) != 4:
            return None
        candidates = []
        for edge in face.edges:
            if edge.hide or any(vertex.hide for vertex in edge.verts):
                continue
            first, last = sorted(edge.verts, key=lambda vertex: vertex.index)
            result = _project_edge(self.region, self.view, mouse, matrix @ first.co, matrix @ last.co)
            if result is not None:
                distance, factor = result
                candidates.append((distance, first.index, last.index, factor))
        if not candidates:
            return None
        _, first, last, factor = min(candidates)
        return mesh, face.index, [first, last], factor

    def _status(self):
        settings = self.settings or {}
        modes = [name for flag, name in (("center", "居中"), ("even", "等距"),
                ("flip", "反侧"), ("preserve_shape", "保形")) if settings.get(flag)]
        note = self.error
        if self.linear_fallbacks:
            note = f"{self.linear_fallbacks} 处使用线性切向"
        suffix = f" ｜ {note}" if note else ""
        mode_label = f" {' + '.join(modes)}" if modes else ""
        self.workspace.status_text_set(
            f"实时环切 {self.cuts} 条{mode_label} ｜ 左键落线 · 滚轮数量 · Ctrl 居中 · Shift 等距"
            f" · F 换侧 · Alt/P 保形 · Esc 退出{suffix}")
        self.area.tag_redraw()

    def _clear_preview(self):
        self.seed, self.settings, self.batch = None, None, None
        self.preview_sha256 = None
        self.points = ()
        self.linear_fallbacks = 0

    def _refresh(self, context, event):
        if not event.alt or (event.type in _ALT_KEYS and event.value == "RELEASE"):
            self.ignore_launch_alt = False
        target = self._target(context, event)
        if target is None:
            self._clear_preview()
            self.error = ""
            self._status()
            return
        mesh, seed, direction, factor = target
        # Modifier releases can carry the state from immediately before the release.
        def held(keys, reported):
            return event.value == "PRESS" if event.type in keys else reported

        center = held({"LEFT_CTRL", "RIGHT_CTRL"}, event.ctrl)
        settings = {"direction_vertices": direction, "factor": 0.5 if center else factor,
                    "cuts": self.cuts, "center": center,
                    "even": held({"LEFT_SHIFT", "RIGHT_SHIFT"}, event.shift), "flip": self.flip,
                    "preserve_shape": self.pin_shape or (not self.ignore_launch_alt and held(_ALT_KEYS, event.alt))}
        if seed == self.seed and settings == self.settings:
            return
        self._clear_preview()
        self.seed, self.settings = seed, settings
        self.error = ""
        try:
            obj = context.edit_object
            preview = mesh_precision_tools.preview_loop_cut(
                obj, mesh, seed, settings, detailed=False, source_corners=self.source_corners)
            self.points = tuple(obj.matrix_world @ Vector(point) for segment in preview["segments"] for point in segment)
            self.linear_fallbacks = len(preview["fallbacks"])
            self.preview_sha256 = preview["preview_sha256"]
        except (ValueError, RuntimeError, ReferenceError) as error:
            self.error = str(error)
        self._status()

    def _commit(self, context, event):
        try:
            self._refresh(context, event)
            if not self.points:
                return
            obj = context.edit_object
            params = {**self.settings, "expected_preview_sha256": self.preview_sha256}
            core.execute(obj, _TOOL, {"kind": "indices", "domain": "FACE", "indices": [self.seed]}, params)
            if bpy.ops.ed.undo_push(message="实时环切") != {"FINISHED"}:
                self.report({"WARNING"}, "环切已提交，Blender 未记录此次撤销")
            self.error = ""
        except (ValueError, RuntimeError, ReferenceError) as error:
            self.report({"WARNING"}, str(error))
            self.error = str(error)
        self._clear_preview()
        self._build_cage(context.edit_object)
        self._status()

    def _same_view(self, context):
        obj = context.edit_object
        return (context.area == self.area and obj is not None and obj.session_uid == self.object_id and
                len(context.objects_in_mode) == 1 and obj.visible_get(view_layer=context.view_layer))

    def modal(self, context, event):
        if self.handle is None:
            return {"CANCELLED"}
        if not self._same_view(context) or event.type == "WINDOW_DEACTIVATE":
            self.cancel(context)
            return {"CANCELLED", "PASS_THROUGH"}
        if event.type in {"ESC", "RIGHTMOUSE"} and event.value == "PRESS":
            self.cancel(context)
            return {"CANCELLED"}
        emulate = context.preferences.inputs.use_mouse_emulate_3_button
        emulated_orbit = emulate and event.type == "LEFTMOUSE" and event.alt
        if event.type == "MIDDLEMOUSE" or emulated_orbit or event.type in _NAVIGATION or event.type.startswith("NDOF_"):
            self._clear_preview()
            self._status()
            return {"PASS_THROUGH"}
        if event.type in {"WHEELUPMOUSE", "WHEELDOWNMOUSE"}:
            self.cuts = min(32, max(1, self.cuts + (1 if event.type == "WHEELUPMOUSE" else -1)))
        elif event.type in {"F", "P"} and event.value == "PRESS" and not event.is_repeat:
            if event.type == "F":
                self.flip = not self.flip
            else:
                self.pin_shape = not self.pin_shape
        elif event.type == "LEFTMOUSE" and event.value == "PRESS":
            if not self._within_view(event):
                self.cancel(context)
                return {"CANCELLED", "PASS_THROUGH"}
            self._commit(context, event)
            return {"RUNNING_MODAL"}
        elif event.type not in _MODIFIER_KEYS and event.type not in {"MOUSEMOVE", "INBETWEEN_MOUSEMOVE"}:
            if event.type == "R" and self.ignore_launch_alt:
                return {"RUNNING_MODAL"}
            if event.value == "PRESS" and event.type not in {"LEFTMOUSE", "F", "P"}:
                # Let Blender handle other editing shortcuts such as undo or a mode change.
                self.cancel(context)
                return {"CANCELLED", "PASS_THROUGH"}
            return {"RUNNING_MODAL"}
        try:
            self._refresh(context, event)
        except (ValueError, RuntimeError, ReferenceError, IndexError) as error:
            self.cancel(context)
            self.report({"WARNING"}, str(error))
            return {"CANCELLED"}
        return {"RUNNING_MODAL"}


def _edge_menu(self, _context):
    row = self.layout.row()
    row.operator_context = "INVOKE_DEFAULT"
    row.operator(OPERATOR)


@persistent
def _close_previews(_unused):
    for operator in list(_ACTIVE.values()):
        operator.cancel(None)


def register():
    bpy.utils.register_class(HSW_OT_loop_cut_interactive)
    bpy.types.VIEW3D_MT_edit_mesh_edges.append(_edge_menu)
    bpy.app.handlers.load_pre.append(_close_previews)
    keyconfig = bpy.context.window_manager.keyconfigs.addon
    if keyconfig is not None:
        keymap = keyconfig.keymaps.new(name="Mesh", space_type="EMPTY")
        item = keymap.keymap_items.new(OPERATOR, "R", "PRESS", alt=True)
        _KEYMAP_ITEMS.append((keymap, item))


def unregister():
    _close_previews(None)
    while _KEYMAP_ITEMS:
        keymap, item = _KEYMAP_ITEMS.pop()
        keymap.keymap_items.remove(item)
    bpy.app.handlers.load_pre.remove(_close_previews)
    bpy.types.VIEW3D_MT_edit_mesh_edges.remove(_edge_menu)
    bpy.utils.unregister_class(HSW_OT_loop_cut_interactive)
