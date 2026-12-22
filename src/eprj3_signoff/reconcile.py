"""按位号核对 SCH 和 PCB。每个问题保留涉及的所有实例来源。"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict

from .extract import Placement, Project


def _different_footprint(a: Placement, b: Placement) -> bool:
    if a.footprint_id and b.footprint_id:
        if a.footprint_id != b.footprint_id:
            return True
        if a.footprint == a.footprint_id or b.footprint == b.footprint_id:
            return False  # 一侧未内嵌该封装，只有 UUID 可比。
    return a.footprint != b.footprint


def _split_groups(project: Project):
    """共享 Unique ID，或同符号的不同位号恰好拼成一套互补 PART。"""
    identities = defaultdict(list)
    symbols = defaultdict(list)
    for parts in project.sch.values():
        for p in parts:
            if p.unique_id:
                identities[p.unique_id].append(p)
            if len(p.symbol_parts) > 1 and p.source.part_id in p.symbol_parts:
                symbols[p.symbol, p.model, p.ccode].append(p)

    seen = set()
    for parts in identities.values():
        refs = tuple(sorted({p.designator for p in parts}))
        if len(refs) > 1 and refs not in seen:
            seen.add(refs)
            yield refs, parts, "同一 Unique ID 对应多个位号", "ERROR"
    for parts in symbols.values():
        refs = tuple(sorted({p.designator for p in parts}))
        ids = [p.source.part_id for p in parts]
        if (len(refs) > 1 and refs not in seen and len(ids) == len(set(ids))
                and set(ids) == set(parts[0].symbol_parts)):
            yield refs, parts, "多个位号的子部件恰好组成一套完整符号，请核实是否拆分", "WARN"


def _statistics(table: dict[str, list[Placement]]) -> dict:
    rows = [parts[0] for parts in table.values()]
    dnp = sorted(p.designator for p in rows if p.dnp)
    return {
        "components": len(rows),
        "placements": sum(map(len, table.values())),
        "fitted": len(rows) - len(dnp),
        "dnp": dnp,
        "unique_ccodes": len({p.ccode for p in rows if p.ccode}),
        "multi_part": {ref: len(parts) for ref, parts in table.items() if len(parts) > 1},
    }


def reconcile(project: Project, *, strict: bool = False) -> dict:
    issues = []

    def report(rule, ref, detail, parts, severity="ERROR"):
        issues.append({
            "severity": "ERROR" if strict else severity,
            "rule_id": rule,
            "designator": ref,
            "detail": detail,
            "sources": [asdict(p.source) for p in parts],
        })

    for refs, parts, reason, severity in _split_groups(project):
        report("MULTI_PART_SPLIT", ", ".join(refs), reason, parts, severity)

    for ref in sorted(project.sch.keys() | project.pcb.keys()):
        sch = project.sch.get(ref, [])
        pcb = project.pcb.get(ref, [])
        if len(sch) > 1:
            conflicts = []
            for key in ("ccode", "model", "add_into_bom", "convert_to_pcb", "dnp"):
                values = {getattr(p, key) for p in sch}
                if len(values) > 1:
                    conflicts.append(f"{key}={sorted(values)!r}")
            if any(_different_footprint(sch[0], p) for p in sch[1:]):
                conflicts.append(f"footprint={[(p.footprint, p.footprint_id) for p in sch]!r}")
            ids = [p.source.part_id for p in sch if p.source.part_id]
            if len(ids) != len(set(ids)):
                conflicts.append("同一 PART 重复放置")
            if conflicts:
                report("MULTI_PART_SPLIT", ref, "子部件冲突 " + "，".join(conflicts), sch)
        if len(pcb) > 1:
            report("DUPLICATE_PCB_COMPONENT", ref, "PCB 同位号重复放置", pcb)

        missing = [p for p in sch + pcb if not p.dnp and not p.ccode]
        if missing:
            report("MISSING_CCODE", ref, "贴装器件缺少有效的立创 C 编号", missing, "WARN")
        if not pcb:
            if any(p.convert_to_pcb for p in sch):
                report("SCH_ONLY_COMPONENT", ref, "原理图要求转 PCB，板上缺失", sch)
            continue
        if not sch or not any(p.convert_to_pcb for p in sch):
            reason = "原理图无对应位号" if not sch else "原理图设置为不转 PCB"
            report("PCB_ONLY_COMPONENT", ref, reason, sch + pcb)
            continue

        a, b = sch[0], pcb[0]
        if a.ccode and b.ccode and a.ccode != b.ccode:
            report("CCODE_MISMATCH", ref, f"SCH={a.ccode}，PCB={b.ccode}", sch + pcb)
        if _different_footprint(a, b):
            report("FOOTPRINT_MISMATCH", ref,
                   f"SCH={a.footprint} ({a.footprint_id})，PCB={b.footprint} ({b.footprint_id})",
                   sch + pcb)
        if (a.add_into_bom, a.dnp) != (b.add_into_bom, b.dnp):
            report("DNP_MISMATCH", ref,
                   f"Add into BOM / DNP：SCH={a.add_into_bom}/{a.dnp}，PCB={b.add_into_bom}/{b.dnp}",
                   sch + pcb)

    counts = Counter(issue["severity"] for issue in issues)
    return {
        "summary": {
            "pages": len(project.pages), "boards": len(project.boards),
            "sch": _statistics(project.sch), "pcb": _statistics(project.pcb),
            "layers": dict(Counter(p.source.layer for ps in project.pcb.values() for p in ps)),
            "nets": project.nets, "pad_nets": project.pad_nets,
            "standalone_pads": project.standalone_pads, "excluded": dict(project.excluded),
            "probe_pads": len(project.probe_pads),
            "errors": counts["ERROR"], "warnings": counts["WARN"],
        },
        "issues": issues,
    }
