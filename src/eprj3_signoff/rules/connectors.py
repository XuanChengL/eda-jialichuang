"""按实际接触脚比对同封装接口。反插使用封装坐标，不依赖板上朝向。"""

import math
import re
from collections import defaultdict
from itertools import combinations


_PREFIX = re.compile(r"^(?:J|P|CN|X|CON)(?:\d|_)", re.I)
_HEADER = re.compile(r"header|排针|排母|(?:^|[\W_])HDR(?:$|[\W_\d])", re.I)
_KEYED = re.compile(r"USB|JST|(?:^|[\W_])(?:XH|PH|SH)(?:$|[\W_\d])|(?<!un)keyed|shrouded|"
                    r"box.?header|(?<!无)防呆|缺口|牛角|简牛", re.I)
_MECHANICAL = re.compile(r"(?:SHIELD|SHELL|CASE|MH|MOUNT|NPTH)\d*|S[1-4]", re.I)
_KIND = re.compile(r"connector|terminal|接插件|端子|插座", re.I)
_GND = re.compile(r"(?:(?:A|D|P|ISO_?|SYS_?|MCU_?|HV_?)?GND(?:_(?:A|D|P|ISO|SYS|MCU|HV|PWR|ANA|DIG|\d+)|\d*)|VSS[A-Z0-9_]*)")
_SIGNAL = re.compile(r"_(?:FB|SENSE|MON|DET|EN|PG|FAULT|ADC)(?:_|$)|^VREF_IN$")
_POS = re.compile(r"(?:VBUS|VIN|VSYS|VCC|VDD|AVDD|DVDD|V3V3)(?:_[A-Z0-9]+)?")
_BAT = re.compile(r"(?:V_?BAT|BAT\+)(?:_[A-Z0-9]+)?")
_LABEL = re.compile(r"\+?(?:(\d+(?:\.\d+)?)V|V?(\d+)V(\d+))(?:_[A-Z0-9]+)?")
POSITIVE = {"POWER_POSITIVE", "BATTERY"}
ROLES = POSITIVE | {"GROUND", "POWER_NEGATIVE", "REFERENCE", "SIGNAL", "SHIELD", "NC", "UNKNOWN"}


def classify(net):
    name = net.upper()
    if not name:
        return "UNKNOWN", None
    if _SIGNAL.search(name):
        return "SIGNAL", None
    if _GND.fullmatch(name):
        return "GROUND", 0
    if _BAT.fullmatch(name):
        return "BATTERY", None
    if match := _LABEL.fullmatch(name):
        v, whole, fraction = match.groups()
        voltage = float(v or f"{whole}.{fraction}")
        return "POWER_POSITIVE", voltage if math.isfinite(voltage) else None
    if _POS.fullmatch(name):
        return "POWER_POSITIVE", None
    if re.fullmatch(r"VEE|VNEG|-\d+(?:\.\d+)?V", name):
        return "POWER_NEGATIVE", None
    if re.fullmatch(r"VREF(?:_[A-Z0-9]+)?", name):
        return "REFERENCE", None
    if name in {"SHIELD", "SHELL", "CASE"}:
        return "SHIELD", None
    if re.fullmatch(r"NC\d*|N/C", name):
        return "NC", None
    return "SIGNAL", None


class Roles:
    def __init__(self, rules):
        self.declared, self.volts = {}, {}
        for row in rules.get("sources", []) + rules.get("rails", []):
            net = row["net"]
            role = classify(net)[0]
            self.declared[net] = role if role in {"REFERENCE", "BATTERY"} else "POWER_POSITIVE"
            if "voltage_v" in row:
                self.volts[net] = row["voltage_v"]
            if "ground_net" in row:
                self.declared[row["ground_net"]] = "GROUND"
        for row in rules.get("grounding", []):
            for key in ("net", "reference_net"):
                self.declared[row[key]] = "GROUND"
        for row in rules.get("connectors", []):
            for spec in row.get("pins", []):
                if "net" in spec:
                    net = spec["net"]
                    if "role" in spec:
                        self.declared[net] = spec["role"]
                    if "voltage_v" in spec:
                        self.volts[net] = spec["voltage_v"]

    def describe(self, net, spec=None):
        # 声明的期望网不能覆盖已经接错的实际网。
        if not spec or spec.get("net", net) != net or not net:
            spec = {}
        role, voltage = classify(net)
        role = spec.get("role", self.declared.get(net, role))
        declared = "voltage_v" in spec or net in self.volts
        voltage = spec.get("voltage_v", self.volts.get(net, voltage))
        return dict(net=net, role=role, voltage_v=0 if role == "GROUND" else voltage,
                    voltage_source="DECLARED" if declared else "INFERRED" if voltage is not None else None)


def finding(rule, detail, refs, pads, hint, *, warn=False, **evidence):
    refs = list(dict.fromkeys(refs))
    return dict(rule_id=rule, detail=detail, designators=refs, designator=", ".join(refs),
                nets=list(dict.fromkeys(p["net"] for p in pads if p["net"])),
                severity="WARN" if warn else "ERROR", confidence="INFERRED" if warn else "CONFIRMED",
                locations=pads, evidence=evidence, fix_target=refs, fix_hint=hint)


def rotated(pins):
    """要求一一对应、无歧义、互为对偶。原始封装坐标单位 mil。"""
    coords = {k: v["local_mil"] for k, v in pins.items()}
    if any(not all(isinstance(x, (int, float)) and math.isfinite(x) for x in xy)
           for xy in coords.values()):
        return {}
    cx, cy = (sum(axis) / len(coords) for axis in zip(*coords.values()))
    pairs = {}
    for k, (x, y) in coords.items():
        candidates = [q for q, xy in coords.items() if math.dist((2*cx-x, 2*cy-y), xy) <= 1]
        if len(candidates) != 1:
            return {}
        pairs[k] = candidates[0]
    return pairs if all(pairs[v] == k for k, v in pairs.items()) else {}


def _swap(a, b):
    return a["role"] in POSITIVE and b["role"] == "GROUND"


def _compare(a, b, issues):
    ref, pins, row, pads, fp = a
    other, peers, config, locs, other_fp = b
    compatible = any(c.get("compatible") is True or target in (c.get("compatible") or [])
                     for c, target in ((row, other), (config, ref)))
    swaps = []
    for num in sorted(pins.keys() & peers.keys()):
        x, y = pins[num], peers[num]
        if _swap(x, y) or _swap(y, x):
            swaps.append([x, y])
        elif (not compatible and x["role"] in POSITIVE and y["role"] in POSITIVE
              and None not in (x["voltage_v"], y["voltage_v"])
              and not math.isclose(x["voltage_v"], y["voltage_v"], abs_tol=1e-6)):
            issues.append(finding("CONNECTOR_VOLTAGE_CONFLICT", "同脚位电源电压不兼容",
                                  [ref, other], pads[num]+locs[num], "核对电压并区分机械键位",
                                  warn=any(p["voltage_source"] != "DECLARED" for p in (x, y)),
                                  contacts=[x, y]))
    if swaps:
        crossed = len({_swap(x, y) for x, y in swaps}) == 2
        explicit = (row.get("footprint_group") and row.get("footprint_group") == config.get("footprint_group")
                    or row.get("interchangeable") or config.get("interchangeable"))
        locations = [p for x, y in swaps for p in pads[x["pin"]]+locs[y["pin"]]]
        issues.append(finding("CONNECTOR_POWER_GND_SWAP", "混插时电源与地重合",
                              [ref, other], locations, "统一电源脚序或使用不同防呆键位",
                              warn=not (explicit or crossed and fp and fp == other_fp), contacts=swaps))


def analyze(project, pcb, rules, issues, sch=None):
    start, groups, gaps = len(issues), defaultdict(list), []
    configs = {r["ref"]: r for r in rules.get("connectors", [])}
    roles = Roles(rules)
    library = next(lib for _, doc, lib in project.documents if doc.kind == "PCB")
    checked = 0
    for ref, parts in sorted(project.pcb.items()):
        part, row = parts[0], configs.get(ref, {})
        if len(parts) != 1 or part.dnp or part.assembly.casefold() == "probe pad only":
            continue
        desc = " ".join([part.device, part.model, part.footprint, *map(str, project.attrs(part).values())])
        if not row and (re.match(r"^(JP|TP)", ref, re.I) or not (
                _PREFIX.match(ref) or _HEADER.search(desc) or _KIND.search(desc))):
            continue
        specs = {p["pin"]: p for p in row.get("pins", [])}
        pins, pads = {}, {}
        for pad in project.pads_for(part):
            num = pad.num
            if not num.isdecimal():
                continue
            # 有的库给外壳焊脚、非金属化定位孔也分配数字编号。
            body = library["FOOTPRINT", part.footprint_id].rows["PAD", pad.id].body
            names = [body.get(key) for key in ("name", "padType", "holeType")]
            if sch:
                names.extend(p["name"] for p in sch.pins.get(f"{ref}.{num}", []))
            if (body.get("isPlated") is False or specs.get(num, {}).get("role") == "SHIELD"
                    or any(_MECHANICAL.fullmatch(str(name).strip()) for name in names)):
                continue
            locs = pcb.pins.get(f"{ref}.{num}", [])
            nets = {p["net"] for p in locs}
            if len(nets) != 1:
                gaps.append(f"{ref}.{num} 接触脚网络不确定")
                continue
            local = None if num in pins else [pad.center_x, pad.center_y]
            pins[num] = dict(ref=ref, pin=num, local_mil=local or [None, None],
                             **roles.describe(next(iter(nets)), specs.get(num)))
            pads[num] = locs
        if len(pins) < 2:
            continue
        key = row.get("footprint_group") or part.footprint_id or part.footprint.casefold()
        if key:
            groups[key, len(pins)].append((ref, pins, row, pads, part.footprint_id))
        if not row.get("reversible", bool(_HEADER.search(desc) and not _KEYED.search(desc))):
            continue
        pairs = rotated(pins)
        if not pairs:
            gaps.append(f"{ref} 无法确定 180° 对偶脚")
            continue
        checked += 1
        conflicts = [[pins[p], pins[q]] for p, q in pairs.items() if _swap(pins[p], pins[q])]
        if conflicts:
            locations = [pad for pair in conflicts for item in pair for pad in pads[item["pin"]]]
            issues.append(finding("CONNECTOR_REVERSE_SHORT", "反插时电源对地短路", [ref], locations,
                                  "调整对偶脚序或增加机械防反插", warn=not row.get("reversible"),
                                  contacts=conflicts, rotation_deg=180))
    pairs, matched = 0, []
    for (_, count), group in groups.items():
        if len(group) >= 2:
            matched.append(dict(refs=[x[0] for x in group], electrical_pin_count=count))
        for a, b in combinations(group, 2):
            pairs += 1
            _compare(a, b, issues)
    return dict(candidates=sum(map(len, groups.values())), groups=matched, pairs_checked=pairs,
                reverse_checked=checked, findings=len(issues)-start), gaps
