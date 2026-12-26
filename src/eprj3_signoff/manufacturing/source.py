"""Resolve physical source geometry in the selected board's world coordinates."""
import json
from dataclasses import dataclass
from math import radians, tan

from .common import finding
from .geometry import Shape, arc, rotate

MIL = .0254


@dataclass
class Copper:
    shape: Shape
    layer: int
    net: str
    kind: str
    line: int
    ref: str = ""


def inner_layers(doc):
    order = []
    for row in doc.records("LAYER_PHYS"):
        key = row.header.get("id")
        if isinstance(key, str) and key.startswith("["):
            key = json.loads(key)
        if isinstance(key, list) and len(key) > 1 and 15 <= int(key[1]) <= 46:
            order.append((row.body["zIndex"], int(key[1])))
    return [layer for _, layer in sorted(order)]


def pours(doc, regions, issues):
    parents = {str(r.header["id"]): r for r in doc.records("POUR")}
    fills = {}
    for r in doc.records("POURED"):
        key = r.header.get("id")
        if isinstance(key, str) and key.startswith("["):
            key = json.loads(key)
        if isinstance(key, list):
            key = key[1]
        if r.body.get("pourFill"):
            fills[str(key)] = r
    for key in sorted(parents.keys()-fills.keys()):
        p = parents[key]
        issues.append(finding("POUR_RESULT_UNVERIFIED", "铺铜缺少实际填充结果",
                              "重新铺铜并核对生产包", warn=True, inferred=True,
                              line=p.line_no, layer=p.body.get("layerId"), nets=[p.body.get("netName")]))
    count = sum(bool(item.get("fill")) for r in fills.values() for item in r.body["pourFill"])
    if regions is not None and count != regions:
        issues.append(finding("POUR_RESULT_UNVERIFIED", "实际填充与铜层区域数不一致",
                              "检查铺铜状态及导出版本", warn=True, inferred=True,
                              filled=count, gerber_regions=regions))
    return (dict(pours=len(parents), matched=len(parents.keys() & fills.keys()),
                 filled=count, gerber_regions=regions),
            [(parents[k], r) for k, r in fills.items() if k in parents])


def paths(data, scale):
    if not data:
        return []
    if not isinstance(data[0], list):
        data = [data]
    result = []
    for path in data:
        points = [(path[0]*scale, path[1]*scale)]
        mode, i = "L", 2
        while i < len(path):
            if isinstance(path[i], str):
                mode = path[i]
                i += 1
            if mode == "ARC":
                sweep = radians(path[i])
                i += 1
            elif mode != "L":
                raise ValueError("unsupported polygon segment")
            end = path[i]*scale, path[i+1]*scale
            i += 2
            if mode == "ARC" and sweep:
                a, b = points[-1], end
                k = .5/tan(sweep/2)
                center = ((a[0]+b[0])/2-(b[1]-a[1])*k, (a[1]+b[1])/2+(b[0]-a[0])*k)
                points.extend(arc(a, b, center, sweep > 0))
            else:
                points.append(end)
        result.append(points)
    return result


def pad_shape(p, body, angle, bottom):
    x, y = p["x_mm"], p["y_mm"]
    spec = body.get("defaultPad") or body
    typ = spec.get("padType")
    w = spec.get("width", spec.get("diameter", 0))*MIL/2
    h = spec.get("height", w*2/MIL)*MIL/2

    def world(a, b):
        u, v = rotate((a, b), radians(angle))
        return x+u, y+v

    if typ == "POLYGON" and spec.get("path"):
        rings = paths(spec["path"], MIL)
        return Shape(rings=[[world(u-body["centerX"]*MIL,
                                   (v-body["centerY"]*MIL)*(-1 if bottom else 1)) for u, v in ring] for ring in rings])
    angle += body.get("padAngle", 0)*(-1 if bottom else 1)
    if typ == "RECT" and w and h:
        return Shape(rings=[[world(-w, -h), world(w, -h), world(w, h), world(-w, h)]])
    u, v = max(w-h, 0), max(h-w, 0)
    return Shape(world(-u, -v), world(u, v), min(w, h))


def geometry(project, board, fills):
    _, doc, library = next(row for row in project.documents if row[1].kind == "PCB")
    components = project.board_components.get(board.board, {})
    for (_, cid, _, pid), p in board.physical.items():
        if p["x_mm"] is None:
            continue
        if cid:
            part = components[cid]
            body = library["FOOTPRINT", part.footprint_id].rows["PAD", pid].body
            angle, bottom = part.source.rotation or 0, part.source.layer == "BOTTOM"
        else:
            body = doc.rows["PAD", pid].body
            angle, bottom = 0, False
        if body.get("plated") is False and body.get("hole"):
            continue
        yield Copper(pad_shape(p, body, angle, bottom), {"TOP": 1, "BOTTOM": 2}.get(p["layer"], 12),
                     p["net"], "PAD", p["line"], p["ref"])
    for r in doc.records("LINE"):
        b = r.body
        layer = int(b.get("layerId", 0))
        if layer in (1, 2) or 15 <= layer <= 46:
            yield Copper(Shape((b["startX"]*MIL, b["startY"]*MIL),
                               (b["endX"]*MIL, b["endY"]*MIL), b.get("width", 0)*MIL/2),
                         layer, b.get("netName", ""), "LINE", r.line_no)
    for r in doc.records("VIA"):
        b = r.body
        yield Copper(Shape((b["centerX"]*MIL, b["centerY"]*MIL),
                           r=b.get("viaDiameter", b.get("holeDiameter", 0))*MIL/2),
                     12, b.get("netName", ""), "VIA", r.line_no)
    for parent, row in fills:
        layer, net = int(parent.body["layerId"]), parent.body.get("netName", "")
        for item in row.body["pourFill"]:
            rings = paths(item["path"], .254)
            if item["fill"]:
                yield Copper(Shape(rings=rings), layer, net, "POURED", row.line_no)
            else:
                for ring in rings:
                    for a, b in zip(ring, ring[1:]):
                        yield Copper(Shape(a, b, item["strokeWidth"]*.127),
                                     layer, net, "POURED", row.line_no)
