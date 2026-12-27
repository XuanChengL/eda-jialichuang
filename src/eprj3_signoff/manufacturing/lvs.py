"""Reconstruct physical copper components before assigning expected net names."""
from collections import defaultdict

from .common import finding
from .geometry import Shape, cells, contact, overlaps
from .polarity import compose


class Islands:
    def __init__(self):
        self.parent = []

    def new(self):
        i = len(self.parent)
        self.parent.append(i)
        return i

    def find(self, i):
        p = self.parent
        while p[i] != i:
            p[i] = p[p[i]]
            i = p[i]
        return i

    def join(self, i, j):
        a, b = self.find(i), self.find(j)
        if a != b:
            self.parent[max(a, b)] = min(a, b)


class Layer:
    def __init__(self, shapes, islands):
        self.grid = defaultdict(list)
        self.large = defaultdict(list)
        self.coarse = defaultdict(list)
        self.items = []
        endpoints = {}
        for shape in shapes:
            i = islands.new()
            self.items.append((i, shape))
            if shape.kind == "draw" and not shape.rings:
                for point in (shape.a, shape.b):
                    islands.join(i, endpoints.setdefault(point, i))

        # Join contiguous paths first. Most outline segments then share a root
        # with their pour after just one successful polygon query.
        for i, s in self.items:
            x, y, u, v = s.box
            large = (u-x)*(v-y) > 50 or s.grid is not None
            candidates = self.query(s, large)
            for j, t in candidates:
                if (overlaps(s.box, t.box) and islands.find(i) != islands.find(j)
                        and contact(s, t)):
                    islands.join(i, j)
            for key in cells(s.box, .125):
                self.coarse[key].append((i, s))
                if large:
                    self.large[key].append((i, s))
            if not large:
                for key in cells(s.box):
                    self.grid[key].append((i, s))

    def query(self, shape, large=False):
        seen = set()
        indices = ((self.coarse, .125),) if large else ((self.large, .125), (self.grid, 2))
        for grid, scale in indices:
            for key in cells(shape.box, scale):
                for pair in grid.get(key, ()):
                    if pair[0] not in seen:
                        seen.add(pair[0])
                        yield pair

    def hits(self, shape):
        for i, s in self.query(shape):
            if contact(shape, s):
                yield i


def components(shapes):
    """Group nested holes with their shells, keeping disjoint G36 islands apart."""
    for s in shapes:
        if len(s.rings) <= 1:
            yield s
            continue
        parts = [Shape(rings=[r]) for r in s.rings]
        parents = [[j for j, other in enumerate(parts) if j != i and other.inside(part.a)]
                   for i, part in enumerate(parts)]
        for i, containers in enumerate(parents):
            if len(containers) % 2 == 0:
                rings = [s.rings[i]]+[s.rings[j] for j, group in enumerate(parents)
                                      if i in group and len(group) == len(containers)+1]
                yield Shape(rings=rings, line=s.line, kind=s.kind)


def analyze(package, board, issues, context=None):
    islands = Islands()
    layers = {}
    for key, shapes in package.copper.items():
        layers[key] = Layer(components(compose(shapes)), islands)
    for hole in package.holes:
        if hole.pth:
            barrel = Shape(hole.xy, hole.end, hole.diameter/2)
            hits = [i for layer in layers.values() for i in layer.hits(barrel)]
            for i in hits[1:]:
                islands.join(hits[0], i)

    by_root, by_net = defaultdict(list), defaultdict(lambda: defaultdict(list))
    anchored = expected = unknown = 0
    for pad in board.physical.values():
        net = pad["net"]
        if not net:
            continue
        expected += 1
        if pad["x_mm"] is None or pad["layer"] == "UNKNOWN":
            unknown += 1
            continue
        probe = Shape((pad["x_mm"], pad["y_mm"]))
        side = {"TOP": 1, "BOTTOM": 2}.get(pad["layer"])
        roots = {islands.find(i) for key, layer in layers.items()
                 if side in (None, key) for i in layer.hits(probe)}
        if roots:
            anchored += 1
        for root in sorted(roots) or [None]:
            if root is not None:
                by_root[root].append(pad)
            by_net[net][root].append(pad)

    shorts = opens = 0
    for root, pads in by_root.items():
        nets = {pad["net"] for pad in pads}
        if len(nets) > 1:
            shorts += 1
            issues.append(finding("GERBER_LVS_SHORT", "同一实铜岛存在多个网络",
                                  "检查所列焊盘间的铜桥、铺铜间隙和金属化孔",
                                  refs=[p["ref"] for p in pads], nets=nets, locations=pads,
                                  island=root, contacts=pads))
    for net, clusters in by_net.items():
        if len(clusters) > 1 or None in clusters:
            opens += 1
            pads = [p for group in clusters.values() for p in group]
            issues.append(finding("GERBER_LVS_OPEN", "网络焊盘分岛或缺铜",
                                  "核对断点、缺失的铜层和金属化孔，重新导出生产包",
                                  refs=[p["ref"] for p in pads], nets=[net], locations=pads,
                                  clusters=[dict(island=k, pads=v) for k, v in clusters.items()]))
    if context is not None:
        # Keep the actual resolved shapes until the delivery view is projected.
        groups = defaultdict(list)
        for key, layer in layers.items():
            for i, shape in layer.items:
                groups[islands.find(i), key].append(shape)
        context["islands"] = [(root, layer, sorted({p["net"] for p in by_root.get(root, ())}), shapes)
                              for (root, layer), shapes in groups.items()]
    stats = dict(islands=sum(i == p for i, p in enumerate(islands.parent)),
                 expected_pads=expected, anchored_pads=anchored, unknown_pads=unknown,
                 shorts=shorts, opens=opens, layers=sorted(layers))
    return stats, {k: [(shape, {p["net"] for p in by_root.get(islands.find(i), ())})
                       for i, shape in layer.items] for k, layer in layers.items()}
