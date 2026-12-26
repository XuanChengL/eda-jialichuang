"""PCB 主网表。空网没有反向索引，每个物理焊盘仍有独立记录。"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field

from ..extract import Project, _text
from ..tables.compare import MIL, _number, pad_position


@dataclass
class PinNetGraph:
    board: str
    physical: dict[tuple, dict] = field(default_factory=dict)
    pins: dict[str, list[dict]] = field(default_factory=lambda: defaultdict(list))
    nets: dict[str, list[dict]] = field(default_factory=lambda: defaultdict(list))
    gaps: list[str] = field(default_factory=list)
    matched: set[str] = field(default_factory=set)

    def add(self, component, number, pad_id, net, ref, position, layer, line, accessible):
        key = self.board, component, number, pad_id
        if key in self.physical:
            raise ValueError(f"重复物理焊盘 {key}")
        x, y = position or (None, None)
        pin = f"{ref}.{number}" if ref else ""
        loc = dict(board=self.board, ref=ref, pin=number, pad_id=pad_id, net=net,
                   x_mm=x, y_mm=y, layer=layer, line=line, accessible=accessible)
        self.physical[key] = loc
        if pin:
            self.pins[pin].append(loc)
        if net:
            self.nets[net].append(loc)


def _key(record, length):
    try:
        key = json.loads(record.header["id"])
        if (isinstance(key, list) and len(key) == length and key[0] == record.type
                and all(isinstance(v, (str, int, type(None))) for v in key)):
            return tuple(map(_text, key[1:]))
    except (ValueError, KeyError, TypeError):
        pass
    raise ValueError(f"第 {record.line_no} 行 {record.type} 外壳 id 无效")


def _side(layer, bottom=False):
    if layer == "12":
        return "MULTI"
    if layer in {"1", "2"}:
        return "BOTTOM" if (layer == "2") != bottom else "TOP"
    return "UNKNOWN"


def _accessible(body):
    return (not body.get("isThermal") and not body.get("isVia")
            and body.get("padType", "NORMAL") not in {"THERMAL", "VIA"}
            and _text(body.get("num")).upper() not in {"EP", "PAD", "THERMAL", "EXP"})


def build_pcb(project: Project) -> PinNetGraph:
    _, doc, library = next(row for row in project.documents if row[1].kind == "PCB")
    graph = PinNetGraph(project.boards[0])
    components = project.board_components.get(graph.board, {})
    for r in doc.records("NET"):
        name, = _key(r, 2)
        if name:
            graph.nets.setdefault(name, [])
    for r in doc.records("PAD"):
        b = r.body
        x, y = b.get("centerX"), b.get("centerY")
        pos = None if x is None or y is None else (_number(x)*MIL, _number(y)*MIL)
        graph.add("", _text(b.get("num")), _text(r.header.get("id")), _text(b.get("netName")),
                  "", pos, _side(_text(b.get("layerId"))), r.line_no, _accessible(b))
    for r in doc.records("PAD_NET"):
        cid, num, pad_id = _key(r, 4)
        part = components.get(cid)
        if "padNet" not in r.body or not isinstance(r.body["padNet"], (str, type(None))):
            raise ValueError(f"第 {r.line_no} 行 padNet 缺失或类型错误")
        if not part:
            graph.gaps.append(f"PAD_NET 第 {r.line_no} 行缺少对应器件")
            continue
        candidates = [p for p in project.pads_for(part)
                      if p.num == num and (not pad_id or p.id == pad_id)]
        if len(candidates) != 1:
            graph.gaps.append(f"{part.designator}.{num} 无法核实封装焊盘 {pad_id}")
            continue
        pad = candidates[0]
        body = library["FOOTPRINT", part.footprint_id].rows["PAD", pad.id].body
        side = _side(pad.layer_id, part.source.layer == "BOTTOM")
        if part.source.layer not in {"TOP", "BOTTOM"}:
            side = "UNKNOWN"
        position = pad_position(part, pad) if side != "UNKNOWN" else None
        if not position:
            graph.gaps.append(f"{part.designator}.{num} 焊盘坐标或层面不确定")
        graph.add(cid, num, pad.id, _text(r.body["padNet"]), part.designator,
                  position, side, r.line_no, _accessible(body))
    for cid, part in components.items():
        for pad in project.pads_for(part):
            if pad.num and (graph.board, cid, pad.num, pad.id) not in graph.physical:
                graph.gaps.append(f"{part.designator}.{pad.num} 缺少有效 PAD_NET")
    return graph
