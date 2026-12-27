"""Factory-startup background regression for the data sent to the viewport."""
import json
from pathlib import Path
import sys
from unittest.mock import patch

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
    from hard_surface_workflow import bake_edges
    from hard_surface_workflow.panel import bake_overlay as overlay, settings


    def displayed(mark=0, sharp=0, lock=0, *, redraw=True):
        lines = overlay.segments(target, state, redraw=redraw)
        sizes = {k: len(v) for k, v in lines.items()}
        assert sizes == {"SET": 2*mark, "HOLD_SHARP": 28*sharp, "LOCK": 10*lock}, sizes
        return lines


    def refresh():
        bmesh.update_edit_mesh(target.data, loop_triangles=False, destructive=False)
        bpy.context.view_layer.update()


    def preview(indices):
        state.explicit_indices = indices
        assert ops.preview_selection() == {"FINISHED"}
        bpy.context.view_layer.update()


    def snapshot():
        return (state.preview_json, state.preview_source, state.needs_preview,
                state.status, tuple(bpy.context.tool_settings.mesh_select_mode),
                tuple((e.index, e.select, e.hide) for e in bm.edges),
                tuple(e.index for e in bm.select_history), target.data.get(bake_edges.BINDING))


    assert bpy.app.background and not bpy.data.filepath
    addon.register()
    try:
        overlay.register()
        assert all(h.count(overlay._invalidate) == 1 for h in overlay._HANDLERS)
        target = bpy.context.object
        ops = bpy.ops.hard_surface
        assert ops.use_active_object() == {"FINISHED"}
        assert ops.choose_tool(tool_id=settings.BAKE_EDGE) == {"FINISHED"}
        state = settings.get_settings(bpy.context)
        props = {b.name: b.prop for b in settings.iter_bindings(state.tool)}
        state.selector_source = "indices"
        state.indices_domain = "EDGE"
        state.bake_overlay = True
        state.bake_protect_edges = "6"
        setattr(state.params, props["create"], True)
        preview("4")
        displayed(lock=1)
        bm = bmesh.from_edit_mesh(target.data)
        old = bm.verts[0].co.copy()
        bm.verts[0].co.x += .002
        refresh()
        displayed()
        bm.verts[0].co = old
        refresh()
        displayed(lock=1)
        assert ops.execute() == {"FINISHED"}
        displayed(1)
        setattr(state.params, props["mode"], "HOLD_SHARP")
        preview("3")
        assert ops.execute() == {"FINISHED"}
        displayed(1, 1)
        preview("4")
        bm = bmesh.from_edit_mesh(target.data)
        before = snapshot()
        with patch.object(bake_edges, "summary", wraps=bake_edges.summary) as summary:
            for _ in range(50):
                lines = displayed(1, 1, 1)
            assert summary.call_count == 1, summary.call_count
            assert lines["SET"] == [target.matrix_world @ v.co for v in bm.edges[4].verts]
        assert before == snapshot()

        # Both an immediate caller and the post-evaluation draw path must reject drift.
        old = bm.verts[4].co.copy()
        bm.verts[4].co.x += .002
        bmesh.update_edit_mesh(target.data)
        displayed(redraw=False)
        bpy.context.view_layer.update()
        with patch.object(bake_edges, "summary", wraps=bake_edges.summary) as summary:
            for _ in range(50):
                displayed()
            assert summary.call_count == 1, summary.call_count
        assert before == snapshot()
        bm.verts[4].co = old
        refresh()
        displayed(1, 1, 1)
        old_name = target.name
        target.name = "Other object"
        displayed()
        target.name = old_name
        displayed(1, 1, 1)
        old_layer = bpy.context.view_layer.name
        bpy.context.view_layer.name = "Other layer"
        displayed()
        bpy.context.view_layer.name = old_layer
        displayed(1, 1, 1)
        original_scene = bpy.context.scene
        other_scene = bpy.data.scenes.new("Independent scene")
        bpy.context.window.scene = other_scene
        displayed()
        bpy.context.window.scene = original_scene
        bpy.data.scenes.remove(other_scene)
        bpy.context.view_layer.update()
        displayed(1, 1, 1)
        target.hide_set(True)
        displayed()
        target.hide_set(False)
        displayed(1, 1, 1)
        target.location.x += 1
        bpy.context.view_layer.update()
        displayed()
        target.location.x -= 1
        bpy.context.view_layer.update()
        displayed(1, 1, 1)

        # A lock is transient. Loss of that lock alone must not remove valid marks.
        setattr(state.params, props["mode"], "CLEAR")
        displayed(1, 1)
        setattr(state.params, props["mode"], "HOLD_SHARP")
        displayed(1, 1, 1)
        saved = state.preview_json
        tampered = json.loads(saved)
        tampered["bake_preview"]["protect"][0]["indices"] = [-1]
        for bad in ("{", "[]", json.dumps(tampered)):
            state.preview_json = bad
            before = snapshot()
            displayed(1, 1)
            assert snapshot() == before
        state.preview_json = saved
        for field in ("preview_object_uid", "preview_mesh_uid"):
            original = getattr(state, field)
            setattr(state, field, original + 1)
            displayed(1, 1)
            setattr(state, field, original)
            displayed(1, 1, 1)
        width = bm.edges.layers.float[bake_edges.WIDTH]
        old = bm.edges[4][width]
        bm.edges[4][width] = .5
        refresh()
        displayed(1, 1)
        bm.edges[4][width] = 0
        refresh()
        displayed()
        bm.edges[4][width] = old
        refresh()
        displayed(1, 1, 1)
        bm.edges[3].hide = True
        refresh()
        displayed(1, 0, 1)
        bm.edges[3].hide = False
        bm.edges[6].hide = True
        refresh()
        displayed(1, 1)
        bm.edges[6].hide = False
        refresh()
        displayed(1, 1, 1)
        bpy.ops.mesh.select_all(action="DESELECT")
        bpy.context.view_layer.update()
        before = snapshot()
        displayed(1, 1)
        assert snapshot() == before
        settings.invalidate_preview(state)
        displayed(1, 1)
        state.bake_protect_edges = "4"
        preview("1")
        displayed(0, 1, 1)
        state.bake_protect_edges = ""
        state.bake_protect_faces = "0"
        face_edges = {e.index for e in bm.faces[0].edges}
        preview(str(min(set(range(len(bm.edges))) - face_edges)))
        displayed(int(4 not in face_edges), int(3 not in face_edges), len(face_edges))
        bm.faces[0].hide = True
        refresh()
        displayed(1, 1)
        bm.faces[0].hide = False
        refresh()
        settings.invalidate_preview(state)
        displayed(1, 1)

        assert bpy.ops.ed.undo_push(message="Valid marks") == {"FINISHED"}
        bm.verts[2].co.y += .002
        refresh()
        displayed()
        assert bpy.ops.ed.undo_push(message="Moved vertex") == {"FINISHED"}
        for op, count in ((bpy.ops.ed.undo, 1), (bpy.ops.ed.redo, 0), (bpy.ops.ed.undo, 1)):
            assert op() == {"FINISHED"}
            target = bpy.context.object
            state = settings.get_settings(bpy.context)
            displayed(count, count)
        bpy.ops.object.mode_set(mode="OBJECT")
        displayed()
        bpy.ops.mesh.primitive_cube_add()
        other = bpy.context.object
        bpy.ops.object.mode_set(mode="EDIT")
        assert not any(overlay.segments(other, state, redraw=True).values())
        displayed()
        bpy.ops.object.mode_set(mode="OBJECT")
        assert bpy.ops.wm.read_factory_settings(use_empty=True) == {"FINISHED"}
        assert overlay._cache is None
        assert all(h.count(overlay._invalidate) == 1 for h in overlay._HANDLERS)
    finally:
        if bpy.context.mode == "EDIT_MESH":
            bpy.ops.object.mode_set(mode="OBJECT")
        addon.unregister()
        overlay.unregister()
        assert all(overlay._invalidate not in h for h in overlay._HANDLERS)
        assert overlay._cache is None and overlay._handle is None

    print("HSW_BAKE_OVERLAY_GUARD_OK")
