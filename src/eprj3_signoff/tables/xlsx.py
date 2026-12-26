"""仅在 ZIP 包内查找工作簿关系，不解压到磁盘，不求值。"""

from __future__ import annotations

import io
import posixpath
import re
import zlib
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile

from .common import Cell, column, map_rows, token


def _safe(name: str):
    if (not name or any(ch in name for ch in "\\:%?#") or name.startswith("/")
            or ".." in name.split("/") or posixpath.normpath(name) != name):
        raise ValueError("XLSX 包含不安全路径")
    return name


def _validate(book):
    files = book.infolist()
    if (len(files) > 2048 or sum(f.file_size for f in files) > 64 * 1024**2
            or len({f.filename for f in files}) != len(files)):
        raise ValueError("XLSX 成员重复、数量或总解压体积超限")
    for f in files:
        _safe(f.filename.removesuffix("/"))
        if (f.file_size > 24 * 1024**2 or f.flag_bits & 1
                or f.compress_type not in (ZIP_STORED, ZIP_DEFLATED)):
            raise ValueError("XLSX 成员过大、加密或压缩方式不支持")


def _xml(book, name):
    with book.open(name) as stream:
        data = stream.read(24 * 1024**2 + 1)
    if len(data) > 24 * 1024**2:
        raise ValueError("XLSX 成员实际解压体积超限")
    markup = data.replace(b"\0", b"")
    if b"<!DOCTYPE" in markup or b"<!ENTITY" in markup:
        raise ValueError("XLSX 禁止 DTD 或实体声明")
    parser = ET.iterparse(io.BytesIO(data), events=("start", "end"))
    depth = count = cells = 0
    for event, elem in parser:
        if event == "start":
            depth += 1
            count += 1
            if elem.tag.rsplit("}", 1)[-1] in {"c", "si"}:
                cells += 1
            if depth > 64 or cells > 200_000 or count > 800_000:
                raise ValueError("XLSX XML 深度、节点或单元格超限")
        else:
            depth -= 1
            if len(elem.text or "") > 32767:
                raise ValueError("XLSX 字符串过长")
    return parser.root


def _rich(element):
    text = "".join(t.text or "" for t in element.findall("{*}t") + element.findall("{*}r/{*}t"))
    if len(text) > 32767:
        raise ValueError("XLSX 富文本过长")
    return text


def _cell(node, strings):
    kind = node.get("t", "n")
    value = node.findtext("{*}v", "")
    if kind == "s":
        if not value.isascii() or not value.isdecimal() or int(value) >= len(strings):
            raise ValueError("XLSX 共享字符串索引越界")
        value = strings[int(value)]
    elif kind == "inlineStr":
        inline = node.find("{*}is")
        value = _rich(inline) if inline is not None else ""
    elif kind == "b":
        value = {"1": "TRUE", "0": "FALSE", "true": "TRUE", "false": "FALSE"}[value]
    elif kind not in {"str", "n", "e", "d"}:
        raise ValueError(f"不支持的 XLSX 单元格类型 {kind}")
    return Cell(value, node.find("{*}f") is not None, kind == "e")


def _rows(root, strings):
    previous = total = 0
    for row in root.findall("{*}sheetData/{*}row"):
        line = int(row.get("r", previous + 1))
        if not previous < line <= 1048576:
            raise ValueError("XLSX 行号越界或重复")
        previous = line
        cells = {}
        index = 0
        for node in row.findall("{*}c"):
            addr = node.get("r", f"{column(index+1)}{line}")
            match = re.fullmatch(r"([A-Z]{1,3})([1-9]\d{0,6})", addr)
            if not match or int(match[2]) != line or match[1] in cells:
                raise ValueError(f"XLSX 单元格坐标错误或重复 {addr}")
            index = 0
            for ch in match[1]:
                index = index * 26 + ord(ch) - 64
            cell = _cell(node, strings)
            total += len(cell.value)
            if index > 16384 or total > 32 * 1024**2:
                raise ValueError("XLSX 列号或文本总量超限")
            cells[match[1]] = cell
        yield line, cells


def _select(workbook, sheet, kind):
    sheets = workbook.findall("{*}sheets/{*}sheet")
    if sheet is not None:
        candidates = [s for s in sheets if s.get("name") == sheet]
    else:
        visible = [s for s in sheets if s.get("state", "visible") == "visible"]
        names = {"bom": {"bom", "采购表", "物料清单"}, "cpl": {"pickandplace", "cpl", "坐标表"}}
        candidates = [s for s in visible if token(s.get("name", "")) in names[kind]]
        if (not candidates and len(visible) == 1
                and not token(visible[0].get("name", "")).startswith(("背面手焊", "dnp", "不装配"))):
            candidates = visible
    if len(candidates) != 1:
        raise ValueError(f"无法确定工作表 {sheet or kind}，请用 --{kind}-sheet 指定")
    selected = candidates[0]
    rid = next((v for k, v in selected.attrib.items() if k.endswith("}id")), None)
    return selected.attrib["name"], rid


def read_xlsx(path: Path, sheet, kind, required, relevant):
    try:
        if path.stat().st_size > 64 * 1024**2:
            raise ValueError("XLSX 文件过大")
        with ZipFile(path) as book:
            _validate(book)
            name, rid = _select(_xml(book, "xl/workbook.xml"), sheet, kind)
            rels = _xml(book, "xl/_rels/workbook.xml.rels")
            targets = {}
            shared = None
            for rel in rels.findall("{*}Relationship"):
                if rel.get("TargetMode", "Internal") != "Internal":
                    raise ValueError("XLSX 禁止外部关系")
                target = rel.attrib["Target"]
                # OPC 包根引用 /xl/... 仍须解析到包内，绝不作为操作系统路径。
                part = _safe(target[1:] if target.startswith("/xl/") else "xl/" + _safe(target))
                key = rel.attrib["Id"]
                if key in targets:
                    raise ValueError("XLSX 关系 ID 重复")
                targets[key] = part
                if rel.get("Type", "").endswith("/sharedStrings"):
                    shared = part
            if not shared and "xl/sharedStrings.xml" in book.namelist():
                shared = "xl/sharedStrings.xml"
            strings = [_rich(si) for si in _xml(book, shared).findall("{*}si")] if shared else []
            rows = _rows(_xml(book, targets[rid]), strings)
            return map_rows(path.name, name, rows, required, relevant)
    except (BadZipFile, ET.ParseError, EOFError, zlib.error, NotImplementedError,
            OverflowError, LookupError) as exc:
        raise ValueError(f"{path.name} XLSX 损坏或关系无效：{exc}") from exc
