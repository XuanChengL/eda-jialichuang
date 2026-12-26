"""只读提取放置实例。库索引只在各自的源文件内有效。"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

from .records import Record, RecordParseError, iter_records, list_source_files


@dataclass
class Document:
    kind: str
    uuid: str
    rows: dict[tuple[str, str], Record] = field(default_factory=dict)

    def records(self, kind: str) -> Iterator[Record]:
        return (r for r in self.rows.values() if r.type == kind)

    @property
    def meta(self) -> dict:
        return next((r.body for r in self.records("META")), {})


# 只保留对账所用的记录，避免保留布线、多边形和库图形。
_KEEP = {
    "SYMBOL": {"META", "PART"},
    "DEVICE": {"META"},
    "FOOTPRINT": {"META", "PAD"},
    "SCH_PAGE": {"META", "COMPONENT", "ATTR"},
    "PCB": {"META", "COMPONENT", "ATTR", "NET", "PAD_NET", "PAD"},
}


def iter_documents(path: Path) -> Iterator[Document]:
    doc = None
    for r in iter_records(path):
        if r.body is not None and not isinstance(r.body, dict):
            raise RecordParseError(path, r.line_no, "记录 body 必须为对象或空")
        if r.type == "DOCHEAD":
            if doc is not None:
                yield doc
            if not r.body or not r.body.get("docType"):
                raise RecordParseError(path, r.line_no, "DOCHEAD 缺少 docType")
            doc = Document(str(r.body["docType"]), str(r.body.get("uuid", "")))
        elif doc is None:
            raise RecordParseError(path, r.line_no, "记录出现在 DOCHEAD 之前")
        elif r.type in _KEEP.get(doc.kind, ()):
            ident = r.header.get("id")
            if r.type == "COMPONENT" and not ident:
                raise RecordParseError(path, r.line_no, "COMPONENT 缺少 id")
            key = (r.type, str(ident if ident is not None else r.line_no))
            # 空 body 为删除记录。不同文档可复用同一个 id。
            if r.body is None:
                doc.rows.pop(key, None)
            else:
                doc.rows[key] = r
    if doc is None:
        raise RecordParseError(path, 1, "空文件，缺少 DOCHEAD")
    yield doc


@dataclass(frozen=True)
class Source:
    file: str
    page: str
    line: int
    component_id: str
    x: float | None
    y: float | None
    rotation: float | None
    layer: str
    part_id: str


@dataclass(frozen=True)
class Placement:
    designator: str
    device: str
    model: str
    supplier_part: str
    ccode: str
    footprint: str
    footprint_id: str
    add_into_bom: bool
    convert_to_pcb: bool
    dnp: bool
    assembly: str
    unique_id: str
    symbol: str
    symbol_parts: tuple[str, ...]
    source: Source


@dataclass(frozen=True)
class Pad:
    id: str
    num: str
    center_x: float | None
    center_y: float | None
    layer_id: str


@dataclass
class Project:
    sch: dict[str, list[Placement]] = field(default_factory=dict)
    pcb: dict[str, list[Placement]] = field(default_factory=dict)
    probe_pads: dict[str, list[Placement]] = field(default_factory=dict)
    pages: list[str] = field(default_factory=list)
    boards: list[str] = field(default_factory=list)
    excluded: Counter = field(default_factory=Counter)
    nets: int = 0
    pad_nets: int = 0
    standalone_pads: int = 0
    # 文件内 UUID 才有意义。保留全部同号焊盘，不能任选一个作为一脚。
    footprint_pads: dict[tuple[str, str], tuple[Pad, ...]] = field(default_factory=dict)

    def pads_for(self, part: Placement) -> tuple[Pad, ...]:
        return self.footprint_pads.get((part.source.file, part.footprint_id), ())


def _text(value) -> str:
    return "" if value is None else str(value).strip()


def _name_ref(raw) -> dict:
    """DeviceName、FootprintName 在线格式中通常是逐键编码的 JSON。"""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.startswith("{"):
        obj = json.loads(raw)
        if not isinstance(obj, dict):
            raise ValueError("名称引用应为对象")
        return obj
    return {"name": _text(raw)}


def _flag(value, default: bool) -> bool:
    token = _text(value).lower()
    if not token:
        return default
    if token in {"yes", "true", "1", "是"}:
        return True
    if token in {"no", "false", "0", "否"}:
        return False
    raise ValueError(f"无法识别的布尔标志 {token!r}")


def _placement(r: Record, source: Source, attrs: dict, library: dict,
               project: Project) -> Placement | None:
    # ATTR > COMPONENT.attrs > DEVICE.META.attributes。null 表示继承。
    own = {k: v for k, v in (r.body.get("attrs") or {}).items() if v is not None}
    own.update({k: v for k, v in attrs.items() if v is not None})
    ref = _text(own.get("Designator"))
    dev_name = _name_ref(own.get("DeviceName"))
    device = library.get(("DEVICE", _text(own.get("Device") or dev_name.get("uuid"))))
    meta = device.meta if device else {}
    props = {**(meta.get("attributes") or {}), **own}
    symbol_id = _text(props.get("Symbol"))
    symbol = library.get(("SYMBOL", symbol_id))
    symbol_type = _text(symbol.meta.get("docType")) if symbol else ""
    if symbol_type in {"17", "18", "19", "20", "21", "22"}:
        project.excluded[f"symbol_type_{symbol_type}"] += 1
        return None
    if not ref or "?" in ref or ref.startswith("#"):
        project.excluded["no_physical_designator"] += 1
        return None

    fp = _text(props.get("Footprint"))
    fp_doc = library.get(("FOOTPRINT", fp))
    fp_name = _name_ref(props.get("FootprintName"))
    if fp and (fp_doc or re.fullmatch("[0-9a-fA-F]{16}", fp) or fp == fp_name.get("uuid")):
        fp_id = fp
        title = fp_doc.meta.get("title") if fp_doc else None
        if not title and fp_name.get("uuid") == fp:
            title = fp_name.get("name")
        footprint = _text(title or fp)
    elif fp:
        fp_id, footprint = "", fp
    else:
        fp_id = _text(fp_name.get("uuid"))
        footprint = _text(fp_name.get("name") or props.get("Supplier Footprint"))

    supplier = _text(props.get("Supplier Part"))
    bom = _flag(props.get("Add into BOM"), True)
    convert = _flag(props.get("Convert to PCB"), True)
    if not source.layer and not footprint and not supplier and not (convert and bom):
        project.excluded["non_physical_annotation"] += 1
        return None
    return Placement(
        designator=ref, device=_text(dev_name.get("name") or meta.get("title")),
        model=_text(props.get("Manufacturer Part") or meta.get("title") or props.get("Name")),
        supplier_part=supplier,
        ccode=supplier.upper() if re.fullmatch(r"[Cc][0-9]+", supplier) else "",
        footprint=footprint, footprint_id=fp_id, add_into_bom=bom, convert_to_pcb=convert,
        dnp=not bom or _flag(props.get("DNP"), False), assembly=_text(props.get("Assembly")),
        unique_id=_text(props.get("Unique ID")), symbol=symbol_id,
        symbol_parts=tuple(str(p.header["id"]) for p in symbol.records("PART")) if symbol else (),
        source=source,
    )


def extract_project(root: Path) -> Project:
    project = Project()
    for path in list_source_files(root):
        if path.suffix not in (".esch2", ".epcb2"):
            continue
        docs = list(iter_documents(path))
        library = {(d.kind, d.uuid): d for d in docs if d.uuid and
                   d.kind in {"SYMBOL", "DEVICE", "FOOTPRINT"}}
        relative = path.relative_to(root).as_posix()
        for (kind, uuid), fp in library.items():
            if kind == "FOOTPRINT" and path.suffix == ".epcb2":
                project.footprint_pads[relative, uuid] = tuple(
                    Pad(_text(r.header.get("id")), _text(r.body.get("num")),
                        r.body.get("centerX"), r.body.get("centerY"), _text(r.body.get("layerId")))
                    for r in fp.records("PAD")
                )
        for doc in docs:
            if doc.kind not in {"SCH_PAGE", "PCB"}:
                continue
            pcb = doc.kind == "PCB"
            page = _text(doc.meta.get("title") or path.stem)
            (project.boards if pcb else project.pages).append(page)
            if pcb:
                project.nets += sum(1 for _ in doc.records("NET"))
                project.pad_nets += sum(1 for _ in doc.records("PAD_NET"))
                project.standalone_pads += sum(1 for _ in doc.records("PAD"))
            attrs = defaultdict(dict)
            for r in doc.records("ATTR"):
                b = r.body
                parent = _text(b.get("parentId") or r.header.get("parentId"))
                if parent and b.get("key"):
                    attrs[parent][_text(b["key"])] = b.get("value")
            for r in doc.records("COMPONENT"):
                b = r.body
                ident = str(r.header["id"])
                layer = _text(b.get("layerId"))
                source = Source(
                    relative, page, r.line_no, ident,
                    b.get("x"), b.get("y"), b.get("angle" if pcb else "rotation"),
                    {"1": "TOP", "2": "BOTTOM"}.get(layer, layer or "UNKNOWN") if pcb else "",
                    _text(b.get("partId")),
                )
                try:
                    part = _placement(r, source, attrs[ident], library, project)
                except (ValueError, TypeError, KeyError, AttributeError) as exc:
                    raise RecordParseError(path, r.line_no, f"器件属性错误：{exc}") from exc
                if part:
                    table = project.pcb if pcb else project.sch
                    table.setdefault(part.designator, []).append(part)
    # 纯探针焊盘没有待装器件。两侧均明确标记才移出器件表，单侧误改仍参与对账。
    for ref in sorted(project.sch.keys() & project.pcb.keys()):
        parts = project.sch[ref] + project.pcb[ref]
        if all(not p.add_into_bom and p.assembly.casefold() == "probe pad only" for p in parts):
            project.probe_pads[ref] = parts
            del project.sch[ref], project.pcb[ref]
    return project
