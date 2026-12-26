"""Subtract later clear artwork before union. Split at every boundary crossing."""
from collections import defaultdict

from .geometry import EPS, Shape, bounds, contact, intersection, x_at


def subtract(shape, mask):
    """Horizontal trapezoids preserve components even when a cut bisects one flash."""
    left, right = (Shape(rings=obj.outline()) if not obj.rings else obj
                   for obj in (shape, mask))
    levels = {p[1] for obj in (left, right) for ring in obj.rings for p in ring}
    for e in left.segments:
        for f in right.nearby(bounds(*e)):
            p = intersection(*e, *f)
            if p:
                levels.add(p[1])
    events = defaultdict(list)
    for side, obj in enumerate((left, right)):
        for edge in obj.segments:
            a, b = sorted([edge[0][1], edge[1][1]])
            if a < b:
                events[a].append((True, side, edge))
                events[b].append((False, side, edge))
    active = set()
    levels = sorted(levels)
    for low, high in zip(levels, levels[1:]):
        for add, side, edge in events[low]:
            (active.add if add else active.discard)((side, edge))
        if high-low <= EPS:
            continue
        mid = (low+high)/2
        inside = [False, False]
        for x, side, edge in sorted((x_at(e, mid), side, e) for side, e in active):
            before = inside[0] and not inside[1]
            inside[side] = not inside[side]
            after = inside[0] and not inside[1]
            if after and not before:
                start, start_x = edge, x
            elif before and not after and x-start_x > EPS:
                ring = [(x_at(e, y), y) for e, y in
                        ((start, low), (edge, low), (edge, high), (start, high))]
                yield Shape(rings=[ring], line=shape.line, kind=shape.kind, path=shape.path)


def compose(shapes):
    if all(s.dark for s in shapes):
        return shapes
    result = []
    for s in shapes:
        if s.dark:
            result.append(s)
        else:
            result = [piece for old in result for piece in
                      (subtract(old, s) if contact(old, s) else (old,))]
    return result
