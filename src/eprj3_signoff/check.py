"""check 报告组装，覆盖率不受输出截断或精简模式影响。"""

from collections import Counter

from . import manufacturing
from .netlist import pcb, sch
from .netlist.compare import compare
from .rules import circuit_safety, connectors, power as supply
from .rules.schema import load_rules
from .rules.physics import SECTIONS


def complete(project, result, args, context=None):
    issues, summary, coverage = result["issues"], result["summary"], result["coverage"]
    for finding in issues:
        finding.setdefault("designators", [r for r in finding["designator"].split(", ") if r])
        finding.setdefault("nets", [])
    board = pcb.build_pcb(project)
    schematic = sch.build_sch(project)
    netlist, gaps = compare(board, schematic, issues)
    rules = load_rules(args.rules, project, board, schematic) if args.rules else {}
    command = getattr(args, "command", "check")
    delivering = command == "deliver"
    if context is not None:
        context.update(board=board, rules=rules)
    power, stages, power_gaps = supply.analyze(project, board, rules, issues)
    gaps.extend(power_gaps)
    interfaces, connector_gaps = connectors.analyze(project, board, rules, issues, schematic)
    safety, safety_gaps, bench = circuit_safety.analyze(project, board, schematic, rules, issues, power)
    gaps.extend(connector_gaps)
    gaps.extend(safety_gaps)
    summary.update(connectors=interfaces, circuit_safety=safety)
    coverage.update(connectors_checked=True, circuit_safety_rules=safety["configured"], bench_tests=bench)
    summary["manufacturing"] = manufacturing.analyze(
        project, board, rules, getattr(args, "gerber", None), issues, coverage, gaps, context if delivering else None)
    coverage["power_integrity_checked"] = False
    physics_warn = False
    path = getattr(args, "physics_out", None)
    if SECTIONS.intersection(rules) or path or delivering:
        from .physics import analyze
        summary["power_integrity"] = analyze(project, board, rules, issues, coverage, gaps,
                                             None if delivering else path,
                                             context if delivering else None)
        physics_warn = bool(summary["power_integrity"].get("gaps"))
    counts = Counter(i["severity"] for i in issues)
    limit = args.max_issues if command == "check" else None
    summary.update(netlist=netlist, power=power, errors=counts["ERROR"], warnings=counts["WARN"],
                   total_issues=len(issues), truncated=limit is not None and limit < len(issues))
    gaps = sorted(set(gaps))
    unresolved = coverage.get("unresolved", 0) + netlist["unresolved"] + len(power["unknown"])
    coverage.update(sch_pcb=bool(project.pages), netlist_sch_pcb=bool(board.pins and schematic.pins),
                    power_rules=power["configured"], gaps=gaps, unresolved=unresolved,
                    complete=not (gaps or unresolved))
    code = 0
    if counts["ERROR"] or args.strict and (counts["WARN"] or physics_warn):
        code = 1
    elif args.require_coverage and not coverage["complete"]:
        code = 4
    result.update(board=board.board, power_sequence=stages, issues=issues[:limit],
                  status="FAIL" if code else "WARN" if counts["WARN"] or physics_warn else "PASS")
    return code
