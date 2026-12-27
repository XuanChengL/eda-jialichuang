"""Hybrid copper graph. Lengths and cross sections are in mm and mm²."""
from collections import defaultdict
from dataclasses import dataclass
from math import ceil, dist, pi

from ..manufacturing.geometry import Shape, contact, project
from .mesh import Grid, MIL, fine_cells


def barrel_area(hole, plate):
    if not 0 < 2*plate < hole:
        raise ValueError("invalid plating")
    return pi*plate*(hole-plate)


@dataclass(slots=True)
class Edge:
    u: int
    v: int
    length: float
    area: float
    kind: str
    src: str
    hole: float = 0.
    current: float = 0.


class Network:
    def __init__(self, board, net, grid, plating, limit):
        self.board = board
        self.net, self.grid, self.stack = net, grid, board.stack
        self.nodes, self.edges, self.xy = [], [], []
        self.pads, self.contacts, self.via_xy = {}, {}, {}
        self.dangling = self.ideal = 0
        self.limit = limit
        self.junctions = []
        self.planes, self.lines = defaultdict(list), defaultdict(list)
        self.islands = {}
        self.volts, self.power, self.density = {}, defaultdict(float), {}
        self.sources, self.loads = set(), defaultdict(float)
        self.inferred = False
        self.thickness = self.stack.get("copper_mm", {})
        for k in board.layers:
            if board.fills[net, k]:
                self._plane(board, k)
        self.plane_count = len(self.nodes)
        for c, src in board.traces[net]:
            self._trace(c.shape, c.layer, src, "trace" if c.kind == "LINE" else "spoke")
        for p, shape, layer, hole in board.pads[net]:
            xy = p["x_mm"], p["y_mm"]
            lands = self._lands(xy, shape, board.layers if layer == 12 else [layer], True)
            if layer == 12 and len(lands) > 1:
                self._column(lands, hole, plating, str(p["line"]))
                self.via_xy[str(p["line"])] = xy
            node = lands[0]
            self.pads[p["ref"], p["pin"]] = node
            self.contacts[node] = xy
        for c, body in board.vias[net]:
            layers = [k for k in board.layers if k not in (body.get("unusedInnerLayers") or [])]
            lands = self._lands(c.shape.a, c.shape, layers, False)
            if len(lands) < 2:
                self.dangling += 1
            else:
                self._column(lands, body["holeDiameter"]*MIL, plating, str(c.line))
                self.via_xy[str(c.line)] = c.shape.a
        self.parent = list(range(len(self.nodes)))
        for e in self.edges:
            self.parent[self.root(e.u)] = self.root(e.v)
        # Recover sub-cell contacts missed by centre samples. A geometric
        # witness may join components, never add a second parallel conductor.
        for u, v, length, width, kind, src in self.junctions:
            a, b = self.root(u), self.root(v)
            if a != b:
                self.horizontal(u, v, max(length, 1e-8), width, kind, src)
                self.parent[a] = b

    def root(self, node):
        parent = self.parent
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def node(self, k, cell, xy):
        idx = len(self.nodes)
        if idx >= self.limit:
            raise MeshLimit
        self.nodes.append((k, *cell))
        self.xy.append(xy)
        return idx

    def horizontal(self, u, v, length, width, kind, src):
        if u != v and length > 1e-9:
            k = self.nodes[u][0]
            self.edges.append(Edge(u, v, length, self.thickness.get(k, 1)*width, kind, src))

    def _plane(self, board, k):
        h = self.grid.h
        step = h/ceil(h/.1)
        for (i, j), faces, central, mask in fine_cells(board, self.grid, self.net, k):
            v = self.node(k, (i, j), self.grid.xy(i, j))
            self.planes[k, i, j].append((v, faces, central))
            if mask:
                self.islands[v] = mask
            for key, side in (((k, i-1, j), 0), ((k, i, j-1), 2)):
                for u, other, bulk in self.planes.get(key, ()):
                    shared = faces[side] & other[side+1]
                    if shared:
                        width = h if central and bulk else step*shared.bit_count()
                        self.horizontal(u, v, h, width, "grid" if central and bulk else "bridge",
                                        f"{k}:{i}:{j}")

    def _island(self, key, p):
        """Pick the nearest fine component without shorting separate islands."""
        group = self.planes.get(key, ())
        if len(group) < 2:
            return group[0][0] if group else None
        _, i, j = key
        n = ceil(self.grid.h/.1)
        x = ((p[0]-self.grid.x)/self.grid.h-i)*n-.5
        y = ((p[1]-self.grid.y)/self.grid.h-j)*n-.5
        return min(((a-x)**2+(b-y)**2, u) for u, _, _ in group
                   for b, row in enumerate(self.islands[u]) for a in range(n) if row & (1 << a))[1]

    def _anchor(self, k, cell, xy, shape):
        key = (k, *cell)
        for u, old in self.lines[key]:
            if contact(shape, old):
                return u
        if key in self.planes and self.board.covered(self.net, k, xy):
            return self._island(key, xy)
        for u, _, central in self.planes.get(key, ()):
            if central and shape.inside(self.xy[u]):
                return u
        return self.node(k, cell, xy)

    def _tip(self, tip, node, k, shape, kind, src):
        disk = Shape(tip, r=shape.r)
        i, j = self.grid.cell(tip)
        for x in range(i-1, i+2):
            for y in range(j-1, j+2):
                for v, old in self.lines.get((k, x, y), ()):
                    if v != node and old is not shape and contact(disk, old):
                        # Use only the piece of the old trace local to this contact.
                        if self.grid.cell(project(tip, old.a, old.b)) == (x, y):
                            length = dist(self.xy[v], self.xy[node])
                            self.junctions.append((node, v, length, shape.r*2, kind, src))
        if node < self.plane_count:
            return
        # The centre of a round spoke end can still be in the clearance hole.
        for fill in self.board.fills[self.net, k]:
            if not contact(disk, fill):
                continue
            points = [tip] if fill.inside(tip) else [
                project(tip, *edge) for edge in fill.nearby(disk.box)]
            for p in sorted(points, key=lambda p: (dist(p, tip), p)):
                if dist(p, tip) > shape.r+1e-9:
                    break
                if any(s.inside(p) for s in self.board.blocked[k]):
                    continue
                v = self._island((k, *self.grid.cell(p)), p)
                if v is not None:
                    length = dist(self.xy[node], p)
                    self.junctions.append((node, v, length, shape.r*2, kind, src))
                    return

    def _trace(self, shape, k, src, kind):
        a, b = shape.a, shape.b
        parts = list(self.grid.walk(a, b))
        previous = None
        for idx, (cell, start, stop, length) in enumerate(parts):
            t = 0 if not idx else 1 if idx == len(parts)-1 else (start+stop)/2
            xy = a[0]+(b[0]-a[0])*t, a[1]+(b[1]-a[1])*t
            u = self._anchor(k, cell, xy, shape)
            key = (k, *cell)
            self.lines[key].append((u, shape))
            on_plane = any(v == u for v, _, _ in self.planes.get(key, ()))
            # Series-combine the two halves on either side of a DDA crossing.
            # End nodes sit at the actual endpoints, so the lengths sum to L.
            if previous is not None and not (on_plane and prev_plane):
                self.horizontal(previous, u, remainder+(length if idx == len(parts)-1 else length/2),
                                shape.r*2, kind, src)
            if idx == 0:
                self._tip(a, u, k, shape, kind, src)
            if idx == len(parts)-1:
                self._tip(b, u, k, shape, kind, src)
            previous, prev_plane = u, on_plane
            remainder = length if not idx else length/2

    def _lands(self, xy, shape, layers, pad):
        grid = self.grid
        i, j = grid.cell(xy)
        l, bottom = grid.cell(shape.box[:2])
        r, top = grid.cell(shape.box[2:])
        lands = []
        for k in layers:
            hits = set()
            for x in range(l-1, r+2):
                for y in range(bottom-1, top+2):
                    key = (k, x, y)
                    for v, s in self.lines.get(key, ()):
                        if contact(s, shape) and (key == (k, i, j) or shape.inside(self.xy[v])
                                                  or grid.cell(project(xy, s.a, s.b)) == (x, y)):
                            hits.add(v)
                    if key in self.planes and (i, j) == (x, y) and self.board.covered(self.net, k, xy):
                        hits.add(self._island(key, xy))
                    for v, _, central in self.planes.get(key, ()):
                        if central and shape.inside(self.xy[v]):
                            hits.add(v)
            if not hits and not pad:
                continue
            if hits:
                u = min(hits, key=lambda v: (dist(xy, self.xy[v]), v))
                for v in sorted(hits-{u}):
                    if max(u, v) >= self.plane_count:
                        self.horizontal(u, v, dist(self.xy[u], self.xy[v]), grid.h, "pad", str(u))
            else:
                u = self.node(k, (i, j), xy)
            if pad:
                self.lines[k, i, j].append((u, shape))
            lands.append(u)
        return lands

    def _column(self, lands, hole, plate, src):
        z = self.stack.get("z_mm", {})
        if not hole:
            self.ideal += 1
        for u, v in zip(lands, lands[1:]):
            a, b = self.nodes[u][0], self.nodes[v][0]
            length = z[b]-z[a] if z else 1.
            self.edges.append(Edge(u, v, length, barrel_area(hole, plate) if hole else 1.,
                                   "via" if hole else "ideal", src, hole))


class MeshLimit(ValueError):
    pass


def build(board, nets, config):
    h = config.get("grid_step_mm", .5)
    limit = config.get("max_nodes_per_net", 6000)
    plate = config.get("via_plating_mm", .025)
    steps = [h]+[s for s in (.4, .5, .6, .75, 1., 1.25) if s > h]
    if "grid_step_mm" not in config and nets:
        steps.insert(0, .4)
    for step in steps:
        grid = Grid(board.box, step)
        try:
            graphs = {n: Network(board, n, grid, plate, limit) for n in nets}
        except MeshLimit:
            continue
        return grid, graphs
    raise MeshLimit("NODE_BUDGET_EXCEEDED")
