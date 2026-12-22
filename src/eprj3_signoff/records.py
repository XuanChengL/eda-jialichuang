"""只读解析 .eprj3 源码文件（.esch2 / .epcb2 / .epan2）。

每行一条记录，形如 ``{header}||{body}|``；body 可以为空（``{header}|||``）。
官方 4.1.128 保存的文件末行可能没有结尾 ``|``（``lceda-pro format validate`` 不报错），
因此结尾 ``|`` 按可选处理。header 至少包含 ``type`` 字段。一个文件里可以有多个文档，
每个文档以 ``DOCHEAD`` 记录开始。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

SOURCE_SUFFIXES = (".esch2", ".epcb2", ".epan2")

_DECODER = json.JSONDecoder()


class RecordParseError(ValueError):
    """某一行不符合 ``{header}||{body}|`` 结构。"""

    def __init__(self, path: Path, line_no: int, reason: str) -> None:
        super().__init__(f"{path}:{line_no}: {reason}")
        self.path = path
        self.line_no = line_no
        self.reason = reason


@dataclass(frozen=True)
class Record:
    line_no: int
    header: dict[str, Any]
    body: dict[str, Any] | None

    @property
    def type(self) -> str:
        return str(self.header.get("type", ""))


def parse_line(line: str, path: Path, line_no: int) -> Record:
    text = line.rstrip("\r\n")
    try:
        header, end = _DECODER.raw_decode(text)
    except json.JSONDecodeError as exc:
        raise RecordParseError(path, line_no, f"header 不是合法 JSON：{exc.msg}") from exc
    if not isinstance(header, dict) or "type" not in header:
        raise RecordParseError(path, line_no, "header 缺少 type 字段")
    rest = text[end:]
    if not rest.startswith("||"):
        raise RecordParseError(path, line_no, "header 后缺少 '||' 分隔符")
    body_text = rest[2:]
    if body_text.endswith("|"):
        body_text = body_text[:-1]
    body: dict[str, Any] | None = None
    if body_text:
        try:
            body = json.loads(body_text)
        except json.JSONDecodeError as exc:
            raise RecordParseError(path, line_no, f"body 不是合法 JSON：{exc.msg}") from exc
    return Record(line_no=line_no, header=header, body=body)


def iter_records(path: Path) -> Iterator[Record]:
    with path.open("r", encoding="utf-8-sig") as fh:
        for line_no, line in enumerate(fh, start=1):
            if not line.strip():
                continue
            yield parse_line(line, path, line_no)


@dataclass
class FileSummary:
    path: Path
    records: int = 0
    documents: list[str] = field(default_factory=list)
    type_counts: dict[str, int] = field(default_factory=dict)


def summarize_file(path: Path) -> FileSummary:
    summary = FileSummary(path=path)
    for rec in iter_records(path):
        summary.records += 1
        summary.type_counts[rec.type] = summary.type_counts.get(rec.type, 0) + 1
        if rec.type == "DOCHEAD" and rec.body is not None:
            summary.documents.append(str(rec.body.get("docType", "?")))
    return summary


def find_project_index(project_dir: Path) -> Path:
    """返回工程目录里的 ``<name>.eprj3`` 索引文件。"""
    candidates = sorted(project_dir.glob("*.eprj3"))
    if not candidates:
        raise FileNotFoundError(f"{project_dir} 下没有 .eprj3 索引文件")
    if len(candidates) > 1:
        names = ", ".join(p.name for p in candidates)
        raise ValueError(f"{project_dir} 下有多个 .eprj3 文件：{names}")
    return candidates[0]


def list_source_files(project_dir: Path) -> list[Path]:
    return sorted(
        p for p in project_dir.rglob("*") if p.is_file() and p.suffix in SOURCE_SUFFIXES
    )
