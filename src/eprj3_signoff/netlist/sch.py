"""按页重建几何接触。网络名是跨页键，局部匿名节点不跨页。"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from ..extract import _flag, _text, attributes, effective_attrs
from ..tables.compare import _number


@dataclass
class Schematic:
    pins: dict[str, list[dict]] = field(default_factory=lambda: defaultdict(list))
    nets: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    gaps: list[str] = field(default_factory=list)


class Contacts:
    def __init__(self):
        self.parents = {}

    def root(self, point):
        parents = self.parents
        parents.setdefault(point, point)
        while parents[point] != point:
            parents[point] = parents[parents[point]]
            point = parents[point]
        return point

    def join(self, a, b):
        self.parents[self.root(a)] = self.root(b)


def _axis(doc, body):
    direction = body.get("yAxisDirection") or doc.meta.get("yAxisDirection")
    if not direction:
        direction = next((r.body.get("yAxisDirection") for r in doc.records("CANVAS")), "down")
    return 1 if direction == "up" else -1


def _point(doc, b, prefix=""):
    x, y = (prefix+"X", prefix+"Y") if prefix else ("x", "y")
    return _number(b[x]), _axis(doc, b) * _number(b[y])


def pin_transform(symbol, page, pin, component):
    # x,y 已是外部触点，length 沿引脚朝符号内部延伸，不能再偏移一次。
    x, y = _point(symbol, pin)
    cx, cy = _point(page, component)
    model = (_number(pin.get("rotation", 0)) + 180) % 360
    angle = _number(component.get("rotation", 0))
    if _flag(component.get("isMirror"), False):
        x, model = -x, 180 - model
    c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    return (round(cx+c*x-s*y, 8), round(cy+s*x+c*y, 8)), (model+angle) % 360


def _on_segment(p, a, b):
    x, y = p
    return (min(a[0], b[0]) <= x <= max(a[0], b[0])
            and min(a[1], b[1]) <= y <= max(a[1], b[1])
            and abs((x-a[0])*(b[1]-a[1]) - (y-a[1])*(b[0]-a[0])) < 1e-8)


def _label(props):
    return _text(props.get("NET") or props.get("_NETLABEL_"))


def _page(result, name, page, library):
    attrs = attributes(page)
    contacts = Contacts()
    marks, pins, labels, segments, short_points = set(), [], [], [], []
    wire_ids = {str(r.header["id"]) for r in page.records("WIRE")}
    seen_wires = set()
    has_bus = any(page.records("BUS"))
    if has_bus:
        result.gaps.append(f"{name} 含总线")
    for r in page.records("JUNCTION"):
        marks.add(_point(page, r.body))
    nc = {_point(page, r.body) for r in page.records("NO_CONNECT") if "x" in r.body}
    nc.update(_point(page, r.body) for r in page.records("ATTR")
              if r.body.get("key") == "NO_CONNECT" and not r.body.get("parentId")
              and "x" in r.body and _flag(r.body.get("value"), True))
    nc_ids = {_text(r.body.get("parentId")) for r in page.records("NO_CONNECT")}
    for r in page.records("LINE"):
        group = _text(r.body.get("lineGroup"))
        if group not in wire_ids:
            continue
        a, b = _point(page, r.body, "start"), _point(page, r.body, "end")
        seen_wires.add(group)
        wire = ("WIRE", group)
        contacts.join(a, wire)
        contacts.join(b, wire)
        marks.update((a, b))
        segments.append((a, b))
    if wire_ids - seen_wires:
        result.gaps.append(f"{name} 有 {len(wire_ids - seen_wires)} 组导线缺少线段")
    for r in page.records("WIRE"):
        group = str(r.header["id"])
        label = _label(attrs[group]) or _label(r.body.get("attrs") or r.body)
        if label:
            labels.append((("WIRE", group), label))
    symbol_attrs = {}
    for r in page.records("COMPONENT"):
        cid = str(r.header["id"])
        props, _, _ = effective_attrs(r, attrs[cid], library)
        ref = _text(props.get("Designator"))
        symbol = library.get(("SYMBOL", _text(props.get("Symbol"))))
        if symbol is None:
            if ref:
                result.gaps.append(f"{name} {ref} 缺少符号")
            continue
        kind = _text(symbol.meta.get("docType"))
        if kind in {"20", "21"}:
            continue
        if kind == "17":
            result.gaps.append(f"{name} 含复用模块")
            continue
        special = kind in {"18", "19", "22"}
        if not special and (not ref or ref.startswith("#") or "?" in ref):
            continue
        if _flag(r.body.get("pinSwap"), False):
            result.gaps.append(f"{name} {ref} 引脚交换")
            continue
        if symbol.uuid not in symbol_attrs:
            symbol_attrs[symbol.uuid] = attributes(symbol)
        pin_attrs = symbol_attrs[symbol.uuid]
        points = []
        part = _text(r.body.get("partId"))
        if not part and len(list(symbol.records("PART"))) > 1:
            result.gaps.append(f"{name} {ref} 未指定 PART")
            continue
        for pin in symbol.records("PIN"):
            p = pin.body
            if part and p.get("partId") and part != p["partId"]:
                continue
            pid = str(pin.header["id"])
            pa = {**(p.get("attrs") or {}), **pin_attrs[pid]}
            point, angle = pin_transform(symbol, page, p, r.body)
            marks.add(point)
            points.append(point)
            if special:
                label = _label(props) or _label(pa)
                if label:
                    labels.append((point, label))
                continue
            num = _text(pa.get("Pin Number"))
            if not num:
                result.gaps.append(f"{name} {ref} 缺少引脚编号")
                continue
            key = f"{cid}-{pid}"
            no_connect = (point in nc or key in nc_ids
                          or _flag(attrs[key].get("NO_CONNECT"), False))
            loc = dict(page=name, line=r.line_no, x=point[0], y=point[1]*_axis(page, r.body),
                       ref=ref, pin=num, name=pa.get("Pin Name"), type=pa.get("Pin Type"),
                       rotation=angle, length=p.get("length"), shape=p.get("pinShape"))
            default = _text(attrs[key].get("Default State", pa.get("Default State"))).lower()
            if default in {"high", "low"}:
                loc["default_state"] = default
            pins.append((point, f"{ref}.{num}", no_connect, loc))
        if special:
            if not points:
                points = [_point(page, r.body)]
                marks.update(points)
            if kind == "22":
                short_points.extend(points)
                for point in points[1:]:
                    contacts.join(points[0], point)
            defaults = {a.body.get("key"): a.body.get("value") for a in symbol.records("ATTR")
                        if not a.body.get("parentId")}
            label = _label(props) or _label(symbol.meta) or _label(defaults)
            if not label and kind != "22":
                label = _text(props.get("Name"))
            if label:
                labels.append((points[0], label))
    # 仅检查已有接触证据的点，不生成任意两线段的交点。
    for a, b in segments:
        for point in marks:
            if _on_segment(point, a, b):
                contacts.join(point, a)
    names = defaultdict(set)
    for key, label in labels:
        names[contacts.root(key)].add(label)
    wired_roots = {contacts.root(("WIRE", g)) for g in seen_wires}
    short_roots = {contacts.root(pt) for pt in short_points}
    pin_counts = Counter(contacts.root(pt) for pt, _, _, _ in pins)
    for point, pin, no_connect, loc in pins:
        root = contacts.root(point)
        candidates = names[root]
        floating = root not in wired_roots and root not in short_roots and pin_counts[root] == 1
        if len(candidates) == 1 and not no_connect:
            net = next(iter(candidates))
            result.nets[net].append(pin)
        elif not candidates and (no_connect or (floating and not has_bus)):
            net = ""
        else:
            net = None
            result.gaps.append(f"{name} {pin} 网络名冲突或无法确定")
        result.pins[pin].append(dict(loc, net=net))


def build_sch(project):
    result = Schematic()
    for file, doc, library in project.documents:
        if doc.kind == "SCH_PAGE":
            try:
                _page(result, doc.meta.get("title") or file, doc, library)
            except (KeyError, TypeError, AttributeError) as exc:
                raise ValueError(f"{file} 原理图记录字段错误 {exc}") from exc
    return result
