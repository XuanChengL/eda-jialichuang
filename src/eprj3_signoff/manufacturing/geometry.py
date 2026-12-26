"""Millimetre geometry. The spatial hash only selects candidates, never copper."""
from bisect import bisect_right
from collections import defaultdict
from math import acos, atan2, ceil, cos, dist, floor, pi, sin, tau

EPS = 1e-9


def rotate(p, angle):
    c, s = cos(angle), sin(angle)
    return p[0]*c-p[1]*s, p[0]*s+p[1]*c


def arc(a, b, center, ccw, tolerance=.01):
    x, y = center
    start = atan2(a[1]-y, a[0]-x)
    sign = 1 if ccw else -1
    sweep = ((atan2(b[1]-y, b[0]-x)-start)*sign) % tau or tau
    r = dist(a, center)
    if not 0 < r < 1e5:
        raise ValueError("invalid arc radius")
    n = ceil(sweep / (2*acos(max(.5, 1-tolerance/r))))
    return [(x+r*cos(start+sign*sweep*i/n), y+r*sin(start+sign*sweep*i/n))
            for i in range(1, n)] + [b]


def cells(box, scale=2):
    x, y, u, v = box
    i, j, k, l = floor(x*scale), floor(y*scale), floor(u*scale), floor(v*scale)
    if (k-i+1)*(l-j+1) > 1000000:
        raise ValueError("geometry exceeds spatial index limit")
    for a in range(i, k+1):
        for b in range(j, l+1):
            yield a, b


def overlaps(a, b):
    return a[0] <= b[2]+EPS and b[0] <= a[2]+EPS and a[1] <= b[3]+EPS and b[1] <= a[3]+EPS


def bounds(a, b, r=0):
    return min(a[0], b[0])-r, min(a[1], b[1])-r, max(a[0], b[0])+r, max(a[1], b[1])+r


def edges(points):
    return zip(points, points[1:]+points[:1])


def project(p, a, b):
    dx, dy = b[0]-a[0], b[1]-a[1]
    if not (dx or dy):
        return a
    t = ((p[0]-a[0])*dx+(p[1]-a[1])*dy)/(dx*dx+dy*dy)
    return a if t <= 0 else b if t >= 1 else (a[0]+dx*t, a[1]+dy*t)


def intersection(a, b, c, d):
    dx, dy = b[0]-a[0], b[1]-a[1]
    ex, ey = d[0]-c[0], d[1]-c[1]
    det = dx*ey-dy*ex
    if not det:
        return None
    x, y = c[0]-a[0], c[1]-a[1]
    t, u = (x*ey-y*ex)/det, (x*dy-y*dx)/det
    if -EPS <= t <= 1+EPS and -EPS <= u <= 1+EPS:
        return a[0]+dx*t, a[1]+dy*t


def closest(a, b, c, d):
    p = intersection(a, b, c, d)
    if p:
        return 0., p, p
    return min((dist(s, t), s, t) for s, t in (
        (a, project(a, c, d)), (b, project(b, c, d)),
        (project(c, a, b), c), (project(d, a, b), d)))


def x_at(edge, y):
    (x, y0), (u, y1) = edge
    return x+(u-x)*(y-y0)/(y1-y0)


class Shape:
    """Capsule (including disks/points) or even-odd contours with indexed edges."""
    __slots__ = ("a", "b", "r", "rings", "box", "segments", "grid", "rows", "cache",
                 "dark", "kind", "line", "path")

    def __init__(self, a=None, b=None, r=0., *, rings=(), dark=True, kind="", line=0, path=0):
        self.dark, self.kind, self.line, self.path = dark, kind, line, path
        self.rings, self.r = rings, r
        if not 0 <= r < 10000:
            raise ValueError("invalid geometry radius")
        self.grid = self.rows = None
        if not rings:
            self.a, self.b = a, b or a
            self.box = bounds(self.a, self.b, r)
            self.segments = [(self.a, self.b)]
            return
        self.a = self.b = rings[0][0]
        xs, ys = zip(*(p for ring in rings for p in ring))
        self.box = min(xs), min(ys), max(xs), max(ys)
        # Cancel doubled keyhole cuts. A retraced slit is not a copper edge.
        unique = {}
        for ring in rings:
            for p, q in edges(ring):
                if p == q:
                    continue
                key = (p, q) if p < q else (q, p)
                if key in unique:
                    del unique[key]
                else:
                    unique[key] = p, q
        self.segments = list(unique.values())
        if len(self.segments) < 3:
            raise ValueError("degenerate polygon")
        if len(self.segments) > 24:
            self.grid, self.rows, self.cache = defaultdict(list), defaultdict(list), {}
            for edge in self.segments:
                box = bounds(*edge)
                for cell in cells(box):
                    self.grid[cell].append(edge)
                for j in range(floor(box[1]*10), floor(box[3]*10)+1):
                    self.rows[j].append(edge)

    def nearby(self, box):
        if self.grid is None:
            return self.segments
        return {e for cell in cells(box) for e in self.grid.get(cell, ())}

    def inside(self, p):
        x, y = p
        l, b, u, t = self.box
        if x < l-EPS or x > u+EPS or y < b-EPS or y > t+EPS:
            return False
        if not self.rings:
            return dist(p, project(p, self.a, self.b)) <= self.r+EPS
        if self.rows is None:
            return sum((a[1] > y) != (b[1] > y) and x_at((a, b), y) > x
                       for a, b in self.segments) % 2
        if y not in self.cache:
            self.cache[y] = sorted(x_at(e, y) for e in self.rows.get(floor(y*10), ())
                                   if (e[0][1] > y) != (e[1][1] > y))
        return bisect_right(self.cache[y], x) % 2

    def outline(self, tolerance=.002):
        if self.rings:
            return self.rings
        a, b, r = self.a, self.b, self.r
        angle = atan2(b[1]-a[1], b[0]-a[0])
        n = max(6, ceil(pi/(2*acos(max(.5, 1-tolerance/r)))))
        return [[(x+r*cos(theta+i*pi/n), y+r*sin(theta+i*pi/n))
                 for (x, y), theta in ((b, angle-pi/2), (a, angle+pi/2))
                 for i in range(n+1)]]


def contact(a, b):
    if not overlaps(a.box, b.box):
        return False
    if len(a.segments) > len(b.segments):
        a, b = b, a
    if b.rings and b.inside(a.a) or a.rings and a.inside(b.a):
        return True
    radius = a.r+b.r+EPS
    if not b.rings:
        if a.a == a.b:
            return dist(a.a, project(a.a, b.a, b.b)) <= radius
        if b.a == b.b:
            return dist(b.a, project(b.a, a.a, a.b)) <= radius
        return closest(a.a, a.b, b.a, b.b)[0] <= radius
    for p, q in a.segments:
        box = bounds(p, q, radius)
        for u, v in b.nearby(box):
            if overlaps(box, bounds(u, v)) and closest(p, q, u, v)[0] <= radius:
                return True
    return False


def nearest(a, b):
    """Return distance and a witness on each boundary, including touching copper."""
    if a.rings and a.inside(b.a):
        return 0., b.a, b.a
    if b.rings and b.inside(a.a):
        return 0., a.a, a.a
    d, p, q = min(closest(*e, *f) for e in a.segments for f in b.segments)
    if d <= EPS:
        return 0., p, p
    dx, dy = (q[0]-p[0])/d, (q[1]-p[1])/d
    x = p[0]+min(a.r, d)*dx, p[1]+min(a.r, d)*dy
    if d <= a.r+b.r:
        return 0., x, x
    return d-a.r-b.r, x, (q[0]-b.r*dx, q[1]-b.r*dy)
