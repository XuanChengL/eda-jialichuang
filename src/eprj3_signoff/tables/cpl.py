"""坐标表字段解码。所有长度转为 mm，旋转角逆时针为正。"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path

from .common import TableRow, normalize, read_table

Point = tuple[float, float]
_SCALE = {"mm": 1.0, "mil": 0.0254, "inch": 25.4}
_NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
_SIDES = {name: side for side, names in (
    ("TOP", ("T", "TOP", "顶层", "正面", "顶面", "F.CU", "1")),
    ("BOTTOM", ("B", "BOTTOM", "底层", "背面", "底面", "B.CU", "2"))
) for name in names}


@dataclass(frozen=True)
class Pick:
    row: TableRow
    ref: str
    side: str
    rotation: float
    mid: Point
    anchor: Point | None
    pin1: Point | None


def _length(row, key, unit, used):
    text = normalize(row.cells[key]).casefold()
    match = re.fullmatch(f"({_NUMBER})" + r"\s*(mm|mil|inch)?", text)
    if not match:
        raise ValueError(f"{row} {key} 缺值或坐标无效")
    units = {u for u in (unit, row.units[key], match[2]) if u}
    used.update(units)
    if not units or len(used) != 1 or not units <= _SCALE.keys():
        raise ValueError(f"{row} {key} 单位缺失、冲突或不支持，请核对 --cpl-unit")
    value = float(match[1]) * _SCALE[units.pop()]
    if not math.isfinite(value):
        raise ValueError(f"{row} {key} 非有限坐标")
    return value


def _point(row, prefix, unit, used):
    x, y = prefix + "_x", prefix + "_y"
    if prefix != "mid" and not (row.cells.get(x) or row.cells.get(y)):
        return None
    return _length(row, x, unit, used), _length(row, y, unit, used)


def read_cpl(path: Path, *, sheet=None, unit=None, encoding=None):
    picks, notices, used = [], [], set()
    required = {"ref", "mid_x", "mid_y", "side", "rotation"}
    fields = required | {"ref_x", "ref_y", "pad_x", "pad_y"}
    rows = read_table(path, sheet, "cpl", required, fields, notices, encoding)
    for row in rows:
        side = _SIDES.get(normalize(row.cells["side"]).upper())
        if not side:
            raise ValueError(f"{row} 无效层面")
        angle = normalize(row.cells["rotation"]).removesuffix("°").strip()
        if (row.units["rotation"] not in {"", "°", "deg", "度", "degrees"}
                or not re.fullmatch(_NUMBER, angle) or not math.isfinite(float(angle))):
            raise ValueError(f"{row} 无效旋转角")
        picks.append(Pick(row, normalize(row.cells["ref"]), side, float(angle) % 360,
                          _point(row, "mid", unit, used), _point(row, "ref", unit, used),
                          _point(row, "pad", unit, used)))
    return picks, notices
