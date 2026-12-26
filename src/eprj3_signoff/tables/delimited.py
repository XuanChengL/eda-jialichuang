"""带物理行号的 CSV/TSV 读取。"""

import codecs
import csv
import io
from pathlib import Path

from .common import Cell, Notice, TableRow, column, header, map_rows


def _rows(text, delimiter):
    stream = io.StringIO(text, newline="")
    reader = csv.reader(stream, delimiter=delimiter, strict=True, skipinitialspace=True)
    while True:
        line = reader.line_num + 1
        values = next(reader, None)
        if values is None:
            return
        if not any(v.strip() for v in values) or values[0].lstrip().startswith("#"):
            continue
        yield line, values


def _score(text, delimiter):
    try:
        rows = _rows(text, delimiter)
        _, titles = next(rows)
        hits = len({header(t)[0] for t in titles} - {""})
        stable = sum(len(row) == len(titles) for _, (_, row) in zip(range(12), rows))
        return hits, stable, len(titles)
    except (StopIteration, csv.Error):
        return -1, 0, 0


def read_delimited(path: Path, required, relevant, notices, encoding):
    if path.stat().st_size > 32 * 1024**2:
        raise ValueError("文本表格超过 32 MiB")
    raw = path.read_bytes()
    if encoding:
        text = raw.decode(encoding)
    elif raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        text = raw.decode("utf-16")
    else:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("gb18030")
            notices.append(Notice("BOM_ENCODING_FALLBACK", "按 GB18030 解码",
                                  TableRow(path.name, "", 1, {}, {})))
    text = text.removeprefix("\ufeff")
    delim = max(",\t;", key=lambda d: _score(text, d))

    def cells():
        width = None
        try:
            for line, values in _rows(text, delim):
                if width is None:
                    width = len(values)
                if len(values) > width and any(values[width:]):
                    raise ValueError(f"{path.name}:{line} 列数超过表头，请检查引号")
                yield line, {column(i): Cell(v) for i, v in enumerate(values, 1)}
        except csv.Error as exc:
            raise ValueError(f"{path.name} CSV 解析失败：{exc}") from exc

    return map_rows(path.name, "", cells(), required, relevant)
