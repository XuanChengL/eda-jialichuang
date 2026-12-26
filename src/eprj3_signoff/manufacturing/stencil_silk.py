"""Paste release screening and conservative bottom-side vector text comparison."""
from collections import defaultdict
from functools import lru_cache
from math import ceil, dist, pi, radians
from statistics import mean

from .common import finding
from .geometry import EPS, Shape, cells, edges, rotate


def area_perimeter(shape):
    if not shape.rings:
        length = dist(shape.a, shape.b)
        return (pi*shape.r**2+2*shape.r*length, 2*(pi*shape.r+length))
    area = perimeter = 0.
    parts = [Shape(rings=[r]) for r in shape.rings] if len(shape.rings) > 1 else []
    for ring in shape.rings:
        depth = sum(other.inside(ring[0]) for other in parts if other.rings[0] is not ring)
        area += (-1)**depth*abs(sum(x*v-y*u for (x, y), (u, v) in edges(ring)))/2
    for a, b in shape.segments:
        perimeter += dist(a, b)
    return area, perimeter


def stencil(package, settings, issues):
    thickness = settings.get("stencil_thickness_mm", .12)
    threshold = settings.get("min_area_ratio", settings.get("stencil_min_area_ratio", .66))
    ratios = []
    for layer, shapes in package.paste.items():
        for shape in shapes:
            if not shape.dark or shape.kind not in ("flash", "region"):
                continue
            area, perimeter = area_perimeter(shape)
            ratio = area/(perimeter*thickness)
            ratios.append(ratio)
            if ratio < threshold-EPS:
                issues.append(finding("STENCIL_AREA_RATIO_LOW", "钢网开窗面积比低于阈值",
                                      "核对实际钢网厚度和开窗尺寸", warn=True,
                                      inferred="stencil_thickness_mm" not in settings,
                                      layer=layer, line=shape.line, xy_mm=shape.a, area_mm2=area,
                                      perimeter_mm=perimeter, thickness_mm=thickness,
                                      area_ratio=ratio, minimum=threshold))
    return dict(openings=len(ratios), thickness_mm=thickness, worst_area_ratio=min(ratios, default=None),
                low=sum(r < threshold-EPS for r in ratios))


# Skeletons on a 0..8 square. Each space starts a separate stroke.
FONT = {
    "B": "00086887766504 6483816000", "C": "8768280701266081",
    "D": "0008588771805000", "E": "88080080 0464", "F": "000888 0464",
    "G": "87682807012660818454", "J": "887872502001",
    "K": "0008 0388 3580", "L": "080080", "N": "00088088",
    "P": "00086887856404", "Q": "68778781602001072868 5380",
    "R": "00086887856404 4480", "S": "876828070524648381602001",
    "Z": "08880080", "1": "064840", "2": "0728688785040080",
    "3": "072868878554 548381602001", "4": "60680383", "5": "880805658381602001",
    "6": "876828070120608385652504", "7": "088820", "9": "0160818768280703256585",
}


def sample(lines):
    points = set()
    for (x, y), (u, v) in lines:
        count = max(1, ceil(8*max(abs(u-x), abs(v-y))))
        for i in range(count+1):
            points.add((round((x+(u-x)*i/count)*32), round((y+(v-y)*i/count)*32)))
    return frozenset(points)


@lru_cache(maxsize=64)
def template(char):
    strokes = []
    for token in FONT[char].split():
        pts = [(int(x)/8, int(y)/8) for x, y in zip(token[::2], token[1::2])]
        strokes.extend(zip(pts, pts[1:]))
    return sample(strokes)


@lru_cache(maxsize=2048)
def chamfer(a, b):
    def directed(src, dst):
        return sum(min(dist(p, q) for q in dst) for p in src)/len(src)
    return (directed(a, b)+directed(b, a))/64


def normalize(group):
    xs, ys = zip(*(p for line in group for p in line))
    left, bottom = min(xs), min(ys)
    w, h = max(xs)-left, max(ys)-bottom
    if w < .01 or h < .01:
        return frozenset()
    return sample([tuple(((x-left)/w, (y-bottom)/h) for x, y in line) for line in group])


def clusters(body, index):
    x, y = body["x"]*.0254, body["y"]*.0254
    h = (body.get("fontSize") or 50)*.0254
    width = body.get("strokeWidth", 0)*.0254
    # Bottom artwork reflects the rotated text. Undo rotation in the reflected frame.
    angle = radians(body.get("angle", 0))
    chars = "".join(body["text"].split())
    reach = h*(len(body["text"])+1)
    candidates = set()
    for key in cells((x-reach, y-reach, x+reach, y+reach), .25):
        candidates.update(index.get(key, ()))
    lines = []
    for s in candidates:
        if width and abs(s.r*2-width) > max(.01, width*.1):
            continue
        pair = sorted(rotate((p[0]-x, p[1]-y), angle) for p in (s.a, s.b))
        if all(abs(v) <= h*(.56 if body.get("origin") == "CENTER_MIDDLE" else 1.15)
               and abs(u) <= reach for u, v in pair):
            lines.append(pair)
    groups, end = [], -float("inf")
    for a, b in sorted(lines):
        if a[0] > end+h*.025:
            groups.append([])
        groups[-1].append((a, b))
        end = max(end, b[0])
    n = len(chars)
    if len(groups) < n:
        return []
    window = min((groups[i:i+n] for i in range(len(groups)-n+1)),
                 key=lambda g: abs(g[0][0][0][0]+max(b[0] for a, b in g[-1])))
    if min(abs(p[0]) for g in window for line in g for p in line) > h*1.2:
        return []
    return [normalize(group) for group in window]


def scores(body, index):
    chars = "".join(body["text"].split())
    if not any(c in FONT for c in chars):
        return None
    groups = clusters(body, index)
    if not groups:
        return None
    normal, reverse = [], []
    for i, c in enumerate(chars):
        if c not in FONT:
            continue
        a, b = groups[i], groups[-1-i]
        if not a or not b:
            continue
        model = template(c)
        normal.append(chamfer(a, model))
        reverse.append(chamfer(frozenset((32-x, y) for x, y in b), model))
    if normal:
        return mean(normal), mean(reverse)


def silkscreen(doc, package, issues):
    rows = [r for r in doc.records("STRING") if str(r.body.get("layerId")) == "4"]
    verified = mismatches = compared = 0
    if 2 not in package.silk:
        if len({bool(r.body.get("mirror")) for r in rows}) > 1:
            issues.append(finding("SILK_SOURCE_MIRROR_SUSPECT", "底层文字混用镜像标志",
                                  "提供底层丝印光绘并从背面复核文字方向", warn=True,
                                  inferred=True, lines=[r.line_no for r in rows]))
    else:
        index = defaultdict(list)
        for s in package.silk[2]:
            if s.kind == "draw" and s.dark:
                for key in cells(s.box, .25):
                    index[key].append(s)
        for row in rows:
            b = row.body
            result = scores(b, index)
            if result is None:
                continue
            compared += 1
            upright, mirrored = result
            if min(result) > .085 or abs(upright-mirrored) < .045:
                continue
            verified += 1
            if upright < mirrored:
                mismatches += 1
                issues.append(finding("SILK_EXPORT_ORIENTATION_MISMATCH", "底层文字顶视正读",
                                      "更正底层文字镜像并重新导出丝印层", text=b["text"],
                                      xy_mm=[b["x"]*.0254, b["y"]*.0254], line=row.line_no,
                                      upright_chamfer=upright, mirrored_chamfer=mirrored))
    return dict(strings=len(rows), compared=compared, verified=verified,
                unknown=len(rows)-verified, mismatches=mismatches,
                status="UNKNOWN" if not verified else "FAIL" if mismatches else "PASS")
