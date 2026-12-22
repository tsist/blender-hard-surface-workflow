"""Guard writes to scene-linked objects independently of their data users."""
from collections import deque

import bpy


def _consumers(source, paths=None):
    """Walk reverse ID links once, including driver owners and nested instances."""
    graph = bpy.data.user_map()
    # UI state and library bookkeeping do not evaluate the selected data.
    administrative = (bpy.types.WindowManager, bpy.types.Screen, bpy.types.WorkSpace, bpy.types.Library)
    previous, pending = {source: None}, deque([source])
    scenes, dependents = set(), set()
    while pending:
        current = pending.popleft()
        if isinstance(current, bpy.types.Scene):
            scenes.add(current)
        if isinstance(current, bpy.types.Object) and current != source:
            dependents.add(current.name)
        users = set(graph.get(current, ()))
        # Master collections are embedded IDs, not necessarily keys in user_map.
        if isinstance(current, bpy.types.Object):
            users.update(current.users_scene)
        elif isinstance(current, bpy.types.Collection):
            users.update(s for s in bpy.data.scenes
                         if current == s.collection or current in s.collection.children_recursive)
        for consumer in users:
            if consumer in previous or isinstance(consumer, administrative):
                continue
            previous[consumer] = current
            pending.append(consumer)
    if paths is not None:
        for scene in scenes:
            node, chain = scene, []
            while node is not None:
                chain.append(f"{node.bl_rna.identifier}:{node.name}")
                node = previous[node]
            paths[scene] = " -> ".join(reversed(chain))
    return scenes, sorted(dependents)


def affected(obj):
    """Read only. A single object can be linked to several scenes with one Mesh user."""
    others = sorted(other.name for other in bpy.data.objects
                    if obj.data is not None and other != obj and other.data == obj.data)
    scenes, dependents = _consumers(obj)
    return {"scenes": sorted(scene.name for scene in scenes),
            "direct_scenes": sorted(scene.name for scene in obj.users_scene),
            "object_dependents": dependents,
            "data_users": sorted([obj.name, *others]) if obj.data is not None else [],
            "collections": sorted(c.name for c in obj.users_collection)}


def require_owner(obj):
    if bpy.context.scene.objects.get(obj.name) != obj:
        raise ValueError(f"Shared object {obj.name!r} is not in the active scene.")
    if len(bpy.data.scenes) == 1:
        return
    paths = {}
    scenes, _ = _consumers(obj, paths)
    outside = sorted(s.name for s in scenes if s != bpy.context.scene)
    if outside:
        routes = "; ".join(sorted(paths[s] for s in scenes if s != bpy.context.scene))
        raise ValueError(f"Shared object {obj.name!r} also belongs to scene(s) {outside} via {routes}. "
                         "Use an independent object and data copy in the active scene before editing.")


def require_destination(collection):
    root = bpy.context.scene.collection
    if collection != root and collection not in root.children_recursive:
        raise ValueError(f"Shared destination collection {collection.name!r} is not in the active scene.")
    if len(bpy.data.scenes) == 1:
        return
    scenes, _ = _consumers(collection)
    others = sorted(scene.name for scene in scenes if scene != bpy.context.scene)
    if others:
        raise ValueError(f"Shared destination collection {collection.name!r} also belongs to scene(s) {others}. "
                         "Choose a collection local to the active scene.")
