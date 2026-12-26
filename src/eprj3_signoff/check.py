"""check 报告组装，覆盖率不受输出截断或精简模式影响。"""

from collections import Counter

from .netlist import pcb, sch
from .netlist.compare import compare
from .rules.power import analyze
from .rules.schema import load_rules


def complete(project, result, args):
    issues, summary, coverage = result["issues"], result["summary"], result["coverage"]
    for finding in issues:
        finding.setdefault("designators", [r for r in finding["designator"].split(", ") if r])
        finding.setdefault("nets", [])
    board = pcb.build_pcb(project)
    schematic = sch.build_sch(project)
    netlist, gaps = compare(board, schematic, issues)
    rules = load_rules(args.rules, project, board, schematic) if args.rules else {}
    power, stages, power_gaps = analyze(project, board, rules, issues)
    gaps.extend(power_gaps)
    counts = Counter(i["severity"] for i in issues)
    limit = args.max_issues
    summary.update(netlist=netlist, power=power, errors=counts["ERROR"], warnings=counts["WARN"],
                   total_issues=len(issues), truncated=limit is not None and limit < len(issues))
    gaps = sorted(set(gaps))
    unresolved = coverage.get("unresolved", 0) + netlist["unresolved"] + len(power["unknown"])
    coverage.update(sch_pcb=bool(project.pages), netlist_sch_pcb=bool(board.pins and schematic.pins),
                    power_rules=power["configured"], gaps=gaps, unresolved=unresolved,
                    complete=not (gaps or unresolved))
    code = 0
    if counts["ERROR"] or args.strict and counts["WARN"]:
        code = 1
    elif args.require_coverage and not coverage["complete"]:
        code = 4
    result.update(board=board.board, power_sequence=stages, issues=issues[:limit],
                  status="FAIL" if code else "WARN" if counts["WARN"] else "PASS")
    return code
