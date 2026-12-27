"""Board geometry, scan conversion and centre-line traversal, in mm."""
from collections import defaultdict
from math import ceil, dist, floor, inf

from ..manufacturing import source
from ..manufacturing.geometry import Shape, x_at

MIL = source.MIL


class Grid:
    def __init__(self, box, step):
        self.x, self.y, x1, y1 = box
        self.h = step
        self.nx = max(1, ceil(round((x1-self.x)/step, 5)))
        self.ny = max(1, ceil(round((y1-self.y)/step, 5)))
        if self.nx*self.ny > 5000000 or max(self.nx, self.ny) > 50000:
            raise ValueError("mesh size limit")

    def cell(self, p):
        return floor((p[0]-self.x)/self.h), floor((p[1]-self.y)/self.h)

    def xy(self, i, j):
        return self.x+(i+.5)*self.h, self.y+(j+.5)*self.h

    def walk(self, a, b):
        """Amanatides–Woo. Yield cell, entry and exit parameters, exact length."""
        length = dist(a, b)
        if length < 1e-9:
            return
        i, j = self.cell(a)
        dx, dy = b[0]-a[0], b[1]-a[1]
        sx, sy = (1 if dx > 0 else -1), (1 if dy > 0 else -1)
        tx = (self.x+(i+(dx > 0))*self.h-a[0])/dx if dx else inf
        ty = (self.y+(j+(dy > 0))*self.h-a[1])/dy if dy else inf
        ux, uy = self.h/abs(dx) if dx else inf, self.h/abs(dy) if dy else inf
        t = 0.
        if length/self.h > 100000:
            raise ValueError("trace too long")
        while t < 1:
            end = min(tx, ty, 1.)
            if end-t > 1e-11:
                yield (i, j), t, end, length*(end-t)
            if tx <= end+1e-12:
                tx += ux
                i += sx
            if ty <= end+1e-12:
                ty += uy
                j += sy
            t = end

    def raster(self, shapes):
        """Each row is a bitset. XOR crossings per object, OR between objects."""
        mask = [0]*self.ny
        for shape in shapes:
            if not shape.rings:
                if not shape.r:
                    continue
                l, b = self.cell(shape.box[:2])
                u, t = self.cell(shape.box[2:])
                for j in range(max(0, b), min(self.ny, t+1)):
                    for i in range(max(0, l), min(self.nx, u+1)):
                        if shape.inside(self.xy(i, j)):
                            mask[j] |= 1 << i
                continue
            crossings = defaultdict(list)
            for edge in shape.segments:
                bottom, top = sorted((edge[0][1], edge[1][1]))
                start = max(0, ceil((bottom-self.y)/self.h-.5))
                stop = min(self.ny, ceil((top-self.y)/self.h-.5))
                for j in range(start, stop):
                    x = x_at(edge, self.y+(j+.5)*self.h)
                    crossings[j].append(max(0, min(self.nx, ceil((x-self.x)/self.h-.5))))
            for j, xs in crossings.items():
                xs.sort()
                for left, right in zip(xs[::2], xs[1::2]):
                    mask[j] |= (1 << right)-(1 << left)
        return mask


def bits(rows):
    for j, row in enumerate(rows):
        while row:
            bit = row & -row
            yield bit.bit_length()-1, j
            row -= bit


class Board:
    def __init__(self, project, board, stack):
        _, doc, lib = next(r for r in project.documents if r[1].kind == "PCB")
        self.layers = stack["layers"] or [1, *source.inner_layers(doc), 2]
        self.names = {r.body.get("layerName"): r.body.get("layerId") for r in doc.records("LAYER")}
        self.names.update(TOP=1, BOTTOM=2)
        self.board, self.stack = board, stack
        self.fills = defaultdict(list)
        self.blocked = defaultdict(list)
        self.traces = defaultdict(list)
        self.vias = defaultdict(list)
        self.pads = defaultdict(list)
        self.via_count = 0
        self.gaps = []
        unverified = []
        _, pours = source.pours(doc, None, unverified)
        self.unverified = {net for issue in unverified for net in issue["nets"]}
        self.drills = []
        self.copper = list(source.geometry(project, board, pours))
        via_data = {r.line_no: r.body for r in doc.records("VIA")}
        parts = project.board_components.get(board.board, {})
        pads = {}
        for (_, cid, _, pid), p in board.physical.items():
            body = (lib["FOOTPRINT", parts[cid].footprint_id].rows["PAD", pid].body
                    if cid else doc.rows["PAD", pid].body)
            pads[p["line"]] = p, body
            hole = body.get("hole")
            if isinstance(hole, dict) and body.get("plated") is False and p["x_mm"] is not None:
                radius = max(hole.get("width", 0), hole.get("height", 0))*MIL/2
                self.drills.append(Shape((p["x_mm"], p["y_mm"]), r=radius))
        for index, c in enumerate(self.copper):
            s, k, n = c.shape, c.layer, c.net
            if c.kind == "PAD":
                p, body = pads[c.line]
                hole = body.get("hole") or {}
                diameter = body.get("holeDiameter") or (hole.get("width", 0) if isinstance(hole, dict) else 0)
                self.pads[n].append((p, s, k, diameter*MIL))
            elif c.kind == "VIA":
                self.via_count += 1
                self.vias[n].append((c, via_data[c.line]))
            elif c.kind == "POURED" and s.rings:
                self.fills[n, k].append(s)
            elif n:
                if not s.r or dist(s.a, s.b) < 1e-9:
                    self.gaps.append(f"INVALID_TRACE:{c.line}")
                    continue
                self.traces[n].append((c, f"{c.line}:{index}"))
        for r in doc.records("REGION"):
            body = r.body
            types = body.get("prohibitType", ["COPPER"])
            if body.get("regionType") == "PROHIBIT" and any(t in types for t in ("COPPER", "FILL", "PLANE")):
                shape = Shape(rings=source.paths(body["path"], MIL))
                k = int(body.get("layerId", 12))
                for layer in self.layers if k == 12 else [k]:
                    self.blocked[layer].append(shape)
        rings = [ring for r in doc.records("POLY") if r.body.get("layerId") == 11
                 for ring in source.paths(r.body["path"], MIL) if len(ring) >= 3]
        self.outline = Shape(rings=rings) if rings else None
        if self.outline:
            self.box = self.outline.box
        elif self.copper:
            boxes = list(zip(*(c.shape.box for c in self.copper)))
            self.box = (floor(min(boxes[0]))-1, floor(min(boxes[1]))-1,
                        ceil(max(boxes[2]))+1, ceil(max(boxes[3]))+1)
        else:
            self.box = (0, 0, 1, 1)

    def covered(self, net, layer, p):
        return (any(s.inside(p) for s in self.fills[net, layer])
                and not any(s.inside(p) for s in self.blocked[layer]))

    def mask(self, grid, net, layer):
        filled = grid.raster(self.fills[net, layer])
        if not self.blocked[layer]:
            return filled
        return [r & ~b for r, b in zip(filled, grid.raster(self.blocked[layer]))]


def fine_cells(board, grid, net, layer):
    """Flood local subcells before coarsening. Separate islands even inside one cell.

    A local island has four bit masks of exposed faces. Touching faces restore
    narrow links. Full cells use a constant-time fast path.
    """
    n = ceil(grid.h/.1)
    fine = Grid(board.box, grid.h/n)
    rows = board.mask(fine, net, layer)+[0]*n
    full = (1 << n)-1
    center = n//2
    for j in range(grid.ny):
        strip = rows[j*n:j*n+n]
        active = 0
        for row in strip:
            active |= row
        while active:
            i = ((active & -active).bit_length()-1)//n
            active &= ~(full << (i*n))
            block = [(row >> (i*n)) & full for row in strip]
            if all(x == full for x in block):
                yield (i, j), (full,)*4, True, None
                continue
            while any(block):
                y = next(t for t, v in enumerate(block) if v)
                todo = [(block[y] & -block[y], y)]
                island = [0]*n
                while todo:
                    bit, t = todo.pop()
                    if not 0 <= t < n or not block[t] & bit:
                        continue
                    block[t] ^= bit
                    island[t] |= bit
                    todo.extend(((bit >> 1, t), (bit << 1, t), (bit, t-1), (bit, t+1)))
                left = sum((r & 1) << t for t, r in enumerate(island))
                right = sum((r >> (n-1)) << t for t, r in enumerate(island))
                # Keep centre samples and through-going slivers; suppress isolated fringe stubs.
                central = bool(island[center] & (1 << center))
                if central or sum(map(bool, (left, right, island[0], island[-1]))) >= 2:
                    yield (i, j), (left, right, island[0], island[-1]), central, island
