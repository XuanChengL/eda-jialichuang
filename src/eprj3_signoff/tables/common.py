"""表头、单元格来源和受控位号展开。"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable


@dataclass(frozen=True)
class Cell:
    value: str
    formula: bool = False
    error: bool = False


@dataclass(frozen=True)
class TableRow:
    file: str
    sheet: str
    row: int
    cells: dict[str, str]
    addresses: dict[str, str]
    units: dict[str, str] = field(default_factory=dict)
    formulas: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()

    def location(self):
        return dict(file=self.file, sheet=self.sheet, row=self.row, addresses=self.addresses)

    def __str__(self):
        return f"{self.file} {self.sheet}!{self.row}"


@dataclass(frozen=True)
class Notice:
    rule: str
    detail: str
    row: TableRow
    ref: str = ""


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).strip()


def token(text: str) -> str:
    return re.sub(r"[\s_-]+", "", normalize(text).casefold())


_ALIASES = {
    "ref": "Designator|Designators|Reference|RefDes|Ref|位号|元件位号|器件位号",
    "qty": "Quantity|Qty|Count|数量|用量",
    "ccode": "Supplier Part|Supplier Part Number|LCSC Part #|LCSC Part|LCSC Part Number|LCSC|立创编号|立创料号|商品编号|C编号",
    "mpn": "Manufacturer Part|MPN|Manufacturer Part Number|制造商型号|厂家型号",
    "footprint": "Footprint|Package|封装|封装名称",
    "value": "Value|阻值|容值|参数",
    "comment": "Comment|Description|备注|描述",
    "assembly": "Assembly|Populate|Mounted|Fitted|装配|装配状态|贴装状态|是否装配|是否贴装|是否贴片",
    "dnp": "DNP|DNI|Not Fitted|不贴|不装配|不贴装|不贴片|是否不贴|是否不贴装|是否不装配|是否不装",
    "top": "顶面 T|顶面|正面|顶层数量|顶面数量|Top|Top Qty|Top Quantity",
    "bottom": "背面 B|底面 B|背面|底面|底层数量|底面数量|Bottom|Bottom Qty|Bottom Quantity",
    "side": "Layer|Side|层|层面|贴装面|层别",
    "rotation": "Rotation|Angle|Rot|旋转|角度|旋转角度|旋转角",
}
for axis in "xy":
    _ALIASES[f"mid_{axis}"] = f"Mid{axis}|Center{axis}|中心{axis}|{axis}坐标|{axis}|坐标{axis}"
    _ALIASES[f"ref_{axis}"] = f"Ref{axis}|Reference{axis}|参考点{axis}"
    _ALIASES[f"pad_{axis}"] = f"Pad{axis}|Pin1{axis}|一脚{axis}|1脚{axis}"
_NAMES = {token(name): key for key, names in _ALIASES.items() for name in names.split("|")}


def header(text: str) -> tuple[str, str]:
    label = normalize(text)
    match = re.search(r"[\[(]([^()\[\]]+)[\])]$", label)
    unit = ""
    if match:
        unit = match[1].strip().casefold()
        label = label[:match.start()]
    return _NAMES.get(token(label), ""), unit


def column(n: int) -> str:
    result = ""
    while n:
        n, digit = divmod(n - 1, 26)
        result = chr(65 + digit) + result
    return result


def map_rows(file: str, sheet: str, rows: Iterable[tuple[int, dict[str, Cell]]],
             required: set[str], relevant: set[str]) -> list[TableRow]:
    columns = {}
    units = {}
    result = []
    for line, raw in rows:
        if not any(c.value.strip() or c.formula or c.error for c in raw.values()):
            continue
        if not columns:
            for col, cell in raw.items():
                key, unit = header(cell.value)
                if key not in relevant:
                    continue
                if cell.formula or cell.error:
                    raise ValueError(f"{file} {sheet}!{col}{line} 表头含公式或错误")
                if key in units and units[key] != unit:
                    raise ValueError(f"{file} {sheet} 重复列 {key} 单位冲突")
                columns[col] = key
                units[key] = unit
            missing = required - units.keys()
            if missing:
                raise ValueError(f"{file} {sheet} 缺列 {sorted(missing)}")
            if len(columns) > 128:
                raise ValueError(f"{file} {sheet} 同义列过多")
            for prefix in ("pad", "ref"):
                if (f"{prefix}_x" in units) != (f"{prefix}_y" in units):
                    raise ValueError(f"{file} {sheet} {prefix} 坐标必须成对")
            continue
        if len(result) >= 200_000:
            raise ValueError(f"{file} {sheet} 数据行超限")
        cells, addresses = {}, {}
        formulas, errors = [], []
        for col, key in columns.items():
            cell = raw.get(col, Cell(""))
            addr = f"{col}{line}"
            value = cell.value.strip()
            if cell.formula:
                formulas.append(addr)
            if cell.error:
                errors.append(addr)
            if key in cells and cells[key] != value:
                raise ValueError(f"{file} {sheet}!{addr} 重复列 {key} 内容冲突")
            cells[key], addresses[key] = value, addr
        row = TableRow(file, sheet, line, cells, addresses, units, tuple(formulas), tuple(errors))
        if formulas or errors:
            raise ValueError(f"{row} 关键字段含公式 {formulas} 或错误 {errors}，请复核并导出静态值")
        if not cells["ref"]:
            raise ValueError(f"{row} 缺少位号")
        result.append(row)
    if not columns:
        raise ValueError(f"{file} {sheet} 表为空，缺少表头")
    return result


def read_table(path: Path, sheet: str | None, kind: str, required: set[str],
               relevant: set[str], notices: list[Notice], encoding: str | None = None):
    from .delimited import read_delimited
    from .xlsx import read_xlsx

    ext = path.suffix.casefold()
    if ext == ".xls":
        raise ValueError("不支持二进制 .xls，请另存为 .xlsx 或 CSV")
    if ext == ".xlsx":
        return read_xlsx(path, sheet, kind, required, relevant)
    if ext not in (".csv", ".tsv"):
        raise ValueError("仅支持 CSV、TSV、XLSX")
    if sheet is not None:
        raise ValueError("仅 XLSX 支持工作表选择")
    return read_delimited(path, required, relevant, notices, encoding)


_RANGE = re.compile(r"([A-Za-z]+)([0-9]+)\s*[-~–—−]\s*([A-Za-z]+)([0-9]+)")


def expand_refs(row: TableRow, notices: list[Notice]) -> tuple[str, ...]:
    refs = []
    for part in re.split(r"[,;、\r\n]", normalize(row.cells["ref"])):
        part = part.strip()
        if not part:
            continue
        if len(part) > 256:
            raise ValueError(f"{row} 位号过长")
        match = _RANGE.fullmatch(part)
        if not match:
            refs.append(part)
            continue
        left, first, right, last = match.groups()
        if left != right or max(len(first), len(last)) > 32:
            raise ValueError(f"{row} 无效位号区间 {part}")
        start, end = int(first), int(last)
        if abs(start - end) >= 2000 or len(refs) + abs(start - end) + 1 > 2000:
            raise ValueError(f"{row} 展开位号超过 2000")
        width = max((len(n) for n in (first, last) if n.startswith("0")), default=0)
        if start > end:
            notices.append(Notice("BOM_RANGE_REVERSED", "反序区间按升序展开", row, part))
            start, end = end, start
        refs.extend(f"{left}{n:0{width}d}" for n in range(start, end + 1))
    if not refs or len(refs) > 2000:
        raise ValueError(f"{row} 位号为空或超过 2000")
    return tuple(refs)
