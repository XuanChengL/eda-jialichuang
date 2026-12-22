"""命令行入口。"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from . import __version__
from .extract import extract_project
from .reconcile import reconcile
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


def _cmd_reconcile(args: argparse.Namespace) -> int:
    try:
        path = Path(args.project).resolve(strict=True)
        if path.is_file() and path.suffix.lower() != ".eprj3":
            raise ValueError("请指定工程目录或 .eprj3 索引")
        index = find_project_index(path.parent if path.is_file() else path)
    except (OSError, ValueError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    try:
        if not isinstance(json.loads(index.read_text(encoding="utf-8-sig")), dict):
            raise ValueError(f"{index} 索引应为 JSON 对象")
        project = extract_project(index.parent)
        if not project.pages and not project.boards:
            raise ValueError("未找到 SCH_PAGE 或 PCB 文档")
    except (OSError, ValueError) as exc:
        print(f"解析错误：{exc}", file=sys.stderr)
        return 3

    result = reconcile(project, strict=args.strict)
    s = result["summary"]
    if args.json:
        output = {"project": index.stem, "strict": args.strict, **result}
        for side in ("sch", "pcb", "probe_pads"):
            output[side] = {ref: [asdict(p) for p in parts]
                            for ref, parts in getattr(project, side).items()}
        print(json.dumps(output, ensure_ascii=False, indent=2))
    else:
        print(f"{index.stem}  原理图 {s['pages']} 页，PCB {s['boards']} 张")
        for side in ("sch", "pcb"):
            t = s[side]
            print(f"{side.upper()}  {t['components']} 个位号，贴装 {t['fitted']}，"
                  f"DNP {len(t['dnp'])}，唯一 C 编号 {t['unique_ccodes']}")
        print(f"纯探针焊盘 {s['probe_pads']}，NET {s['nets']}，"
              f"PAD_NET {s['pad_nets']}，独立 PAD {s['standalone_pads']}")
        for issue in result["issues"]:
            locations = ", ".join(f"{p['page']} ({p['x']}, {p['y']})" for p in issue["sources"])
            print(f"{issue['severity']} {issue['rule_id']} {issue['designator']} "
                  f"{issue['detail']}  {locations}")
        print(f"ERROR {s['errors']}  WARN {s['warnings']}")
    return int(s["errors"] > 0)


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

    p_reconcile = sub.add_parser("reconcile", help="只读核对原理图与 PCB 的放置器件")
    p_reconcile.add_argument("project", help=".eprj3 工程目录或 .eprj3 索引文件")
    p_reconcile.add_argument("--json", action="store_true", help="输出实体、统计和问题详情")
    p_reconcile.add_argument("--strict", action="store_true", help="将 WARN 升级为 ERROR")
    p_reconcile.set_defaults(func=_cmd_reconcile)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))
