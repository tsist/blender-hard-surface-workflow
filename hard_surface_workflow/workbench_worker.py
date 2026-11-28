"""Produce a review board from an isolated, saved copy."""

import importlib
import json
import os
from pathlib import Path
import sys
import traceback


def write_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def main():
    import bpy

    request, status, result, log = map(Path, sys.argv[sys.argv.index("--") + 1:])
    with log.open("wb") as stream:
        for fd in (1, 2):
            os.dup2(stream.fileno(), fd)
        try:
            here = Path(__file__).resolve()
            sys.path.insert(0, str(here.parent.parent))
            review = importlib.import_module(f"{here.parent.name}.review_grid")
            config = json.loads(request.read_text(encoding="utf-8"))
            scene = bpy.data.scenes[config["scene"]]
            view_layer = scene.view_layers[config["view_layer"]]
            bpy.context.window.scene, bpy.context.window.view_layer = scene, view_layer

            def progress(index, total):
                write_json(status, {"progress": 0.1 + 0.85 * index / total,
                                    "detail": f"已渲染 {index}/{total} 个视角"})

            report = review.produce(scene, config["params"], on_tile=progress)
            write_json(result, {"ok": True, "review": report})
        except Exception as exc:
            traceback.print_exc()
            write_json(result, {"ok": False, "error": str(exc)})


if __name__ == "__main__":
    main()
