"""Theme the Outliner groups created and owned by hard-surface tools."""

import bpy

from ._ui_kit import apply_collection_theme


def theme_collection(collection):
    apply_collection_theme(collection, "hard-surface")


def organize_cutter(cutter, scene):
    source = tuple(cutter.users_collection)
    group = next((item for item in scene.collection.children if item.get("hsw_owned_cutters")
                  and not item.library and not item.override_library and item.users == 1), None)
    if group is None:
        group = bpy.data.collections.new("切刀")
        group["hsw_owned_cutters"] = True
        scene.collection.children.link(group)
    if group not in source:
        group.objects.link(cutter)
    for collection in source:
        if collection != group:
            collection.objects.unlink(cutter)
    cutter.hide_render = True
    theme_collection(group)
