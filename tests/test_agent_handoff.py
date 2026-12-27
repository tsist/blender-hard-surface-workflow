"""Run in a disposable Blender 5.3 background process, no input file or UI."""
import sys
import unittest
from tempfile import TemporaryDirectory
from zipfile import ZipFile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

try:
    import bpy
except ImportError:
    bpy = None


@unittest.skipIf(bpy is None, "Blender 5.3 required")
class AgentHandoff(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if (not bpy.app.background or bpy.data.filepath or bpy.app.online_access
                or not {"--factory-startup", "--disable-autoexec"} <= set(sys.argv)):
            raise RuntimeError("Use an empty background Blender process")
        package = Path(sys.argv[sys.argv.index("--") + 1]).resolve(strict=True)
        temp = TemporaryDirectory(prefix="hsw-batch-")
        cls.addClassCleanup(temp.cleanup)
        with ZipFile(package) as archive:
            archive.extractall(Path(temp.name) / "hard_surface_workflow")
        sys.path.insert(0, temp.name)
        cls.addClassCleanup(sys.path.remove, temp.name)
        import hard_surface_workflow as addon
        addon.register()
        cls.addClassCleanup(addon.unregister)
        cls.addon = addon

    def setUp(self):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.mesh.primitive_cube_add()
        self.body = bpy.context.object
        self.other = bpy.data.scenes.new("Other")
        self.scene = bpy.context.scene

    def boolean(self, shared, hide, fail=False, invalid=False):
        cutter = self.body.copy()
        cutter.data = self.body.data.copy()
        self.scene.collection.objects.link(cutter)
        if shared:
            self.other.collection.objects.link(cutter)
        bpy.context.view_layer.update()
        try:
            result = bpy.ops.hard_surface.stack_boolean(
                action="BATCH", modifier_name="" if invalid else "Subtract",
                cutter_name=cutter.name, hide_cutter_render=hide)
        except RuntimeError as exc:
            if fail:
                self.assertRegex(str(exc), "Shared object|name|名称")
            else:
                raise
            result = {"CANCELLED"}
        self.assertEqual(result, {"CANCELLED" if fail else "FINISHED"})
        self.assertEqual(len(self.body.modifiers), int(not fail))
        self.assertEqual(cutter.hide_render, hide and not fail)

    def test_shared_cutter_stops_before_boolean(self):
        self.boolean(True, True, True)

    def test_shared_cutter_read_only(self):
        self.boolean(True, False)

    def test_local_cutter(self):
        self.boolean(False, True)

    def test_bad_boolean_leaves_cutter(self):
        self.boolean(False, True, True, True)

    def boolean_dialog(self, change):
        operator = self.addon.stack_panel.HSW_OT_stack_boolean
        cutter = self.body.copy()
        extra = self.body.copy()
        for obj in (cutter, extra):
            self.scene.collection.objects.link(obj)
        bpy.context.view_layer.update()
        reports = []
        dialog = SimpleNamespace(action="BATCH", modifier_name="Slot", cutter_name=cutter.name,
                                 operation="DIFFERENCE", hide_cutter_render=True,
                                 use_selection=True, use_self=False, report=lambda kind, text: reports.append(text))
        dialog._cut = lambda *args: operator._cut(dialog, *args)
        ctx = SimpleNamespace(object=self.body, selected_objects=[self.body],
                              window_manager=SimpleNamespace(invoke_props_dialog=lambda op: {"RUNNING_MODAL"}))
        operator.invoke(dialog, ctx, None)
        if change == "active":
            ctx.object = extra
        elif change == "selection":
            ctx.selected_objects.append(extra)
        result = operator.execute(dialog, ctx)
        self.assertEqual(result, {"CANCELLED"} if change else {"FINISHED"}, reports)
        self.assertEqual(len(self.body.modifiers), int(not change))
        self.assertFalse(extra.modifiers)
        self.assertEqual(cutter.hide_render, not change)

    def test_boolean_active_changed(self):
        self.boolean_dialog("active")

    def test_boolean_selection_changed(self):
        self.boolean_dialog("selection")

    def test_boolean_dialog_unchanged(self):
        self.boolean_dialog(None)

    def test_shared_reference_destination(self):
        group = bpy.data.collections.new("References")
        self.scene.collection.children.link(group)
        locate = self.addon.reference_contour._destination
        self.assertEqual(locate(group.name)[0], group)
        self.other.collection.children.link(group)
        with self.assertRaisesRegex(ValueError, "Shared destination"):
            locate(group.name)

    def guide(self, remote):
        data = bpy.data.annotations.new("Guides")
        layer = data.layers.new("Marks", set_active=True)
        frame = layer.frames.new(1)
        frame.strokes.new().points.add(count=2)
        (self.other if remote else self.scene).annotation = data
        bpy.context.view_layer.update()

        def clear():
            return self.addon.core.execute(self.body, "looptools.remove_annotation", {}, params={
                "confirm": True, "expected_stroke_count": 1, "name": data.name,
                "layer": "Marks", "frame": 1})
        if remote:
            with self.assertRaisesRegex(ValueError, "scene|Shared"):
                clear()
            self.assertEqual(len(frame.strokes), 1)
        else:
            self.assertEqual(clear()["strokes_removed"], 1)
            self.assertEqual(len(frame.strokes), 0)

    def test_foreign_annotation(self):
        self.guide(True)

    def test_local_annotation(self):
        self.guide(False)

    def test_instance_drawing(self):
        group = bpy.data.collections.new("Guides")
        self.scene.collection.children.link(group)
        data = bpy.data.grease_pencils.new("Guide")
        obj = bpy.data.objects.new("Lines", data)
        group.objects.link(obj)
        frame = data.layers.new("Marks", set_active=True).frames.new(1)
        frame.drawing.add_strokes([2])
        instance = bpy.data.objects.new("Instance", None)
        self.other.collection.objects.link(instance)
        instance.instance_type = "COLLECTION"
        instance.instance_collection = group
        bpy.context.view_layer.update()
        with self.assertRaisesRegex(ValueError, "Shared object"):
            self.addon.core.execute(self.body, "looptools.remove_gpencil", {}, params={
                "confirm": True, "expected_stroke_count": 1, "name": obj.name,
                "layer": "Marks", "frame": 1})
        self.assertEqual(len(frame.drawing.strokes), 1)

    def test_empty_protect(self):
        self.body.vertex_groups.new(name="Pin")
        with self.assertRaisesRegex(ValueError, "protect|Protect"):
            self.addon.core.execute(self.body, "native.mark_sharp",
                                    dict(kind="indices", domain="EDGE", indices=[0]),
                                    protect=[dict(kind="vertex_group", group="Pin")])

    def test_positional_pick_order_and_data(self):
        data = self.body.data
        marker = data.attributes.new("InspectID", "INT", "POINT")
        marker.data[1].value = 77
        self.body.vertex_groups.new(name="Anchor").add([6], .625, "REPLACE")
        uv = data.uv_layers.active
        uv_name = uv.name
        uv.uv[0].vector = (.625, .375)
        data.materials.append(bpy.data.materials.new("Ink"))
        data.normals_split_custom_set_from_vertices([(0, 0, 1)] * len(data.vertices))
        for order in ([2, 0, 1], [1, 2, 0]):
            self.addon.core.execute(self.body, "native.smooth",
                                    dict(kind="indices", domain="VERT", indices=order),
                                    params={"factor": .02})
            self.assertEqual(self.body.data, data)
            self.assertEqual(data.attributes["InspectID"].data[1].value, 77)
            self.assertEqual(self.body.vertex_groups["Anchor"].weight(6), .625)
            self.assertEqual(tuple(data.uv_layers[uv_name].uv[0].vector), (.625, .375))
            self.assertEqual(data.materials[0].name, "Ink")
            self.assertTrue(data.has_custom_normals)
            found = self.addon.core.preview(self.body, dict(kind="current", domain="VERT"))
            self.assertEqual(found.get("selection_history", found["indices"]), order)

    def test_positional_edge_and_face_order(self):
        for domain in ("EDGE", "FACE"):
            order = [2, 0]
            self.addon.core.execute(self.body, "native.smooth",
                                    dict(kind="indices", domain=domain, indices=order),
                                    params={"factor": .01})
            found = self.addon.core.preview(self.body, dict(kind="current", domain=domain))
            self.assertEqual(found["indices"], sorted(order))
            self.assertEqual(found.get("selection_history", found["indices"]), order)

    def test_protection_members(self):
        from hard_surface_workflow.panel import settings
        group = self.body.vertex_groups.new(name="Pin")
        group.add([1, 3], 1, "REPLACE")
        bpy.ops.hard_surface.use_active_object()
        state = settings.get_settings(bpy.context)
        bpy.ops.hard_surface.choose_tool(tool_id="native.mark_sharp")
        state.use_protect = True
        state.protect_group = group.name
        original = settings.execution_sha256(state)
        self.assertIsNotNone(original)
        group.remove([3])
        self.assertNotEqual(original, settings.execution_sha256(state))

    def shell(self, change=None):
        import json
        selector = self.addon.shell_tools._active_faces(self.body)
        if change == "selection":
            self.body.data.polygons[0].select = False
        if change == "object":
            bpy.ops.mesh.primitive_cube_add()
        if change == "position":
            self.body.data.vertices[0].co.z += .05
        try:
            result = bpy.ops.hard_surface.shell_extract(
                output_name="Panel", prepared_selector=json.dumps(selector))
        except RuntimeError as exc:
            if not change:
                raise
            self.assertRegex(str(exc), "Stale|stale|changed|变化")
            result = {"CANCELLED"}
        self.assertEqual(result, {"CANCELLED" if change else "FINISHED"})
        self.assertEqual("Panel" in bpy.data.objects, not change)

    def test_shell_local(self):
        self.shell()

    def test_shell_changed_selection(self):
        self.shell("selection")

    def test_shell_changed_object(self):
        self.shell("object")

    def test_shell_changed_point(self):
        self.shell("position")

    def test_commit_rejects_bad_pick_before_writing(self):
        obj = self.body
        original = self.addon.core.preview(obj, dict(kind="indices", domain="VERT", indices=[0]))
        stage = obj.data.copy()
        stage.vertices[0].co.z += .25
        with self.assertRaises(IndexError):
            self.addon.core._commit(obj, obj.data, stage, True, [('verts', 100)])
        after = self.addon.core.preview(obj, dict(kind="indices", domain="VERT", indices=[0]))
        self.assertEqual(original["region_sha256"], after["region_sha256"])

    def test_grid_fill_refuses_unchanged_stage(self):
        # Blender can return FINISHED together with an informational
        # "Connecting edge loops overlap" and no edit at all.
        core = self.addon.core
        src = self.body.data
        with patch.object(core.mesh_tools, "run", return_value={"status": "FINISHED"}), \
                patch.object(core, "_commit") as commit:
            with self.assertRaisesRegex(ValueError, "native.grid_fill.*no topology change"):
                core.execute(self.body, "native.grid_fill", dict(kind="indices", domain="EDGE", indices=[0]))
            commit.assert_not_called()
        self.assertEqual(self.body.data, src)
        self.assertEqual(self.body.mode, "OBJECT")

    def test_grid_fill_real_open_rim(self):
        bpy.ops.mesh.primitive_cylinder_add(vertices=12, end_fill_type="NOTHING")
        rim = dict(kind="box", space="LOCAL", domain="EDGE",
                   minimum=[-2, -2, .99], maximum=[2, 2, 1.01])
        result = self.addon.core.execute(bpy.context.object, "native.grid_fill", rim)
        self.assertEqual(result["status"], "FINISHED")
        self.assertNotEqual(result["selection"]["topology_sha256"], result["result_topology_sha256"])

if __name__ == "__main__":
    outcome = unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(AgentHandoff))
    if not outcome.wasSuccessful():
        raise RuntimeError("Agent handoff failures")
