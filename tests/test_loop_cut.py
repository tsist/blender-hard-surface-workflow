"""Verify the built Hard Surface Workflow extension in Blender 5.3."""

from collections import Counter
import json
import math
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import bpy

TOOL = "native.loop_cut_slide"
TAPER_SETTINGS = {"direction_vertices": [2, 3], "factor": 0.75, "cuts": 3, "even": True, "flip": True}


def object_with_mesh(name, points, faces):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(points, [], faces)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    bpy.context.view_layer.update()
    return obj


def taper(name):
    widths = (1, 1.5, 2, 2.5, 3)
    points = [(sign * width, row, 0) for row, width in enumerate(widths) for sign in (-1, 1)]
    faces = [(2 * row, 2 * row + 1, 2 * row + 3, 2 * row + 2) for row in range(4)]
    obj = object_with_mesh(name, points + [(10, 0, 0), (11, 0, 0), (11, 1, 0), (10, 1, 0)],
                           faces + [(10, 11, 12, 13)])
    obj.scale = (2, 3, 1)
    obj.location = (4, -3, 8)
    bpy.context.view_layer.update()
    return obj


def arc():
    angles = [math.radians(degrees) for degrees in (-30, 0, 30, 60)]
    points = [(math.cos(angle), row, math.sin(angle)) for row in range(3) for angle in angles]
    faces = [(4 * row + col, 4 * row + col + 1, 4 * row + col + 5, 4 * row + col + 4)
             for row in range(2) for col in range(3)]
    obj = object_with_mesh("Arc", points, faces)
    mesh = obj.data
    charts = [mesh.uv_layers.new(name=name) for name in ("MainUV", "AtlasUV")]
    for face in mesh.polygons:
        for corner in face.loop_indices:
            vertex = mesh.loops[corner].vertex_index
            charts[0].uv[corner].vector = (vertex + 10 * face.index, face.index)
            charts[1].uv[corner].vector = (2 * vertex - 20 * face.index, 3 * face.index)
    seam = next(edge for edge in mesh.edges if set(edge.vertices) == {5, 6})
    seam.use_seam = True
    seam.use_edge_sharp = True
    mesh.attributes.new("crease_edge", "FLOAT", "EDGE").data[seam.index].value = 0.5
    return obj


def selector(domain, *indices):
    return {"kind": "indices", "domain": domain, "indices": list(indices)}


def preview(obj, seed, settings):
    with selection._mesh_access(obj) as (mesh, _):
        return mesh_precision_tools.preview_loop_cut(obj, mesh, seed, settings)


def state(obj):
    mesh = obj.data
    return (tuple(tuple(vertex.co) for vertex in mesh.vertices),
            tuple(tuple(edge.vertices) for edge in mesh.edges),
            tuple(tuple(face.vertices) for face in mesh.polygons), tuple(map(tuple, obj.matrix_world)))


def rejects_without_edit(obj, plan, params, message, protect=None):
    before, mesh = state(obj), obj.data
    try:
        core.execute(obj, TOOL, selector("FACE", 1), params, protect=protect)
    except ValueError as error:
        assert message in str(error).lower(), str(error)
    else:
        raise AssertionError(f"Expected rejection containing {message!r}")
    assert obj.data == mesh and state(obj) == before
    assert preview(obj, 1, plan["settings"])["preview_sha256"] == plan["preview_sha256"]


def segment_key(segment):
    return tuple(sorted(tuple(round(float(value), 6) for value in point) for point in segment))


def check_edges(obj, plan, receipt):
    mesh = obj.data
    assert receipt["preview_sha256"] == plan["preview_sha256"]
    edge_pairs = [tuple(sorted(mesh.edges[index].vertices)) for index in receipt["cut_edges"]]
    assert edge_pairs == [tuple(pair) for pair in receipt["cut_edge_vertices"]]
    assert Counter(segment_key(mesh.vertices[index].co for index in pair) for pair in edge_pairs) == Counter(
        segment_key(segment) for segment in plan["segments"])
    assert resolved_edge_indices(obj, receipt["output_selector"]) == sorted(receipt["cut_edges"])
    for cut in receipt["cut_positions"]:
        assert all(tuple(mesh.vertices[station["cut_vertex"]].co) == tuple(station["position"])
                   for station in cut["stations"])


def resolved_edge_indices(obj, selector):
    resolved = selection.resolve(obj, selector)
    assert resolved["domain"] == "EDGE"
    return sorted(resolved["indices"])


def test_legacy_and_taper():
    obj = taper("Legacy")
    old_settings = {"direction_vertices": [2, 3], "factor": 0.25}
    plan = preview(obj, 1, old_settings)
    assert plan["cuts"] == 1 and plan["source_faces"] == [0, 1, 2, 3]
    for station in plan["cut_positions"][0]["stations"]:
        first, last = (obj.data.vertices[index].co for index in station["source_vertices"])
        assert tuple(first.lerp(last, 0.25)) == tuple(station["position"])
    action = core.execute(obj, TOOL, selector("FACE", 1), old_settings)
    assert len(action["passes"][0]["cut_edges"]) == 4
    check_edges(obj, plan, action["passes"][0])

    obj = taper("Even")
    before = state(obj)
    plan = preview(obj, 1, TAPER_SETTINGS)
    assert state(obj) == before
    assert all(math.isclose(cut["seed_factor"], expected) for cut, expected in
               zip(plan["cut_positions"], (0.75, 5 / 6, 11 / 12)))
    assert all(math.isclose(cut["distance_from_reference"], expected) for cut, expected in
               zip(plan["cut_positions"], (1.5, 1.0, 0.5)))
    from_start = preview(obj, 1, {**TAPER_SETTINGS, "factor": 0.5, "flip": False})
    assert [cut["seed_factor"] for cut in from_start["cut_positions"]] == [1 / 6, 1 / 3, 0.5]
    assert [cut["distance_from_reference"] for cut in from_start["cut_positions"]] == [1.0, 2.0, 3.0]
    default = preview(obj, 1, {**TAPER_SETTINGS, "even": False})
    assert [cut["seed_factor"] for cut in default["cut_positions"]] == [0.375, 0.75, 0.875]
    for cut in plan["cut_positions"]:
        for station in cut["stations"]:
            last = obj.data.vertices[station["source_vertices"][1]].co
            distance = abs(last.x - station["position"][0]) * obj.scale.x
            assert math.isclose(distance, cut["distance_from_reference"], abs_tol=1e-6)
    rejects_without_edit(obj, plan, {**TAPER_SETTINGS, "expected_preview_sha256": "0" * 64}, "stale loop-cut preview")
    rejects_without_edit(obj, plan, {**TAPER_SETTINGS, "factor": 0.30}, "do not fit")
    rejects_without_edit(obj, plan, TAPER_SETTINGS, "protected face", selector("FACE", 0))
    rejects_without_edit(obj, plan, TAPER_SETTINGS, "protected edge", selector("EDGE", plan["source_edges"][0]))
    action = core.execute(obj, TOOL, selector("FACE", 1),
                          {**TAPER_SETTINGS, "expected_preview_sha256": plan["preview_sha256"]},
                          protect=selector("FACE", 4))
    assert action["moved_source_vertices"] == 0 and len(obj.data.polygons) == 17
    assert state(obj)[0][:len(before[0])] == before[0] and state(obj)[-1] == before[-1]
    assert (10, 11, 12, 13) in state(obj)[2]
    check_edges(obj, plan, action["passes"][0])


def test_curvature_and_uv():
    obj = arc()
    settings = {"direction_vertices": [5, 6], "factor": 0.5}
    flat = preview(obj, 1, settings)
    settings["preserve_shape"] = True
    plan = preview(obj, 1, settings)

    def radial_error(report):
        x, _, z = report["cut_positions"][0]["stations"][0]["position"]
        return abs(math.hypot(x, z) - 1)

    assert not plan["fallbacks"] and radial_error(plan) < radial_error(flat) * 0.1
    details = core.execute(obj, TOOL, selector("FACE", 1), settings)["passes"][0]
    check_edges(obj, plan, details)
    mesh = obj.data
    cut_vertex = details["stations"][0]["cut_vertex"]
    from_seam = [edge for edge in mesh.edges if cut_vertex in edge.vertices and edge.use_seam]
    assert len(from_seam) == 2
    crease = mesh.attributes["crease_edge"].data
    assert all(edge.use_edge_sharp and crease[edge.index].value == 0.5 for edge in from_seam)
    assert all(not mesh.edges[index].use_seam and not mesh.edges[index].use_edge_sharp and crease[index].value == 0
               for index in details["cut_edges"])
    corners = [corner.index for corner in mesh.loops if corner.vertex_index == cut_vertex]
    assert {mesh.uv_layers["MainUV"].uv[index].vector.x for index in corners} == {15.5, 45.5}
    assert {mesh.uv_layers["AtlasUV"].uv[index].vector.x for index in corners} == {-9.0, -69.0}


def test_closed_tube():
    sides = 8
    circle = [(math.cos(math.tau * i / sides), math.sin(math.tau * i / sides)) for i in range(sides)]
    points = [(x, y, height) for height in (0, 1) for x, y in circle]
    faces = [(i, (i + 1) % sides, sides + (i + 1) % sides, sides + i) for i in range(sides)]
    obj = object_with_mesh("Closed Tube", points, faces)
    settings = {"direction_vertices": [0, sides], "factor": 0.14, "cuts": 32, "center": True,
                "even": True, "flip": True, "preserve_shape": True}
    plan = preview(obj, 0, settings)
    assert plan["closed"] and len(plan["segments"]) == 32 * sides
    assert len(plan["fallbacks"]) == sides
    assert [cut["seed_factor"] for cut in plan["cut_positions"]] == [i / 33 for i in range(1, 33)]
    result = core.execute(obj, TOOL, selector("FACE", 0), settings)
    assert len(obj.data.polygons) == 33 * sides and result["moved_source_vertices"] == 0
    check_edges(obj, plan, result["passes"][0])



def cold_reopen(candidate, receipt_path):
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert bpy.ops.wm.open_mainfile(filepath=str(candidate), load_ui=False, use_scripts=False) == {"FINISHED"}
    original = bpy.data.objects["Signature Fixture"]
    assert preview(original, 1, TAPER_SETTINGS)["preview_sha256"] == receipt["signature"]
    check_edges(bpy.data.objects["Cold Candidate"], receipt["plan"], receipt["operation"])


def check_release(package, directory):
    test_legacy_and_taper()
    test_curvature_and_uv()
    test_closed_tube()

    signature_input = taper("Signature Fixture")
    signature = preview(signature_input, 1, TAPER_SETTINGS)["preview_sha256"]
    obj = taper("Cold Candidate")
    plan = preview(obj, 1, TAPER_SETTINGS)
    params = {**TAPER_SETTINGS, "expected_preview_sha256": plan["preview_sha256"]}
    operation = core.execute(obj, TOOL, selector("FACE", 1), params)["passes"][0]
    fixture = directory / "candidate.blend"
    receipt = directory / "receipt.json"
    assert bpy.ops.wm.save_as_mainfile(filepath=str(fixture)) == {"FINISHED"}
    receipt.write_text(json.dumps({"signature": signature, "plan": plan, "operation": operation}), encoding="utf-8")
    subprocess.run([bpy.app.binary_path, "--background", "--factory-startup",
                    "--python-exit-code", "1", "--python", str(Path(__file__).resolve()),
                    "--", str(package), "--cold", str(fixture), str(receipt)],
                   check=True, timeout=60)
    print("HSW_0.3.8_LOOP_CUT_REGRESSION=PASS")


if __name__ == "__main__":
    args = sys.argv[sys.argv.index("--") + 1:]
    if len(args) != 1 and not (len(args) == 4 and args[1] == "--cold"):
        raise SystemExit("Pass the built extension ZIP after Blender's -- delimiter")
    package = Path(args[0]).resolve(strict=True)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    with TemporaryDirectory(prefix="hsw-loop-cut-") as relative:
        directory = Path(relative)
        with ZipFile(package) as archive:
            archive.extractall(directory / "hard_surface_workflow")
        sys.path.insert(0, str(directory))
        import hard_surface_workflow as extension
        from hard_surface_workflow import core, mesh_precision_tools, selection

        assert extension.bl_info["version"] == (0, 3, 8)
        extension.register()
        try:
            assert bpy.ops.hard_surface.loop_cut_interactive.get_rna_type().identifier == "HARD_SURFACE_OT_loop_cut_interactive"
            if len(args) == 1:
                check_release(package, directory)
            else:
                cold_reopen(Path(args[2]), Path(args[3]))
        finally:
            extension.unregister()
        try:
            bpy.ops.hard_surface.loop_cut_interactive.get_rna_type()
        except (AttributeError, RuntimeError, KeyError):
            pass
        else:
            raise AssertionError("Interactive loop cut survived extension unregister")
