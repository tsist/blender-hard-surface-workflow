"""Hard Surface Workflow sidebar package.

The parent add-on owns ``core``.  This package imports it only at runtime
(``from .. import core``) while loading the catalog or executing an operator,
so the panel can be registered after ``core.register()`` without a module-level
dependency cycle.
"""

_registered = False


def register(*, include_panels=True):
    """Register the dynamic state, operators and View3D sidebar panels."""
    global _registered
    if _registered:
        return
    from . import settings, operators, ui, bake_overlay

    settings.install()
    try:
        operators.register()
        try:
            ui.register(include_panels=include_panels)
            bake_overlay.register()
        except Exception:
            ui.unregister()
            raise
    except Exception:
        operators.unregister()
        settings.uninstall()
        raise
    _registered = True


def unregister():
    """Undo :func:`register` in reverse order; safe to call repeatedly."""
    global _registered
    from . import settings, operators, ui, bake_overlay

    bake_overlay.unregister()
    ui.unregister()
    operators.unregister()
    settings.uninstall()
    _registered = False


__all__ = ("register", "unregister")

