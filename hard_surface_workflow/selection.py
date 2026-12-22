"""Resolve exact mesh selections against the live topology without changing selection."""

from contextlib import contextmanager
import hashlib
import json
import math
import re
import struct

import bmesh
import bpy


from . import edit_scope
from .selector_spec import (
    DOMAINS, FACE_DIRECTION, FINGERPRINT, SELECT_MODES, SELECTOR_SCHEMA, TYPE_DOMAIN, _SELECTORS,
)


@contextmanager
def _mesh_access(obj):
    if obj is None or obj.type != "MESH":
        raise ValueError("A mesh object is required")
    in_edit = obj.mode == "EDIT"
    if in_edit:
        editing = bpy.context.objects_in_mode
        if len(editing) != 1 or editing[0] != obj:
            raise ValueError("Select exactly one mesh in Edit Mode")
        mesh = bmesh.from_edit_mesh(obj.data)
    elif obj.mode == "OBJECT":
        mesh = bmesh.new()
        mesh.from_mesh(obj.data)
    else:
        raise ValueError("Use Object Mode or single-object Edit Mode")
    try:
        for name in DOMAINS.values():
            sequence = getattr(mesh, name)
            sequence.ensure_lookup_table()
            sequence.index_update()
        yield mesh, in_edit
    finally:
        if not in_edit:
            mesh.free()


def _topology(mesh):
    contents = {
        "vertices": len(mesh.verts),
        "edges": [[v.index for v in edge.verts] for edge in mesh.edges],
        "faces": [[loop.vert.index for loop in face.loops] for face in mesh.faces],
    }
    serialized = json.dumps(contents, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def topology_hash(obj):
    """Fingerprint vertex count, ordered edges and ordered face corners."""
    with _mesh_access(obj) as (mesh, _):
        return _topology(mesh)


def _indexed(sequence, index, domain):
    if type(index) is not int or not 0 <= index < len(sequence):
        raise ValueError(f"{domain} index is invalid: {index!r}")
    return sequence[index]


def _visible(element):
    if element.hide:
        raise ValueError(f"Selection refers to a hidden element at index {element.index}")
    return element


def _edge(mesh, seed):
    if isinstance(seed, (list, tuple)) and len(seed) == 2:
        ends = tuple(_visible(_indexed(mesh.verts, index, "VERT")) for index in seed)
        if ends[0] == ends[1]:
            raise ValueError("Seed edge endpoints must differ")
        edge = mesh.edges.get(ends)
        if edge is None:
            raise ValueError(f"Seed endpoints do not form an edge: {seed!r}")
    else:
        edge = _indexed(mesh.edges, seed, "EDGE")
    _visible(edge)
    if len(edge.link_faces) > 2:
        raise ValueError(f"The seed is a non-manifold junction: edge {edge.index}")
    return edge


def _single_or_list(selector, singular, plural):
    if (singular in selector) == (plural in selector):
        raise ValueError(f"Give exactly one of {singular!r} and {plural!r}")
    items = [selector[singular]] if singular in selector else selector[plural]
    if not isinstance(items, (list, tuple)) or not items:
        raise ValueError(f"{plural} must contain at least one seed")
    return items


def _continue_loop(incoming, vertex):
    adjacent = list(vertex.link_edges)
    face_count = len(incoming.link_faces)
    if face_count == 0:
        if len(adjacent) == 2 and all(not edge.link_faces for edge in adjacent):
            return next(edge for edge in adjacent if edge != incoming)
        return None
    if face_count == 1:
        boundary = [edge for edge in adjacent if len(edge.link_faces) == 1]
        if len(boundary) == 2 and all(len(edge.link_faces) in (1, 2) for edge in adjacent):
            return next(edge for edge in boundary if edge != incoming)
        return None
    if len(adjacent) != 4 or len(vertex.link_faces) != 4:
        return None
    if any(len(edge.link_faces) != 2 for edge in adjacent) or any(len(face.verts) != 4 for face in vertex.link_faces):
        return None
    connected_faces = set(incoming.link_faces)
    opposite = [edge for edge in adjacent if edge != incoming and not connected_faces.intersection(edge.link_faces)]
    return opposite[0] if len(opposite) == 1 else None


def _edge_loop(seed, links=None):
    selected = {seed}
    for first_vertex in seed.verts:
        incoming, vertex = seed, first_vertex
        while True:
            _visible(vertex)
            following = _continue_loop(incoming, vertex)
            if following is None:
                break
            _visible(following)
            if links is not None:
                links.append((incoming, following))
            if following in selected:
                break
            selected.add(following)
            incoming, vertex = following, following.other_vert(vertex)
    return selected


def _opposite_quad_edge(face, edge):
    if len(face.verts) != 4:
        return None
    loop = next(loop for loop in face.loops if loop.edge == edge)
    return loop.link_loop_next.link_loop_next.edge


def _edge_ring(seed, links=None):
    selected = {seed}
    for initial_face in seed.link_faces:
        incoming, face = seed, initial_face
        while face is not None:
            _visible(face)
            following = _opposite_quad_edge(face, incoming)
            if following is None or len(following.link_faces) > 2:
                break
            _visible(following)
            if links is not None:
                links.append((incoming, following))
            if following in selected:
                break
            selected.add(following)
            incoming = following
            face = next((other for other in following.link_faces if other != face), None)
    return selected


def _face_loop(mesh, selector, links=None):
    if "seeds" in selector:
        if "seed_face" in selector or "direction_edge" in selector:
            raise ValueError("Give either one face direction or a list of face directions")
        seeds = selector["seeds"]
    else:
        seeds = [{key: selector.get(key) for key in FACE_DIRECTION["required"]}]
    if not isinstance(seeds, (list, tuple)) or not seeds:
        raise ValueError("seeds must contain at least one face direction")
    if links is not None and len(seeds) != 1:
        raise ValueError("Sampling requires exactly one topology seed")
    selected = set()
    for item in seeds:
        if not isinstance(item, dict) or set(item) != set(FACE_DIRECTION["required"]):
            raise ValueError("Each face-loop seed requires exactly seed_face and direction_edge")
        seed_face = _visible(_indexed(mesh.faces, item["seed_face"], "FACE"))
        seed_edge = _edge(mesh, item["direction_edge"])
        if seed_edge not in seed_face.edges or len(seed_face.verts) != 4:
            raise ValueError("direction_edge must be on the seed quad")
        strip = {seed_face}
        for start in (seed_edge, _opposite_quad_edge(seed_face, seed_edge)):
            incoming, face = start, seed_face
            while len(incoming.link_faces) == 2:
                _visible(incoming)
                following = next(other for other in incoming.link_faces if other != face)
                if len(following.verts) != 4:
                    break
                _visible(following)
                if links is not None:
                    links.append((face, following))
                if following in strip:
                    break
                strip.add(following)
                incoming, face = _opposite_quad_edge(following, incoming), following
        selected.update(strip)
    return selected


def _box(obj, elements, domain, selector):
    minimum, maximum = selector["minimum"], selector["maximum"]
    for point in (minimum, maximum):
        if (not isinstance(point, (list, tuple)) or len(point) != 3
                or any(type(value) not in (int, float) or (type(value) is float and not math.isfinite(value))
                       for value in point)):
            raise ValueError("Box bounds must be finite XYZ triples")
    if any(low > high for low, high in zip(minimum, maximum)):
        raise ValueError("Box minimum must not exceed maximum on any axis")
    space = selector["space"]
    if space not in ("LOCAL", "WORLD"):
        raise ValueError("Box space must be LOCAL or WORLD")
    matrix = obj.matrix_world.copy() if space == "WORLD" else None

    def inside(vertex):
        coord = matrix @ vertex.co if matrix is not None else vertex.co
        return not vertex.hide and all(low <= value <= high for low, value, high in zip(minimum, coord, maximum))

    if domain == "VERT":
        return {vertex for vertex in elements if inside(vertex)}
    return {element for element in elements if not element.hide and all(inside(vertex) for vertex in element.verts)}


def _sample_path(selection, links, sampling):
    if (not isinstance(sampling, dict) or not {"start", "step"} <= sampling.keys()
            or set(sampling).difference(("start", "toward", "step", "phase", "limit"))
            or any(type(value) is not int or value < 0 for value in sampling.values())):
        raise ValueError("Sampling needs start and step, with optional toward, phase and limit integer fields")
    start, step = sampling["start"], sampling["step"]
    toward, phase, limit = sampling.get("toward"), sampling.get("phase", 0), sampling.get("limit")
    if not 0 <= phase < step or limit == 0:
        raise ValueError("Sampling requires step >= 1, phase < step and a positive limit when given")
    neighbors = {element.index: set() for element in selection}
    for a, b in links:
        neighbors[a.index].add(b.index)
        neighbors[b.index].add(a.index)
    if any(len(adjacent) > 2 for adjacent in neighbors.values()):
        raise ValueError("Sampling requires an unbranched path")
    if start not in neighbors:
        raise ValueError("Sampling start is outside the resolved path")
    if toward is None and len(neighbors[start]) > 1:
        raise ValueError("An interior or closed path start requires its adjacent toward index")
    if toward is not None and toward not in neighbors[start]:
        raise ValueError("Sampling toward is not adjacent to start along the resolved path")
    current = start
    following = toward if toward is not None else next(iter(neighbors[start]), None)
    path = [start]
    visited = {start}
    while following is not None and following not in visited:
        path.append(following)
        visited.add(following)
        current, following = following, next(iter(neighbors[following] - {current}), None)
    ordered = path[phase:limit:step]
    return ordered, {"path_length": len(path), "path_start": start, "path_end": path[-1], "closed": following == start}


def _vertex_groups(obj, mesh, selector):
    names = _single_or_list(selector, "group", "groups")
    indices = set()
    for name in names:
        if not isinstance(name, str) or not name or obj.vertex_groups.get(name) is None:
            raise ValueError(f"Vertex group does not exist: {name!r}")
        indices.add(obj.vertex_groups[name].index)
    min_weight = selector.get("min_weight", 0.0)
    if type(min_weight) not in (int, float) or not 0 <= min_weight <= 1:
        raise ValueError("min_weight must be between 0 and 1")
    weights_layer = mesh.verts.layers.deform.active
    if weights_layer is None:
        return set()
    return {vertex for vertex in mesh.verts if any(group in indices and weight > 0 and weight >= min_weight
                                                  for group, weight in vertex[weights_layer].items())}


def _selector_domain(selector):
    if not isinstance(selector, dict) or not isinstance(selector.get("kind"), str):
        raise ValueError("Selector must be a JSON object with a kind")
    kind = selector["kind"]
    shape = _SELECTORS.get(kind)
    if shape is None:
        raise ValueError(f"Unknown selector kind: {kind!r}")
    unknown = set(selector).difference(shape["properties"])
    missing = set(shape["required"]).difference(selector)
    if unknown or missing:
        raise ValueError(f"Unexpected selector fields {sorted(unknown)} or missing fields {sorted(missing)}")
    domain = selector.get("domain", TYPE_DOMAIN.get(kind))
    if not isinstance(domain, str) or domain not in shape["properties"]["domain"]["enum"]:
        raise ValueError(f"{kind} cannot resolve selection domain {domain!r}")
    if "slide_rails_sha256" in selector:
        if domain != "EDGE" or "region_sha256" not in selector:
            raise ValueError("A slide rail lock requires a signed EDGE selection")
        stamp = selector["slide_rails_sha256"]
        if not isinstance(stamp, str) or not re.fullmatch(FINGERPRINT["pattern"], stamp):
            raise ValueError("slide_rails_sha256 must be a lower-case SHA-256 hex digest")
    return kind, domain


def _check_fingerprint(expected, actual):
    if not isinstance(expected, str) or re.fullmatch(FINGERPRINT["pattern"], expected) is None:
        raise ValueError("topology_sha256 must be a lower-case SHA-256 hex digest")
    if expected != actual:
        raise ValueError(
            f"Stale topology_sha256: expected {expected}, current {actual}. "
            "Preview the control cage selection again. For CLI edits use flow_selection.commit_selector. "
            "face_flow.identity.topology_sha256 uses a different format."
        )


def _region_digest(obj, mesh, domain, indices, topology, history):
    """Bind selected coordinates and transform without freezing unrelated vertices."""
    # Blender stores only the individually picked suffix after box/lasso selection.
    # Preserve that suffix, including the last active element, for explicit replay.
    picked = set(history)
    order = [i for i in sorted(indices) if i not in picked] + list(history)
    header = [2, obj.name, topology, domain, order, [list(row) for row in obj.matrix_world]]
    digest = hashlib.sha256(json.dumps(header, separators=(",", ":"), allow_nan=False).encode("utf8"))
    elements = [_indexed(getattr(mesh, DOMAINS[domain]), i, domain) for i in indices]
    vertices = elements if domain == "VERT" else {v for element in elements for v in element.verts}
    for v in sorted(vertices, key=lambda x: x.index):
        if not all(math.isfinite(x) for x in v.co):
            raise ValueError("Non-finite coordinate in selected region")
        digest.update(struct.pack("<I3f", v.index, *v.co))
    return digest.hexdigest()


def _check_region(request, current):
    if "region_sha256" not in request:
        return  # Existing topology-only selectors remain valid for initial discovery.
    expected = request["region_sha256"]
    if not isinstance(expected, str) or not re.fullmatch("[0-9a-f]{64}", expected):
        raise ValueError("region_sha256 must be a lower-case SHA-256 hex digest")
    if expected != current:
        raise ValueError(
            "Stale region_sha256: selected members, coordinates or object transform changed. "
            "Check the frame and view layer, even for a LOCAL box. Preview again."
        )


def _slide_rails(mesh, indices, region):
    """Bind the immediate tracks on both sides of the selected edges.

    The direction of a Blender edge slide is only known after the native
    operator resolves its rails. Do not freeze distant points on the mesh.
    """
    selected = {v for i in indices for v in mesh.edges[i].verts}
    neighbours = {edge.other_vert(v) for v in selected for edge in v.link_edges} - selected
    digest = hashlib.sha256(b"hsw.edge-slide.v1\x00" + region.encode("ascii"))
    for v in sorted(neighbours, key=lambda v: v.index):
        if not all(math.isfinite(x) for x in v.co):
            raise ValueError("Non-finite coordinate on an edge slide rail")
        digest.update(struct.pack("<I3f", v.index, *v.co))
    return digest.hexdigest()


def _cut_path(mesh, cut, closed):
    """Walk the actual cut edges, oriented through the seed face, not by mesh index."""
    stations = cut["stations"]
    ids = cut["cut_edges"]
    vertices = [s["cut_vertex"] for s in stations]
    if (not ids or len(ids) != len(cut["cut_edge_vertices"]) or len(vertices) < 2
            or len(set(vertices)) != len(vertices) or len(vertices) != len(ids) + int(not closed)):
        raise ValueError("Invalid loop-cut station or edge count")
    for station in stations:
        vertex = _visible(_indexed(mesh.verts, station["cut_vertex"], "VERT"))
        if list(vertex.co) != list(station["position"]):
            raise ValueError("Stale loop-cut station position")

    links, by_pair = [], {}
    ends = set()
    for index, recorded in zip(ids, cut["cut_edge_vertices"]):
        edge = _visible(_indexed(mesh.edges, index, "EDGE"))
        pair = tuple(sorted(v.index for v in edge.verts))
        if pair != tuple(recorded) or pair in by_pair:
            raise ValueError("Duplicate or mismatched loop-cut edge endpoints")
        links.append(tuple(edge.verts))
        by_pair[pair] = index
        ends.symmetric_difference_update(pair)
    seed, other = vertices[:2]
    if len(ends) != (0 if closed else 2) or by_pair.get(tuple(sorted((seed, other)))) != ids[0]:
        raise ValueError("Invalid loop-cut ends or seed direction")
    sampling = {"start": seed, "toward": other, "step": 1} if closed else {"start": next(iter(ends)), "step": 1}
    members = {v for link in links for v in link}
    path, info = _sample_path(members, links, sampling)
    if info["closed"] != closed or set(path) != set(vertices):
        raise ValueError("Loop-cut edges do not form one connected chain")
    if not closed and path.index(seed) > path.index(other):
        path.reverse()
    neighbours = path[1:] + (path[:1] if closed else [])
    return path, [by_pair[tuple(sorted(pair))] for pair in zip(path, neighbours)]


def _check_split_rails(mesh, cuts, count):
    """Each original station must now run through all its cuts, in order."""
    rows = [cut["stations"] for cut in cuts]
    if any(len(row) != count for row in rows):
        raise ValueError("Inconsistent loop-cut station count")
    seen = set()
    for column in zip(*rows):
        source = column[0]["source_vertices"]
        if any(station["source_vertices"] != source for station in column):
            raise ValueError("Loop-cut station changed between cuts")
        start, end = source
        path = [start, *(station["cut_vertex"] for station in column), end]
        if len(set(path)) != len(path) or seen.intersection(path[1:-1]):
            raise ValueError("Repeated loop-cut station vertex")
        seen.update(path[1:-1])
        verts = [_visible(_indexed(mesh.verts, i, "VERT")) for i in path]
        for a, b in zip(verts, verts[1:]):
            edge = mesh.edges.get((a, b))
            if edge is None or edge.hide:
                raise ValueError("Cut vertices do not follow the recorded source rail")


def ordered_cut_chains(obj, receipt):
    """Sign both pick directions of each final cut in one read of the reopened mesh."""
    output = receipt["output_selector"]
    if _selector_domain(output) != ("indices", "EDGE"):
        raise ValueError("Loop-cut output must be an indexed edge selection")
    cuts = receipt["cut_positions"]
    ids = [i for cut in cuts for i in cut["cut_edges"]]
    stations = [{"source_vertices": s["source_vertices"], "cut_vertex": s["cut_vertex"]}
                for cut in cuts for s in cut["stations"]]
    if (not cuts or len(cuts) != receipt["cuts"] or len(ids) != len(set(ids))
            or stations != receipt["stations"] or type(receipt["closed"]) is not bool
            or ids != receipt["cut_edges"] or ids != output["indices"]
            or [p for cut in cuts for p in cut["cut_edge_vertices"]] != receipt["cut_edge_vertices"]):
        raise ValueError("Inconsistent loop-cut membership")
    if obj.mode == "OBJECT":
        bpy.context.view_layer.update()
    with _mesh_access(obj) as (mesh, _):
        topology = _topology(mesh)
        _check_fingerprint(output["topology_sha256"], topology)
        _check_split_rails(mesh, cuts, len(receipt["source_edges"]))

        def signed(order):
            region = _region_digest(obj, mesh, "EDGE", order, topology, order)
            return {"kind": "indices", "domain": "EDGE", "indices": order, "topology_sha256": topology,
                    "region_sha256": region, "slide_rails_sha256": _slide_rails(mesh, order, region)}

        chains = []
        for index, cut in enumerate(cuts, 1):
            if cut["index"] != index or len(cut["cut_edges"]) != len(receipt["source_faces"]):
                raise ValueError("Inconsistent loop-cut grouping")
            vertices, order = _cut_path(mesh, cut, receipt["closed"])
            chains.append({"index": index, "ordered_vertices": vertices,
                           "commit_selector": signed(order), "reverse_commit_selector": signed(order[::-1])})
        return chains


def operation_selector(tool, request):
    """Only edge slide consumes rail locks. Keep other tools' region scope."""
    if not isinstance(request, dict):
        return request
    if tool == "native.edge_slide":
        if "region_sha256" in request and "slide_rails_sha256" not in request:
            raise ValueError("Stale edge slide preview without rail positions. Preview again.")
    elif "slide_rails_sha256" in request:
        _selector_domain(request)
        return {k: v for k, v in request.items() if k != "slide_rails_sha256"}
    return request


def _check_slide_rails(selector, current):
    if "slide_rails_sha256" not in selector:
        return
    stamp = selector["slide_rails_sha256"]
    if not isinstance(stamp, str) or not re.fullmatch("[0-9a-f]{64}", stamp):
        raise ValueError("slide_rails_sha256 must be a lower-case SHA-256 hex digest")
    if stamp != current:
        raise ValueError("Stale slide_rails_sha256: adjacent track changed. Preview the edge slide again.")


def resolve(obj, selector):
    """Return a JSON-serializable domain and stable indices; never change selection."""
    kind, domain = _selector_domain(selector)
    if obj is not None and obj.mode == "OBJECT":
        bpy.context.view_layer.update()
    with _mesh_access(obj) as (mesh, _):
        fingerprint = _topology(mesh)
        if "topology_sha256" in selector:
            _check_fingerprint(selector["topology_sha256"], fingerprint)
        elements = getattr(mesh, DOMAINS[domain])
        links = [] if "sampling" in selector else None
        if kind == "indices":
            indices = selector["indices"]
            if not isinstance(indices, (list, tuple)):
                raise ValueError("indices must be an array")
            selection = {_indexed(elements, index, domain) for index in indices}
            if len(selection) != len(indices):
                raise ValueError("Explicit selection indices must be unique")
        elif kind == "current":
            selection = {element for element in elements if element.select}
        elif kind == "vertex_group":
            selection = _vertex_groups(obj, mesh, selector)
        elif kind == "box":
            selection = _box(obj, elements, domain, selector)
        elif kind == "face_loop":
            selection = _face_loop(mesh, selector, links)
        else:
            seeds = _single_or_list(selector, "seed_edge", "seed_edges")
            if links is not None and len(seeds) != 1:
                raise ValueError("Sampling requires exactly one topology seed")
            edges = set()
            travel = _edge_ring if kind == "edge_ring" else _edge_loop
            for seed in seeds:
                edges.update(travel(_edge(mesh, seed), links if kind != "vertex_loop" else None))
            if kind == "vertex_loop":
                selection = {vertex for edge in edges for vertex in edge.verts}
                if links is not None:
                    links = [tuple(edge.verts) for edge in edges]
            else:
                selection = edges
        indices = sorted(_visible(element).index for element in selection)
        result = {"domain": domain, "indices": indices, "topology_sha256": fingerprint}
        if links is not None:
            order, result["sampling"] = _sample_path(selection, links, selector["sampling"])
            result["indices"] = sorted(order)
        elif kind == "indices":
            order = list(selector["indices"])
        elif kind == "current":
            element_type = {"VERT": bmesh.types.BMVert, "EDGE": bmesh.types.BMEdge, "FACE": bmesh.types.BMFace}[domain]
            order = [el.index for el in mesh.select_history if isinstance(el, element_type) and el in selection]
        else:
            order = indices
        if order != result["indices"]:
            result["selection_history"] = order
        result["region_sha256"] = _region_digest(obj, mesh, domain, result["indices"], fingerprint, order)
        _check_region(selector, result["region_sha256"])
        if domain == "EDGE":
            result["slide_rails_sha256"] = _slide_rails(mesh, result["indices"], result["region_sha256"])
            _check_slide_rails(selector, result["slide_rails_sha256"])
        return result


def require_displayed_selection(obj, resolved):
    """Check the actual panel selection before any operation can restore a cached pick."""
    domain = resolved["domain"]
    actual = resolve(obj, {"kind": "current", "domain": domain})
    if actual["indices"] != resolved["indices"]:
        raise ValueError("手调后的选区与预览不一致，请重新预览当前选区。")
    if obj.mode == "EDIT":
        if tuple(bpy.context.tool_settings.mesh_select_mode) != tuple(SELECT_MODES[domain]):
            raise ValueError("点、边或面选择模式已改变，请重新预览。")
        if actual.get("selection_history", actual["indices"]) != resolved.get("selection_history", resolved["indices"]):
            raise ValueError("选择顺序或活动元素已改变，请重新预览。")


def apply(obj, resolved):
    """Validate a previously resolved region before changing any selection flags."""
    if (not isinstance(resolved, dict) or not isinstance(resolved.get("domain"), str)
            or resolved["domain"] not in DOMAINS or not isinstance(resolved.get("indices"), (list, tuple))):
        raise ValueError("Resolved selection requires a valid domain and indices")
    edit_scope.require_owner(obj)
    domain = resolved["domain"]
    with _mesh_access(obj) as (mesh, in_edit):
        _check_fingerprint(resolved.get("topology_sha256"), _topology(mesh))
        if "region_sha256" in resolved:
            _check_region(resolved, _region_digest(obj, mesh, domain, resolved["indices"], resolved["topology_sha256"],
                                                   resolved.get("selection_history", resolved["indices"])))
        if "slide_rails_sha256" in resolved:
            if domain != "EDGE" or "region_sha256" not in resolved:
                raise ValueError("A slide rail lock needs a signed EDGE selection")
            _check_slide_rails(resolved, _slide_rails(mesh, resolved["indices"], resolved["region_sha256"]))
        if obj.data.users - int(obj.data.use_fake_user) > 1:
            raise ValueError("A shared mesh would affect the selection of other objects")
        targets = [_visible(_indexed(getattr(mesh, DOMAINS[domain]), index, domain)) for index in resolved["indices"]]
        if len(set(targets)) != len(targets):
            raise ValueError("Resolved selection indices must be unique")
        history = resolved.get("selection_history", resolved["indices"])
        if not isinstance(history, (list, tuple)) or any(type(i) is not int for i in history):
            raise ValueError("Selection history must contain integer indices")
        if len(set(history)) != len(history) or not set(history) <= set(resolved["indices"]):
            raise ValueError("Selection history must reference unique selected elements")
        if in_edit:
            bpy.context.tool_settings.mesh_select_mode = SELECT_MODES[domain]
        for name in reversed(list(DOMAINS.values())):
            for element in getattr(mesh, name):
                element.select = False
        mesh.select_history.clear()
        mesh.select_mode = {domain}
        for element in targets:
            element.select_set(True)
        for index in history:
            mesh.select_history.add(getattr(mesh, DOMAINS[domain])[index])
        mesh.select_flush_mode()
        if in_edit:
            bmesh.update_edit_mesh(obj.data, loop_triangles=False, destructive=False)
        else:
            for domain_name, attribute in (("VERT", "vertices"), ("EDGE", "edges"), ("FACE", "polygons")):
                getattr(obj.data, attribute).foreach_set("select", [el.select for el in getattr(mesh, DOMAINS[domain_name])])
            obj.data.update()
    return resolved


def diagnose(obj, resolved):
    """Inspect the selected control mesh and its incident edges without changing it."""
    def summary(items):
        ids = sorted(item.index for item in items)
        return {"count": len(ids), "first_indices": ids[:32]}

    def split_fan(vertex):
        unseen = set(vertex.link_faces)
        if len(unseen) < 2:
            return False
        pending = [unseen.pop()]
        while pending:
            face = pending.pop()
            for edge in face.edges:
                if vertex in edge.verts:
                    neighbors = unseen.intersection(edge.link_faces)
                    unseen.difference_update(neighbors)
                    pending.extend(neighbors)
        return bool(unseen)

    with _mesh_access(obj) as (mesh, _):
        _check_fingerprint(resolved["topology_sha256"], _topology(mesh))
        elements = getattr(mesh, DOMAINS[resolved["domain"]])
        chosen = [elements[i] for i in resolved["indices"]]
        vertices = set(chosen) if resolved["domain"] == "VERT" else {v for item in chosen for v in item.verts}
        edges = {e for v in vertices for e in v.link_edges}
        faces = {f for v in vertices for f in v.link_faces}
        return {
            "scope": "selected vertices and their one-ring edges and faces; control mesh, local space",
            "vertices": len(vertices), "incident_edges": len(edges), "incident_faces": len(faces),
            "isolated_vertices": summary(v for v in vertices if not v.link_edges),
            "wire_edges": summary(e for e in edges if not e.link_faces),
            "open_boundary_edges": summary(e for e in edges if e.is_boundary),
            "edges_over_two_faces": summary(e for e in edges if len(e.link_faces) > 2),
            "inconsistent_winding_edges": summary(e for e in edges if e.is_manifold and not e.is_contiguous),
            "disconnected_face_fans": summary(v for v in vertices if split_fan(v)),
            "interior_quad_poles": summary(v for v in vertices if v.link_faces and len(v.link_edges) != 4
                                         and all(e.is_manifold for e in v.link_edges)
                                         and all(len(f.verts) == 4 for f in v.link_faces)),
            "zero_length_edges": summary(e for e in edges if e.calc_length() == 0),
            "zero_area_faces": summary(f for f in faces if f.calc_area() == 0),
        }
