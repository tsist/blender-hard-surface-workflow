"""Shared UV support of area reduction followed by bilinear EXTEND sampling."""
import numpy as np


def levels(size, target):
    if not (type(size) is int and type(target) is int and 1 <= target <= size <= 2048):
        raise ValueError("EDGE_PROTECT_SIZE")
    result = [size]
    while result[-1] > target:
        result.append(max(target, result[-1] // 2))
    return result


def _spans(segment, n):
    # Work in the grid where integer positions are texel centres. A bilinear
    # tap has nonzero weight in an open square of radius one. Slice that
    # square along Y, then project the surviving segment onto X. This also
    # handles a point, a line on grid centres, and clamping at image borders.
    # Blender UV coordinates are binary fractions. Use a shared power-of-two
    # denominator for exact open-square crossings: dividing a slope in float
    # can include the next texel when the line just grazes its zero-weight corner.
    fractions = [float(v).as_integer_ratio() for v in segment.flat]
    unit = max(2, *(d for _, d in fractions))
    x0, y0, x1, y1 = [v * (unit // d) * n - unit // 2 for v, d in fractions]
    if y0 > y1 or (y0 == y1 and x0 > x1):
        x0, y0, x1, y1 = x1, y1, x0, y0
    rows = np.arange(max(0, y0 // unit), min(n, -(-y1 // unit) + 1))
    if y0 == y1:
        first = np.full(rows.shape, max(0, x0 // unit))
        stop = np.full(rows.shape, min(n, -(-x1 // unit) + 1))
    else:
        dx, dy = x1 - x0, y1 - y0
        denom, base = unit * dy, x0 * dy
        sign = 1 if dx >= 0 else -1

        def bounds():
            for row in rows.tolist():
                at = row * unit - y0
                lo = base + dx * min(dy, max(0, at - sign * unit))
                hi = base + dx * min(dy, max(0, at + sign * unit))
                yield max(0, lo // denom)
                yield min(n, -(-hi // denom) + 1)

        first, stop = np.fromiter(bounds(), dtype=np.int64, count=2*len(rows)).reshape(-1, 2).T
    return rows, first, stop


def support(size, target, segments):
    """Union of all source texels sampled along segments at the listed levels.

    Coordinates are normalized, bottom-up. Segments include seam copies and
    degenerate segments for held vertices on other faces of the same slot.
    Map each target run directly to a half-open rectangle of source texels.
    Keeping integer bin boundaries avoids a one-pixel error at odd ratios.
    """
    grids = levels(size, target)
    pairs = np.asarray(list(segments), dtype=np.float64)
    if not len(pairs):
        return np.zeros((size, size), bool)
    if (pairs.shape[1:] != (2, 2) or not np.isfinite(pairs).all()
            or (pairs < 0).any() or (pairs > 1).any()):
        raise ValueError("EDGE_PROTECT_UV")
    if len(pairs) > 8192 or len(pairs) * len(grids) > 65536:
        raise ValueError("EDGE_PROTECT_BUDGET")
    diff = np.zeros((size + 1, size + 1), dtype=np.int32)
    remaining = 4_000_000
    for n in grids:
        for pair in pairs:
            rows, first, stop = _spans(pair, n)
            remaining -= len(rows)
            if remaining < 0:
                raise ValueError("EDGE_PROTECT_BUDGET")
            y0 = rows * size // n
            y1 = ((rows + 1) * size + n - 1) // n
            x0 = first * size // n
            x1 = (stop * size + n - 1) // n
            # Each set of start rows is unique, as is each set of end rows.
            diff[y0, x0] += 1
            diff[y0, x1] -= 1
            diff[y1, x0] -= 1
            diff[y1, x1] += 1
    np.cumsum(diff, axis=0, out=diff)
    np.cumsum(diff, axis=1, out=diff)
    return diff[:-1, :-1] > 0
