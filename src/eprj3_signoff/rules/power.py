"""实装低阻边、最短证据路径和供电冲突。"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import defaultdict, deque
from itertools import combinations

from .schema import RESERVED

_ZERO = re.compile(r"0+(?:\.0+)?(?:r0*|ω|ohms?|欧姆?)?")
_EXCLUDE = re.compile(r"磁珠|珠|电感|采样|检流|分流|保险|熔断|bead|inductor|shunt|sense|fuse|current.?sampl|capacitor|电容")
_VOLTAGE = re.compile(r"(?<!\d)([+-]?\d+(?:\.\d+)?)V(\d*)(?![A-Z0-9])", re.I)
_UNKNOWN = {"DNP_MISMATCH", "BOM_DNP_CONFLICT", "BOM_DNP_UNKNOWN", "BOM_DNP_LEAK",
            "DUPLICATE_PCB_COMPONENT"}


def is_zero_ohm(part, attrs, terminal_count):
    if terminal_count != 2 or re.match(r"^(FB|L|F)(?:\d|_|$)", part.designator, re.I):
        return False
    description = " ".join(str(attrs.get(k, "")) for k in
                           ("Name", "Type", "Category", "Description", "LCSC Part Name", "_tags"))
    description = f"{description} {part.device} {part.model} {part.footprint}".casefold()
    if (_EXCLUDE.search(description)
            or any(str(attrs.get(k, "")).upper() in {"FB", "F", "L"} for k in ("Type", "Name"))):
        return False
    value = str(attrs.get("Value", attrs.get("Resistance", "")))
    token = "".join(unicodedata.normalize("NFKC", value).casefold().split())
    resistor = (re.search(r"电阻|resistor|\bres\b|r[_-]?\d{4}", description)
                or re.match(r"^(?:R|JP)(?:\d|_)", part.designator, re.I))
    return bool(resistor and _ZERO.fullmatch(token))


def _voltage(net):
    match = _VOLTAGE.search(net)
    if match:
        number, fraction = match.groups()
        if not fraction or "." not in number:
            return float(number + ("." + fraction if fraction else ""))
    return None


class ConductiveGraph:
    def __init__(self, links, fitted):
        self.adj = defaultdict(list)
        for ref, (a, b) in sorted(links.items()):
            if ref in fitted and a and b:
                self.adj[a].append((ref, b))
                self.adj[b].append((ref, a))

    def path(self, a, b):
        # 交替返回网络与位号，保留直接同网（路径长度 0）的证据。
        queue, prev = deque([a]), {a: None}
        while queue:
            node = queue.popleft()
            if node == b:
                path = [node]
                while prev[node] is not None:
                    node, ref = prev[node]
                    path.extend((ref, node))
                return path[::-1]
            for ref, other in self.adj.get(node, ()):
                if other not in prev:
                    prev[other] = node, ref
                    queue.append(other)
        return []


def issue(rule, detail, refs=(), nets=(), path=None, warn=False, inferred=False, **evidence):
    if path is not None:
        evidence["witness_path"] = path
    refs = list(dict.fromkeys(refs))
    return dict(rule_id="POWER_" + rule, detail=detail, designators=refs,
                designator=", ".join(refs), nets=list(dict.fromkeys(nets)),
                severity="WARN" if warn else "ERROR",
                confidence="INFERRED" if inferred else "CONFIRMED",
                locations=[], evidence=evidence, fix_target=refs,
                fix_hint="核对装配变体、选通关系与供电约束，在排除冲突前停止上电")


class Power:
    def __init__(self, project, pcb, rules, existing):
        self.project, self.pcb, self.rules = project, pcb, rules
        self.pads = defaultdict(list)
        for pad in pcb.physical.values():
            if pad["ref"]:
                self.pads[pad["ref"]].append(pad)
        self.auto, self.links = set(), {}
        self.fitted = {ref for ref, parts in project.pcb.items() if not parts[0].dnp}
        self.gaps = [f"{s} 仅校验配置，未执行专项判据" for s in sorted(RESERVED.intersection(rules))]
        self.configured = any(rules.get(k) for k in (
            "sources", "rails", "links", "converters", "mutex", "forbidden_paths",
            "sequence", "grounding"))
        if not self.configured:
            self.gaps.append("未声明供电规则，仅检查候选风险")
        for ref, parts in sorted(project.pcb.items()):
            part = parts[0]
            pads = sorted(self.pads.get(ref, []), key=lambda p: p["pin"])
            nums = {p.num for p in project.pads_for(part) if p.num}
            if len(parts) == 1 and is_zero_ohm(part, project.attrs(part), len(nums)):
                self.auto.add(ref)
                if len(pads) == 2 and len({p["pin"] for p in pads}) == 2:
                    self.links[ref] = tuple(p["net"] for p in pads)
                else:
                    self.gaps.append(f"{ref} 无法确定零欧两端")
        for row in rules.get("links", []):
            self.links[row["ref"]] = row["from"], row["to"]
        critical = set(self.links)
        for row in rules.get("grounding", []):
            if "unique_zero_ohm_bridge" in row:
                critical.add(row["unique_zero_ohm_bridge"])
        for group in rules.get("mutex", []):
            critical.update(group["refs"])
        for row in rules.get("converters", []):
            critical.add(row["ref"])
        for row in rules.get("sequence", []):
            critical.update(row.get("fit", []))
        self.unknown = set()
        for finding in existing:
            if finding["rule_id"] in _UNKNOWN:
                self.unknown.update(critical.intersection(finding.get("designators", [])))
        self.fitted -= self.unknown
        self.sources = rules.get("sources", [])
        self.grounds = {n for n in pcb.nets if n.upper() in {"GND", "AGND", "DGND", "ISO_GND"}}
        for row in rules.get("grounding", []):
            self.grounds.update([row["net"], row["reference_net"]])
        for row in rules.get("rails", []):
            if "ground_net" in row:
                self.grounds.add(row["ground_net"])
        self.blocked = False

    def conflicts(self, fitted, *, final=True):
        graph = ConductiveGraph(self.links, fitted)
        for group in self.rules.get("mutex", []):
            refs = group["refs"]
            active = sorted(fitted.intersection(refs))
            nets = sorted({net for r in active for net in self.links.get(r, ()) if net})
            if len(active) > group.get("max_fitted", 1):
                # 优先取两条选通边的非公共端，避免只展示半条路径。
                paths = []
                for a, b in combinations(active, 2):
                    left, right = set(self.links.get(a, ())), set(self.links.get(b, ()))
                    for start in sorted(left - right):
                        for end in sorted(right - left):
                            path = graph.path(start, end)
                            if path:
                                paths.append(path)
                witness = min(paths, key=lambda p: (len(p), p), default=[])
                if not witness and nets:
                    witness = graph.path(nets[0], nets[-1])
                yield issue("MUTEX_VIOLATION", "互斥组实装数超过上限", active, nets,
                            witness, group=group, fitted=active)
            elif (final and len(active) + len(self.unknown.intersection(refs))
                  < group.get("min_fitted", 0)):
                yield issue("SELECTION_MISSING", "选通组实装数低于下限", refs, warn=True,
                            group=group, fitted=active)

        for a, b in combinations(self.sources, 2):
            path = graph.path(a["net"], b["net"])
            if not path:
                continue
            va, vb = a.get("voltage_v"), b.get("voltage_v")
            if a.get("parallel_allowed") and b.get("parallel_allowed"):
                if (va is not None and vb is not None
                        and not math.isclose(va, vb, rel_tol=0, abs_tol=1e-6)):
                    yield issue("SOURCE_COLLISION", "允许并联的电源声明电压不一致，请核实压差风险",
                                path[1::2], path[::2], path, warn=True, inferred=True,
                                sources=[a["id"], b["id"]], voltages=[va, vb])
                continue
            yield issue("SOURCE_COLLISION", "未许可并联的电源存在低阻路径",
                        path[1::2], path[::2], path, sources=[a["id"], b["id"]],
                        voltages=[va, vb],
                        parallel_allowed=[bool(a.get("parallel_allowed")),
                                          bool(b.get("parallel_allowed"))])
        if not self.sources:
            seen = set()
            for center in sorted(graph.adj):
                for (_, a), (_, b) in combinations(graph.adj[center], 2):
                    pair = tuple(sorted((a, b)))
                    if pair in seen or None in (_voltage(a), _voltage(b)) or _voltage(a) == _voltage(b):
                        continue
                    seen.add(pair)
                    path = graph.path(*pair)
                    yield issue("SOURCE_COLLISION", "不同电压标签经零欧汇合，请核实电源定义",
                                path[1::2], path[::2], path, warn=True, inferred=True)
        for net in sorted({r["net"] for r in self.sources + self.rules.get("rails", [])}):
            for ground in sorted(self.grounds):
                path = graph.path(net, ground)
                if path:
                    yield issue("RAIL_GND_SHORT", "电源与地网低阻连通", path[1::2], path[::2], path)
        for row in self.rules.get("forbidden_paths", []):
            path = graph.path(row["from"], row["to"])
            if path:
                reverse = row["mode"] in {"reverse_feed", "battery_backfeed"}
                code = "BATTERY_BACKFEED" if reverse else "VREF_VDDA_SHORT"
                yield issue(code, "声明禁止的低阻路径可达", path[1::2], path[::2], path,
                            forbidden_path=row)


def analyze(project, pcb, rules, issues):
    from .power_sequence import derive

    power = Power(project, pcb, rules, issues)
    findings = list(power.conflicts(power.fitted))
    for ref in sorted(power.unknown):
        findings.append(issue("ASSEMBLY_UNKNOWN", "关键器件装配状态不确定", [ref],
                              warn=True, inferred=True))
        power.gaps.append(f"{ref} 关键器件装配状态不确定")
    stages = derive(power, findings)
    for finding in findings:
        finding["locations"] = [pad for ref in finding["designators"] for pad in power.pads[ref]]
    issues.extend(findings)
    stats = dict(configured=power.configured, zero_ohm_count=len(power.auto), zero_ohm_refs=sorted(power.auto),
                 fitted_links=sorted(power.fitted.intersection(power.links)),
                 unknown=sorted(power.unknown), stages=len(stages), blocked=power.blocked)
    return stats, stages, power.gaps
