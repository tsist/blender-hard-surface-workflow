# Hard Surface Workflow

Hard Surface Workflow is an editable mesh and modifier-stack extension for Blender. Version **0.3.14** adds editable edge marks and independent material-slot masks for normal-map bevels. It preserves ordered picks across position edits and checks the target and selection again before applying dialog edits. Modifier dialogs submit only changed fields. The extension protects shared cutters, drawing data and reference collections, checks automatic bridge and loft budgets, and rejects Grid Fill when Blender finishes without changing topology.

Tested on **Windows Blender 5.3.0**, build `02f0899d78e3`. A successful save confirms the edit was recorded. Inspect the result from several angles before continuing. If native spacing cancels on a closed loop, try an open chain or use LoopTools Space. For radial arrays, mesh tools use degrees and include the endpoint of a partial arc. The modifier preset uses radians divided by count. Changing count alone keeps the pivot's existing angular step.

## Selected edges and material handoff

[Modeling skill](skills/blender-hard-surface-modeling/SKILL.md) · [Mark and revise edges](skills/blender-hard-surface-modeling/references/bake-edges.md) · [Bake in Surface Workflow](https://github.com/tsist/blender-material-workflow/blob/main/skills/blender-material-authoring/references/edge-handoff.md)

Use real geometry for silhouettes, holes, clearances and moving parts. For a small reflected highlight, mark a supported edge on a separate copy of the final mesh, set its width per side in millimeters and protect the edges that must remain sharp. Check both sides of shared vertices before changing a slot mask. Recheck the selected edges after a geometry or UV revision. Marking alone changes neither geometry nor shading.

Use [blenderctl 1.0.5](https://github.com/tsist/blenderctl/blob/main/docs/HARD_SURFACE.md) for modeling commands. Use the standalone [Surface Workflow 0.11.0](https://github.com/tsist/blender-material-workflow) launcher for inspection and baking. Keep the original white model, marked copy and material author file separate.

## Build and install

The public repository contains the project-authored extension source. The build uses a separately supplied, qualified dependency bundle containing the pinned LoopTools, EdgeFlow and Edit Mesh Tools members. The 17 dependency members from the previously qualified 0.3.1 package are byte-identical and can be reused.

```sh
python build.py --dependency-bundle /path/to/qualified-hard-surface-package.zip --output hard_surface_workflow-0.3.14.zip
```

The builder verifies every dependency member against `dependencies.json` and preserves the upstream notices. Install the resulting ZIP through **Preferences → Extensions → Install from Disk**.

## Agent handoff

Use the [companion CLI source with 0.3.14 support](https://github.com/tsist/blenderctl/blob/main/docs/HARD_SURFACE.md) and its pinned package installer. The CLI and the Blender extensions directory have separate installations. For an edit, use the current file digest and the complete `flow_selection.commit_selector`. Refresh it after changing the mesh. In a long batch, progress records describe in-memory work. Start the next segment only from a verified saved candidate.

Run the archive handoff tests in a disposable background process. They cover pick order, shared data, stale edits and the Grid Fill no-change guard.

```sh
blender --background --factory-startup --offline-mode --disable-autoexec --python-exit-code 1 --python tests/test_agent_handoff.py -- hard_surface_workflow-0.3.14.zip
```

The same command with `tests/bake_panel.py`, `tests/bake_overlay_guard.py` or `tests/bake_slot_mask.py` checks marking and reselection, overlay invalidation, or isolation of slot weights across shared vertices. Run one script per background process.

## Reference-based modeling

Follow the [plate walkthrough](skills/blender-hard-surface-modeling/references/reference-blocks.md) to check a held-out view, build an editable Boolean bore and revise the diameter on a new candidate. The [synthetic example](https://github.com/tsist/blenderctl/tree/main/examples/reference_fit) and [view-mark handoff](https://github.com/tsist/blenderctl/blob/main/skills/blender-cli/references/view-mark.md) use the companion CLI. These workflows do not change the extension package.

## Loop cut

In a single mesh's Edit Mode, press **Alt+R** in the 3D viewport. You can also use the Edge menu or the workbench's Face Flow section. Hover to preview, left-click to cut, then continue to the next strip. Scroll for 1–32 cuts. Hold **Ctrl** to center, hold **Shift** for even spacing measured from the reference side, and press **F** to switch that side. Hold **Alt** or toggle **P** for curvature fitting. Press **Esc** or right-click to finish. Blender Undo reverses the cuts one click at a time.

The viewport and CLI use the same control-cage placement. Curvature fitting moves new points using neighboring rails and records linear fallbacks. If a part depends on its existing subdivided silhouette, compare the result at the same subdivision level. The [modeling skill](skills/blender-hard-surface-modeling/references/tool-workbench.md#用工作台环切卡线) covers placement and inspection.

From [the matching blenderctl checkout](https://github.com/tsist/blenderctl), query `model flow-tools --tool native.loop_cut_slide`. Then run `model inspect FILE --expected-sha256 SHA --loop-cut REQUEST.json` against a saved Object Mode working copy. A request with `object` and `seed_face` lists the available directed edges. Add `params.direction_vertices` to plan a cut, or supply a world-space `ray` to pick the face and direction. Submit the resulting `loop-cut-commit.json` with `blenderctl request`. The receipt returns an `output_selector` for selecting the new edges on the saved candidate. [CLI walkthrough](https://github.com/tsist/blenderctl/blob/main/skills/blender-cli/references/loop-cut.md)

Public workflow references include Loop Cut Pro 1.5 for click placement and multi-cut modes, and Loopkut, Fast Loop and EdgeFlow for alternative interaction and edge-flow behavior. The new tool builds on the project's existing BMesh implementation. [Loop Cut Pro](https://superhivemarket.com/products/loop-cut-pro/docs/) · [Loopkut](https://extensions.blender.org/add-ons/loopkut/) · [Fast Loop](https://github.com/Jrome90/Fast-Loop) · [EdgeFlow](https://github.com/BenjaminSauder/EdgeFlow)

Run the synthetic loop-cut regression with the built extension archive. It covers signed placement, geometry and UV continuity, atomic rejection and reopening the candidate in a second Blender process.

```sh
blender --background --factory-startup --python-exit-code 1 --python tests/test_loop_cut.py -- hard_surface_workflow-0.3.14.zip
```

## Linux headless installation check

Run `bash tests/linux-smoke.sh /absolute/blender /absolute/hard_surface_workflow-0.3.14.zip` with a qualified archive built from this checkout. The test installs the ZIP in a temporary profile, checks its version against the source manifest, cold-loads the registered add-on, splits a quad, and independently reopens its topology. For signed cuts and UV continuity, run the separate loop-cut regression above. Neither test qualifies the interactive viewport or external CLI.

## Surface sweep

In Object Mode, select the installation surface and open **N → Hard Surface → 贴面扫掠**. Load a recipe from a Blender Text datablock. Preview the sweep, review its section dimensions and minimum clearance, then commit it. A named station Empty controls a local edit. The preview marks the affected route and the saved file retains the last committed state.

The [walkthrough](skills/blender-hard-surface-modeling/references/surface-sweep.md) starts with a flat test surface and a [paste-ready recipe](skills/blender-hard-surface-modeling/references/surface-sweep-example.json). It covers rounded bends, miter limits, and a hollow pipe with open ends.

## Modeling skill

The [hard surface modeling skill](skills/blender-hard-surface-modeling/SKILL.md) covers upfront modeling plans and five-tier part breakdown methodology, three modeling routes (full-quad Sub-D cages, mid-poly bevel + weighted normals, and hybrid assemblies), three blockout strategies, Blender 5.3 golden modifier stacks, assembly interfaces, and in-process wireframe/highlight checks aligned with G1-G4 white-model review. It ships 8 focused craft guides, 22 visual comparison plates, and 2 precision rewind planners. Install the skill by copying its complete directory to your agent's skill directory.

The extension panel runs in Blender 5.3.0. Older examples explicitly marked workspace CLI 0.91.0 and the vertex rewind planner require that workspace distribution. The [step rewind planner](skills/blender-hard-surface-modeling/references/inspection-and-rework.md) accepts an explicit trusted CLI tools directory. See the [public blenderctl releases](https://github.com/tsist/blenderctl/releases) for their supported commands.

The extension source is GPL-3.0-or-later. See the [license](hard_surface_workflow/LICENSE).
