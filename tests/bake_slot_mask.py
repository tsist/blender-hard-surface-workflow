"""Factory background test. Two slots sharing points and a material, isolated overrides."""
from pathlib import Path
import sys
from unittest.mock import Mock, patch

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
    from hard_surface_workflow import bake_edges, bake_layer_mask, bake_slot_mask as mask
    from hard_surface_workflow import bake_slot_scope, core
    from hard_surface_workflow.panel import settings, ui


    def rejected(fn, phrase):
        try:
            fn()
        except (ValueError, RuntimeError) as exc:
            assert phrase in str(exc), exc
        else:
            raise AssertionError("Expected rejection: " + phrase)


    def select(*ids, domain="VERT"):
        core.select_region(obj, dict(kind="indices", domain=domain, indices=list(ids)))


    def unchanged():
        bm = bmesh.from_edit_mesh(obj.data)
        # Includes binding to geometry, transform, UV and material slot assignment.
        return (bake_edges.summary(obj), bake_layer_mask.values(obj), obj.active_material_index,
                getattr(obj.data.attributes.active, "name", None), tuple(bpy.context.tool_settings.mesh_select_mode),
                [[(item.select, item.hide) for item in seq] for seq in (bm.verts, bm.edges, bm.faces)],
                [(type(item).__name__, item.index) for item in bm.select_history],
                bm.faces.active.index if bm.faces.active else None)


    assert bpy.app.background and not bpy.data.filepath
    addon.register()
    try:
        with TemporaryDirectory() as work:
            mesh = bpy.data.meshes.new("Strip")
            mesh.from_pydata([(x, y, 0) for y in range(2) for x in range(5)], [],
                             [(i, i+1, i+6, i+5) for i in range(4)])
            obj = bpy.data.objects.new("Slot mask test", mesh)
            bpy.context.scene.collection.objects.link(obj)
            bpy.ops.object.select_all(action="DESELECT")
            bpy.context.view_layer.objects.active = obj
            obj.select_set(True)
            material = bpy.data.materials.new("Same material")
            for _ in range(2):
                mesh.materials.append(material)
            for face in mesh.polygons:
                face.material_index = int(face.index >= 2)
            mesh.uv_layers.new()
            obj.active_material_index = 1
            edges = {tuple(sorted(e.vertices)): e.index for e in mesh.edges}
            left, seam, right = [edges[i, i+5] for i in (1, 2, 3)]
            assert mask.read(obj) == {}
            assert bpy.ops.wm.save_as_mainfile(filepath=str(Path(work) / "white.blend")) == {"FINISHED"}
            ops = bpy.ops.hard_surface
            assert ops.use_active_object() == ops.choose_tool(tool_id=settings.BAKE_EDGE) == {"FINISHED"}
            state = settings.get_settings(bpy.context)
            props = {b.name: b.prop for b in settings.iter_bindings(settings.BAKE_EDGE)}
            state.selector_source, state.indices_domain, state.explicit_indices = "indices", "EDGE", f"{left},{right}"
            setattr(state.params, props["create"], True)
            assert ops.preview_selection() == ops.execute() == {"FINISHED"}
            marks = bake_edges.summary(obj)
            assert marks["set_count"] == 2 and marks["source_sha256"]
            with patch.object(mask, "inspect", side_effect=AssertionError("redraw scanned mesh")):
                ui._draw_parameters(Mock(), bpy.context, state)
            scope = bake_slot_scope.inspect(obj)
            assert scope["slot"] == 1 and scope["shared_vertices"] == [2, 7]
            assert ops.reselect_bake_slot_scope(domain="VERT", expected=scope["stamp"]) == {"FINISHED"}
            assert state.bake_overlay_slot == -1
            mesh.attributes.active = mesh.attributes[bake_edges.MODE]
            before = unchanged()
            state.bake_influence = 0.
            assert bpy.ops.ed.undo_push(message="Before slot override") == {"FINISHED"}
            assert ops.set_bake_slot_mask() == ops.inspect_bake_slot_mask() == {"FINISHED"}
            first = [-1.] * 10
            first[2] = first[7] = 0.
            assert mask.read(obj) == {1: first}
            assert mask.inspect(obj)["examples"] == [dict(vertex=i, base=1., override=0.) for i in (2, 7)]
            assert unchanged() == before and bake_layer_mask.values(obj) is None
            assert bpy.ops.ed.undo_push(message="With override") == bpy.ops.ed.undo() == {"FINISHED"}
            assert mask.read(bpy.context.object) == {}
            assert mask.owner_name(1) not in bpy.context.object.data.attributes
            assert bpy.ops.ed.redo() == {"FINISHED"}
            obj = bpy.context.object
            mesh = obj.data
            state = settings.get_settings(bpy.context)
            assert mask.read(obj) == {1: first}
            select(seam, domain="EDGE")
            assert bake_layer_mask.set_selected(obj, .375) == 2
            state.bake_overlay_slot = 0
            state.bake_influence = .75
            before = unchanged()
            assert ops.set_bake_slot_mask() == {"FINISHED"} and unchanged() == before
            second = [-1.] * 10
            second[2] = second[7] = .75
            expected = {0: second, 1: first}
            assert mask.read(obj) == expected
            select(2)
            before = unchanged()
            assert ops.set_bake_slot_mask(clear=True) == {"FINISHED"}
            second[2] = -1.
            assert mask.read(obj) == expected and unchanged() == before
            assert mask.inspect(obj, 0)["examples"] == [dict(vertex=2, base=.375, override=None)]
            assert mask.inspect(obj, 1)["examples"] == [dict(vertex=2, base=.375, override=0.)]
            rejected(lambda: ops.set_bake_slot_mask(clear=True), "没有本槽覆盖")
            for invalid in (True, -2, 1., 2):
                rejected(lambda: mask.set_selected(obj, invalid, 0.), "超出")
            for invalid in (False, -1, -1e-6, 2., float("nan"), float("inf")):
                rejected(lambda: mask.set_selected(obj, 0, invalid), "有限数值")
            other = obj.copy()
            rejected(ops.set_bake_slot_mask, "共用网格")
            bpy.data.objects.remove(other)
            bm = bmesh.from_edit_mesh(mesh)
            bm.faces[2].hide = True
            rejected(ops.set_bake_slot_mask, "隐藏")
            bm.faces[2].hide = False
            bm.verts[0].co.x += 1.
            rejected(ops.set_bake_slot_mask, "Stale bake edges")
            bm.verts[0].co.x -= 1.
            binding = mesh[bake_edges.BINDING]
            mesh[bake_edges.BINDING] = marks["geometry_sha256"] + ":"
            rejected(ops.set_bake_slot_mask, "已保存白模")
            mesh[bake_edges.BINDING] = binding
            # A damaged unselected point in the other slot must block writes too.
            layer = bm.verts.layers.float[mask.name(1)]
            for invalid in (float("nan"), float("inf"), -.5, 1.1):
                bm.verts[7][layer] = invalid
                rejected(ops.set_bake_slot_mask, "有限数值")
            bm.verts[7][layer] = .25
            rejected(ops.set_bake_slot_mask, "归属")
            bm.verts[7][layer] = 0.
            bm.verts[0][layer] = 0.
            rejected(ops.set_bake_slot_mask, "槽外顶点")
            bm.verts[0][layer] = -1.
            assert unchanged() == before and mask.read(obj) == expected
            select(2, 4)
            rejected(ops.set_bake_slot_mask, "槽外顶点")
            rejected(lambda: ops.set_bake_slot_mask(clear=True), "槽外顶点")
            select(right, domain="EDGE")
            rejected(ops.set_bake_slot_mask, "槽外边")
            select(2, domain="FACE")
            rejected(ops.set_bake_slot_mask, "槽外面")
            select(0, domain="FACE")
            before = unchanged()
            assert mask.set_selected(obj, 0, 1.) == 4 and unchanged() == before
            assert mask.set_selected(obj, 0, None) == 4 and mask.read(obj) == expected
            bpy.ops.mesh.select_all(action="DESELECT")
            rejected(ops.set_bake_slot_mask, "请先选择")
            bpy.ops.object.mode_set(mode="OBJECT")
            assert not ops.set_bake_slot_mask.poll() and ops.inspect_bake_slot_mask() == {"FINISHED"}
            assert mask.read(obj) == expected and bake_edges.summary(obj) == marks
            marked = str(Path(work) / "marked.blend")
            assert bpy.ops.wm.save_as_mainfile(filepath=marked) == {"FINISHED"}
            assert bpy.ops.wm.open_mainfile(filepath=marked, load_ui=False, use_scripts=False) == {"FINISHED"}
            obj = bpy.context.object
            mesh = obj.data
            assert mask.read(obj) == expected and bake_edges.summary(obj) == marks
            bpy.ops.object.mode_set(mode="EDIT")
            select(7)
            before = unchanged()
            with patch.object(bmesh, "update_edit_mesh", side_effect=[RuntimeError("test rollback"), None]):
                rejected(lambda: mask.set_selected(obj, 0, None), "test rollback")
            assert mask.read(obj) == expected and unchanged() == before
            assert mask.set_selected(obj, 0, None) == 1 and unchanged() == before
            assert mask.read(obj) == {1: first} and mask.name(0) not in mesh.attributes
            assert mask.owner_name(0) not in mesh.attributes
            with patch.object(bmesh, "update_edit_mesh", side_effect=[RuntimeError("test rollback"), None]):
                rejected(lambda: mask.set_selected(obj, 0, .1), "test rollback")
            assert mask.read(obj) == {1: first} and unchanged() == before
            select(seam, domain="EDGE")
            assert bpy.ops.ed.undo_push(message="Before release") == {"FINISHED"}
            assert mask.set_selected(obj, 1, None) == 2 and mask.read(obj) == {}
            assert bpy.ops.ed.undo_push(message="Released") == bpy.ops.ed.undo() == {"FINISHED"}
            assert mask.read(bpy.context.object) == {1: first}
            assert bpy.ops.ed.redo() == {"FINISHED"}
            obj = bpy.context.object
            mesh = obj.data
            assert mask.read(obj) == {} and mask.owner_name(1) not in mesh.attributes
            assert bake_layer_mask.values(obj)[2] == .375 and bake_edges.summary(obj) == marks
            bpy.ops.object.mode_set(mode="OBJECT")
            for suffix in ("", "00", "-1", "2", "0.001", "１", "1 "):
                attr = mesh.attributes.new(mask.PREFIX + suffix, "FLOAT", "POINT")
                rejected(lambda: mask.read(obj), "属性名")
                mesh.attributes.remove(attr)
            for kind, domain in (("FLOAT", "EDGE"), ("INT", "POINT")):
                attr = mesh.attributes.new(mask.name(0), kind, domain)
                rejected(lambda: mask.read(obj), "POINT/FLOAT")
                bpy.ops.object.mode_set(mode="EDIT")
                rejected(lambda: mask.set_selected(obj, 0, 0.), "POINT/FLOAT")
                bpy.ops.object.mode_set(mode="OBJECT")
                attr = mesh.attributes[mask.name(0)]
                assert (attr.data_type, attr.domain) == (kind, domain)
                mesh.attributes.remove(attr)
            # A coincidentally valid POINT/FLOAT layer on the actual original white
            # must never be claimed, replaced, or removed. All cube points use slot 0.
            bpy.ops.mesh.primitive_cube_add()
            obj = bpy.context.object
            mesh = obj.data
            original = [.25] * len(mesh.vertices)
            mesh.attributes.new(mask.name(0), "FLOAT", "POINT").data.foreach_set("value", original)
            assert bpy.ops.wm.save_as_mainfile(filepath=str(Path(work) / "collision.blend")) == {"FINISHED"}
            assert ops.use_active_object() == ops.choose_tool(tool_id=settings.BAKE_EDGE) == {"FINISHED"}
            state = settings.get_settings(bpy.context)
            state.selector_source, state.indices_domain, state.explicit_indices = "indices", "EDGE", "0"
            setattr(state.params, props["create"], True)
            assert ops.preview_selection() == ops.execute() == {"FINISHED"}
            select(*range(len(original)))
            before = unchanged()
            for fn in (lambda: mask.read(obj), lambda: mask.inspect(obj, 0),
                       lambda: mask.set_selected(obj, 0, .1), lambda: mask.set_selected(obj, 0, None)):
                rejected(fn, "归属")
                assert unchanged() == before and mask.owner_name(0) not in mesh.attributes
                bm = bmesh.from_edit_mesh(mesh)
                layer = bm.verts.layers.float[mask.name(0)]
                assert [v[layer] for v in bm.verts] == original
            bpy.ops.object.mode_set(mode="OBJECT")
            rejected(lambda: mask.read(obj), "归属")
            assert [v.value for v in mesh.attributes[mask.name(0)].data] == original
            # An unrelated or orphaned companion must also be preserved.
            mesh.attributes.new(mask.owner_name(0), "INT", "POINT")
            rejected(lambda: mask.read(obj), "归属")
            mesh.attributes.remove(mesh.attributes[mask.name(0)])
            rejected(lambda: mask.read(obj), "归属")
    finally:
        if bpy.context.mode == "EDIT_MESH":
            bpy.ops.object.mode_set(mode="OBJECT")
        addon.unregister()
    print("HSW_BAKE_SLOT_MASK_OK")
