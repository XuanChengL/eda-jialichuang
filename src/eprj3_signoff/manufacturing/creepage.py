"""In-plane clearance and shortest visible paths around routed openings."""
import heapq
import re
from collections import defaultdict
from itertools import combinations
from math import dist, inf

from .common import finding
from .geometry import EPS, Shape, bounds, cells, contact, intersection, nearest, overlaps, project
from .source import Copper, geometry


def slots(package):
    for hole in package.holes:
        if not hole.pth:
            yield Shape(rings=Shape(hole.xy, hole.end, hole.diameter/2).outline(.01))
    for layer, shapes in package.outline.items():
        paths, loops = defaultdict(list), []
        for s in shapes:
            if s.kind == "draw" and not s.rings:
                paths[s.path].append(s)
            elif s.rings:
                loops.append(s)
            elif s.kind == "flash":
                yield Shape(rings=s.outline(.01))
        # Some exporters use a fresh move before each side of a cutout.
        chains = list(paths.values())
        while chains:
            path = chains.pop(0)
            while dist(path[-1].b, path[0].a) >= 1e-5:
                tail = path[-1].b
                match = next((i for i, chain in enumerate(chains)
                              if dist(chain[0].a, tail) < 1e-5 or dist(chain[-1].b, tail) < 1e-5), None)
                if match is None:
                    break
                nxt = chains.pop(match)
                if dist(nxt[0].a, tail) >= 1e-5:
                    nxt = [Shape(s.b, s.a, s.r, dark=s.dark, kind=s.kind, line=s.line, path=s.path)
                           for s in reversed(nxt)]
                path.extend(nxt)
            points = [path[0].a]+[s.b for s in path]
            if len(points) > 3 and dist(points[0], points[-1]) < 1e-5:
                loops.append(Shape(rings=[points[:-1]]))
            else:
                for s in path:
                    yield Shape(rings=s.outline(.01))
        if layer == "GKO" and loops:
            loops.remove(max(loops, key=lambda s: (s.box[2]-s.box[0])*(s.box[3]-s.box[1])))
        yield from loops


def visible(a, b, obstacles):
    """Allow tangency and travel along slot edges, never through an interior."""
    box = bounds(a, b)
    for slot in obstacles:
        if not overlaps(box, slot.box):
            continue
        cuts = {a, b}
        for c, d in slot.segments:
            hit = intersection(a, b, c, d)
            if hit:
                cuts.add(hit)
        dx, dy = b[0]-a[0], b[1]-a[1]
        points = sorted(cuts, key=lambda p: (p[0]-a[0])*dx+(p[1]-a[1])*dy)
        for p, q in zip(points, points[1:]):
            if dist(p, q) < EPS:
                continue
            mid = (p[0]+q[0])/2, (p[1]+q[1])/2
            if slot.inside(mid) and not any(dist(mid, project(mid, c, d)) < EPS
                                            for c, d in slot.segments):
                return False
    return True


def expanded(box, d):
    x, y, u, v = box
    return x-d, y-d, u+d, v+d


def boundaries(objects):
    for obj in objects:
        if obj.shape.rings:
            for a, b in obj.shape.segments:
                yield Shape(a, b), obj
        else:
            yield obj.shape, obj


def minimum(left, right, obstacles=(), limit=2.):
    """Expand a search radius until all potentially closer pairs were examined."""
    # Edge distances alone miss a pad fully inside the opposite domain's plane.
    if not obstacles:
        for group, other, reverse in ((left, right, False), (right, left, True)):
            centers = defaultdict(list)
            for candidate in other:
                x, y = candidate.shape.a
                centers[int(x//4), int(y//4)].append(candidate)
            for obj in group:
                if obj.shape.rings:
                    for key in cells(obj.shape.box, .25):
                        for candidate in centers.get(key, ()):
                            p = candidate.shape.a
                            if obj.shape.inside(p):
                                pair = (candidate, obj) if reverse else (obj, candidate)
                                return 0., p, p, *pair
    grid = defaultdict(list)
    for s, obj in boundaries(right):
        for key in cells(s.box, .25):
            grid[key].append((s, obj))
    best = (inf, None, None, None, None)
    while True:
        for s, a in boundaries(left):
            box = expanded(s.box, min(limit, best[0]))
            seen = set()
            for key in cells(box, .25):
                for t, b in grid.get(key, ()):
                    if t in seen or not overlaps(t.box, box):
                        continue
                    seen.add(t)
                    d, p, q = nearest(s, t)
                    if d < best[0] and visible(p, q, obstacles):
                        best = d, p, q, a, b
                        if d <= EPS:
                            return best
        if best[0] <= limit or limit >= 4096 or obstacles:
            return best
        limit *= 2


def shortest(left, right, direct, obstacles):
    d, a, b, _, _ = direct
    if visible(a, b, obstacles):
        return d, [a, b]
    vertices = sorted({p for slot in obstacles for ring in slot.rings for p in ring})
    graph = defaultdict(list)
    for i, j in combinations(range(len(vertices)), 2):
        p, q = vertices[i], vertices[j]
        if visible(p, q, obstacles):
            graph[i].append((j, dist(p, q)))
            graph[j].append((i, dist(p, q)))
    # Virtual source and sink: project each obstacle vertex onto copper boundaries.
    start, end = -2, -1
    witness = {}
    for i, p in enumerate(vertices):
        for node, group in ((start, left), (end, right)):
            best = inf
            for obj in group:
                if not overlaps(expanded(obj.shape.box, best), bounds(p, p)):
                    continue
                length, _, point = nearest(Shape(p), obj.shape)
                if length < best and visible(p, point, obstacles):
                    best, witness[node, i] = length, point
            if best < inf:
                if node == start:
                    graph[start].append((i, best))
                else:
                    graph[i].append((end, best))
    queue, costs, prev = [(0., start)], {start: 0.}, {}
    while queue:
        length, node = heapq.heappop(queue)
        if length > costs[node]:
            continue
        if node == end:
            break
        for nxt, weight in graph[node]:
            if length+weight < costs.get(nxt, inf):
                costs[nxt], prev[nxt] = length+weight, node
                heapq.heappush(queue, (length+weight, nxt))
    if end not in prev:
        alt = minimum(left, right, obstacles, limit=max(d*2, 10.))
        return (alt[0], [alt[1], alt[2]]) if alt[0] < inf else (None, [])
    chain = [prev[end]]
    while prev[chain[-1]] != start:
        chain.append(prev[chain[-1]])
    path = [witness[start, chain[-1]], *(vertices[i] for i in reversed(chain)), witness[end, chain[0]]]
    # A different pair of copper edges can have an unobstructed shorter path.
    alt = minimum(left, right, obstacles, limit=costs[end])
    if alt[0] < costs[end]:
        return alt[0], [alt[1], alt[2]]
    return costs[end], path


def layer_id(value, names):
    token = str(value).upper()
    if token in names:
        return names[token]
    if token.isdecimal():
        return int(token)
    if token in ("TOP", "TOPLAYER") or token.endswith("_TOP"):
        return 1
    if token in ("BOTTOM", "BOTTOMLAYER") or token.endswith("_BOTTOM"):
        return 2
    m = re.match(r"L(\d+)", token)
    if m:
        return 1 if m[1] == "1" else 13+int(m[1])
    raise ValueError(f"未知铜层 {value}")


def analyze(project, board, doc, fills, package, artwork, bands, issues):
    if not bands:
        return []
    names = {r.body["layerName"].upper(): int(r.body["layerId"]) for r in doc.records("LAYER")
             if r.body.get("layerName")}
    source = list(geometry(project, board, fills))
    actual = [Copper(s, k, next(iter(nets)) if len(nets) == 1 else "", "Gerber", s.line)
              for k, entries in artwork.items() for s, nets in entries]
    physical = list(slots(package))
    results = []
    for band in bands:
        keepout = Shape(rings=[list(map(tuple, band["polygon"]))])
        layers = {layer_id(v, names) for v in band.get("layers", [])}
        exempt = set(band.get("exempt_refs", []))
        domains = [set(band.get("domain_"+side+"_nets", [])) for side in "ab"]
        groups = defaultdict(lambda: [[], []])
        hits = 0
        source_hits = []
        for obj in source+actual:
            if obj.layer != 12 and layers and obj.layer not in layers:
                continue
            if obj.ref not in exempt and contact(obj.shape, keepout):
                if obj.kind == "Gerber":
                    if obj.shape.kind == "flash" and any(
                            p.ref in exempt and p.layer in (12, obj.layer) and contact(obj.shape, Shape(p.shape.a))
                            for p in source if p.kind == "PAD"):
                        continue
                    if any(h.layer in (12, obj.layer) and (not obj.net or not h.net or h.net == obj.net)
                           and contact(obj.shape, h.shape) for h in source_hits):
                        continue
                else:
                    source_hits.append(obj)
                hits += 1
                issues.append(finding("ISO_BAND_INTRUSION", "铜对象侵入隔离带",
                                      "移动铜对象并重新铺铜", refs=[obj.ref], nets=[obj.net],
                                      band=band["id"], layer=obj.layer, line=obj.line,
                                      kind=obj.kind, xy_mm=nearest(obj.shape, keepout)[1]))
            for i, domain in enumerate(domains):
                if obj.net in domain:
                    for layer in (layers or {1, 2}) if obj.layer == 12 else (obj.layer,):
                        groups[layer][i].append(obj)
        obstacles = physical+[Shape(rings=[list(map(tuple, p))]) for p in band.get("slots", [])]
        result = dict(id=band["id"], intrusions=hits, slots=len(obstacles))
        results.append(result)
        for layer, (left, right) in groups.items():
            if not left or not right:
                continue
            direct = minimum(left, right)
            d, a, b, obj_a, obj_b = direct
            if not obj_a:
                continue
            if d < result.get("clearance_mm", inf):
                result.update(clearance_mm=d, clearance_segment_mm=[a, b], clearance_layer=layer)
            length, path = shortest(left, right, direct, obstacles)
            if length is not None and length < result.get("creepage_mm", inf):
                result.update(creepage_mm=length, creepage_path_mm=path, creepage_layer=layer)
        for key, rule, field in (("clearance", "CLEARANCE_VIOLATION", "clearance_segment_mm"),
                                 ("creepage", "CREEPAGE_VIOLATION", "creepage_path_mm")):
            threshold = band.get("min_"+key+"_mm", 0)
            metric = key+"_mm"
            if result.get(metric, inf)+EPS < threshold:
                issues.append(finding(rule, "异域铜间距低于声明值", "增加隔离间距并复核铣槽",
                                      nets=domains[0] | domains[1], band=band["id"], minimum_mm=threshold,
                                      layer=result[key+"_layer"], **{metric: result[metric], field: result[field]}))
    return results
