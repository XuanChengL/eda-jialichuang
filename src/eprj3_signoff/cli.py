"""命令行入口。"""

from __future__ import annotations

import argparse
import codecs
import json
import math
import re
import sys
from dataclasses import asdict
from pathlib import Path

from . import RequestError, __version__
from .extract import BoardSelectionError, extract_project
from .reconcile import reconcile
from .records import RecordParseError, find_project_index, list_source_files, summarize_file
from .tables.bom import read_bom
from .tables.compare import Audit
from .tables.cpl import read_cpl


def _error(args: argparse.Namespace, code: int, error_code: str, message: str) -> int:
    prefix = "解析错误" if code == 3 else "错误"
    print(f"{prefix}：{message}", file=sys.stderr)
    if getattr(args, "json", False):
        detail: dict[str, object] = {
            "code": error_code,
            "message": message,
        }
        match = re.match(r"^(.+):(\d+):(\d+):\s*(.*)$", message)
        if match:
            detail.update(file=match[1], line=int(match[2]), column=int(match[3]))
        else:
            match2 = re.match(r"^(.+):(\d+):\s*(.*)$", message)
            if match2:
                detail.update(file=match2[1], line=int(match2[2]), column=1)
        payload = {
            "schema": "eprj3-signoff/error@1",
            "ok": False,
            "status": "ERROR",
            **detail,
            "error": dict(detail),
        }
        print(json.dumps(payload, ensure_ascii=False))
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
        except UnicodeDecodeError as exc:
            return _error(args, 3, "E_ENCODING", f"{path} 不是有效的 UTF-8 源文件：{exc}")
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


def analyze(args):
    checking = args.command != "reconcile"
    context = {}
    code = 0
    strict = args.strict and not checking
    try:
        _validate_options(args)
        if checking:
            if args.command == "fix-plan" and not 1 <= args.max_items <= 100:
                raise ValueError("--max-items 范围为 1–100")
            if args.gerber is not None and not args.gerber.exists():
                raise ValueError(f"找不到生产包 {args.gerber}")
            if args.rules is not None and not args.rules.is_file():
                raise ValueError(f"找不到规则文件 {args.rules}")
            if args.max_issues is not None and args.max_issues < 0:
                raise ValueError("--max-issues 应为非负整数")
        path = Path(args.project).resolve(strict=True)
        if path.is_file() and path.suffix.lower() != ".eprj3":
            raise ValueError("请指定工程目录或 .eprj3 索引")
        index = find_project_index(path.parent if path.is_file() else path)
        if args.command == "deliver":
            from .deliver import destinations
            context["paths"] = destinations(args, index)
        elif checking and args.physics_out:
            dest = args.physics_out.resolve()
            if dest.is_dir() or not dest.parent.is_dir():
                raise ValueError("无效物理场输出路径")
            inputs = (index, args.bom, args.cpl, args.gerber, args.rules)
            if dest.suffix.lower() in (".eprj3", ".epcb2", ".esch2", ".epan2") or any(
                    f and f.exists() and dest.exists() and dest.samefile(f) for f in inputs):
                raise ValueError("物理场输出不能覆盖工程或检查输入")
    except (OSError, ValueError) as exc:
        raise RequestError(2, "E_USAGE", str(exc)) from exc
    try:
        data = json.loads(index.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError(f"{index} 索引应为 JSON 对象")
        if checking:
            project = extract_project(index.parent, electrical=True, board=args.board,
                                      profile=data.get("profile"))
        else:
            project = extract_project(index.parent)
        if not project.pages and not project.boards:
            raise ValueError("未找到 SCH_PAGE 或 PCB 文档")
    except BoardSelectionError as exc:
        raise RequestError(2, "E_USAGE", str(exc)) from exc
    except (OSError, ValueError, OverflowError, AttributeError, TypeError) as exc:
        raise RequestError(3, "E_PARSE", str(exc)) from exc

    result = reconcile(project, strict=strict)
    if checking or args.bom or args.cpl:
        if len(project.boards) != 1:
            raise RequestError(2, "E_USAGE", "外部表格核对要求单张 PCB")
        audit = Audit(project, result, strict)
        try:
            if args.bom:
                groups, notes = read_bom(args.bom, sheet=args.bom_sheet, dnp_sheet=args.dnp_sheet,
                                         encoding=args.encoding)
                audit.bom(groups, notes)
                if checking:
                    expanded = {(g.row.sheet, g.row.row): list(g.refs) for g in groups}
                    for finding in result["issues"]:
                        if finding["rule_id"] == "BOM_DNP_UNKNOWN":
                            loc = finding["locations"][-1]
                            finding["designators"] = expanded[loc["sheet"], loc["row"]]
            if args.cpl:
                audit.cpl(*read_cpl(args.cpl, sheet=args.cpl_sheet, unit=args.cpl_unit,
                                    encoding=args.encoding),
                          scope=args.cpl_scope or "all-fitted", origin=args.origin_mm,
                          pos_tol=args.pos_tol_mm, pin_tol=args.pin1_tol_mm,
                          angle_tol=args.angle_tol_deg)
            audit.finish()
        except (OSError, ValueError, OverflowError) as exc:
            raise RequestError(3, "E_PARSE", str(exc)) from exc
    if checking:
        from .check import complete
        try:
            code = complete(project, result, args, context)
        except (OSError, ValueError, OverflowError) as exc:
            raise RequestError(3, "E_PARSE", str(exc)) from exc
    result.update(project=index.stem, strict=args.strict)
    context.update(index=index, project=project)
    return result, context, code


def full_report(result, project):
    return dict(result, **{
        side: {ref: [asdict(p) for p in parts] for ref, parts in getattr(project, side).items()}
        for side in ("sch", "pcb", "probe_pads")
    })


def _cmd_reconcile(args):
    try:
        result, context, code = analyze(args)
        if args.command in ("fix-plan", "deliver"):
            if args.command == "fix-plan":
                from .fix_plan import build_fix_plan
                payload = build_fix_plan(result, context, args.max_items)
                code = int(args.fail_on_issues and (result["summary"]["errors"] > 0 or
                                                    args.strict and result["status"] != "PASS"))
            else:
                from .deliver import deliver
                try:
                    payload = deliver(result, context, args, code)
                except (ValueError, OverflowError, UnicodeError) as exc:
                    raise RequestError(3, "E_PARSE", str(exc)) from exc
                code = payload["exit_code"]
            if args.json:
                print(json.dumps(payload, ensure_ascii=False, indent=None if args.compact else 2))
            else:
                print(payload["status"], payload.get("out_dir", payload["project"]))
                for item in payload.get("plan", []):
                    print(item["id"], item["rule_id"], item["fix_action"]["instruction"])
            return code
    except RequestError as exc:
        return _error(args, exc.code, exc.name, str(exc))
    checking = args.command == "check"
    index, project = context["index"], context["project"]
    s = result["summary"]
    if args.json:
        output = result if checking and args.compact else full_report(result, project)
        print(json.dumps(output, ensure_ascii=False, indent=None if checking and args.compact else 2))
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
        if checking:
            netlist = s["netlist"]
            print(f"有网引脚匹配 {netlist['matched']}/{netlist['connected']}，"
                  f"零欧器件 {s['power']['zero_ohm_count']}，分级 {len(result['power_sequence'])}，"
                  f"覆盖缺口 {len(result['coverage']['gaps'])}")
        for issue in result["issues"]:
            locations = ", ".join(f"{p['page']} ({p['x']}, {p['y']})" for p in issue.get("sources", []))
            for loc in issue.get("locations", []):
                if "row" in loc:
                    locations += f" {loc['file']} {loc['sheet']}!{loc['row']}"
            print(f"{issue['severity']} {issue['rule_id']} {issue['designator']} "
                  f"{issue['detail']}  {locations}")
        print(f"ERROR {s['errors']}  WARN {s['warnings']}")
    return code if checking else int(s["errors"] > 0)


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
    p_check = argparse.ArgumentParser(add_help=False)
    p_check.add_argument("--board", help="PCB 文档标题")
    p_check.add_argument("--rules", type=Path, help="受限 YAML 或 JSON 板级规则")
    p_check.add_argument("--gerber", type=Path, help="Gerber / Excellon ZIP 或目录")
    p_check.set_defaults(physics_out=None)
    p_check.add_argument("--compact", action="store_true", help="省略实体表")
    p_check.add_argument("--max-issues", type=int, help="限制输出问题条数")
    p_check.add_argument("--require-coverage", action="store_true", help="覆盖不足时返回 4")
    for command in (p_reconcile, p_check):
        command.add_argument("project", help=".eprj3 工程目录或 .eprj3 索引文件")
        command.add_argument("--json", action="store_true", help="输出实体、统计和问题详情")
        command.add_argument("--strict", action="store_true", help="有 WARN 时返回失败")
        command.add_argument("--bom", type=Path, help="采购表 CSV/TSV/XLSX")
        command.add_argument("--cpl", type=Path, help="坐标表 CSV/TSV/XLSX")
        command.add_argument("--bom-sheet", help="采购工作表名")
        command.add_argument("--dnp-sheet", help="额外的不装配工作表名")
        command.add_argument("--cpl-sheet", help="坐标工作表名")
        command.add_argument("--cpl-scope", choices=("all-fitted", "smd-only"))
        command.add_argument("--cpl-unit", choices=("mm", "mil", "inch"))
        command.add_argument("--origin-mm", type=float, nargs=2, metavar=("X", "Y"),
                             help="CPL 原点在 PCB 中的毫米坐标")
        command.add_argument("--pos-tol-mm", type=float, help="中心、参考点容差，默认 0.05")
        command.add_argument("--pin1-tol-mm", type=float, help="一脚容差，默认 0.05")
        command.add_argument("--angle-tol-deg", type=float, help="环形角度容差，默认 0.5")
        command.add_argument("--encoding", help="显式指定 CSV/TSV 文本编码")
        command.set_defaults(func=_cmd_reconcile)
    sub.add_parser("check", parents=[p_check], help="双源网表互校和供电检查").add_argument(
        "--physics-out", type=Path, help="导出 physics@1 稀疏电热网格 JSON")
    fix = sub.add_parser("fix-plan", parents=[p_check], help="只读生成修复建议")
    fix.add_argument("--max-items", type=int, default=20)
    fix.add_argument("--fail-on-issues", action="store_true")
    bundle = sub.add_parser("deliver", parents=[p_check], help="生成离线签核交付包")
    bundle.add_argument("--out", required=True, type=Path)
    bundle.add_argument("--mcu")
    bundle.add_argument("--title")
    bundle.add_argument("--physics-out", type=Path)
    mcp = sub.add_parser("mcp", help="启动本地 stdio MCP 服务")
    mcp.add_argument("--root", type=Path, default=Path.cwd())
    mcp.add_argument("--log-level", choices=("debug", "info", "warn", "error"), default="warn")
    mcp.set_defaults(func=_mcp, json=False)
    return parser


def _mcp(args):
    from .mcp_server import serve
    if not args.root.is_dir():
        return _error(args, 2, "E_USAGE", "无效 root 目录")
    return serve(args.root.resolve(), args.log_level)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] != "mcp":
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:
        if exc.code == 2 and "--json" in argv:
            known = ("inspect", "reconcile", "check", "fix-plan", "deliver", "mcp")
            lead = [a for a in argv if a != "--json"]
            if lead and lead[0] in known:
                msg = f"{lead[0]} 参数错误，请查看 --help"
            elif lead and not lead[0].startswith("-"):
                msg = f"未知子命令 {lead[0]}，请查看 --help"
            else:
                msg = "命令行参数错误，请查看 --help"
            return _error(argparse.Namespace(json=True), 2, "E_USAGE", msg)
        raise
    try:
        return int(args.func(args))
    except Exception as exc:
        kind = type(exc).__name__
        error = {
            "schema": "eprj3-signoff/error@1",
            "ok": False,
            "status": "ERROR",
            "code": "E_INTERNAL",
            "type": kind,
            "error": {"code": "E_INTERNAL", "type": kind},
        }
        print(json.dumps(error), file=sys.stdout if args.json else sys.stderr)
        return 5


if __name__ == "__main__":
    raise SystemExit(main())
