"""以实装焊盘网络验证声明的电路约束。缺失参数或不确定脚义单列为覆盖缺口。"""

import math
import re
import unicodedata
from collections import defaultdict

from . import guard, interlock
from .connectors import POSITIVE, Roles, finding
from .power import ConductiveGraph


def resistance(value):
    token = "".join(unicodedata.normalize("NFKC", str(value)).split())
    token = re.sub(r"(?:Ω|ohms?|欧姆?)$", "", token, flags=re.I)
    token = re.sub(r"(?<=[mkKM])[Rr]$", "", token)
    match = re.fullmatch(r"(\d+(?:\.\d+)?|\.\d+)([RrKkMm]?)(\d*)", token)
    if not match:
        return None
    number, unit, frac = match.groups()
    if frac and "." in number:
        return None
    multiplier = {"m": .001, "k": 1000, "K": 1000, "M": 1e6}.get(unit, 1)
    result = float(number + ("."+frac if frac else "")) * multiplier
    return result if math.isfinite(result) else None


class Circuit:
    def __init__(self, project, pcb, sch, rules, issues, power):
        self.project, self.pcb, self.sch = project, pcb, sch
        self.roles, self.issues = Roles(rules), issues
        self.gaps, self.bench = [], []
        self.pads = defaultdict(list)
        for p in pcb.physical.values():
            if p["ref"]:
                self.pads[p["ref"]].append(p)
        self.fitted = {ref for ref, parts in project.pcb.items() if len(parts) == 1 and not parts[0].dnp}
        self.fitted.difference_update(power["unknown"])
        edges = {ref: [p["net"] for p in self.pads[ref]] for ref in power["zero_ohm_refs"]
                 if len(self.pads[ref]) == 2}
        self.graph = ConductiveGraph(edges, self.fitted)

    def report(self, rule, refs, detail, hint, *, extra_locations=(), **evidence):
        pads = [p for ref in dict.fromkeys(refs) for p in self.pads[ref]]
        pads.extend(extra_locations)
        self.issues.append(finding(rule, detail, refs, pads, hint, **evidence))

    def net(self, ref, pin):
        nets = {p["net"] for p in self.pcb.pins.get(f"{ref}.{pin}", [])}
        if len(nets) == 1:
            return nets.pop()
        self.gaps.append(f"{ref}.{pin} 无法确定实际网络")
        return None

    def nets(self, ref):
        return {p["net"] for p in self.pads[ref]}

    def spans(self, ref, a, b):
        return ref in self.fitted and a != b and self.nets(ref) == {a, b}

    def ohms(self, ref):
        props = self.project.attrs(self.project.pcb[ref][0])
        return resistance(props.get("Value", props.get("Resistance", "")))

    def voltage(self, net):
        if self.roles.describe(net)["role"] == "GROUND":
            return 0
        return self.roles.volts.get(net)

    def polarity(self, row):
        ref = row["ref"]
        if ref not in self.fitted:
            self.gaps.append(f"{ref} 未实装，无法核对极性")
            return
        a, k = row.get("anode_pin", row.get("positive_pin")), row.get("cathode_pin", row.get("negative_pin"))
        nums = {p["pin"] for p in self.pads[ref]}
        # 两端器件只要显式指定一端，另一端也随之确定，优先于库符号名。
        explicit = a is not None or k is not None
        for side, labels in enumerate(({"A", "ANODE", "+", "P"}, {"K", "C", "CATHODE", "-", "N"})):
            if explicit and len(nums) == 2:
                break
            matches = {num for num in nums if num.upper() in labels or any(
                str(p["name"]).strip().upper() in labels for p in self.sch.pins.get(f"{ref}.{num}", []))}
            if len(matches) == 1:
                if side == 0 and a is None:
                    a = matches.pop()
                if side == 1 and k is None:
                    k = matches.pop()
        if len(nums) == 2:
            if a in nums and not k:
                k = next(iter(nums-{a}))
            if k in nums and not a:
                a = next(iter(nums-{k}))
        if a not in nums or k not in nums or a == k:
            self.gaps.append(f"{ref} 极性脚未知，请声明 anode_pin/cathode_pin")
            return
        expected_a = row.get("anode_net", row.get("positive_net"))
        expected_k = row.get("cathode_net", row.get("negative_net"))
        actual_a, actual_k = self.net(ref, a), self.net(ref, k)
        va, vk = self.voltage(actual_a or ""), self.voltage(actual_k or "")
        swapped = expected_a != expected_k and (actual_a, actual_k) == (expected_k, expected_a)
        invalid = row.get("bias_mode") == "reverse_bias" and None not in (va, vk) and vk <= va
        if swapped or invalid:
            if any(i["rule_id"] == "POLARITY_REVERSED" and ref in i["designators"] for i in self.issues):
                return
            self.report("POLARITY_REVERSED", [ref], "正负端接反或未满足反向偏置",
                        f"核对 {ref}.{a} → {expected_a}、{ref}.{k} → {expected_k} 及偏置电位",
                        anode_pin=a, cathode_pin=k, actual_anode_net=actual_a, actual_cathode_net=actual_k,
                        expected_anode_net=expected_a, expected_cathode_net=expected_k, anode_v=va, cathode_v=vk)
        elif (actual_a, actual_k) != (expected_a, expected_k):
            self.gaps.append(f"{ref} 实际接线与期望不符，不能判定为极性互换")

    def led(self, row):
        ref, resistor = row["ref"], row["resistor"]
        anode, supply = row["anode_net"], row.get("supply_net")
        self.polarity(row)
        reason = f"led_overcurrent {ref}/{resistor}"
        if not self.spans(ref, anode, row["cathode_net"]) or resistor not in self.fitted:
            self.gaps.append(reason+" 未实装或 LED 接线不符")
            return
        nets = self.nets(resistor)
        if len(nets) != 2 or anode not in nets:
            self.gaps.append(reason+" 限流电阻未串接到阳极")
            return
        driver = next(iter(nets-{anode}))
        driven = False
        for pad in self.pcb.nets.get(driver, []):
            chip = pad["ref"]
            if (chip not in self.fitted or not re.match(r"^(U|IC|MCU)\w", chip, re.I)
                    or supply not in self.nets(chip)):
                continue
            for symbol in self.sch.pins.get(f"{chip}.{pad['pin']}", []):
                kind = str(symbol["type"]).lower()
                if kind not in {"input", "in", "输入"} and (
                        kind in {"output", "out", "输出"} or
                        re.search(r"(?:^|_)OUT(?:PUT)?(?:\d|_|$)", driver, re.I) or
                        re.match(r"^(?:OUT|Q|Y)\d*$", str(symbol["name"]), re.I)):
                    driven = True
        if not driver or driver == row["cathode_net"] or (driver != supply and not (
                driven and self.roles.describe(driver)["role"] == "SIGNAL")):
            self.gaps.append(reason+" 无法确认供电轨或同轨供电的驱动输出")
            return
        r = self.ohms(resistor)
        vs, vf, limit = row.get("supply_v", self.voltage(supply or "")), row.get("vf_v"), row["max_current_a"]
        if None in (r, vs, vf):
            self.gaps.append(reason+" 缺少有效 Value、供电电压或 vf_v")
            return
        current = max(0, vs-vf)/r if r else None
        minimum = max(0, vs-vf)/limit
        if not math.isfinite(minimum) or current is not None and not math.isfinite(current):
            self.gaps.append(reason+" 计算结果超出有限数范围")
            return
        if r == 0 or current > limit and not math.isclose(current, limit, rel_tol=1e-12):
            self.report("LED_OVERCURRENT", [ref, resistor], "限流电阻为零或最大正向电流超限",
                        f"将 {resistor} 改为 ≥{max(1, math.ceil(minimum - 1e-12))} Ω，并校核余量",
                        supply_v=vs, vf_v=vf, resistance_ohm=r, calculated_current_a=current,
                        max_current_a=limit, min_required_ohm=minimum, driver_net=driver)

    def reachable(self, net):
        seen, stack = {net}, [net]
        while stack:
            for _, peer in self.graph.adj.get(stack.pop(), ()):
                if peer not in seen:
                    stack.append(peer)
                    seen.add(peer)
        return seen

    def level(self, net):
        role = self.roles.describe(net)["role"]
        return "high" if role in POSITIVE else "low" if role == "GROUND" else None

    def enable(self, row):
        ref, pin = row["ref"], row["pin"]
        if ref not in self.fitted:
            self.gaps.append(f"{ref} 未实装，跳过使能检查")
            return
        net = self.net(ref, pin)
        if net is None:
            return
        internal = row.get("internal_pull", "none")
        aliases = self.reachable(net) if net else set()
        direct = {self.level(n) for n in aliases} - {None}
        pulls, targets, drivers, unresolved = {}, {}, {}, set()
        for alias in sorted(aliases):
            for pad in self.pcb.nets[alias]:
                other = pad["ref"]
                if other not in self.fitted or (other == ref and pad["pin"] == pin):
                    continue
                peers = self.nets(other) - aliases
                if re.match(r"^(R|JP)(?:\d|_)", other, re.I) and len(peers) == 1:
                    target = peers.pop()
                    if self.ohms(other) is None:
                        unresolved.add(other)
                        continue
                    levels = {self.level(n) for n in self.reachable(target)} - {None}
                    if len(levels) == 1:
                        pulls[other] = levels.pop()
                        targets[other] = target
                        if "pull_allowed_nets" in row and target not in row["pull_allowed_nets"]:
                            self.gaps.append(f"{other} 上下拉网络 {target} 未获许可")
                elif re.match(r"^(U|IC|MCU)\w", other, re.I):
                    key = f"{other}.{pad['pin']}"
                    symbols = self.sch.pins.get(key, [])
                    if symbols and all(str(p["type"]).lower() in {"input", "in", "输入"} for p in symbols):
                        continue
                    states = {p.get("default_state") for p in symbols}
                    if len(states) == 1 and None not in states:
                        drivers[key] = states.pop()
                    else:
                        unresolved.add(key)
        if direct and "allow_direct_tie_nets" in row and not aliases.intersection(row["allow_direct_tie_nets"]):
            self.gaps.append(f"{ref}.{pin} 直连网络未获许可")
        if internal in ("up", "down"):
            pulls["internal"] = "high" if internal == "up" else "low"
        levels = direct or set(drivers.values()) or set(pulls.values())
        if not direct and unresolved:
            self.gaps.append(f"{ref}.{pin} 驱动默认态或阻值未知 {sorted(unresolved)}")
            return
        if not levels:
            unknown = internal == "unknown"
            if unknown:
                self.gaps.append(f"{ref}.{pin} 内部上下拉未知")
            self.report("EN_FLOATING", [ref], "使能脚无已知驱动或偏置", "按安全默认态设置上下拉",
                        pin=pin, enable_net=net, internal_pull=internal, warn=unknown)
        elif len(levels) > 1:
            self.gaps.append(f"{ref}.{pin} 上下拉冲突，默认态未知")
        else:
            level = levels.pop()
            actual = "on" if level == row["active"] else "off"
            if actual != row["safe_default"]:
                hint = "下拉到 GND" if level == "high" else "上拉到允许的逻辑电源"
                refs = [ref]+[r for r in pulls if r != "internal"]+[k.split(".")[0] for k in drivers]
                self.report("EN_DEFAULT_STATE_UNSAFE", refs,
                            "使能默认态与要求矛盾", f"核对直连与驱动状态，将 {ref}.{pin} {hint}", pin=pin,
                            enable_net=net, level=level, default=actual, safe_default=row["safe_default"],
                            active=row["active"], pulls=pulls, pull_targets=targets, drivers=drivers,
                            direct=sorted(aliases) if direct else [])

    def afe(self, afe):
        if "photodiode" in afe:
            self.polarity(afe["photodiode"])
        missing_clamps = defaultdict(list)
        for row in afe.get("clamps", []):
            ref = row["ref"]
            if "anode_net" not in row:
                self.gaps.append(f"afe.clamps {ref} 缺少 anode_net")
            elif not self.spans(ref, row["anode_net"], row["cathode_net"]):
                missing_clamps[tuple(sorted((row["anode_net"], row["cathode_net"])))].append(ref)
            else:
                self.polarity(row)
        for pair, refs in missing_clamps.items():
            self.report("AFE_CLAMP_MISSING", refs, "钳位器件缺装或跨接网络不符",
                        f"在 {pair[0]} 与 {pair[1]} 之间恢复 {', '.join(refs)} 的装配和连接",
                        expected_nets=pair, missing=refs, dnp=[r for r in refs if r not in self.fitted],
                        actual_nets={r: sorted(self.nets(r)) for r in refs})
        if "tia" in afe:
            row = afe["tia"]
            op, fb = row["opamp"], row["feedback"]
            a, b = row.get("output_net", fb.get("from_net")), row.get("inverting_net", fb.get("to_net"))
            if not a or not b:
                self.gaps.append(f"afe.tia {op} 缺少反馈网络")
            else:
                refs = [fb[key] for key in ("resistor", "capacitor") if key in fb]
                missing = [r for r in refs if not self.spans(r, a, b)]
                if op not in self.fitted or not {a, b} <= self.nets(op):
                    missing.append(op)
                if missing or (fb.get("from_net", a), fb.get("to_net", b)) != (a, b):
                    self.report("AFE_TIA_FEEDBACK_MISSING", [op]+refs, "跨阻反馈支路不完整",
                                f"核对 {op} 的输出和反相端，将 {', '.join(refs)} 实装在 {a} 和 {b} 之间",
                                missing=missing, expected=[a, b],
                                actual={r: sorted(self.nets(r)) for r in [op]+refs})
        if "guard_ring" in afe:
            row = afe["guard_ring"]
            ref, net = row["driver_ref"], row["net"]
            if "protected_net" not in row:
                self.gaps.append(f"afe.guard_ring {ref} 缺少保护节点")
            else:
                pads = self.pcb.nets[row["protected_net"]]
                layer = row.get("copper_layer", "TOP")
                actual = self.net(ref, row["driver_pin"])
                expected = row.get("driver_output_net", net)
                bad_copper, evidence = guard.inspect(self.project, layer, net, pads)
                if bad_copper or ref not in self.fitted or actual != expected:
                    self.report("AFE_GUARD_RING_WRONG_NET", [ref], "保护环驱动或铜层网络不符",
                                f"将 {ref}.{row['driver_pin']} 接回 {expected}，核对 {layer} 层环铜归属 {net}",
                                extra_locations=evidence, expected_net=net,
                                driver_pin=row["driver_pin"], driver_output_net=expected,
                                actual_driver_net=actual, copper_layer=layer, copper=evidence,
                                protected_net=row["protected_net"], protected_pads=pads)
        if "rc_filter" in afe:
            self.rc(afe["rc_filter"])

    def rc(self, row):
        if not {"input_net", "output_net"} <= row.keys():
            self.gaps.append("afe.rc_filter 缺少输入或输出")
            return
        series, shunts, missing, bypassed = {}, set(), [], []
        refs = []
        for element in row["elements"]:
            ref, a, b = (element[key] for key in ("ref", "from_net", "to_net"))
            refs.append(ref)
            if not self.spans(ref, a, b):
                missing.append(dict(ref=ref, nodes=[a, b], actual=sorted(self.nets(ref))))
                continue
            if element["kind"] == "shunt_c":
                roles = [self.roles.describe(n)["role"] for n in (a, b)]
                if roles[1] in {"GROUND", "REFERENCE"}:
                    shunts.add(a)
                elif roles[0] in {"GROUND", "REFERENCE"}:
                    shunts.add(b)
                else:
                    missing.append(dict(ref=ref, nodes=[a, b]))
            else:
                value = self.ohms(ref)
                if value is None:
                    self.gaps.append(f"afe.rc_filter {ref} 阻值未知")
                    return
                if a in series:
                    self.gaps.append(f"afe.rc_filter {a} 存在并行路径")
                    return
                short = self.graph.path(a, b)
                if not value or short:
                    bypassed.append(dict(ref=ref, nodes=[a, b], witness_path=short))
                series[a] = b, bool(value and not short)
        node, end, visited, count = row["input_net"], row["output_net"], set(), 0
        while node != end and node in series and node not in visited:
            visited.add(node)
            node, active = series[node]
            if active and self.reachable(node).intersection(shunts):
                count += 1
        if node != end:
            count = 0
        if count != row["stages"]:
            self.report("AFE_RC_STAGE_COUNT", refs, "有效 RC 级数与声明不符",
                        "恢复串联非零电阻与对应节点的对地电容", expected_stages=row["stages"],
                        actual_stages=count, missing=missing, bypassed=bypassed, last_node=node,
                        shunt_nodes=sorted(shunts))

    def gate_nodes(self, start, controlled, inputs):
        # 只穿过信号路径中的实装逻辑器件与串联电阻，不能经共享电源/地绕回。
        contacts = defaultdict(set)
        for item in inputs:
            if len(item["pins"]) == 2 and item["ref"] in self.fitted:
                a, b = (self.net(item["ref"], p) for p in item["pins"])
                contacts[a].add(b)
                contacts[b].add(a)
        nodes, stack = {start}, [start]
        while stack:
            node = stack.pop()
            peers = set(contacts[node])
            for pad in self.pcb.nets.get(node, []):
                ref = pad["ref"]
                if ref == controlled or ref not in self.fitted or not re.match(r"^(?:U|IC|Q|R|JP|SW|K|S|D)\w", ref, re.I):
                    continue
                peers.update(self.nets(ref))
            for peer in peers - nodes:
                if peer and self.roles.describe(peer)["role"] == "SIGNAL":
                    nodes.add(peer)
                    stack.append(peer)
        return nodes

    def lock(self, row):
        ref, pin, enable = row["controlled_ref"], row["enable_pin"], row["enable_net"]
        actual = self.net(ref, pin)
        refs, faults, path = [ref], [], []
        forbidden_tie = None
        if ref not in self.fitted or actual != enable:
            faults.append(f"{ref}.{pin} 未实装或未接到 {enable}")
        for forbidden in row.get("forbid_enable_tie", []):
            path = self.graph.path(actual, forbidden)
            if path:
                forbidden_tie = forbidden
                refs.extend(path[1::2])
                faults.append(f"使能脚直通 {forbidden}")
                break
        nodes = self.gate_nodes(enable, ref, row.get("required_inputs", []))
        inputs = {}
        for item in row.get("required_inputs", []):
            owner = item["ref"]
            refs.append(owner)
            nets = [self.net(owner, num) for num in item["pins"]]
            inputs[item["id"]] = nets
            if owner not in self.fitted or not all(nets) or not nodes.intersection(nets):
                faults.append(f"{owner} 未接入门控链")
            if len(nets) == 2 and all(nets):
                bypass = self.graph.path(*nets)
                if bypass:
                    path = bypass
                    refs.extend(path[1::2])
                    faults.append(f"{owner} 接点被短接")
        for prefix, terminal in (("pull", "supply"), ("contact", "return")):
            owner = row.get(prefix+"_ref")
            if not owner:
                continue
            refs.append(owner)
            target = row[f"{prefix}_{terminal}_net"]
            if (owner not in self.fitted or self.net(owner, row[prefix+"_pin_enable"]) != enable
                    or self.net(owner, row[f"{prefix}_pin_{terminal}"]) != target):
                faults.append(f"{owner} 未实装或接线错误")
            if prefix == "pull" and owner in self.fitted:
                value = self.ohms(owner)
                if value == 0 or self.level(target) == row["enable_active"]:
                    faults.append(f"{owner} 未提供安全默认偏置")
                elif value is None or value != row.get("pull_value_ohm", value):
                    self.gaps.append(f"{owner} 联锁偏置阻值未核实")
            if prefix == "contact":
                bypass = self.graph.path(enable, target)
                if bypass:
                    path = bypass
                    refs.extend(path[1::2])
                    faults.append(f"{owner} 干接点被短接")
        if "readback_pin" in row:
            owner, number = row["readback_pin"].split(".")
            refs.append(owner)
            if owner not in self.fitted or self.net(owner, number) != row["readback_net"]:
                self.gaps.append(f"{owner} 联锁回读网络不符")
        if "clamp_ref" in row:
            owner = row["clamp_ref"]
            refs.append(owner)
            if owner not in self.fitted or enable not in self.nets(owner):
                self.gaps.append(f"{owner} 联锁钳位未核实")
        example = interlock.counterexample(row)
        if faults or example is not None:
            self.report("INTERLOCK_BYPASSED", refs, "联锁结构旁路或非授权状态仍允许开启",
                        f"将 {ref}.{pin} 接回 {enable} 并加入必要门控，确保故障、断线和复位时禁止开启",
                        id=row["id"], forbidden_tie=forbidden_tie,
                        enable_pin=pin, enable_net=enable, actual_enable_net=actual,
                        counterexample=example, faults=faults, witness_path=path, inputs=inputs)
        self.bench.append(dict(id=row["id"], ref=ref, pin=pin, net=actual, expected=enable,
                               inputs=inputs, readback=row.get("readback_pin")))


def analyze(project, pcb, sch, rules, issues, power):
    counts = {key: len(rules.get(key, [])) for key in
              ("polarity", "led_overcurrent", "enable_pins", "afe", "interlocks")}
    start = len(issues)
    circuit = Circuit(project, pcb, sch, rules, issues, power)
    for key, method in (("polarity", circuit.polarity), ("led_overcurrent", circuit.led),
                        ("enable_pins", circuit.enable), ("interlocks", circuit.lock)):
        for row in rules.get(key, []):
            method(row)
    circuit.afe(rules.get("afe", {}))
    if circuit.bench:
        circuit.report("INTERLOCK_DYNAMIC_UNVERIFIED", [r["ref"] for r in circuit.bench],
                       "静态拓扑无法证明上电毛刺、开关抖动、关断延时与边沿质量，须在实板示波器复测",
                       "在实板同步测量门控输入、使能脚与输出，记录断线和复位响应",
                       warn=True, measurements=circuit.bench)
    return dict(configured=any(counts.values()), findings=len(issues)-start, **counts), circuit.gaps, circuit.bench
