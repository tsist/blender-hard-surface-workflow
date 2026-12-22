"""Hard Surface Workflow for Blender."""

SUPPORTED_BLENDER = (5, 3, 0)

bl_info = {
    "name": "硬表面工作台", "author": "Blender AI",
    "version": (0, 3, 13), "blender": SUPPORTED_BLENDER,
    "location": "三维视口 > 侧栏 > H·硬面", "category": "Mesh",
}
_registered = []


def require_supported_blender():
    import bpy

    if tuple(bpy.app.version) < SUPPORTED_BLENDER:
        raise RuntimeError("Hard Surface Workflow requires Blender 5.3.0 or later")


def register():
    require_supported_blender()
    from . import core, draw_tools, face_flow_panel, face_flow_reference_panel, panel, profiles, recipe_panel, reference_contour, review_grid, seat_tools, shell_tools, stack_panel
    from . import loop_cut_modal, surface_sweep_panel, workbench
    if _registered:
        return
    try:
        for module in (core, face_flow_reference_panel, face_flow_panel, panel, shell_tools, seat_tools,
                       stack_panel, profiles, reference_contour, review_grid, recipe_panel, draw_tools,
                       surface_sweep_panel, loop_cut_modal, workbench):
            if module in (core, shell_tools, seat_tools, loop_cut_modal, workbench):
                module.register()
            else:
                module.register(include_panels=False)
            _registered.append(module)
    except Exception:
        unregister()
        raise


def unregister():
    errors = []
    while _registered:
        module = _registered.pop()
        try:
            module.unregister()
        except RuntimeError as exc:
            errors.append(f"{module.__name__}: {exc}")
    if errors:
        raise RuntimeError("\n".join(errors))
