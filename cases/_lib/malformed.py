"""Small, deterministic malformed inputs, used only by the Case 4 runner."""
from __future__ import annotations

from contextlib import contextmanager
from io import BytesIO
import os
from pathlib import Path
import struct
import subprocess
from zipfile import ZipFile, ZipInfo

from . import ziputil


def _archive(op):
    """Generate tiny stored entries. Never extract names or allocate the declared size."""
    stream = BytesIO()
    with ZipFile(stream, "w") as book:
        for name, text in sorted(op["members"].items()):
            # These two fixtures contain only a zero-byte directory-traversal marker.
            if name not in ("../x", "../evil.gbr") or text:
                ziputil.validate_name(name)
            info = ZipInfo(name, ziputil.FIXED_DATE_TIME)
            info.create_system = 3
            book.writestr(info, text.encode("utf-8"))
    data = bytearray(stream.getvalue())
    if "declared_size" in op:
        size = op["declared_size"]
        if len(op["members"]) != 1 or not isinstance(size, int) or not 0 < size <= 200 * 1024**2:
            raise ValueError("声明体积仅用于单成员小样本")
        # The central directory offset is stored 6 bytes before the end of
        # the comment-free EOCD. Keep both uncompressed-size fields consistent.
        central, = struct.unpack_from("<I", data, len(data) - 6)
        struct.pack_into("<I", data, 22, size)
        struct.pack_into("<I", data, central + 24, size)
    if op.get("truncate"):
        del data[-22:]  # omit end-of-central-directory record
    return data


def apply(path: Path, op: dict):
    """The caller checks that path is inside the disposable fixture copy."""
    if op["op"] == "archive":
        path.write_bytes(_archive(op))
    elif op["op"] == "transcode":
        text = path.read_text(encoding="utf-8")
        path.write_text(text, encoding=op["encoding"], newline="\n")
    elif op["op"] == "replace_line":
        lines = path.read_text(encoding="utf-8").splitlines()
        line = op["line"]
        if not 1 <= line <= len(lines):
            raise ValueError("源文件行号越界")
        lines[line - 1] = op["text"]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    else:
        raise ValueError("未知异常输入操作")


@contextmanager
def readonly_parent(directory: Path):
    """Deny child creation only inside a newly created scratch directory."""
    directory.mkdir()
    if os.name == "nt":
        acl = str(Path(os.environ["SystemRoot"]) / "System32" / "icacls.exe")

        def permissions(*args):
            subprocess.run([acl, str(directory), *args], capture_output=True, timeout=10, check=True)

        def restrict():
            permissions("/deny", "*S-1-1-0:(WD,AD)")

        def restore():
            permissions("/remove:d", "*S-1-1-0")
    else:
        original = directory.stat().st_mode

        def restrict():
            directory.chmod(0o444)

        def restore():
            directory.chmod(original)

    try:
        restrict()
    except (PermissionError, FileNotFoundError, subprocess.CalledProcessError) as exc:
        yield f"无法设置临时目录只读权限 ({type(exc).__name__})"
        return
    try:
        probe = directory / "permission-probe"
        try:
            probe.mkdir()
        except PermissionError:
            yield None
        else:
            probe.rmdir()
            yield "当前进程仍可在只读目录下创建子目录"
    finally:
        restore()
