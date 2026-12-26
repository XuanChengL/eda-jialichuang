"""分级装配模拟。只输出规则中的电气参数，缺失项必须人工确认。"""

from __future__ import annotations

import re
from collections import defaultdict, deque
from graphlib import TopologicalSorter

from .power import ConductiveGraph, issue

PENDING = "待人工确认"


def cycles(graph):
    """非递归 Tarjan，输出含自环的强连通分量。"""
    low, index, stack, active = {}, {}, [], set()

    def enter(node):
        low[node] = index[node] = len(index)
        active.add(node)
        stack.append(node)
        return node, iter(sorted(graph.get(node, ())))

    for node in sorted(graph):
        if node in index:
            continue
        frames = [enter(node)]
        while frames:
            v, edges = frames[-1]
            w = next(edges, None)
            if w is not None:
                if w not in index:
                    frames.append(enter(w))
                elif w in active:
                    low[v] = min(low[v], index[w])
                continue
            frames.pop()
            if frames:
                parent = frames[-1][0]
                low[parent] = min(low[parent], low[v])
            if low[v] == index[v]:
                group = []
                while True:
                    w = stack.pop()
                    group.append(w)
                    active.remove(w)
                    if w == v:
                        break
                if len(group) > 1 or v in graph.get(v, ()):
                    yield sorted(group)


def order(graph):
    sorter = TopologicalSorter(graph)
    sorter.prepare()
    while sorter.is_active():
        ready = sorted(sorter.get_ready())
        yield from ready
        sorter.done(*ready)


class PowerDependencyGraph:
    def __init__(self, power):
        self.power = power
        self.parents = defaultdict(set)
        self.sources = {row["net"] for row in power.sources}
        self.edges = []
        for row in power.rules.get("converters", []):
            self.edges.append((row["input"], row["output"], row["ref"]))
        for row in power.rules.get("links", []):
            if row.get("role") == "ground_tie":
                continue
            self.edges.append((row["from"], row["to"], row["ref"]))
        for start, end, ref in self.edges:
            self.parents[end].add(start)
            self.parents.setdefault(start, set())
        if not self.sources:
            self.sources = {n for n, deps in self.parents.items() if not deps}

    def reachable(self, fitted):
        # 已闭合的导通边可双向传播，转换器仅允许输入到输出。
        graph = ConductiveGraph(self.power.links, fitted)
        for row in self.power.rules.get("converters", []):
            if row["ref"] in fitted:
                graph.adj[row["input"]].append((row["ref"], row["output"]))
        reached = set(self.sources)
        queue = deque(sorted(reached))
        while queue:
            for _, other in graph.adj.get(queue.popleft(), []):
                if other not in reached:
                    reached.add(other)
                    queue.append(other)
        return reached

    def automatic(self):
        rank = {net: i for i, net in enumerate(order(self.parents))}
        staged = [(a, b, ref) for a, b, ref in self.edges
                  if ref in self.power.links and ref in self.power.fitted]
        plan = [dict(id="auto-1", require=sorted(self.sources))]
        fitted = self.power.fitted - {ref for _, _, ref in staged}
        while staged:
            available = self.reachable(fitted)
            ready = sorted((rank[b], ref, a) for a, b, ref in staged if a in available)
            if not ready:
                self.power.gaps.append("部分隔离边无法从声明的输入源到达")
                return []
            _, ref, net = ready[0]
            fitted.add(ref)
            staged = [edge for edge in staged if edge[2] != ref]
            plan.append(dict(id=f"auto-{len(plan)+1}", after=[plan[-1]["id"]],
                             fit=[ref], require=[net]))
        return plan


def select_point(power, net):
    explicit = [row for row in power.rules.get("testpoints", []) if row["net"] == net]
    choices = []
    for pad in power.pcb.nets.get(net, []):
        ref, pin = pad["ref"], pad["pin"]
        if pad["x_mm"] is None or pad["layer"] == "UNKNOWN":
            continue
        if any(row["ref"] == ref and str(row.get("pin", pin)) == pin for row in explicit):
            priority = 0
        elif explicit:
            continue
        elif not pad["accessible"]:
            continue
        elif ref.upper().startswith("TP") and f"{ref}.{pin}" in power.pcb.matched:
            priority = 1
        elif ref in power.project.probe_pads:
            priority = 2
        elif re.match(r"^(J|P|CN)(\d|_)", ref, re.I):
            priority = 3
        else:
            priority = 4
        choices.append((priority, ref, pin, pad["pad_id"], pad))
    if not choices:
        return dict(net=net, manual_confirm_required=True, source=PENDING)
    rank, _, _, _, pad = min(choices, key=lambda item: item[:4])
    return dict(pad, manual_confirm_required=rank == 4,
                source=["rules", "TP", "probe_pad", "connector", "pad"][rank])


def _expected(rules, net):
    values = {}
    for row in rules.get("sources", []) + rules.get("rails", []):
        if row["net"] == net:
            values.update(row)
    return {key: values.get(key, PENDING) for key in ("voltage_v", "tolerance_v", "current_limit_a")}


def derive(power, findings):
    deps = PowerDependencyGraph(power)
    explicit = {row["id"]: row for row in power.rules.get("sequence", [])}
    after = {key: row.get("after", []) for key, row in explicit.items()}
    blocked = False
    for name, graph in (("power", deps.parents), ("sequence", after)):
        for group in cycles(graph):
            blocked = True
            refs = [r for a, b, r in deps.edges if a in group and b in group] if name == "power" else []
            findings.append(issue("DEPENDENCY_CYCLE", "分级依赖存在环，阻断自动推导", refs,
                                  group if name == "power" else [], graph=name, cycle=group))
    if blocked or power.unknown or any(i["severity"] == "ERROR" for i in findings):
        power.blocked = True
        return []
    if not explicit and not deps.sources:
        return []
    if not explicit and not power.sources:
        power.gaps.append("供电输入由依赖图根节点推断，待人工确认")
    plan = [explicit[k] for k in order(after)] if explicit else deps.automatic()
    if explicit and not power.sources:
        # 无 sources 时可把首阶段明确要求的外部输入作为起点，但不能反推其他输入。
        deps.sources.update(plan[0].get("require", []))
        power.gaps.append("未声明输入源，分级输入条件待人工确认")
    deferred = {ref for row in plan for ref in row.get("fit", [])}
    fitted = power.fitted - deferred
    previous, result = set(), []
    for idx, row in enumerate(plan):
        fit = row.get("fit", [])
        before = deps.reachable(fitted)
        missing = set(row.get("require", [])) - before
        if missing:
            power.gaps.append(f"{row['id']} 缺少可确认的前置网络 {sorted(missing)}")
            return []
        fitted.update(fit)
        conflicts = list(power.conflicts(fitted, final=idx == len(plan)-1))
        for conflict in conflicts:
            conflict["evidence"]["stage"] = row["id"]
            if not any((c["rule_id"], c["designators"], c["nets"]) ==
                       (conflict["rule_id"], conflict["designators"], conflict["nets"]) for c in findings):
                findings.append(conflict)
        if any(c["severity"] == "ERROR" for c in conflicts):
            power.blocked = True
            return []
        reached = deps.reachable(fitted)
        new = sorted(reached - previous)
        targets = list(dict.fromkeys(row.get("verify", []) + new))
        probes = [select_point(power, net) for net in targets]
        for probe in probes:
            if probe["manual_confirm_required"]:
                power.gaps.append(f"{row['id']} {probe['net']} 测点需人工确认")
        result.append(dict(
            id=row["id"], depends_on=sorted(row.get("after", [])), fit=fit,
            do_not_fit=sorted((deferred | set(power.links)) - fitted),
            input_conditions=row.get("require", []), target_rails=targets, testpoints=probes,
            expected_values={net: _expected(power.rules, net) for net in targets},
            measured_placeholder={net: None for net in targets},
            pass_criteria="按已确认的板级限值逐项核验，缺项待人工确认", stop_on_fail=True,
            evidence=dict(source="sequence" if explicit else "topology", newly_reachable=new,
                          verify=row.get("verify", []))))
        previous = reached
    for rail in power.rules.get("rails", []):
        if rail["net"] not in previous:
            power.gaps.append(f"{rail['net']} 未确认从输入源可达")
    return result
