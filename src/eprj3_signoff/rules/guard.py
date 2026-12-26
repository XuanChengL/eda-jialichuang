"""保护环网络与二维闭合轮廓筛查。坐标统一转换成 mm。"""

import json
import math
from collections import defaultdict

from ..extract import COPPER
from ..tables.compare import MIL


def _point(x, y):
    if all(type(v) in (int, float) and math.isfinite(v) for v in (x, y)):
        return round(x*MIL, 6), round(y*MIL, 6)


def _paths(body):
    start = _point(body.get("startX"), body.get("startY"))
    end = _point(body.get("endX"), body.get("endY"))
    if start and end:
        yield [start, end]
    raw = body.get("path") or body.get("points")
    if not isinstance(raw, list) or not raw:
        return
    if all(isinstance(pt, dict) for pt in raw):
        raw = [[pt.get("x"), pt.get("y")] for pt in raw]
    if all(isinstance(pt, list) and len(pt) == 2 for pt in raw):
        raw = [v for pair in raw for v in pair]
    for path in raw if isinstance(raw[0], list) else [raw]:
        if not isinstance(path, list):
            continue
        points, index = [], 0
        while index < len(path):
            if path[index] in ("L", "M", "Z"):
                index += 1
                continue
            if index+1 >= len(path) or not (pt := _point(path[index], path[index+1])):
                # 曲线不能当作直线闭合。
                break
            points.append(pt)
            index += 2
        else:
            if len(points) >= 2:
                yield points


def _inside(point, edges):
    x, y = point
    inside = False
    for (x1, y1), (x2, y2) in edges:
        if (y1 > y) != (y2 > y) and x < (x2-x1)*(y-y1)/(y2-y1)+x1:
            inside = not inside
    return inside


def _loops(edges):
    # 用生成树中的路径还原每条非树边闭合的环，允许环外引出驱动线。
    graph = defaultdict(list)
    for a, b, row in edges:
        graph[a].append((b, row))
        graph[b].append((a, row))
    parent, depth = {}, {}
    for start in graph:
        if start in depth:
            continue
        stack = [(start, iter(graph[start]))]
        depth[start] = 0
        while stack:
            a, remaining = stack[-1]
            item = next(remaining, None)
            if not item:
                stack.pop()
                continue
            b, row = item
            if b not in depth:
                parent[b], depth[b] = (a, row), depth[a]+1
                stack.append((b, iter(graph[b])))
            elif depth[b]+1 < depth[a]:
                loop = [(a, b, row)]
                while a != b:
                    prev, edge = parent[a]
                    loop.append((a, prev, edge))
                    a = prev
                yield loop


def inspect(project, layer, net, protected):
    doc = next(d for _, d, _ in project.documents if d.kind == "PCB")
    traces, copper, rings = defaultdict(list), [], []
    points = [(p["x_mm"], p["y_mm"]) for p in protected
              if p["x_mm"] is not None and p["y_mm"] is not None and p["layer"] in {layer, "MULTI"}]
    for r in doc.rows.values():
        if r.type not in COPPER:
            continue
        b = r.body
        if r.type == "POURED":
            if not b.get("filled", True):
                continue
            try:
                key = json.loads(str(r.header["id"]))
            except ValueError:
                key = None
            if isinstance(key, list) and len(key) == 2:
                source = doc.rows.get(("POUR", str(key[1])))
                if source:
                    b = {**source.body, **b}
        actual = b.get("netName") or b.get("net")
        side = str(b.get("layerId")).upper()
        if not actual or {"1": "TOP", "2": "BOTTOM"}.get(side, side) != layer:
            continue
        paths = list(_paths(b))
        evidence = dict(line=r.line_no, type=r.type, layer=layer, net=actual,
                        points_mm=paths[0][:8] if paths else [])
        copper.append(evidence)
        if not points or r.type == "ARC":
            continue
        for path in paths:
            if r.type in {"POLYGON", "POLY", "FILL", "REGION", "POUR", "POURED"} and len(path) >= 3:
                # 大面积地平面覆盖焊盘不能作为接错保护环的证据。
                if r.type in {"POUR", "POURED"} and actual != net:
                    continue
                if path[-1] != path[0]:
                    path.append(path[0])
            traces[actual].extend((a, b, evidence) for a, b in zip(path, path[1:]) if a != b)
    for actual, edges in traces.items():
        for loop in _loops(edges):
            vertices = [a for a, _, _ in loop]
            if not any(_inside(pt, [(a, b) for a, b, _ in loop]) for pt in points):
                continue
            # 过滤远处板框和大面积填充，仅据紧邻受保护节点的异网闭环判错。
            if actual != net and any(max(axis)-min(axis) > 20 for axis in zip(*vertices)):
                continue
            rings.extend({row["line"]: row for _, _, row in loop}.values())
    expected = [row for row in copper if row["net"] == net]
    wrong = bool(rings) and not any(row["net"] == net for row in rings)
    return not expected or wrong, (rings or expected or copper)[:16]
