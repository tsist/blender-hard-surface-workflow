"""Select the state before a recorded model.prepare operation. Emit a public CLI request."""

import sys

# A copied script and its working directory need not be trusted import roots.
if __name__ == "__main__":
    sys.path[:] = [p for p in sys.path if p.startswith((sys.base_prefix + "\\", sys.base_prefix + "/"))]

import argparse
import json
import os
from pathlib import Path
import tempfile

sys.dont_write_bytecode = True
HARD_SURFACE_OPERATIONS = {"mesh.flow", "hard_surface.stack"}
# These tools only read or change modifier layers. stack_toggle controls a
# modifier's visibility, never the object's membership or hide_viewport.
# Never infer this from the stack prefix: other tools create objects.
SELECTION_STABLE_STACK = {
    "stack_snapshot", "stack_add", "stack_update", "stack_toggle", "stack_reorder", "boolean_consumers",
}
CREATES_OBJECT = {"object.create", "object.duplicate", "mesh.create", "mesh.lod", "curve.create", "text.create"}
# Explicit cases only. New operators that can create or reveal a selected
# object must be reviewed before using the final visibility as prefix evidence.
SELECTION_STABLE = CREATES_OBJECT | {
    "scene.create", "scene.remove", "scene.configure", "view_layer.create", "view_layer.remove",
    "collection.create", "collection.rename", "object.transform", "object.parent", "object.convert_axes",
    "constraint.add", "constraint.remove", "camera.configure", "light.configure", "world.create",
    "mesh.positions", "mesh.scale_absolute", "mesh.extrude", "mesh.inset", "mesh.bevel",
    "mesh.subdivide", "mesh.delete_faces", "mesh.triangulate", "mesh.dissolve_limited",
    "mesh.merge_distance", "mesh.normals", "mesh.flow", "modifier.add", "modifier.remove",
    "modifier.apply", "uv.layer", "uv.set", "uv.seams", "uv.unwrap", "uv.pack", "uv.layout",
}


def configure_tools(root):
    # Never search the job, cwd, PYTHONPATH or arbitrary ancestors of a mirror.
    required = ("blenderctl/protocol.py", "blenderctl/model_contract.py", "blenderctl/modeling.py",
                "blenderctl/scene_contract.py", "blenderctl/production_contract.py")
    if not root or not root.is_absolute() or not all((root / f).is_file() for f in required):
        raise ValueError("Specify --tools-root with the absolute path of the trusted project tools directory")
    root = root.resolve()
    sys.path[:0] = [str(root / "blenderctl"), str(root)]


def unique_record(rows, name, field):
    matches = [row for row in rows if row["name"] == name]
    if len(matches) != 1:
        raise ValueError(f"context.{field} cannot be verified: {name!r}")
    return matches[0]


def prefix_context(job, manifest, index):
    """Work backwards from verified visibility, never substitute another scene or selection."""
    context = manifest["context"]
    prefix, suffix = manifest["operations"][:index], manifest["operations"][index:]
    before = read(job / "model-before.json")["scene"]
    after = read(job / "model-report.json")["scene"]
    expected = read(job / "model-expected.json")["scene"]
    if any(after[k] != expected[k] for k in ("evaluation_context", "scenes")):
        raise ValueError("context.scene/view_layer or selection differs between the saved and reopened reports")
    if after["evaluation_context"] != {k: context[k] for k in ("scene", "view_layer", "frame", "mode")}:
        raise ValueError("context.scene/view_layer/frame/mode differs from the reopened report")
    scene, layer = context["scene"], context["view_layer"]
    final = unique_record(after["scenes"], scene, "scene")
    view = unique_record(final["view_layers"], layer, "view_layer")
    selected, active = context["selected_objects"], context["active_object"]
    if (final["frame"] != context["frame"] or view["active"] != active
            or view["selected_objects"] != sorted(selected) or active and active not in selected):
        raise ValueError("context.frame/active_object/selected_objects differs from the reopened report")
    for name in selected:
        item = unique_record(after["objects"], name, "selected_objects")
        if name not in view["objects"] or item["hide_viewport"] or not item["evaluated_in_active_view_layer"]:
            raise ValueError(f"context.selected_objects: {name!r} is not visible in {scene}/{layer}")

    # Creation/removal can recycle names. An earlier scene or layer of the same
    # name is not a substitute for the one in which the job finished.
    for op in suffix:
        kind = op["op"]
        if kind in {"scene.create", "scene.remove"} and op.get("name", op.get("scene")) == scene:
            raise ValueError(f"context.scene {scene!r} changes after the cut ({kind})")
        if (kind in {"view_layer.create", "view_layer.remove"} and op["scene"] == scene
                and op.get("name", op.get("view_layer")) == layer):
            raise ValueError(f"context.view_layer {layer!r} changes after the cut ({kind})")

    future = {op["name"] for op in suffix if op["op"] in CREATES_OBJECT}
    dropped = future.intersection(selected)
    keep = [name for name in selected if name not in dropped]
    if not any(op["op"] == "scene.create" and op["name"] == scene for op in prefix):
        parent_scene = unique_record(before["scenes"], scene, "scene")
        if not any(op["op"] == "view_layer.create" and op["scene"] == scene and op["name"] == layer
                   for op in prefix):
            unique_record(parent_scene["view_layers"], layer, "view_layer")
    known = {row["name"] for row in before["objects"]}
    known.update(op["name"] for op in prefix if op["op"] in CREATES_OBJECT)
    if set(keep) - known:
        raise ValueError(f"context.selected_objects: no verified origin for {sorted(set(keep) - known)}")
    if dropped:
        if known & dropped:
            raise ValueError(f"context.selected_objects: reused names {sorted(known & dropped)}")
        # prepare_context only sets scene/layer/frame. Keep this exception narrow:
        # no assumptions about operators that may consume the requested selection.
        from model_contract import SCENE_OPS
        independent = SCENE_OPS.keys() | CREATES_OBJECT | {"mesh.positions", "mesh.normals", "mesh.scale_absolute"}
        for op in prefix:
            if op["op"] not in independent:
                raise ValueError(f"Cannot change context.active_object/selected_objects for retained {op['op']}")

    # A successful final selection proves visibility at the cut only if the
    # discarded steps cannot have established it. Do not infer it from a global
    # object list, a sibling scene, or even the saved parent's selection.
    for op in suffix:
        kind = op["op"]
        if not keep:
            break
        if kind in SELECTION_STABLE:
            continue
        if kind == "hard_surface.stack" and op.get("tool") in SELECTION_STABLE_STACK:
            continue
        if kind == "view_layer.configure" and (op["scene"], op["view_layer"]) != (scene, layer):
            continue
        if kind in {"collection.member", "object.visibility"} and op["object"] not in keep:
            continue
        raise ValueError(f"context.selected_objects {keep} in {scene}/{layer}: cannot prove visibility before {kind}")
    return {**context, "active_object": None if active in dropped else active, "selected_objects": keep}


def read(path):
    def unique_fields(pairs):
        fields = dict(pairs)
        if len(pairs) != len(fields):
            raise ValueError(f"Duplicate JSON field in {path.name}")
        return fields

    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_fields)


def current_addon_version():
    from production_contract import HARD_SURFACE_MODEL_RELEASE, HARD_SURFACE, launch_binding
    # Use the pinned runtime selected by this checkout. Never import the job's code.
    launch_binding({"domain": HARD_SURFACE, "release": HARD_SURFACE_MODEL_RELEASE})
    return HARD_SURFACE_MODEL_RELEASE


def recorded_addon_version(job, result):
    version = (result.get("data") or {}).get("addon_version")
    report = job / "hard-surface-report.json"
    if version is None and report.is_file():
        # A failed job can still have applied some operations and written this report.
        version = read(report).get("addon_version")
    return version or "unknown"


def write_new(path, request):
    """Publish one complete request. Replanning the identical request is allocation-free."""
    payload = (json.dumps(request, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
    if path.suffix.lower() != ".json":
        raise ValueError("The request output must be a new JSON file")
    if path.exists():
        if path.read_bytes() == payload:
            return
        raise ValueError(f"Different output already exists: {path}")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        if os.name == "nt":
            os.rename(tmp, path)  # Windows never replaces an existing destination here.
        else:
            os.link(tmp, path)
    except FileExistsError:
        if path.read_bytes() != payload:
            raise
    finally:
        tmp.unlink(missing_ok=True)


def plan(job, index, current):
    from protocol import SCHEMA, VERSION, digest, validate

    request = read(job / "request.json")
    result = read(job / "result.json")
    status = read(job / "status.json")
    if not (request["schema_version"] == result["schema_version"] == SCHEMA
            and request["command"] == result["command"] == "model.prepare"
            and result["job_id"] == status["job_id"] == job.name
            and Path(result["artifacts"]["job_directory"]).resolve() == job
            and Path(result["artifacts"]["request"]).resolve() == job / "request.json"
            and status["state"] in ("succeeded", "failed")
            and result["ok"] is (status["state"] == "succeeded")):
        raise ValueError("Expected a terminal model.prepare job with matching identity and status")
    validate(request)
    params = request["params"]
    if not params.get("file") or not params.get("expected_sha256"):
        raise ValueError("This job has no saved parent anchor; use its recorded initial construction recipe")
    source = Path(params["file"])
    anchor_sha = params["expected_sha256"]
    if not source.is_absolute() or source.suffix.lower() != ".blend" or digest(source) != anchor_sha:
        raise ValueError("Parent .blend does not match the recorded file SHA")
    if status.get("source_sha256_before") != anchor_sha:
        raise ValueError("Job status disagrees with the parent anchor")
    manifest = params["manifest"]
    operations = manifest["operations"]
    action_path = job / "model-actions.json"
    actions = read(action_path) if action_path.exists() else []
    if not isinstance(actions, list) or len(actions) > len(operations) or any(
        type(row.get("index")) is not int or row["index"] != i or row.get("op") != operations[i]["op"]
        or row.get("status") != "applied_in_candidate_memory" for i, row in enumerate(actions)
    ):
        raise ValueError("Action log does not match the recorded operation order")
    if result["ok"]:
        data = result["data"]
        change = read(job / "model-change.json")
        if not (change["operations"] == operations and change["context"] == data["context"] == manifest["context"]
                and change["reopen"] == "pass" and type(data["operations"]) is int
                and Path(data["report"]).resolve() == job / "model-report.json"
                and Path(data["candidate"]).resolve() == job / "model-candidate.blend"
                and data.get("source_sha256") == anchor_sha and data.get("source_unchanged") is True
                and data.get("input_hashes", {}).get(str(source)) == anchor_sha
                and data.get("reopen") == "pass" and len(actions) == len(operations) == data["operations"]):
            raise ValueError("Saved operation values, context or source differ from the successful job receipt")
        if digest(job / "model-candidate.blend") != data["candidate_sha256"]:
            raise ValueError("Recorded candidate SHA differs from the successful job receipt")
        for filename, expected in data.get("input_hashes", {}).items():
            if Path(filename) != source and digest(Path(filename)) != expected:
                raise ValueError(f"Recorded external input changed: {filename}")
    if current is not None and (not result["ok"] or digest(current) != result["data"]["candidate_sha256"]):
        raise ValueError("Current disk state differs from the job candidate; inspect later edits before branching")
    summary = {
        "job": job.name, "source": str(source), "source_sha256": anchor_sha,
        "blender": read(job / "launch.json")["blender"], "cli_version": result["cli_version"],
        "recorded_addon_version": recorded_addon_version(job, result),
        "current_addon_version": current_addon_version(),
        "completed_operations": len(actions), "context": manifest["context"],
        "steps": [{"index": i, "operation": op["op"], "object": op.get("object"), "tool": op.get("tool")}
                  for i, op in enumerate(operations)],
    }
    if index is None:
        return summary, None
    if not 0 <= index < len(operations) or index > len(actions):
        raise ValueError("Use the zero-based index of the first unwanted operation, after a recorded prefix")
    prefix = operations[:index]
    recorded_version = summary["recorded_addon_version"]
    current_version = summary["current_addon_version"]
    if prefix and not result["ok"]:
        raise ValueError("Failed job has no verified operation values or reopened context; inspect index 0")
    if prefix and result["cli_version"] != VERSION:
        raise ValueError(f"Recorded CLI version differs from local {VERSION}")
    if (recorded_version != current_version
            and any(op["op"] in HARD_SURFACE_OPERATIONS for op in prefix)):
        raise ValueError(f"Prefix requires Hard Surface Workflow {recorded_version}; "
                         f"the local implementation is {current_version}")
    next_params = {"file": str(source), "expected_sha256": anchor_sha}
    if index:
        context = prefix_context(job, manifest, index)
        next_params["manifest"] = {**manifest, "operations": prefix, "context": context}
        summary["replay_context"] = context
        summary["excluded_selection"] = [name for name in manifest["context"]["selected_objects"]
                                         if name not in context["selected_objects"]]
    # Index zero is a file/context handoff, with no model diagnostics.
    next_request = {"schema_version": SCHEMA, "command": "model.prepare" if index else "scene.inspect",
                    "params": next_params}
    validate(next_request)
    summary.update(first_excluded=summary["steps"][index], retained_operations=index,
                   target="replayed_prefix_candidate" if index else "original_disk_anchor")
    return summary, next_request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tools-root", type=Path, required=True, help="Absolute tools directory of the trusted blenderctl checkout")
    parser.add_argument("job", type=Path, help="Original job directory, including its recorded receipts")
    parser.add_argument("--before-index", type=int, help="Zero-based index of the first operation to exclude")
    parser.add_argument("--current", type=Path, help="Check that this .blend still matches the old job output")
    parser.add_argument("--output", type=Path, help="Write the public request here; existing content is protected")
    args = parser.parse_args()
    if (args.before_index is None) != (args.output is None):
        parser.error("Use --before-index and --output together, or omit both to list the steps")
    job = args.job.resolve()
    if args.output and job in args.output.resolve().parents:
        parser.error("Keep the new request outside the original job directory")
    configure_tools(args.tools_root)
    from protocol import Failure
    try:
        summary, request = plan(job, args.before_index, args.current)
    except Failure as error:
        raise ValueError(str(error)) from error
    if request is not None:
        write_new(args.output, request)
        summary["request"] = str(args.output.resolve())
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ImportError, RuntimeError, OverflowError) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False), file=sys.stderr)
        sys.exit(1)
