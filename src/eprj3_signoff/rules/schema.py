"""先验证结构，再对选板的物理器件、封装脚和网络做引用检查。"""

from __future__ import annotations

import math
import re

from .yaml_lite import RuleError, load


# 必填、可选。尚未实现判据的段单独校验并进入报告的覆盖缺口。
_FIELDS = {
    "sources": ("id net", "voltage_v parallel_allowed current_limit_a tolerance_v"),
    "rails": ("net", "voltage_v tolerance_v current_a current_limit_a ground_net"),
    "converters": ("ref input output", ""),
    "links": ("ref from to", "role"),
    "mutex": ("refs", "id min_fitted max_fitted"),
    "forbidden_paths": ("from to mode", "id"),
    "grounding": ("net reference_net", "unique_zero_ohm_bridge"),
    "testpoints": ("net ref", "pin"),
    "sequence": ("id", "after fit require verify"),
}
RESERVED = {"stackup", "thermal"}
_SAFETY = {"led_overcurrent", "afe", "connectors", "polarity", "enable_pins", "interlocks"}
_NETS = {"net", "from", "to", "input", "output", "reference_net", "ground_net"}
_REFS = {"ref", "unique_zero_ohm_bridge", "opamp", "resistor", "capacitor", "driver_ref"}
_LISTS = {"refs", "after", "fit", "require", "verify"}
_MODES = {"dc_short", "vref_vdda", "reverse_feed", "battery_backfeed"}


def _string(value, key):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} 应为非空字符串")


def _positive(value, key):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError(f"{key} 应为非负有限数")


def _rows(value, name):
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        raise ValueError(f"{name} 应为对象列表")
    return value


class UnknownField(ValueError):
    def __init__(self, key):
        super().__init__(f"未知顶层字段 {key!r}")
        self.key = key


class SemanticRefError(ValueError):
    def __init__(self, message, token):
        super().__init__(message)
        self.token = str(token)


def _safety(data, check_ref, check_net, check_pin, sch):
    from .connectors import ROLES
    from .interlock import parse, state

    def fields(row, required, optional=""):
        if not isinstance(row, dict):
            raise ValueError("安全规则应为对象")
        missing = set(required.split()) - row.keys()
        extra = row.keys() - set((required+" "+optional).split())
        if missing or extra:
            raise ValueError(f"安全规则缺少字段 {sorted(missing)}，未知字段 {sorted(extra)}")
        for key, value in row.items():
            if key in _REFS or key.endswith("_ref"):
                check_ref(value)
            elif key == "net" or key.endswith("_net"):
                check_net(value)
            elif key.endswith("_nets") or key == "forbid_enable_tie":
                if not isinstance(value, list):
                    raise ValueError(f"{key} 应为网络列表")
                for net in value:
                    check_net(net)
            elif key.endswith(("_v", "_a", "_ohm", "_pf")):
                _positive(value, key)
                if key in {"max_current_a", "pull_value_ohm"} and not value:
                    raise ValueError(f"{key} 应大于 0")
            elif key in {"reversible", "interchangeable", "dynamic_verified", "readback_active_low"}:
                if type(value) is not bool:
                    raise ValueError(f"{key} 应为布尔值")
            elif key in {"id", "footprint_group", "boolean_expr", "readback_gpio_mode", "notes"}:
                _string(value, key)
        return row

    def choice(row, key, options):
        if key in row and row[key] not in options.split():
            raise ValueError(f"{key} 应取 {options} 之一")

    def pin(ref, value):
        if type(value) not in (str, int):
            raise ValueError("引脚应为字符串或整数")
        num = str(value).removeprefix(ref+".")
        if "." in num:
            raise ValueError(f"引脚与位号 {ref} 不符")
        if sch and f"{ref}.{num}" not in sch.pins and not num.isdecimal():
            matches = {p["pin"] for key, pins in sch.pins.items() if key.startswith(ref+".")
                       for p in pins if p["name"] == num}
            if len(matches) == 1:
                num = matches.pop()
        check_pin(ref, num)
        return num

    seen = set()
    for row in _rows(data.get("connectors", []), "connectors"):
        fields(row, "ref", "footprint_group pins reversible compatible interchangeable")
        ref = row["ref"]
        if ref in seen:
            raise ValueError(f"接插件重复 {ref}")
        seen.add(ref)
        compatible = row.get("compatible", False)
        if isinstance(compatible, list):
            for peer in compatible:
                check_ref(peer)
        elif type(compatible) is not bool:
            raise ValueError("compatible 应为布尔值或位号列表")
        numbers = set()
        for spec in _rows(row.get("pins", []), "connectors.pins"):
            fields(spec, "pin", "net role voltage_v")
            num = spec["pin"] = pin(ref, spec["pin"])
            if num in numbers:
                raise ValueError(f"{ref}.{num} 重复")
            numbers.add(num)
            if "role" in spec:
                _string(spec["role"], "role")
                role = spec["role"].upper()
                spec["role"] = {"POWER": "POWER_POSITIVE", "GND": "GROUND"}.get(role, role)
                if spec["role"] not in ROLES:
                    raise ValueError("未知接插件角色")

    terminals = "anode_pin cathode_pin positive_pin negative_pin"

    def terminal_pins(row):
        for key in terminals.split():
            if key in row:
                row[key] = pin(row["ref"], row[key])
        a = row.get("anode_pin", row.get("positive_pin"))
        k = row.get("cathode_pin", row.get("negative_pin"))
        if a is not None and a == k:
            raise ValueError("正负极不可使用同一引脚")

    for row in _rows(data.get("polarity", []), "polarity"):
        fields(row, "ref", "anode_net cathode_net positive_net negative_net "+terminals)
        if not ({"anode_net", "cathode_net"} <= row.keys() or {"positive_net", "negative_net"} <= row.keys()):
            raise ValueError("polarity 需要正负两端网络")
        terminal_pins(row)
    for row in _rows(data.get("led_overcurrent", []), "led_overcurrent"):
        fields(row, "ref resistor anode_net cathode_net max_current_a",
               "supply_net supply_v vf_v "+terminals)
        terminal_pins(row)
    for row in _rows(data.get("enable_pins", []), "enable_pins"):
        fields(row, "ref pin active safe_default", "pull_allowed_nets internal_pull allow_direct_tie_nets")
        row["pin"] = pin(row["ref"], row["pin"])
        choice(row, "active", "high low")
        choice(row, "safe_default", "on off")
        choice(row, "internal_pull", "up down none unknown")

    afe = fields(data.get("afe", {}), "", "tia guard_ring photodiode clamps rc_filter")
    if "photodiode" in afe:
        pd = fields(afe["photodiode"], "ref anode_net cathode_net", "bias_mode "+terminals)
        choice(pd, "bias_mode", "reverse_bias photovoltaic")
        terminal_pins(pd)
    for row in _rows(afe.get("clamps", []), "afe.clamps"):
        fields(row, "ref cathode_net", "anode_net "+terminals)
        terminal_pins(row)
    if "guard_ring" in afe:
        row = fields(afe["guard_ring"], "net driver_ref driver_pin",
                     "protected_net driver_output_net copper_layer")
        row["driver_pin"] = pin(row["driver_ref"], row["driver_pin"])
        choice(row, "copper_layer", "TOP BOTTOM")
    if "tia" in afe:
        row = fields(afe["tia"], "opamp feedback", "inverting_net noninverting_net output_net")
        fields(row["feedback"], "resistor", "capacitor from_net to_net resistance_ohm capacitance_pf")
    if "rc_filter" in afe:
        row = fields(afe["rc_filter"], "stages elements", "input_net output_net")
        if type(row["stages"]) is not int or row["stages"] < 1:
            raise ValueError("stages 应为正整数")
        for element in _rows(row["elements"], "rc_filter.elements"):
            fields(element, "ref kind from_net to_net", "value")
            choice(element, "kind", "series_r shunt_c")
            if "value" in element:
                if isinstance(element["value"], str):
                    _string(element["value"], "value")
                else:
                    _positive(element["value"], "value")

    ids = set()
    for row in _rows(data.get("interlocks", []), "interlocks"):
        fields(row, "id enable_pin enable_net",
               "controlled_ref switch_ref enable_active enable_polarity required_inputs forbid_enable_tie "
               "boolean_expr pull_ref pull_pin_supply pull_supply_net pull_pin_enable pull_value_ohm "
               "contact_ref contact_pin_enable contact_pin_return contact_return_net contact_closed_means "
               "readback_pin readback_net readback_active_low readback_gpio_mode truth_table "
               "dynamic_verified notes clamp_ref")
        if row["id"] in ids:
            raise ValueError("interlocks.id 重复")
        ids.add(row["id"])
        ref = row.get("controlled_ref", row.get("switch_ref"))
        check_ref(ref)
        if row.get("switch_ref", ref) != ref:
            raise ValueError("switch_ref 与 controlled_ref 指向不同器件")
        row["controlled_ref"] = ref
        row["enable_pin"] = pin(ref, row["enable_pin"])
        choice(row, "enable_polarity", "active_low active_high")
        row.setdefault("enable_active", row.get("enable_polarity", "").removeprefix("active_"))
        choice(row, "enable_active", "high low")
        if row.get("enable_polarity", "active_"+row["enable_active"]) != "active_"+row["enable_active"]:
            raise ValueError("enable_polarity 与 enable_active 不一致")
        choice(row, "contact_closed_means", "allow deny")
        for prefix, suffixes in (("pull", ("pin_supply", "pin_enable", "supply_net")),
                                 ("contact", ("pin_enable", "pin_return", "return_net"))):
            keys = [prefix+"_"+s for s in suffixes]
            if any(k.startswith(prefix+"_") for k in row):
                if not all(k in row for k in keys+[prefix+"_ref"]):
                    raise ValueError(f"{prefix} 缺少引脚、网络或位号")
                for key in keys[:2]:
                    row[key] = pin(row[prefix+"_ref"], row[key])
        if "readback_pin" in row or "readback_net" in row:
            raw = row.get("readback_pin")
            _string(raw, "readback_pin")
            if "." not in raw or "readback_net" not in row:
                raise ValueError("回读需要位号.脚号和网络")
            owner = raw.split(".")[0]
            check_ref(owner)
            row["readback_pin"] = owner+"."+pin(owner, raw)
        names = set()
        for item in _rows(row.get("required_inputs", []), "required_inputs"):
            fields(item, "ref", "id name pin pins safe_state fault_state")
            if ("pin" in item) == ("pins" in item):
                raise ValueError("必需输入应指定 pin 或 pins")
            nums = [item.pop("pin")] if "pin" in item else item["pins"]
            if not isinstance(nums, list) or not nums:
                raise ValueError("pins 应为非空列表")
            item["pins"] = [pin(item["ref"], n) for n in nums]
            if len(set(item["pins"])) != len(nums):
                raise ValueError("联锁输入的引脚重复")
            name = item.setdefault("id", item.get("name", item["ref"]))
            _string(name, "输入标识")
            if name in names or name.upper() in {"TRUE", "FALSE", "UNKNOWN", "AND", "OR", "NOT", "ALLOW"}:
                raise ValueError("联锁输入重名或使用保留词")
            names.add(name)
            safe = state(item.setdefault("safe_state", True))
            if safe is None or state(item.setdefault("fault_state", not safe)) == safe:
                raise ValueError("安全输入状态必须确定且区别于故障态")
        if "boolean_expr" in row:
            if len(names) > 10:
                raise ValueError("布尔表达式最多支持 10 个输入")
            parse(row["boolean_expr"], names)
        for entry in _rows(row.get("truth_table", []), "truth_table"):
            if "allow" in entry:
                if entry.keys() != names | {"allow"} or type(entry["allow"]) is not bool:
                    raise ValueError("真值行须给出每个输入及布尔值 allow")
                for name in names:
                    state(entry[name])
                continue
            fields(entry, "gate enable_level switch_state")
            choice(entry, "gate", "closed open unknown")
            choice(entry, "enable_level", "high low unknown")
            choice(entry, "switch_state", "on off unknown")


def _manufacturing(data, check_ref, check_net):
    from ..manufacturing.geometry import edges, intersection

    def number(v):
        if type(v) not in (int, float) or not math.isfinite(v):
            raise ValueError("隔离带坐标必须是有限数")
        return v

    def polygon(row):
        if isinstance(row, list):
            points = row
        elif isinstance(row, dict):
            if "polygon" in row:
                if any(k in row for k in box_keys):
                    raise ValueError("不能同时声明多边形和矩形")
                points = row["polygon"]
            else:
                coords = []
                for k in ("x_min", "y_min", "x_max", "y_max"):
                    if k in row and k+"_mm" in row:
                        raise ValueError(f"重复坐标 {k}")
                    coords.append(number(row.get(k, row.get(k+"_mm"))))
                x, y, u, v = coords
                if x >= u or y >= v:
                    raise ValueError("隔离带矩形边界无效")
                points = [[x, y], [u, y], [u, v], [x, v]]
        else:
            raise ValueError("隔离带或槽孔格式错误")
        if not isinstance(points, list) or not 3 <= len(points) <= 1024:
            raise ValueError("多边形需要 3 至 1024 个顶点")
        for p in points:
            if not isinstance(p, list) or len(p) != 2:
                raise ValueError("多边形顶点应为 [x, y]")
            for v in p:
                number(v)
        if points[0] == points[-1]:
            points = points[:-1]
        if len(set(map(tuple, points))) != len(points) or not sum(
                x*v-y*u for (x, y), (u, v) in edges(points)):
            raise ValueError("多边形退化")
        lines = list(edges(points))
        for i, line in enumerate(lines):
            for j in range(i+2, len(lines)):
                if not (i == 0 and j == len(lines)-1) and intersection(*line, *lines[j]):
                    raise ValueError("多边形自交")
        return points

    config = data.get("manufacturing", {})
    if not isinstance(config, dict) or config.keys()-{
            "stencil_thickness_mm", "min_area_ratio", "stencil_min_area_ratio"}:
        raise ValueError("manufacturing 配置错误")
    if "min_area_ratio" in config and "stencil_min_area_ratio" in config:
        raise ValueError("重复钢网阈值")
    for k, v in config.items():
        if number(v) <= 0:
            raise ValueError(f"{k} 应大于 0")
    box_keys = {f"{axis}_{end}{suffix}" for axis in "xy" for end in ("min", "max")
                for suffix in ("", "_mm")}
    allowed = box_keys | {"polygon", "layers", "exempt_refs", "id", "domain_a", "domain_b",
                          "domain_a_nets", "domain_b_nets", "min_clearance_mm", "min_creepage_mm",
                          "slots", "band_policy", "body_crossing_exemptions"}
    ids = set()
    for i, row in enumerate(_rows(data.get("isolation_bands", []), "isolation_bands")):
        if row.keys()-allowed:
            raise ValueError(f"未知隔离带字段 {sorted(row.keys()-allowed)}")
        name = row.setdefault("id", str(i+1))
        _string(name, "id")
        if name in ids:
            raise ValueError("隔离带 id 重复")
        ids.add(name)
        row["polygon"] = polygon(row)
        for k in box_keys:
            row.pop(k, None)
        for key in ("layers", "exempt_refs", "domain_a_nets", "domain_b_nets", "slots"):
            if key in row and not isinstance(row[key], list):
                raise ValueError(f"{key} 应为列表")
        for k in ("min_clearance_mm", "min_creepage_mm"):
            if k in row:
                _positive(row[k], k)
        if row.get("band_policy", "copper_keepout_all_layers_all_nets") != "copper_keepout_all_layers_all_nets":
            raise ValueError("未知隔离带策略")
        for value in row.get("layers", []):
            if type(value) is int or isinstance(value, str) and value.isdecimal():
                if int(value) not in (1, 2) and not 15 <= int(value) <= 46:
                    raise ValueError("隔离带层号无效")
            else:
                _string(value, "layers")
        for ref in row.get("exempt_refs", []):
            check_ref(ref)
        for item in _rows(row.get("body_crossing_exemptions", []), "body_crossing_exemptions"):
            check_ref(item.get("ref"))
            polygon({k.removeprefix("body_"): v for k, v in item.items() if k.startswith("body_")})
            if item.keys()-{"ref", "mounting"}-{"body_"+k for k in box_keys}:
                raise ValueError("未知器件本体字段")
        for key in ("domain_a", "domain_b"):
            if key in row:
                spec = row[key]
                if not isinstance(spec, dict) or spec.keys()-{"name", "anchor_net"}-box_keys:
                    raise ValueError("隔离域配置错误")
                check_net(spec.get("anchor_net"))
                for k in box_keys & spec.keys():
                    number(spec[k])
                row.setdefault(key+"_nets", [spec["anchor_net"]])
            for net in row.get(key+"_nets", []):
                check_net(net)
        a, b = (set(row.get(key+"_nets", [])) for key in ("domain_a", "domain_b"))
        if a & b or bool(a) != bool(b):
            raise ValueError("隔离域应成对声明且网络不可重叠")
        for slot in row.get("slots", []):
            if isinstance(slot, dict) and slot.keys()-box_keys-{"polygon"}:
                raise ValueError("未知槽孔字段")
        row["slots"] = [polygon(slot) for slot in row.get("slots", [])]


def _validate(data, project, pcb, sch):
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise ValueError("必须声明整数 schema_version: 1")
    extra = data.keys() - _FIELDS.keys() - RESERVED - _SAFETY - {
        "schema_version", "board", "variant", "isolation_bands", "manufacturing"}
    if extra:
        raise UnknownField(sorted(extra)[0])
    for key in ("board", "variant"):
        if key in data:
            _string(data[key], key)

    def check_ref(ref, probe=False):
        _string(ref, "ref")
        if project is not None and ref not in project.pcb and not (probe and ref in project.probe_pads):
            raise SemanticRefError(f"板上不存在位号 {ref}", ref)

    def check_net(net):
        _string(net, "net")
        if pcb is not None and net not in pcb.nets:
            raise SemanticRefError(f"板上不存在网络 {net}", net)

    def check_pin(ref, num):
        if type(num) not in (str, int) or not str(num).strip():
            raise ValueError("引脚号应为字符串或整数")
        if project is None:
            return
        parts = project.pcb.get(ref) or project.probe_pads[ref]
        if not (any(p.num == str(num) for part in parts for p in project.pads_for(part))
                or sch and f"{ref}.{num}" in sch.pins):
            raise SemanticRefError(f"不存在引脚 {ref}.{num}", num)

    ids = set()
    for section, (required, optional) in _FIELDS.items():
        seen = set()
        for row in _rows(data.get(section, []), section):
            missing = set(required.split()) - row.keys()
            unknown = row.keys() - set(required.split()) - set(optional.split())
            if missing or unknown:
                raise ValueError(f"{section} 缺少字段 {sorted(missing)}，未知字段 {sorted(unknown)}")
            for key, value in row.items():
                if key in _NETS:
                    check_net(value)
                elif key in _REFS:
                    check_ref(value, section == "testpoints")
                elif key in _LISTS:
                    if not isinstance(value, list) or (key == "refs" and not value):
                        raise ValueError(f"{section}.{key} 应为列表，refs 不可为空")
                    for item in value:
                        _string(item, key)
                        if key in {"refs", "fit"}:
                            check_ref(item)
                        elif key in {"require", "verify"}:
                            check_net(item)
                    if len(set(value)) != len(value):
                        raise ValueError(f"{section}.{key} 包含重复条目")
                elif key in {"min_fitted", "max_fitted"}:
                    if type(value) is not int or value < 0:
                        raise ValueError(f"{key} 应为非负整数")
                elif key == "parallel_allowed":
                    if type(value) is not bool:
                        raise ValueError("parallel_allowed 必须为布尔值")
                elif key.endswith(("_v", "_a")):
                    _positive(value, key)
                elif key == "pin":
                    check_pin(row["ref"], value)
                else:
                    _string(value, key)
            if section == "mutex":
                if not row.get("min_fitted", 0) <= row.get("max_fitted", 1) <= len(row["refs"]):
                    raise ValueError("mutex 实装数上下限无效")
            if section == "forbidden_paths" and row["mode"] not in _MODES:
                raise ValueError(f"不支持的禁通模式 {row['mode']}")
            identity = (row["net"] if section == "rails" else row["ref"]
                        if section == "links" else row.get("id"))
            if identity is not None:
                if identity in seen:
                    raise ValueError(f"{section} 重复条目 {identity}")
                seen.add(identity)
            if section == "sequence":
                ids.add(row["id"])
            if section == "testpoints" and pcb is not None:
                number = row.get("pin")
                candidates = [p for p in pcb.nets[row["net"]] if p["ref"] == row["ref"]
                              and (number is None or str(number) == p["pin"])]
                if not candidates:
                    raise ValueError(f"测点 {row['ref']} 没有对应网络 {row['net']} 的焊盘")
            if section == "links" and pcb is not None:
                actual = {p["net"] for p in pcb.physical.values() if p["ref"] == row["ref"]}
                if not {row["from"], row["to"]} <= actual:
                    raise ValueError(f"{row['ref']} 的焊盘与 links 声明不符")
    for stage in data.get("sequence", []):
        missing_after = sorted(set(stage.get("after", [])) - ids)
        if missing_after:
            raise SemanticRefError(f"{stage['id']} 引用了不存在的前置阶段 {missing_after[0]}",
                                   missing_after[0])

    _safety(data, check_ref, check_net, check_pin, sch)
    _manufacturing(data, check_ref, check_net)

    def extension(obj):
        if isinstance(obj, list):
            for item in obj:
                extension(item)
        elif isinstance(obj, dict):
            for k, v in obj.items():
                if k in _REFS or k.endswith("_ref"):
                    check_ref(v)
                elif k == "net" or k.endswith("_net"):
                    check_net(v)
                elif k == "driver_pin" and "driver_ref" in obj:
                    check_pin(obj["driver_ref"], v)
                elif k.endswith(("_a", "_v", "_mm", "_ohm", "_pf", "_oz")):
                    _positive(v, k)
                elif k in {"layer_count", "stages"} and (type(v) is not int or v < 1):
                    raise ValueError(f"{k} 应为正整数")
                elif isinstance(v, (list, dict)):
                    extension(v)

    for key in sorted(RESERVED.intersection(data)):
        value = data[key]
        if key in {"stackup", "thermal"}:
            if not isinstance(value, dict):
                raise ValueError(f"{key} 应为对象")
            if key == "stackup" and value.get("unit", "auto") not in ("mil", "decimm", "auto", "unknown"):
                raise ValueError("stackup.unit 无效")
        else:
            _rows(value, key)
        extension(value)
    return data


def validate(data, project=None, pcb=None, sch=None, file="<rules>"):
    try:
        return _validate(data, project, pcb, sch)
    except UnknownField as exc:
        line = column = 1
        if hasattr(file, "read_text"):
            source = file.read_text(encoding="utf-8-sig")
            match = re.search(r"""(?m)(?:^|[{,])\s*(['"]?""" + re.escape(exc.key) + r"""['"]?)\s*:""", source)
            if match:
                line = source.count("\n", 0, match.start(1)) + 1
                column = match.start(1) - source.rfind("\n", 0, match.start(1))
        raise RuleError(f"{file}:{line}:{column}: {exc}") from exc
    except SemanticRefError as exc:
        line = column = 1
        if hasattr(file, "read_text"):
            source = file.read_text(encoding="utf-8-sig")
            match = re.search(r"""(?<!\w)(['"]?""" + re.escape(exc.token) + r"""['"]?)(?!\w)""", source)
            if match:
                line = source.count("\n", 0, match.start(1)) + 1
                column = match.start(1) - source.rfind("\n", 0, match.start(1))
        raise RuleError(f"{file}:{line}:{column}: {exc}") from exc
    except (ValueError, OverflowError, RecursionError) as exc:
        raise RuleError(f"{file}:1:1: {exc}") from exc


def load_rules(path, project, pcb, sch):
    return validate(load(path), project, pcb, sch, path)
