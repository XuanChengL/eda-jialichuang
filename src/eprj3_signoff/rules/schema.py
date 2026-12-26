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
RESERVED = {"stackup", "thermal", "led_overcurrent", "afe", "connectors", "polarity",
            "enable_pins", "interlocks", "isolation_bands"}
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


def _validate(data, project, pcb, sch):
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise ValueError("必须声明整数 schema_version: 1")
    extra = data.keys() - _FIELDS.keys() - RESERVED - {"schema_version", "board", "variant"}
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
        if key in {"stackup", "thermal", "afe"}:
            if not isinstance(value, dict):
                raise ValueError(f"{key} 应为对象")
            if key == "afe":
                for section, obj in value.items():
                    if isinstance(obj, list):
                        _rows(obj, f"afe.{section}")
                    elif not isinstance(obj, dict):
                        raise ValueError("afe 子项应为对象或对象列表")
                for section, child in (("tia", "feedback"), ("rc_filter", "elements")):
                    block = value.get(section, {})
                    if not isinstance(block, dict):
                        raise ValueError(f"afe.{section} 应为对象")
                    if child == "feedback" and not isinstance(block.get(child, {}), dict):
                        raise ValueError("afe.tia.feedback 应为对象")
                    if child == "elements":
                        _rows(block.get(child, []), "afe.rc_filter.elements")
            if key == "stackup" and value.get("unit", "auto") not in ("mil", "decimm", "auto", "unknown"):
                raise ValueError("stackup.unit 无效")
        else:
            _rows(value, key)
        if key == "led_overcurrent" and any(not {"ref", "resistor"} <= r.keys() for r in value):
            raise ValueError("led_overcurrent 缺少 ref/resistor")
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
