"""Sample actual reference copper and search for clearance-checked via pairs."""
from collections import defaultdict, deque
from math import atan2, ceil, cos, dist, hypot, sin

from ..manufacturing.common import finding
from ..manufacturing.creepage import layer_id
from ..manufacturing.geometry import Shape, cells, contact, project
from .mesh import Grid
from .si_pi import area, shortest


class Plane:
    def __init__(self, board, net, layer):
        self.board, self.net, self.layer = board, net, layer
        self.grid = Grid(board.box, .25)
        self.mask = board.mask(self.grid, net, layer)
        self.index = None

    def inside(self, i, j):
        return 0 <= i < self.grid.nx and 0 <= j < self.grid.ny and self.mask[j] & (1 << i)

    def nearest(self, p):
        x, y = self.grid.cell(p)
        return min(((i, j) for i in range(x-1, x+2) for j in range(y-1, y+2) if self.inside(i, j)),
                   key=lambda key: dist(p, self.grid.xy(*key)), default=None)

    def neighbors(self, cell):
        i, j = cell
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, -1), (-1, 1), (1, -1)):
            if self.inside(i+dx, j+dy):
                yield (i+dx, j+dy), self.grid.h*hypot(dx, dy), None

    def component(self, seed, center, radius):
        found = {seed}
        queue = deque(found)
        while queue:
            for cell, _, _ in self.neighbors(queue.popleft()):
                if cell not in found and dist(self.grid.xy(*cell), center) <= radius:
                    found.add(cell)
                    queue.append(cell)
        return found

    def normal(self, center, a, b):
        r = max(2., 2*dist(a, b)+1.)
        x, y = self.grid.cell(center)
        span = ceil(r/self.grid.h)
        points = [(i, j) for i in range(max(0, x-span), min(self.grid.nx, x+span+1))
                  for j in range(max(0, y-span), min(self.grid.ny, y+span+1))
                  if not self.inside(i, j) and dist(self.grid.xy(i, j), center) <= r]
        if len(points) < 2:
            return (b[0]-a[0])/dist(a, b), (b[1]-a[1])/dist(a, b)
        x = sum(i for i, j in points)/len(points)
        y = sum(j for i, j in points)/len(points)
        cross = sum((i-x)*(j-y) for i, j in points)
        diff = sum((i-x)**2-(j-y)**2 for i, j in points)
        theta = atan2(2*cross, diff)/2
        nx, ny = -sin(theta), cos(theta)
        return (-nx, -ny) if nx*(b[0]-a[0])+ny*(b[1]-a[1]) < 0 else (nx, ny)

    def obstacles(self):
        index = defaultdict(list)
        for c in self.board.copper:
            if c.net != self.net or c.kind in ("VIA", "PAD"):
                for cell in cells(c.shape.box, .5):
                    index[cell].append(c)
        return index

    def valid(self, p, component, cfg):
        board = self.board
        rad = cfg.get("via_diameter_mm", .6)/2
        keep = rad+cfg.get("clearance_mm", .25)
        edge = rad+cfg.get("edge_clearance_mm", .3)
        pitch = cfg.get("min_pitch_mm", .6)
        if self.grid.cell(p) not in component or not board.covered(self.net, self.layer, p):
            return False
        if not all(board.covered(self.net, self.layer, (p[0]+rad*cos(i*.7853981633974483),
                                                        p[1]+rad*sin(i*.7853981633974483))) for i in range(8)):
            return False
        if not board.outline.inside(p) or any(dist(p, project(p, a, b)) < edge
                                               for a, b in board.outline.segments):
            return False
        disk = Shape(p, r=keep)
        if any(dist(p, hole.a) < max(pitch, keep+hole.r) for hole in board.drills):
            return False
        if any(contact(disk, s) for shapes in board.blocked.values() for s in shapes):
            return False
        seen = set()
        for key in cells(Shape(p, r=max(pitch, keep)).box, .5):
            for c in self.index.get(key, ()):
                if id(c) in seen:
                    continue
                seen.add(id(c))
                if c.kind in ("PAD", "VIA"):
                    l, bot, r, t = c.shape.box
                    radius = max(r-l, t-bot)/2
                    if dist(p, ((l+r)/2, (bot+t)/2)) < max(pitch, keep+radius):
                        return False
                if contact(disk, c.shape):
                    return False
        return True

    def candidates(self, center, a, b, seeds, cfg):
        if not self.board.outline or None in seeds:
            return []
        if self.index is None:
            self.index = self.obstacles()
        nx, ny = self.normal(center, a, b)
        diameter = cfg.get("via_diameter_mm", .6)
        keep = diameter/2+cfg.get("clearance_mm", .25)
        half_seam = abs((b[0]-a[0])*nx+(b[1]-a[1])*ny)/2
        radius = cfg.get("search_radius_mm", 5.)
        sides = [self.component(seed, center, max(radius, 10)+3) for seed in seeds]

        def first(u, sign, side, bound):
            start_step = max(2, ceil((half_seam+keep)*20))
            for step in range(start_step, int((half_seam+bound)*20)+1):
                s = step*.05
                p = (center[0]-ny*u+sign*s*nx, center[1]+nx*u+sign*s*ny)
                if self.valid(p, side, cfg):
                    return s, dict(x_mm=p[0], y_mm=p[1])

        pairs = []
        for bound in sorted({radius, max(radius, 10.)}):
            for offset in (0, .25, .5, .75, 1., 1.25, 1.5, 2.):
                for u in ((offset, -offset) if offset else (0.,)):
                    left = first(u, -1, sides[0], bound)
                    if not left:
                        continue
                    right = first(u, 1, sides[1], bound)
                    if not right:
                        continue
                    sa, sb = left[0], right[0]
                    if sa+sb < max(cfg.get("min_pitch_mm", .6), diameter+cfg.get("clearance_mm", .25)):
                        continue
                    da, db = sa-half_seam, sb-half_seam
                    pairs.append(dict(side_a=left[1], side_b=right[1], layer=self.layer, net=self.net,
                                      hole_mm=cfg.get("via_hole_mm", .3), diameter_mm=diameter,
                                      offset_u_mm=u, distance_to_seam_mm=min(da, db),
                                      clearance_margin_mm=min(da, db)-keep,
                                      score=da+db+2*abs(u)+.001*abs(da-db)))
            if pairs:
                break
        pairs.sort(key=lambda v: (v["score"], v["offset_u_mm"]))
        return [dict(p, pair_id=i+1) for i, p in enumerate(pairs[:cfg.get("max_candidates", 2)])]


def crossing(board, c, ref, layer):
    shape = c.shape
    x, y = shape.a
    n = ceil(dist(shape.a, shape.b)/min(shape.r, .1))
    if n > 1000000:
        raise ValueError("trace sampling limit")
    start = worst = None
    for i in range(n+1):
        p = x+(shape.b[0]-x)*i/n, y+(shape.b[1]-y)*i/n
        if board.covered(ref, layer, p):
            if start and (not worst or dist(start, p) > dist(*worst)):
                worst = start, p
            last, start = p, None
        elif i == 0:
            last = None
        elif last and not start:
            start = last
    return worst


def check(board, cfg, issues, gaps):
    ref = cfg.get("reference_net", "GND")
    z = board.stack.get("z_mm", {k: i for i, k in enumerate(board.layers)})
    planes = {}
    names = {str(k).upper(): int(v) for k, v in board.names.items() if k is not None and v is not None}

    def resolve_layer(val):
        try:
            return layer_id(val, names)
        except ValueError:
            return val

    for entry in cfg.get("critical_nets", []):
        row = {"net": entry} if isinstance(entry, str) else entry
        net = row["net"]
        if ref in board.unverified:
            gaps.append("REFERENCE_PLANE_UNRESOLVED:"+net)
            continue
        checked = 0
        allowed_layers = [resolve_layer(k) for k in row.get("layers", board.layers)]
        for c, _ in board.traces[net]:
            if c.kind != "LINE" or c.layer not in allowed_layers:
                continue
            layer = row.get("reference_layer")
            if layer is None:
                layer = min((k for k in z if k != c.layer and board.fills[ref, k]),
                            key=lambda k: abs(z[k]-z[c.layer]), default=None)
            else:
                layer = resolve_layer(layer)
            if not board.fills[ref, layer] or layer == c.layer:
                gaps.append("REFERENCE_PLANE_UNRESOLVED:"+net)
                continue
            checked += 1
            worst = crossing(board, c, ref, layer)
            if not worst:
                continue
            direct = dist(*worst)
            if direct < cfg.get("min_gap_mm", .5) and not (
                    "max_detour_ratio" in cfg or "max_loop_area_increment_mm2" in cfg):
                continue
            if layer not in planes:
                planes[layer] = Plane(board, ref, layer)
            plane = planes[layer]
            a, b = worst
            center = (a[0]+b[0])/2, (a[1]+b[1])/2
            seeds = plane.nearest(a), plane.nearest(b)
            detour = ratio = increment = None
            path = []
            if None not in seeds:
                try:
                    length, route, _ = shortest(seeds[0], {seeds[1]}, plane.neighbors)
                    path = [plane.grid.xy(*cell) for cell in route]
                    detour = length+dist(a, path[0])+dist(b, path[-1])
                    ratio, increment = detour/direct, area([a, *path, b])
                except ValueError:
                    pass
            if detour is None:
                gaps.append("RETURN_DETOUR_UNRESOLVED:"+net)
            if direct < cfg.get("min_gap_mm", .5) and not (
                    ratio and ratio > cfg.get("max_detour_ratio", float("inf")) or
                    increment and increment > cfg.get("max_loop_area_increment_mm2", float("inf"))):
                continue
            stitch = cfg.get("stitching", {})
            pairs, reason = [], None
            hint = f"在参考层 {layer} 的 {center} mm 处调整走线，保持回流连续"
            if stitch.get("enabled", True):
                pairs = plane.candidates(center, a, b, seeds, stitch)
                if pairs:
                    hint += f"，核实另一参考层连通后可在 {pairs[0]['side_a']} 和 {pairs[0]['side_b']} 缝合"
                else:
                    reason = "NO_VALID_STITCHING_SITE"
                    gaps.append(reason+":"+net)
            issues.append(finding("RETURN_PATH_SPLIT_CROSSING", "关键信号跨越参考铜缺口", hint,
                                  nets=[net, ref], net=net, trace_layer=c.layer, reference_layer=layer,
                                  locations=[dict(layer=layer, x_mm=center[0], y_mm=center[1])],
                                  trace_segment=[c.shape.a, c.shape.b], reference_net=ref,
                                  crossing_points_mm=worst, gap_mm=direct, direct_length_mm=direct,
                                  detour_length_mm=detour, detour_ratio=ratio, detour_path_mm=path,
                                  loop_area_increment_mm2=increment, stitching_candidates=pairs,
                                  stitching_reason=reason))
        if not checked:
            gaps.append("RETURN_TRACE_UNRESOLVED:"+net)
