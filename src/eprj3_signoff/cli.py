"""命令行入口。"""

from __future__ import annotations

import argparse
import codecs
import json
import math
import sys
from dataclasses import asdict
from pathlib import Path

from . import __version__
from .extract import extract_project
from .reconcile import reconcile
from .records import RecordParseError, find_project_index, list_source_files, summarize_file
from .tables.bom import read_bom
from .tables.compare import Audit
from .tables.cpl import read_cpl


def _error(args: argparse.Namespace, code: int, error_code: str, message: str) -> int:
    prefix = "解析错误" if code == 3 else "错误"
    print(f"{prefix}：{message}", file=sys.stderr)
    if getattr(args, "json", False):
        print(json.dumps({
            "schema": "eprj3-signoff/error@1",
            "status": "ERROR",
            "code": error_code,
            "message": message,
        }, ensure_ascii=False))
    return code


def _cmd_inspect(args: argparse.Namespace) -> int:
    project_dir = Path(args.project).resolve()
    if project_dir.is_file() and project_dir.suffix == ".eprj3":
        project_dir = project_dir.parent
    try:
        index = find_project_index(project_dir)
    except (FileNotFoundError, ValueError) as exc:
        return _error(args, 2, "E_USAGE", str(exc))

    files = []
    for path in list_source_files(project_dir):
        try:
            s = summarize_file(path)
        except RecordParseError as exc:
            return _error(args, 3, "E_PARSE", str(exc))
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


def _validate_options(args):
    for path in (args.bom, args.cpl):
        if path is not None and not path.is_file():
            raise ValueError(f"未找到表格文件 {path.name}")
    if not args.bom and (args.bom_sheet is not None or args.dnp_sheet is not None):
        raise ValueError("BOM 工作表需要 --bom")
    if args.dnp_sheet is not None and args.dnp_sheet == args.bom_sheet:
        raise ValueError("BOM 和 DNP 工作表不能相同")
    if not args.cpl and any(v is not None for v in (
        args.cpl_sheet, args.cpl_unit, args.origin_mm, args.cpl_scope,
        args.pos_tol_mm, args.pin1_tol_mm, args.angle_tol_deg
    )):
        raise ValueError("坐标参数需要 --cpl")
    if args.encoding is not None:
        if not (args.bom or args.cpl):
            raise ValueError("--encoding 需要外部表格")
        try:
            codecs.lookup(args.encoding)
            b"test".decode(args.encoding, errors="ignore")
        except (LookupError, TypeError) as exc:
            raise ValueError("无效文本编码") from exc
    for key, default in (("pos_tol_mm", 0.05), ("pin1_tol_mm", 0.05), ("angle_tol_deg", 0.5)):
        value = getattr(args, key)
        if value is None:
            setattr(args, key, default)
        elif not math.isfinite(value) or value < 0:
            raise ValueError("容差必须是非负有限数")
    if args.origin_mm and not all(map(math.isfinite, args.origin_mm)):
        raise ValueError("原点必须是有限数")


def _cmd_reconcile(args: argparse.Namespace) -> int:
    try:
        _validate_options(args)
        path = Path(args.project).resolve(strict=True)
        if path.is_file() and path.suffix.lower() != ".eprj3":
            raise ValueError("请指定工程目录或 .eprj3 索引")
        index = find_project_index(path.parent if path.is_file() else path)
    except (OSError, ValueError) as exc:
        return _error(args, 2, "E_USAGE", str(exc))
    try:
        if not isinstance(json.loads(index.read_text(encoding="utf-8-sig")), dict):
            raise ValueError(f"{index} 索引应为 JSON 对象")
        project = extract_project(index.parent)
        if not project.pages and not project.boards:
            raise ValueError("未找到 SCH_PAGE 或 PCB 文档")
    except (OSError, ValueError) as exc:
        return _error(args, 3, "E_PARSE", str(exc))

    result = reconcile(project, strict=args.strict)
    if args.bom or args.cpl:
        if len(project.boards) != 1:
            return _error(args, 2, "E_USAGE", "外部表格核对要求单张 PCB")
        audit = Audit(project, result, args.strict)
        try:
            if args.bom:
                audit.bom(*read_bom(args.bom, sheet=args.bom_sheet, dnp_sheet=args.dnp_sheet,
                                    encoding=args.encoding))
            if args.cpl:
                audit.cpl(*read_cpl(args.cpl, sheet=args.cpl_sheet, unit=args.cpl_unit,
                                    encoding=args.encoding),
                          scope=args.cpl_scope or "all-fitted", origin=args.origin_mm,
                          pos_tol=args.pos_tol_mm, pin_tol=args.pin1_tol_mm,
                          angle_tol=args.angle_tol_deg)
            audit.finish()
        except (OSError, ValueError, OverflowError) as exc:
            return _error(args, 3, "E_PARSE", str(exc))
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
        if "bom" in s:
            print(f"BOM  实装 {s['bom']['fitted']}，DNP {len(s['bom']['dnp'])}")
        if "cpl" in s:
            cpl = s["cpl"]
            print(f"CPL  匹配 {cpl['matched']}/{cpl['expected']}，"
                  f"一脚已核对 {result['coverage']['pin1_checked']}")
        for issue in result["issues"]:
            locations = ", ".join(f"{p['page']} ({p['x']}, {p['y']})" for p in issue["sources"])
            for loc in issue.get("locations", []):
                if "row" in loc:
                    locations += f" {loc['file']} {loc['sheet']}!{loc['row']}"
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
    p_reconcile.add_argument("--bom", type=Path, help="采购表 CSV/TSV/XLSX")
    p_reconcile.add_argument("--cpl", type=Path, help="坐标表 CSV/TSV/XLSX")
    p_reconcile.add_argument("--bom-sheet", help="采购工作表名")
    p_reconcile.add_argument("--dnp-sheet", help="额外的不装配工作表名")
    p_reconcile.add_argument("--cpl-sheet", help="坐标工作表名")
    p_reconcile.add_argument("--cpl-scope", choices=("all-fitted", "smd-only"))
    p_reconcile.add_argument("--cpl-unit", choices=("mm", "mil", "inch"))
    p_reconcile.add_argument("--origin-mm", type=float, nargs=2, metavar=("X", "Y"),
                             help="CPL 原点在 PCB 中的毫米坐标")
    p_reconcile.add_argument("--pos-tol-mm", type=float, help="中心、参考点容差，默认 0.05")
    p_reconcile.add_argument("--pin1-tol-mm", type=float, help="一脚容差，默认 0.05")
    p_reconcile.add_argument("--angle-tol-deg", type=float, help="环形角度容差，默认 0.5")
    p_reconcile.add_argument("--encoding", help="显式指定 CSV/TSV 文本编码")
    p_reconcile.set_defaults(func=_cmd_reconcile)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:
        error = {"schema": "eprj3-signoff/error@1", "status": "ERROR",
                 "code": "E_INTERNAL", "type": type(exc).__name__}
        print(json.dumps(error), file=sys.stdout if args.json else sys.stderr)
        return 5
