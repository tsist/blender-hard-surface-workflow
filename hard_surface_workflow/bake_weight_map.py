"""Point-weight reference on the original mesh, before dilation or filtering.

Use the same input and work limits as the material edge raster. Full layout
checks (including subpixel overlaps and padding) belong to the exporter.
"""
import numpy as np

from . import bake_layer_mask


def _field(items, name, width=1, dtype=np.int32):
    result = np.empty(len(items) * width, dtype=dtype)
    items.foreach_get(name, result)
    return result.reshape(-1, width) if width != 1 else result


def _input(obj, uv, size, weights):
    if getattr(obj, "type", None) != "MESH" or obj.data is None:
        raise ValueError("请选择网格对象。")
    mesh = obj.data
    if obj.mode != "OBJECT" or mesh.is_editmode:
        raise ValueError("请切回物体模式再检查权重像素。")
    if type(size) is not int or not 64 <= size <= 2048:
        raise ValueError("贴图边长须为 64 至 2048 的整数。")
    if type(uv) is not str or not uv.strip() or "\0" in uv or uv not in mesh.uv_layers:
        raise ValueError("找不到指定的交付 UV。")
    if not 0 < len(mesh.loops) <= 1_000_000:
        raise ValueError("权重贴图需要 1 至 1000000 个面角。")
    if weights is not None:
        if (not isinstance(weights, (list, tuple)) or len(weights) != len(mesh.vertices)
                or any(type(w) not in (float, int) or not 0 <= w <= 1 for w in weights)):
            raise ValueError("每个顶点需按顺序提供一个 0 至 1 的有限权重。")
        weights = np.asarray(weights, dtype=np.float64)
    mesh.calc_loop_triangles()
    triangles = mesh.loop_triangles
    slots = _field(mesh.polygons, "material_index")[_field(triangles, "polygon_index")]
    corners = _field(triangles, "loops", 3)
    coords = _field(mesh.uv_layers[uv].uv, "vector", 2, np.float32)
    vertices = _field(mesh.loops, "vertex_index")
    return slots, corners, coords, vertices, weights


def _sample(obj, slot, size, source):
    if type(slot) is not int or not 0 <= slot < max(1, len(obj.material_slots)):
        raise ValueError("材质槽编号不存在。")
    slots, corners, coords, vertices, weights = source
    ids = corners[slots == slot]
    if not 0 < len(ids) <= 32768:
        raise ValueError("材质槽需要 1 至 32768 个三角面。")
    points = coords[ids].astype(np.float64)
    if not np.isfinite(points).all() or points.min() < 0 or points.max() > 1:
        raise ValueError("UV 含非有限坐标或超出 1001。")
    points *= size
    w = np.ones(ids.shape) if weights is None else weights[vertices[ids]]
    # Inclusive pixel centres on a shared diagonal have identical weights.
    lo = np.ceil(points.min(1) - .5).astype(int)
    hi = np.floor(points.max(1) - .5).astype(int) + 1
    if np.prod(hi - lo, axis=1).sum() > 32_000_000:
        raise ValueError("UV 三角形包围框合计超过 3200 万像素。")
    values = np.zeros((size, size), dtype=np.float32)
    covered = np.zeros(values.shape, dtype=bool)
    missed = undersampled = 0
    lost_weight = False
    for tri, (wa, wb, wc), (left, bottom), (dx, dy) in zip(points, w, lo, hi - lo):
        a, b, c = tri
        ux, uy = b - a
        vx, vy = c - a
        det = ux * vy - uy * vx
        if det <= 1e-12 * size**2:
            raise ValueError("UV 存在翻转或退化三角面。")
        samples = 0
        for offset in range(0, dx * dy, 65536):
            index = np.arange(offset, min(dx * dy, offset + 65536))
            x, y = left + index % dx, bottom + index // dx
            px, py = x + .5 - a[0], y + .5 - a[1]
            u = (px * vy - py * vx) / det
            v = (ux * py - uy * px) / det
            hit = (u >= -1e-12) & (v >= -1e-12) & (u + v <= 1 + 1e-12)
            if not hit.any():
                continue
            row, col = y[hit], x[hit]
            sample = np.clip(wa + u[hit] * (wb - wa) + v[hit] * (wc - wa), 0, 1)
            if np.any(covered[row, col] & (np.abs(values[row, col] - sample) > 1e-6)):
                raise ValueError("UV 重叠，像素权重冲突。")
            values[row, col] = sample
            covered[row, col] = True
            samples += len(sample)
        if not samples:
            missed += 1
            lost_weight |= bool(min(wa, wb, wc) < 1)
        elif samples == 1 and not wa == wb == wc:
            undersampled += 1
    return values, covered, missed, lost_weight, undersampled


def checked_raster(obj, slot, uv, size, weights):
    """Resolve a delivery mask and reject gradients too small to sample."""
    values, covered, missed, _, sparse = _sample(obj, slot, size, _input(obj, uv, size, weights))
    if missed or sparse:
        raise ValueError(f"LAYER_UNDERSAMPLED_UV missed={missed} single_gradient={sparse}")
    return values, covered


def raster(obj, slot, uv, size, weights):
    """Return bottom-up float32 weights (zero outside) and bool centre coverage.

    Supply mesh vertex order or None for uniform full influence. A subpixel
    island with no centre is uncovered, never silently filled or dilated.
    """
    return _sample(obj, slot, size, _input(obj, uv, size, weights))[:2]


def _summary(obj, slot, size, source):
    values, covered, missed, lost, sparse = _sample(obj, slot, size, source)
    samples = values[covered]
    total = len(samples)
    zero = int(np.count_nonzero(samples == 0))
    full = int(np.count_nonzero(samples == 1))
    lo = float(samples.min()) if total else None
    hi = float(samples.max()) if total else None
    if not total:
        status = "NO_PIXELS"
    elif zero == total:
        status = "ZERO"
    elif full == total:
        status = "FULL"
    elif lo == hi:
        status = "PARTIAL"
    else:
        status = "VARIED"
    return dict(slot=slot, status=status, covered_pixels=total, zero_pixels=zero,
                partial_pixels=total-zero-full, full_pixels=full, min=lo, max=hi,
                missed_triangles=missed, missed_weight=lost, single_sample_gradients=sparse)


def resolve(base, override):
    """Resolve one validated slot, keeping absence distinct from explicit full weight."""
    if override is None:
        return base
    override = np.asarray(override, dtype=np.float32)
    return np.where(override >= 0, override, 1. if base is None else np.asarray(base, dtype=np.float32))


def report(obj, slots, uv, size):
    """One compact diagnostic per marked slot. No mesh or scene writes."""
    result = dict(uv=uv, size=size, scope="slot_pixel_centres", slots=[])
    try:
        from . import bake_slot_mask
        overrides = bake_slot_mask.read(obj)
        weights = bake_layer_mask.values(obj)
        if weights is None and not overrides:
            raise ValueError("未创建倒角影响权重层。")
        source = _input(obj, uv, size, weights)
        if not slots:
            raise ValueError("当前范围没有归属明确的指定倒角边。")
        if len(slots) > 64 or len(slots) * size**2 > 16777216:
            raise ValueError("检查范围过大，请指定单个材质槽。")
        for slot in slots:
            try:
                resolved = resolve(source[-1], overrides.get(slot))
                if resolved is None:
                    raise ValueError("本槽没有基础权重或独立覆盖。")
                row = _summary(obj, slot, size, (*source[:-1], np.asarray(resolved, dtype=np.float64)))
            except (ValueError, RuntimeError) as exc:
                row = dict(slot=slot, error=str(exc))
            result["slots"].append(row)
    except (ValueError, RuntimeError) as exc:
        result["error"] = str(exc)
    return result


def inspect(obj, slots):
    """Fixed-size CLI snapshot. Keep alternate delivery UVs within the same budget."""
    layers = obj.data.uv_layers
    active = layers.active.name if layers.active else ""
    result = report(obj, slots, active, 512)
    if slots and active and len(layers) > 1:
        alternatives = [layer.name for layer in layers if layer.name != active]
        limit = max(0, 64 // len(slots) - 1)
        result["other_uvs"] = [report(obj, slots, uv, 512) for uv in alternatives[:limit]]
        result["skipped_uvs"] = alternatives[limit:]
    return result
