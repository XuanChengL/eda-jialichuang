"""采购分组和单独的不装配表。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .common import Notice, TableRow, expand_refs, normalize, read_table, token


@dataclass(frozen=True)
class Group:
    row: TableRow
    refs: tuple[str, ...]
    dnp: bool
    conflict: bool
    qty: int | None
    top: int | None
    bottom: int | None


def _quantity(row, key):
    value = normalize(row.cells.get(key, ""))
    if not value:
        if key not in row.cells:
            return None
        if key == "qty":
            raise ValueError(f"{row} 数量列为空")
        return 0  # 导出器常将该面无器件的计数留空。
    if not re.fullmatch(r"[0-9]+(?:\.0+)?", value):
        raise ValueError(f"{row} {key} 数量无效")
    return int(value.split(".")[0])


def _state(row, dnp_sheet, notices):
    states = {True} if dnp_sheet else set()
    for key in ("dnp", "assembly"):
        original = row.cells.get(key, "")
        if not original:
            continue
        value = token(original)
        if value in {"yes", "true", "1", "y", "是", "√", "x", "有"}:
            states.add(key == "dnp")
        elif value in {"no", "false", "0", "n", "否", "无"}:
            states.add(key != "dnp")
        elif value in {"dnp", "dni", "dnf", "dnm", "nc", "notfitted", "notmounted",
                       "donotpopulate", "donotfit", "donotmount", "notpopulated", "donotinstall",
                       "不贴", "不贴装", "不贴片", "不装", "不装配", "不焊", "不焊接", "不安装"}:
            states.add(True)
        elif value in {"fit", "fitted", "mounted", "populate", "populated", "装配", "贴装", "实装", "安装", "焊接"}:
            states.add(False)
        else:
            notices.append(Notice("BOM_DNP_UNKNOWN", f"无法识别 {key}={original}",
                                  row, row.cells["ref"]))
    return True in states, len(states) > 1


def read_bom(path: Path, *, sheet=None, dnp_sheet=None, encoding=None):
    groups, notices = [], []
    fields = {"ref", "qty", "ccode", "footprint", "assembly", "dnp", "top", "bottom"}
    total = 0
    for name, is_dnp in [(sheet, False), (dnp_sheet, True)]:
        if is_dnp and name is None:
            continue
        rows = read_table(path, name, "bom", {"ref"}, fields, notices, encoding)
        if not is_dnp and rows and rows[0].sheet == dnp_sheet:
            raise ValueError("DNP 工作表与自动选择的主采购表相同")
        for row in rows:
            refs = expand_refs(row, notices)
            total += len(refs)
            if total > 200_000:
                raise ValueError(f"{row} BOM 展开总量超限")
            dnp, conflict = _state(row, is_dnp, notices)
            groups.append(Group(row, refs, dnp, conflict, _quantity(row, "qty"),
                                _quantity(row, "top"), _quantity(row, "bottom")))
    return groups, notices
