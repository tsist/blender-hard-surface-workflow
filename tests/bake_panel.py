"""Run in a factory-startup background Blender. No user scene is opened or saved."""
from pathlib import Path
import sys
sys.dont_write_bytecode = True
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import bpy

if not (bpy.app.background and not bpy.data.filepath and not bpy.app.online_access
        and {"--factory-startup", "--disable-autoexec"} <= set(sys.argv)):
    raise RuntimeError("Use a disposable offline Blender process with factory settings")
package = Path(sys.argv[sys.argv.index("--") + 1]).resolve(strict=True)


with TemporaryDirectory(prefix="hsw-edges-") as root:
    with ZipFile(package) as archive:
        archive.extractall(Path(root) / "hard_surface_workflow")
    sys.path.insert(0, root)
    import bmesh
    import hard_surface_workflow as addon
    from hard_surface_workflow import bake_edges, core
    from hard_surface_workflow.panel import settings


    def rejected(op, phrase):
        try:
            result = op()
        except RuntimeError as exc:
            assert phrase in str(exc), str(exc)
        else:
            assert result == {"CANCELLED"} and phrase in state.status, result


    def pick(text):
        state.selector_source = "indices"
        state.indices_domain = "EDGE"
        state.explicit_indices = text


    def param(name, value):
        setattr(state.params, props[name], value)


    def selected():
        return core.preview(target, {"kind": "current", "domain": "EDGE"})["indices"]


    def preview():
        assert ops.preview_selection() == {"FINISHED"}


    def submit():
        assert ops.execute() == {"FINISHED"}
        assert not state.preview_json
        return bake_edges.summary(target)


    assert bpy.app.background and not bpy.data.filepath
    addon.register()
    try:
        bpy.ops.mesh.primitive_cube_add()
        target = bpy.context.object
        ops = bpy.ops.hard_surface
        assert ops.use_active_object() == {"FINISHED"}
        assert ops.choose_tool(tool_id=settings.BAKE_EDGE) == {"FINISHED"}
        state = settings.get_settings(bpy.context)
        props = {b.name: b.prop for b in settings.iter_bindings(state.tool)}
        assert set(props) == {"width_mm", "create", "mode"}
        assert not getattr(state.params, props["create"])
        assert abs(getattr(state.params, props["width_mm"]) - .2) < 1e-6
        face = target.data.loops[target.data.polygons[0].loop_start].edge_index
        pick(str(face))
        rejected(ops.execute, "预览")
        other = bpy.data.objects.new("Keep selected", None)
        bpy.context.scene.collection.objects.link(other)
        other.select_set(True)
        selection = set(bpy.context.selected_objects)
        units = bpy.context.scene.unit_settings
        units.scale_length = .001
        rejected(ops.preview_selection, "每单位一米")
        assert bpy.context.mode == "OBJECT" and set(bpy.context.selected_objects) == selection
        units.scale_length = 1
        modifier = target.modifiers.new("Keep bevel", "BEVEL")
        rejected(ops.preview_selection, "保留原修改器")
        assert bpy.context.mode == "OBJECT" and set(bpy.context.selected_objects) == selection
        target.modifiers.remove(modifier)
        other.select_set(False)
        rejected(ops.preview_selection, "首次创建")
        param("create", True)
        state.bake_protect_faces = "0"
        rejected(ops.preview_selection, "受保护")
        state.bake_protect_faces = ""
        state.bake_protect_edges = str(face)
        rejected(ops.preview_selection, "受保护")
        state.use_protect = True
        rejected(ops.preview_selection, "顶点组")
        state.use_protect = False
        state.bake_protect_edges = "9"
        pick("0,2")
        preview()
        assert not bake_edges.summary(target)["created"]
        state.bake_protect_edges = "10"
        rejected(ops.execute, "预览")
        preview()
        param("width_mm", .4)
        rejected(ops.execute, "预览")
        assert not bake_edges.summary(target)["created"]
        param("width_mm", .2)
        preview()
        # Background Blender has no event loop to push the operator's undo step.
        before = bake_edges.summary(target)
        assert bpy.ops.ed.undo_push(message="Before marks") == {"FINISHED"}
        created = submit()
        assert created["set_count"] == 2
        assert bpy.ops.ed.undo_push(message="First marks") == {"FINISHED"}
        assert bpy.ops.ed.undo() == {"FINISHED"}
        assert bake_edges.summary(bpy.context.object) == before
        assert bpy.ops.ed.redo() == {"FINISHED"}
        target = bpy.context.object
        state = settings.get_settings(bpy.context)
        assert bake_edges.summary(target) == created
        assert not getattr(state.params, props["create"])
        rejected(ops.execute, "预览")
        pick("3")
        param("mode", "HOLD_SHARP")
        preview()
        assert submit()["hold_count"] == 1
        modifier = target.modifiers.new("Keep bevel", "BEVEL")
        rejected(lambda: ops.reselect_bake_edges(mode="SET"), "保留原修改器")
        target.modifiers.remove(modifier)
        assert ops.reselect_bake_edges(mode="SET") == {"FINISHED"}
        assert selected() == [0, 2] and not state.preview_json
        assert ops.reselect_bake_edges(mode="HOLD_SHARP") == {"FINISHED"}
        assert selected() == [3] and not state.preview_json
        param("mode", "CLEAR")
        preview()
        bm = bmesh.from_edit_mesh(target.data)
        bm.edges.ensure_lookup_table()
        bm.edges[0][bm.edges.layers.float[bake_edges.WIDTH]] = .6
        bmesh.update_edit_mesh(target.data, destructive=False)
        dirty = bake_edges.summary(target)
        rejected(ops.execute, "标记或保护范围")
        assert not state.preview_json and bake_edges.summary(target) == dirty
        preview()
        assert submit()["hold_count"] == 0
        assert ops.reselect_bake_edges(mode="SET") == {"FINISHED"}
        assert selected() == [2]
        assert ops.choose_tool(tool_id="native.mark_seam") == {"FINISHED"}
        pick("1")
        preview()
        assert ops.execute() == {"FINISHED"}
        assert bmesh.from_edit_mesh(target.data).edges[1].seam
        print("HSW_BAKE_PANEL_OK")
    finally:
        if bpy.context.mode == "EDIT_MESH":
            bpy.ops.object.mode_set(mode="OBJECT")
        addon.unregister()
