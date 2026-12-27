"""确定性 ZIP 读写：固定时间戳、显式 Unix 属性、条目按名排序、拒绝越界路径。

写出的每个条目满足：
- date_time = 1980-01-01 00:00:00（ZIP 纪元起点）
- ZipInfo.create_system = 3（Unix）
- external_attr = 0o644 << 16
- 条目按完整名称排序
- ZIP_DEFLATED，compresslevel=9

同时兼容 ``zipfile`` 读取时的基本安全检查：拒绝绝对路径、反斜杠与 ``..`` 段。
"""
from __future__ import annotations

import hashlib
import io
import zipfile
from pathlib import Path
from typing import Iterable, Mapping

FIXED_DATE_TIME = (1980, 1, 1, 0, 0, 0)
FIXED_CREATE_SYSTEM = 3
FIXED_EXTERNAL_ATTR = (0o644 & 0xFFFF) << 16
FIXED_COMPRESSLEVEL = 9


class ZipSecurityError(ValueError):
    """ZIP 条目名不安全（绝对路径、上跳目录、反斜杠或空名）。"""


def validate_name(name: str) -> str:
    """校验并返回一个安全的 POSIX 相对条目名；非法时抛 ZipSecurityError。"""
    if not isinstance(name, str) or not name or "\x00" in name:
        raise ZipSecurityError(f"非法 ZIP 条目名: {name!r}")
    if name.startswith("/") or name.startswith("\\"):
        raise ZipSecurityError(f"拒绝绝对路径条目: {name!r}")
    if "\\" in name:
        raise ZipSecurityError(f"拒绝反斜杠路径条目: {name!r}")
    if len(name) >= 2 and name[1] == ":":
        raise ZipSecurityError(f"拒绝盘符绝对路径条目: {name!r}")
    parts = name.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ZipSecurityError(f"拒绝空段/上跳目录条目: {name!r}")
    return name


def _normalise(entries: Mapping[str, bytes] | Iterable[tuple[str, bytes]]) -> list[tuple[str, bytes]]:
    items = entries.items() if isinstance(entries, Mapping) else entries
    result: list[tuple[str, bytes]] = []
    seen: set[str] = set()
    for name, data in items:
        validate_name(name)
        if name in seen:
            raise ZipSecurityError(f"重复 ZIP 条目: {name!r}")
        if isinstance(data, str):
            data = data.encode("utf-8")
        elif isinstance(data, bytearray):
            data = bytes(data)
        if not isinstance(data, (bytes, memoryview)):
            raise TypeError(f"ZIP 条目 {name!r} 的内容必须是 bytes")
        seen.add(name)
        result.append((name, bytes(data)))
    result.sort(key=lambda item: item[0])
    return result


def build_deterministic_bytes(entries: Mapping[str, bytes] | Iterable[tuple[str, bytes]]) -> bytes:
    """把 entries 序列化为确定性 ZIP 字节串。"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(
        buffer,
        mode="w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=FIXED_COMPRESSLEVEL,
    ) as book:
        for name, data in _normalise(entries):
            info = zipfile.ZipInfo(filename=name, date_time=FIXED_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = FIXED_CREATE_SYSTEM
            info.external_attr = FIXED_EXTERNAL_ATTR
            info.comment = b""
            info.extra = b""
            book.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=FIXED_COMPRESSLEVEL)
    return buffer.getvalue()


def write_deterministic(
    path: str | Path,
    entries: Mapping[str, bytes] | Iterable[tuple[str, bytes]],
) -> Path:
    """写出确定性 ZIP 文件，返回写入路径。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(build_deterministic_bytes(entries))
    return target


def read_entries(path: str | Path, *, skip_dirs: bool = True) -> dict[str, bytes]:
    """读取 ZIP 全部条目并校验条目名；目录条目可跳过。"""
    result: dict[str, bytes] = {}
    with zipfile.ZipFile(Path(path), "r") as book:
        for info in book.infolist():
            name = info.filename
            if skip_dirs and name.endswith("/"):
                validate_name(name[:-1])
                continue
            validate_name(name)
            if name in result:
                raise ZipSecurityError(f"重复 ZIP 条目: {name!r}")
            result[name] = book.read(info)
    return result


def sha256_file(path: str | Path) -> str:
    """文件内容 SHA-256 十六进制摘要。"""
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_tree(root: str | Path) -> str:
    """目录树（相对路径 + 文件字节）的单一 SHA-256 摘要，用于确定性比对。"""
    base = Path(root)
    digest = hashlib.sha256()
    files = sorted(p for p in base.rglob("*") if p.is_file())
    for path in files:
        rel = path.relative_to(base).as_posix().encode("utf-8")
        digest.update(rel)
        digest.update(b"\x00")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()