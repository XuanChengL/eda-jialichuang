"""比较两个来源可独立判定的逻辑引脚。"""


def compare(pcb, sch, issues):
    gaps = pcb.gaps + sch.gaps
    if not pcb.pins or not sch.pins:
        gaps.append("缺少可互校的 SCH 引脚或 PCB 焊盘")
    matched = total = nc = unresolved = mismatches = 0
    for key in sorted(pcb.pins.keys() | sch.pins.keys()):
        pads, pins = pcb.pins.get(key, []), sch.pins.get(key, [])
        observed = {p["net"] for p in pads}
        expected = {p["net"] for p in pins}
        connected = bool(observed - {""})
        total += connected
        if len(expected) != 1 or None in expected or len(observed) != 1:
            if None not in expected:
                gaps.append(f"{key} 缺少引脚对应关系或同号焊盘网络冲突")
            unresolved += 1
            continue
        actual, target = next(iter(observed)), next(iter(expected))
        if actual == target:
            matched += connected
            nc += not connected
            pcb.matched.add(key)
            continue
        ref, num = key.rsplit(".", 1)
        mismatches += 1
        issues.append(dict(rule_id="NETLIST_SCH_PCB_MISMATCH", severity="ERROR",
                           confidence="CONFIRMED", designator=ref, designators=[ref], pin=num,
                           nets=[target, actual], locations=pins + pads,
                           detail=f"{key} 原理图 {target!r} 与 PCB {actual!r} 不一致",
                           evidence=dict(expected_sch_net=target, observed_pcb_net=actual),
                           fix_hint="核对符号脚号、封装映射和网络名，再同步 PCB"))
    return dict(connected=total, matched=matched, unconnected_matched=nc,
                mismatches=mismatches, unresolved=unresolved), gaps
