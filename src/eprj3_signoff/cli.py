"""命令行入口。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .records import RecordParseError, find_project_index, list_source_files, summarize_file


def _cmd_inspect(args: argparse.Namespace) -> int:
    project_dir = Path(args.project).resolve()
    if project_dir.is_file() and project_dir.suffix == ".eprj3":
        project_dir = project_dir.parent
    try:
        index = find_project_index(project_dir)
    except (FileNotFoundError, ValueError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2

    files = []
    for path in list_source_files(project_dir):
        try:
            s = summarize_file(path)
        except RecordParseError as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 3
        files.append(
            {
                "file": path.relative_to(project_dir).as_posix(),
                "records": s.records,
                "documents": s.documents,
                "types": dict(sorted(s.type_counts.items())),
            }
        )

    report = {"project": index.stem, "index": index.name, "files": files}
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"工程：{report['project']}（{len(files)} 个源文件）")
        for f in files:
            types = ", ".join(f"{k}={v}" for k, v in f["types"].items())
            print(f"- {f['file']}：{f['records']} 条记录；{types}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="eprj3-signoff",
        description="嘉立创EDA专业版 .eprj3 工程的超越 DRC 签核与手焊交付工具",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_inspect = sub.add_parser("inspect", help="只读统计工程源文件里的记录类型")
    p_inspect.add_argument("project", help=".eprj3 工程目录或 .eprj3 索引文件")
    p_inspect.add_argument("--json", action="store_true", help="输出 JSON")
    p_inspect.set_defaults(func=_cmd_inspect)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))
