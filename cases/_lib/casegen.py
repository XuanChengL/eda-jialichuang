"""M4 确定性案例变体物化器（纯标准库，Python 3.10 语法）。

对外主入口::

    dest, meta = materialize(case_dir, variant_id, dest=None)

它把 ``case_dir/good/`` 与 ``case_dir/rules/`` 复制到一个全新临时目录（或给定空目录），
再顺序执行 ``expected/variants.json`` 中该变体的 ``ops``。lceda 源文件按行读写：
``{header}||{body}|``；仅重写被修改的行，其余行保持原始字节（含行尾与 BOM）。
规则 YAML 用 ``eprj3_signoff.rules.yaml_lite`` 读取，由本模块自行序列化（双引号字符串、
两空格缩进、列表/字典 flow 形式），写后仍可被 yaml_lite 重新解析。

支持的 ops（可在 variants.json 的 ``ops`` 数组中按顺序出现）：

- lceda 记录类：``attr``、``dup_component``、``drop_component``、``set_pad_net``、
  ``add_via``、``drop_record``、``move_pad``、``add_line``（别名 ``add_trace``）、
  ``resize_line``（别名 ``resize_trace``）、``dup_string``（按文字与层复制并指定镜像标志）
- CSV 类：``csv_patch``、``csv_drop``、``csv_dup``、``csv_append``
- YAML 类：``yaml_patch``、``yaml_delete``、``yaml_add``
- Gerber/Excellon 类：``gerber_op``（``action`` ∈ add_flash / add_trace / drop_layer /
  unmirror_gbo / shrink_paste / drop_slot / drop_drill / shift_drill；也接受
  ``gerber_add_flash`` 等扁平写法）与 ``regen_gerber``（延迟 import ``gerber_synth``）

``file`` 字段支持别名：sch / pcb / index / rules / bom / cpl / gerber，或相对物化根目录的
路径（如 ``rules/case1.yaml``、``ext/bom_good.csv``、``gerber/case_gerber.zip``）。
"""
from __future__ import annotations

import copy
import csv
import io
import json
import math
import re
import shutil
import sys
import tempfile
from pathlib import Path

from . import ziputil

MIL_PER_MM = 1.0 / 0.0254
PLACEMENT_DOCS = {"SCH_PAGE", "PCB"}


class CasegenError(ValueError):
    """变体物化失败（配置错误、目标缺失或文件不合法）。"""


# ---------------------------------------------------------------------------
# eprj3_signoff.rules.yaml_lite 延迟可导入（优先已安装包，其次仓库 src/）
# ---------------------------------------------------------------------------

def _yaml_lite():
    try:
        from eprj3_signoff.rules import yaml_lite  # type: ignore
        return yaml_lite
    except ImportError:
        src = Path(__file__).resolve().parents[2] / "src"
        if src.is_dir() and str(src) not in sys.path:
            sys.path.insert(0, str(src))
        try:
            from eprj3_signoff.rules import yaml_lite  # type: ignore
            return yaml_lite
        except ImportError as exc:  # pragma: no cover - 仓库结构异常时
            raise CasegenError(f"无法导入 eprj3_signoff.rules.yaml_lite: {exc}") from exc


# ---------------------------------------------------------------------------
# YAML 序列化（无第三方依赖，输出可被 yaml_lite.loads 重新解析）
# ---------------------------------------------------------------------------

def _flow_yaml(value) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise CasegenError("YAML 序列化拒绝非有限浮点数")
        text = repr(value)
        if text in ("inf", "-inf", "nan"):
            raise CasegenError(f"YAML 序列化拒绝非法浮点数: {value!r}")
        return text
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_flow_yaml(item) for item in value) + "]"
    if isinstance(value, dict):
        parts = []
        for key, item in value.items():
            if not isinstance(key, str) or not key:
                raise CasegenError(f"YAML 映射键必须是非空字符串: {key!r}")
            parts.append(f"{json.dumps(key, ensure_ascii=False)}: {_flow_yaml(item)}")
        return "{" + ", ".join(parts) + "}"
    raise CasegenError(f"无法序列化的 YAML 值: {type(value).__name__}")


def _dump_yaml_mapping(mapping: dict, indent: int = 0) -> list[str]:
    pad = " " * (2 * indent)
    lines: list[str] = []
    for key, value in mapping.items():
        if not isinstance(key, str) or not key:
            raise CasegenError(f"YAML 映射键必须是非空字符串: {key!r}")
        name = json.dumps(key, ensure_ascii=False)
        if isinstance(value, dict) and value:
            lines.append(f"{pad}{name}:")
            lines.extend(_dump_yaml_mapping(value, indent + 1))
        elif isinstance(value, (list, tuple)) and value:
            lines.append(f"{pad}{name}:")
            item_pad = " " * (2 * (indent + 1))
            for item in value:
                lines.append(f"{item_pad}- {_flow_yaml(item)}")
        else:
            lines.append(f"{pad}{name}: {_flow_yaml(value)}")
    return lines


def dump_yaml(data) -> str:
    """把 JSON 值序列化为 yaml_lite 可解析的 YAML 文本。"""
    if isinstance(data, dict):
        if not data:
            return "{}\n"
        return "\n".join(_dump_yaml_mapping(data)) + "\n"
    return _flow_yaml(data) + "\n"


# ---------------------------------------------------------------------------
# lceda 记录文件（.esch2 / .epcb2 / .epan2）
# ---------------------------------------------------------------------------

def _parse_record_text(text: str, where: str) -> tuple[dict, dict | None]:
    decoder = json.JSONDecoder()
    stripped = text.strip()
    if not stripped:
        raise CasegenError(f"{where}: 空行不能作为记录")
    start = len(text) - len(text.lstrip())
    header, end = decoder.raw_decode(text, start)
    if not isinstance(header, dict) or "type" not in header:
        raise CasegenError(f"{where}: header 缺少 type 字段")
    rest = text[end:]
    if not rest.startswith("||"):
        raise CasegenError(f"{where}: header 后缺少 '||' 分隔符")
    body_text = rest[2:]
    if body_text.endswith("|"):
        body_text = body_text[:-1]
    body: dict | None = None
    if body_text:
        try:
            body = json.loads(body_text)
        except json.JSONDecodeError as exc:
            raise CasegenError(f"{where}: body 不是合法 JSON: {exc}") from exc
        if not isinstance(body, dict):
            raise CasegenError(f"{where}: body 必须为对象或空")
    return header, body


def _format_record(header: dict, body: dict | None) -> str:
    h = json.dumps(header, ensure_ascii=False, separators=(",", ":"))
    b = "" if body is None else json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    return h + "||" + b + "|"


def _split_eol(line: str) -> tuple[str, str]:
    for eol in ("\r\n", "\n", "\r"):
        if line.endswith(eol):
            return line[: -len(eol)], eol
    return line, ""


class LcedaFile:
    """按行保存的 lceda 记录文件，未修改行渲染时保持原始字节。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        raw = path.read_bytes()
        self.bom = raw.startswith(b"\xef\xbb\xbf")
        if self.bom:
            raw = raw[3:]
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CasegenError(f"{path}: 不是 UTF-8 文本: {exc}") from exc
        self.entries: list[dict] = []
        self.insertions: dict[int, list[tuple[dict, dict | None]]] = {}
        self.default_eol = "\r\n" if "\r\n" in text else "\n"
        doc_serial = -1
        doc_kind = ""
        used_ids: set[str] = set()
        max_ticket = 0
        for line_no, line in enumerate(text.splitlines(keepends=True) if text else [], 1):
            content, eol = _split_eol(line)
            if not content.strip():
                self.entries.append({"raw": content, "eol": eol, "header": None, "body": None,
                                     "doc": doc_kind, "doc_serial": doc_serial, "dirty": False,
                                     "removed": False, "line_no": line_no})
                continue
            header, body = _parse_record_text(content, f"{path}:{line_no}")
            if header.get("type") == "DOCHEAD":
                doc_serial += 1
                if body is not None and body.get("docType"):
                    doc_kind = str(body["docType"])
            self.entries.append({"raw": content, "eol": eol, "header": header, "body": body,
                                 "doc": doc_kind, "doc_serial": doc_serial, "dirty": False,
                                 "removed": False, "line_no": line_no})
            ident = header.get("id")
            if isinstance(ident, str):
                used_ids.add(ident)
            ticket = header.get("ticket")
            if isinstance(ticket, int) and not isinstance(ticket, bool) and ticket > max_ticket:
                max_ticket = ticket
        self._used_ids = used_ids
        self._next_ticket = max_ticket + 1
        self._id_counter = 0

    # -- id / ticket allocation -------------------------------------------------
    def new_ticket(self) -> int:
        value = self._next_ticket
        self._next_ticket += 1
        return value

    def new_id(self, kind: str, stem: str | None = None) -> str:
        while True:
            self._id_counter += 1
            if stem:
                candidate = f"{stem}-{kind.lower()}-{self._id_counter}"
            else:
                candidate = f"casegen-{kind.lower()}-{self._id_counter}"
            if candidate not in self._used_ids:
                self._used_ids.add(candidate)
                return candidate

    def new_record(self, kind: str, body: dict, *, header_extra: dict | None = None) -> tuple[dict, dict]:
        header = {"type": kind, "ticket": self.new_ticket(), "id": self.new_id(kind)}
        if header_extra:
            header.update(header_extra)
        return header, body

    # -- queries ----------------------------------------------------------------
    def target_indices(self, doc_filter: set[str] | None = None) -> list[int]:
        return [
            idx for idx, entry in enumerate(self.entries)
            if entry["header"] is not None and not entry["removed"]
            and entry["doc"] in (doc_filter or PLACEMENT_DOCS)
        ]

    def doc_entries(self, doc_filter: set[str]) -> list[int]:
        return self.target_indices(doc_filter)

    def insertion_anchor(self, doc_filter: set[str]) -> int:
        indices = self.doc_entries(doc_filter)
        if not indices:
            raise CasegenError(f"{self.path}: 找不到文档 {sorted(doc_filter)}")
        return max(indices)

    def insert_after(self, idx: int, header: dict, body: dict | None) -> None:
        self.insertions.setdefault(idx, []).append((header, body))

    # -- component / attr discovery --------------------------------------------
    def attr_children(self, doc_serial: int, comp_id: str) -> list[int]:
        result = []
        for idx, entry in enumerate(self.entries):
            if entry["removed"] or entry["header"] is None:
                continue
            if entry["header"].get("type") != "ATTR" or entry["doc_serial"] != doc_serial:
                continue
            body = entry["body"] or {}
            parent = body.get("parentId", entry["header"].get("parentId"))
            if parent is not None and str(parent) == comp_id:
                result.append(idx)
        return result

    def component_ref(self, idx: int) -> str:
        entry = self.entries[idx]
        header, body = entry["header"], entry["body"] or {}
        comp_id = str(header.get("id", ""))
        values: dict[str, object] = {}
        for attr_idx in self.attr_children(entry["doc_serial"], comp_id):
            abody = self.entries[attr_idx]["body"] or {}
            key = abody.get("key")
            if key:
                values[str(key)] = abody.get("value")
        ref = values.get("Designator")
        if ref is None:
            ref = (body.get("attrs") or {}).get("Designator")
        return "" if ref is None else str(ref).strip()

    def components(self, doc_filter: set[str], ref: str | None = None) -> list[int]:
        result = []
        for idx in self.target_indices(doc_filter):
            entry = self.entries[idx]
            if entry["header"].get("type") != "COMPONENT":
                continue
            if ref is None or self.component_ref(idx) == str(ref):
                result.append(idx)
        return result

    def component_ids_for_ref(self, doc_filter: set[str], ref: str) -> list[tuple[int, str]]:
        found = []
        for idx in self.components(doc_filter, ref):
            ident = self.entries[idx]["header"].get("id")
            found.append((idx, str(ident)))
        return found

    # -- rendering --------------------------------------------------------------
    def render(self) -> bytes:
        pieces: list[tuple[str, str]] = []
        for idx, entry in enumerate(self.entries):
            if not entry["removed"]:
                content = _format_record(entry["header"], entry["body"]) if entry["dirty"] else entry["raw"]
                pieces.append((content, entry["eol"]))
            for header, body in self.insertions.get(idx, []):
                pieces.append((_format_record(header, body), self.default_eol))
        if not pieces:
            text = ""
        else:
            lines: list[str] = []
            for pos, (content, eol) in enumerate(pieces):
                if pos < len(pieces) - 1:
                    lines.append(content + (eol or self.default_eol))
                else:
                    lines.append(content + (eol or self.default_eol))
            text = "".join(lines)
        return (b"\xef\xbb\xbf" if self.bom else b"") + text.encode("utf-8")

    def save(self) -> None:
        self.path.write_bytes(self.render())


def _load_lceda(path: Path) -> LcedaFile:
    if not path.is_file():
        raise CasegenError(f"找不到 lceda 文件: {path}")
    return LcedaFile(path)


def _doc_filter_for(path: Path, doc: object | None) -> set[str]:
    if doc:
        return {str(item) for item in ([doc] if isinstance(doc, str) else list(doc))}
    if path.suffix.lower() == ".epcb2":
        return {"PCB"}
    if path.suffix.lower() == ".esch2":
        return {"SCH_PAGE"}
    return set(PLACEMENT_DOCS)


def _coerce_attr_value(value):
    if isinstance(value, bool):
        return "yes" if value else "no"
    return value


def _mm_to_mil(value_mm: float) -> float:
    return round(float(value_mm) * MIL_PER_MM, 6)


def _number(value, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CasegenError(f"{where} 必须是数字: {value!r}")
    result = float(value)
    if not math.isfinite(result):
        raise CasegenError(f"{where} 必须是有限数字: {value!r}")
    return result


# ---------------------------------------------------------------------------
# 记录谓词匹配
# ---------------------------------------------------------------------------

def _match_scalar(actual, cond) -> bool:
    if isinstance(cond, dict):
        for op, want in cond.items():
            if op == "eq":
                if actual != want:
                    return False
            elif op == "ne":
                if actual == want:
                    return False
            elif op in ("gt", "gte", "lt", "lte"):
                try:
                    a, w = float(actual), float(want)
                except (TypeError, ValueError):
                    return False
                if op == "gt" and not a > w:
                    return False
                if op == "gte" and not a >= w:
                    return False
                if op == "lt" and not a < w:
                    return False
                if op == "lte" and not a <= w:
                    return False
            elif op == "in":
                if actual not in want:
                    return False
            elif op == "contains":
                if str(want) not in str(actual):
                    return False
            else:
                raise CasegenError(f"不支持的谓词操作符: {op!r}")
        return True
    return actual == cond


def _record_field(entry: dict, key: str):
    body = entry["body"] or {}
    header = entry["header"]
    if key in ("type", "kind", "record"):
        return header.get("type")
    if key in ("net", "netName"):
        return body.get("netName")
    if key in ("layer", "layerId"):
        return body.get("layerId")
    return body.get(key)


def _pad_net_parts(header: dict) -> tuple[str, str, str] | None:
    ident = header.get("id")
    if isinstance(ident, str) and ident.startswith("["):
        try:
            parsed = json.loads(ident)
        except json.JSONDecodeError:
            return None
        if isinstance(parsed, list) and len(parsed) >= 4 and parsed[0] == "PAD_NET":
            return tuple(str(x) for x in parsed[1:4])
    return None


def _record_ref(fdoc: LcedaFile, idx: int, comp_refs: dict[tuple[int, str], str]) -> str:
    entry = fdoc.entries[idx]
    header, body = entry["header"], entry["body"] or {}
    kind = header.get("type")
    if kind == "COMPONENT":
        return fdoc.component_ref(idx)
    if kind == "ATTR":
        parent = body.get("parentId", header.get("parentId"))
        if parent is not None:
            return comp_refs.get((entry["doc_serial"], str(parent)), "")
        return ""
    if kind == "PAD_NET":
        parts = _pad_net_parts(header)
        if parts:
            return comp_refs.get((entry["doc_serial"], parts[0]), "")
    return ""


def _match_record(fdoc: LcedaFile, idx: int, pred: dict | None) -> bool:
    if not pred:
        return True
    entry = fdoc.entries[idx]
    if "ref" in pred:
        cache: dict[tuple[int, str], str] = {}
        for comp_idx in range(idx):
            centry = fdoc.entries[comp_idx]
            if centry["header"] and centry["header"].get("type") == "COMPONENT" \
                    and centry["doc_serial"] == entry["doc_serial"]:
                cache[(entry["doc_serial"], str(centry["header"].get("id", "")))] = fdoc.component_ref(comp_idx)
        if _record_ref(fdoc, idx, cache) != str(pred["ref"]):
            return False
    if "pin" in pred:
        header, body = entry["header"], entry["body"] or {}
        pin_actual = body.get("pin")
        if pin_actual is None and header.get("type") == "PAD_NET":
            parts = _pad_net_parts(header)
            pin_actual = parts[1] if parts else None
        if str(pin_actual) != str(pred["pin"]):
            return False
    for key, cond in pred.items():
        if key in ("ref", "pin"):
            continue
        actual = _record_field(entry, key)
        if not _match_scalar(actual, cond):
            return False
    return True


# ---------------------------------------------------------------------------
# lceda 操作实现
# ---------------------------------------------------------------------------

def _set_map_from_op(op: dict) -> dict:
    for key in ("set", "attrs", "values", "changes", "patch"):
        if key in op and op[key] is not None:
            value = op[key]
            if not isinstance(value, dict):
                raise CasegenError(f"ops 字段 {key} 必须是映射")
            return dict(value)
    if "key" in op:
        return {op["key"]: op.get("value")}
    raise CasegenError("缺少属性修改映射（set/key）")


def op_attr(fdoc: LcedaFile, op: dict, doc_filter: set[str]) -> None:
    if "ref" not in op:
        raise CasegenError("attr 缺少 ref")
    ref = str(op["ref"])
    set_map = _set_map_from_op(op)
    matches = fdoc.components(doc_filter, ref)
    if not matches:
        raise CasegenError(f"attr: 找不到位号 {ref}")
    changed = False
    for comp_idx in matches:
        entry = fdoc.entries[comp_idx]
        comp_id = str(entry["header"].get("id", ""))
        body = entry["body"]
        if body is None:
            raise CasegenError(f"attr: COMPONENT {ref} body 为空")
        attr_indices = fdoc.attr_children(entry["doc_serial"], comp_id)
        by_key: dict[str, list[int]] = {}
        for attr_idx in attr_indices:
            abody = fdoc.entries[attr_idx]["body"] or {}
            key = abody.get("key")
            if key:
                by_key.setdefault(str(key), []).append(attr_idx)
        for key, raw_value in set_map.items():
            value = _coerce_attr_value(raw_value)
            key = str(key)
            if key in by_key:
                for attr_idx in by_key[key]:
                    aentry = fdoc.entries[attr_idx]
                    aentry["body"]["value"] = value
                    aentry["dirty"] = True
                    changed = True
            elif isinstance(body.get("attrs"), dict):
                body["attrs"][key] = value
                entry["dirty"] = True
                changed = True
            else:
                header, new_body = fdoc.new_record("ATTR", {"parentId": comp_id, "key": key, "value": value})
                anchor = max(attr_indices) if attr_indices else comp_idx
                fdoc.insert_after(anchor, header, new_body)
                changed = True
    if not changed:
        raise CasegenError(f"attr: 位号 {ref} 没有发生任何修改")


def op_dup_component(fdoc: LcedaFile, op: dict, doc_filter: set[str]) -> None:
    if "ref" not in op:
        raise CasegenError("dup_component 缺少 ref")
    ref = str(op["ref"])
    set_map = _set_map_from_op(op) if any(k in op for k in ("set", "attrs", "values", "changes", "patch", "key")) else {}
    matches = fdoc.components(doc_filter, ref)
    if not matches:
        raise CasegenError(f"dup_component: 找不到位号 {ref}")
    # 先完成所有发现，再统一插入，避免引用已变动的索引。
    for comp_idx in matches:
        comp_entry = fdoc.entries[comp_idx]
        comp_header = copy.deepcopy(comp_entry["header"])
        comp_body = copy.deepcopy(comp_entry["body"] or {})
        orig_id = str(comp_header.get("id", ""))
        new_comp_id = fdoc.new_id("component", orig_id)
        comp_header["id"] = new_comp_id
        comp_header["ticket"] = fdoc.new_ticket()
        original_attrs = fdoc.attr_children(comp_entry["doc_serial"], orig_id)
        attr_keys: set[str] = set()
        copied_attrs: list[tuple[int, dict, dict]] = []
        for attr_idx in original_attrs:
            aentry = fdoc.entries[attr_idx]
            aheader = copy.deepcopy(aentry["header"])
            abody = copy.deepcopy(aentry["body"] or {})
            key = str(abody.get("key", ""))
            attr_keys.add(key)
            if key in set_map:
                abody["value"] = _coerce_attr_value(set_map[key])
            if aheader.get("id") is not None:
                aheader["id"] = fdoc.new_id("attr", str(aheader["id"]))
            aheader["ticket"] = fdoc.new_ticket()
            abody["parentId"] = new_comp_id
            if "parentId" in aheader:
                aheader["parentId"] = new_comp_id
            copied_attrs.append((attr_idx, aheader, abody))
        for key, raw_value in set_map.items():
            key = str(key)
            value = _coerce_attr_value(raw_value)
            if key in attr_keys:
                continue
            if isinstance(comp_body.get("attrs"), dict):
                comp_body["attrs"][key] = value
            else:
                copied_attrs.append((None, *fdoc.new_record(
                    "ATTR", {"parentId": new_comp_id, "key": key, "value": value})))
        fdoc.insert_after(comp_idx, comp_header, comp_body)
        if copied_attrs:
            anchors = [idx for idx, _, _ in copied_attrs if idx is not None]
            anchor = max(anchors) if anchors else comp_idx
            for attr_idx, aheader, abody in copied_attrs:
                fdoc.insert_after(attr_idx if attr_idx is not None else anchor, aheader, abody)
        # 复制该器件的 PAD_NET 记录（新 component id 重映射）。
        doc_entries = fdoc.target_indices(doc_filter)
        for idx in doc_entries:
            entry = fdoc.entries[idx]
            if entry["header"].get("type") != "PAD_NET" or entry["doc_serial"] != comp_entry["doc_serial"]:
                continue
            parts = _pad_net_parts(entry["header"])
            if not parts or parts[0] != orig_id:
                continue
            pheader = copy.deepcopy(entry["header"])
            pbody = copy.deepcopy(entry["body"] or {})
            ident_list = ["PAD_NET", new_comp_id, parts[1], parts[2]]
            pheader["id"] = json.dumps(ident_list, ensure_ascii=False, separators=(",", ":"))
            pheader["ticket"] = fdoc.new_ticket()
            fdoc.insert_after(idx, pheader, pbody)


def op_drop_component(fdoc: LcedaFile, op: dict, doc_filter: set[str]) -> None:
    if "ref" not in op:
        raise CasegenError("drop_component 缺少 ref")
    ref = str(op["ref"])
    matches = fdoc.components(doc_filter, ref)
    if not matches:
        raise CasegenError(f"drop_component: 找不到位号 {ref}")
    for idx in matches:
        fdoc.entries[idx]["removed"] = True


def op_set_pad_net(fdoc: LcedaFile, op: dict, doc_filter: set[str]) -> None:
    for key in ("ref", "pin"):
        if key not in op:
            raise CasegenError(f"set_pad_net 缺少 {key}")
    net = op.get("net", op.get("netName", op.get("padNet")))
    if net is not None and not isinstance(net, str):
        raise CasegenError("set_pad_net.net 必须是字符串或 null")
    ref, pin = str(op["ref"]), str(op["pin"])
    pad_id_filter = op.get("pad_id")
    comps = fdoc.component_ids_for_ref(doc_filter, ref)
    if not comps:
        raise CasegenError(f"set_pad_net: 找不到位号 {ref}")
    changed = 0
    available: set[str] = set()
    for comp_idx, comp_id in comps:
        serial = fdoc.entries[comp_idx]["doc_serial"]
        for idx in fdoc.target_indices(doc_filter):
            entry = fdoc.entries[idx]
            if entry["header"].get("type") != "PAD_NET" or entry["doc_serial"] != serial:
                continue
            parts = _pad_net_parts(entry["header"])
            if not parts or parts[0] != comp_id:
                continue
            available.add(parts[1])
            if parts[1] != pin:
                continue
            if pad_id_filter is not None and parts[2] != str(pad_id_filter):
                continue
            body = entry["body"]
            if body is None:
                body = {}
                entry["body"] = body
            body["padNet"] = net
            if "netName" in body:
                body["netName"] = net
            entry["dirty"] = True
            changed += 1
    if not changed:
        raise CasegenError(f"set_pad_net: {ref}.{pin} 找不到 PAD_NET（已有脚: {sorted(available)}）")


def _require_float(op: dict, *names: str) -> float:
    for name in names:
        if name in op:
            return _number(op[name], name)
    raise CasegenError(f"缺少数值参数 {' / '.join(names)}")


def op_add_via(fdoc: LcedaFile, op: dict, doc_filter: set[str]) -> None:
    x = _require_float(op, "x_mm", "x")
    y = _require_float(op, "y_mm", "y")
    hole = _require_float(op, "hole_mm", "hole")
    dia = _require_float(op, "dia_mm", "diameter_mm", "via_diameter_mm", "dia")
    net = op.get("net", op.get("netName", ""))
    if net is None:
        net = ""
    if not isinstance(net, str):
        raise CasegenError("add_via.net 必须是字符串")
    body = {
        "centerX": _mm_to_mil(x), "centerY": _mm_to_mil(y),
        "holeDiameter": _mm_to_mil(hole), "viaDiameter": _mm_to_mil(dia),
        "netName": net,
    }
    header, record_body = fdoc.new_record("VIA", body)
    anchor = fdoc.insertion_anchor(doc_filter)
    fdoc.insert_after(anchor, header, record_body)


def _normalise_layer(value) -> int:
    if isinstance(value, bool):
        raise CasegenError(f"非法层号: {value!r}")
    if isinstance(value, int):
        return value
    text = str(value).strip().upper()
    alias = {"TOP": 1, "TOP_LAYER": 1, "L1": 1, "BOTTOM": 2, "BOT": 2, "BOTTOM_LAYER": 2, "L2": 2}
    if text in alias:
        return alias[text]
    try:
        return int(text)
    except ValueError as exc:
        raise CasegenError(f"非法层号: {value!r}") from exc


def op_add_line(fdoc: LcedaFile, op: dict, doc_filter: set[str]) -> None:
    net = op.get("net", op.get("netName", ""))
    if net is None:
        net = ""
    if not isinstance(net, str):
        raise CasegenError("add_line.net 必须是字符串")
    layer_raw = op.get("layer", op.get("layerId"))
    if layer_raw is None:
        raise CasegenError("add_line 缺少 layer")
    layer = _normalise_layer(layer_raw)
    width_mm = _number(op.get("width_mm", op.get("w", op.get("width"))), "width_mm")
    points = op.get("points")
    if not isinstance(points, list) or len(points) < 2:
        raise CasegenError("add_line.points 至少需要两个 [x_mm, y_mm] 点")
    coords = []
    for idx, point in enumerate(points):
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            raise CasegenError(f"add_line.points[{idx}] 必须是 [x_mm, y_mm]")
        coords.append((_number(point[0], f"points[{idx}][0]"), _number(point[1], f"points[{idx}][1]")))
    width = _mm_to_mil(width_mm)
    anchor = fdoc.insertion_anchor(doc_filter)
    for (x1, y1), (x2, y2) in zip(coords, coords[1:]):
        body = {
            "layerId": layer, "netName": net,
            "startX": _mm_to_mil(x1), "startY": _mm_to_mil(y1),
            "endX": _mm_to_mil(x2), "endY": _mm_to_mil(y2),
            "width": width,
        }
        header, record_body = fdoc.new_record("LINE", body)
        fdoc.insert_after(anchor, header, record_body)


def op_resize_line(fdoc: LcedaFile, op: dict, doc_filter: set[str]) -> None:
    width_mm = _number(op.get("width_mm", op.get("w", op.get("width"))), "width_mm")
    kind = str(op.get("kind", op.get("record", "LINE")))
    pred = op.get("pred", op.get("where", op.get("match")))
    if pred is not None and not isinstance(pred, dict):
        raise CasegenError("resize_line.pred 必须是映射")
    # 允许把 pred 条件平铺在 op 顶层（net/layer/nth 等）。
    if pred is None:
        pred = {k: op[k] for k in ("net", "netName", "layer", "layerId") if k in op}
    nth = op.get("nth", op.get("index"))
    matches = [
        idx for idx in fdoc.target_indices(doc_filter)
        if fdoc.entries[idx]["header"].get("type") == kind
        and _match_record(fdoc, idx, pred)
    ]
    if not matches:
        raise CasegenError(f"resize_line: 没有匹配 {kind} 的记录（pred={pred!r}）")
    if nth is not None:
        if isinstance(nth, bool) or not isinstance(nth, int):
            raise CasegenError("resize_line.nth 必须是整数")
        try:
            chosen = [matches[nth]]
        except IndexError as exc:
            raise CasegenError(f"resize_line: nth={nth} 越界（共 {len(matches)} 条）") from exc
    else:
        chosen = matches
    for idx in chosen:
        entry = fdoc.entries[idx]
        entry["body"]["width"] = _mm_to_mil(width_mm)
        entry["dirty"] = True


def op_drop_record(fdoc: LcedaFile, op: dict, doc_filter: set[str]) -> None:
    kind = op.get("kind", op.get("record", op.get("record_type", op.get("target"))))
    if not kind:
        raise CasegenError("drop_record 缺少 kind")
    pred = op.get("pred", op.get("where", op.get("match")))
    if pred is not None and not isinstance(pred, dict):
        raise CasegenError("drop_record.pred 必须是映射")
    matches = [
        idx for idx in fdoc.target_indices(doc_filter)
        if fdoc.entries[idx]["header"].get("type") == str(kind)
        and _match_record(fdoc, idx, pred)
    ]
    if not matches:
        raise CasegenError(f"drop_record: 没有匹配 {kind} 的记录（pred={pred!r}）")
    for idx in matches:
        fdoc.entries[idx]["removed"] = True


def op_dup_string(fdoc: LcedaFile, op: dict, doc_filter: set[str]) -> None:
    if not isinstance(op.get("mirror"), bool) or not op.get("text"):
        raise CasegenError("dup_string 需要 text 与布尔 mirror")
    matches = [i for i in fdoc.target_indices(doc_filter)
               if fdoc.entries[i]["header"]["type"] == "STRING"
               and _match_record(fdoc, i, {"text": op["text"], "layerId": op.get("layer", 4)})]
    if len(matches) != 1:
        raise CasegenError("dup_string 需要匹配一条文字")
    idx = matches[0]
    body = dict(fdoc.entries[idx]["body"], mirror=op["mirror"])
    fdoc.insert_after(idx, *fdoc.new_record("STRING", body))


def op_move_pad(fdoc: LcedaFile, op: dict, doc_filter: set[str]) -> None:
    if "ref" not in op:
        raise CasegenError("move_pad 缺少 ref")
    ref = str(op["ref"])
    delta = op.get("delta_mm", op.get("shift_mm"))
    dx = dy = None
    abs_x = abs_y = None
    if delta is not None:
        if not isinstance(delta, (list, tuple)) or len(delta) != 2:
            raise CasegenError("move_pad.delta_mm 必须是 [dx_mm, dy_mm]")
        dx, dy = _number(delta[0], "delta_mm[0]"), _number(delta[1], "delta_mm[1]")
    if "dx_mm" in op or "dx" in op:
        dx = _require_float(op, "dx_mm", "dx")
    if "dy_mm" in op or "dy" in op:
        dy = _require_float(op, "dy_mm", "dy")
    at = op.get("at_mm")
    if at is not None:
        if not isinstance(at, (list, tuple)) or len(at) != 2:
            raise CasegenError("move_pad.at_mm 必须是 [x_mm, y_mm]")
        abs_x, abs_y = _number(at[0], "at_mm[0]"), _number(at[1], "at_mm[1]")
    if "x_mm" in op or "y_mm" in op:
        if "x_mm" in op:
            abs_x = _number(op["x_mm"], "x_mm")
        if "y_mm" in op:
            abs_y = _number(op["y_mm"], "y_mm")
    if dx is None and dy is None and abs_x is None and abs_y is None:
        raise CasegenError("move_pad 需要 dx_mm/dy_mm、delta_mm 或 x_mm/y_mm/at_mm")
    dx = 0.0 if dx is None else dx
    dy = 0.0 if dy is None else dy
    comps = fdoc.components(doc_filter, ref)
    if comps:
        for idx in comps:
            entry = fdoc.entries[idx]
            body = entry["body"]
            if body is None or "x" not in body or "y" not in body:
                raise CasegenError(f"move_pad: COMPONENT {ref} 缺少坐标 x/y")
            old_x = _number(body["x"], "component.x") * 0.0254
            old_y = _number(body["y"], "component.y") * 0.0254
            new_x = (abs_x if abs_x is not None else old_x + dx)
            new_y = (abs_y if abs_y is not None else old_y + dy)
            body["x"] = round(new_x / 0.0254, 6)
            body["y"] = round(new_y / 0.0254, 6)
            entry["dirty"] = True
        return
    # 回退：PCB 文档内的独立 PAD 记录（header id 或 num 命中 ref）。
    pin = op.get("pin")
    for idx in fdoc.target_indices(doc_filter):
        entry = fdoc.entries[idx]
        if entry["header"].get("type") != "PAD":
            continue
        body = entry["body"] or {}
        ident = str(entry["header"].get("id", ""))
        num = str(body.get("num", ""))
        if not (ident == ref or num == ref or (pin is not None and num == str(pin) and ident.startswith(ref))):
            continue
        if "centerX" not in body or "centerY" not in body:
            raise CasegenError(f"move_pad: PAD {ref} 缺少 centerX/centerY")
        old_x = _number(body["centerX"], "pad.centerX") * 0.0254
        old_y = _number(body["centerY"], "pad.centerY") * 0.0254
        new_x = (abs_x if abs_x is not None else old_x + dx)
        new_y = (abs_y if abs_y is not None else old_y + dy)
        body["centerX"] = round(new_x / 0.0254, 6)
        body["centerY"] = round(new_y / 0.0254, 6)
        entry["dirty"] = True
        return
    raise CasegenError(f"move_pad: 找不到位号或焊盘 {ref}")


# ---------------------------------------------------------------------------
# CSV 操作
# ---------------------------------------------------------------------------

def _read_csv(path: Path) -> tuple[bool, list[str], list[list[str]]]:
    if not path.is_file():
        raise CasegenError(f"找不到 CSV: {path}")
    raw = path.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    if bom:
        raw = raw[3:]
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CasegenError(f"{path}: CSV 不是 UTF-8: {exc}") from exc
    rows = list(csv.reader(io.StringIO(text, newline="")))
    rows = [row for row in rows if any(cell.strip() for cell in row)]
    if not rows:
        raise CasegenError(f"{path}: CSV 为空")
    header, data = rows[0], rows[1:]
    return bom, header, data


def _write_csv(path: Path, bom: bool, header: list[str], data: list[list[str]]) -> None:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(header)
    for row in data:
        writer.writerow(row)
    payload = buffer.getvalue().encode("utf-8")
    path.write_bytes((b"\xef\xbb\xbf" if bom else b"") + payload)


def _cell_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _row_matches(header: list[str], row: list[str], where: dict | None) -> bool:
    if not where:
        return True
    for col, want in where.items():
        if col not in header:
            raise CasegenError(f"CSV 列不存在: {col!r}（表头: {header}）")
        idx = header.index(col)
        cell = row[idx].strip() if idx < len(row) else ""
        if isinstance(want, bool):
            if cell.lower() not in ({"yes", "true", "1", "是"} if want else {"no", "false", "0", "否", ""}):
                return False
        elif isinstance(want, (int, float)) and not isinstance(want, bool):
            try:
                if float(cell) != float(want):
                    return False
            except ValueError:
                return False
        else:
            if cell != str(want).strip():
                return False
    return True


def _require_where(op: dict, op_name: str) -> dict:
    where = op.get("where", op.get("match"))
    if not isinstance(where, dict) or not where:
        raise CasegenError(f"{op_name} 需要非空 where 映射")
    return where


def _apply_csv_changes(header: list[str], row: list[str], changes: dict) -> list[str]:
    result = list(row)
    while len(result) < len(header):
        result.append("")
    for col, value in changes.items():
        if col not in header:
            raise CasegenError(f"CSV 列不存在: {col!r}")
        result[header.index(col)] = _cell_text(value)
    return result


def op_csv_patch(path: Path, op: dict) -> None:
    bom, header, data = _read_csv(path)
    changes: dict = {}
    for key in ("set", "changes", "values"):
        if key in op and isinstance(op[key], dict):
            changes.update(op[key])
    if "col" in op or "column" in op:
        col = op.get("col", op.get("column"))
        if "value" not in op:
            raise CasegenError("csv_patch 缺少 value")
        changes[str(col)] = op["value"]
    if not changes:
        raise CasegenError("csv_patch 需要 set 或 col+value")
    for col in changes:
        if col not in header:
            raise CasegenError(f"csv_patch 列不存在: {col!r}")
    row_no = op.get("row")
    where = op.get("where", op.get("match"))
    if row_no is not None:
        if isinstance(row_no, bool) or not isinstance(row_no, int) or not 1 <= row_no <= len(data):
            raise CasegenError(f"csv_patch.row 越界: {row_no!r}")
        targets = [row_no - 1]
    else:
        where = _require_where(op, "csv_patch")
        targets = [i for i, row in enumerate(data) if _row_matches(header, row, where)]
    if not targets:
        raise CasegenError(f"csv_patch: 没有匹配行（where={where!r}）")
    for i in targets:
        data[i] = _apply_csv_changes(header, data[i], changes)
    _write_csv(path, bom, header, data)


def op_csv_drop(path: Path, op: dict) -> None:
    bom, header, data = _read_csv(path)
    where = _require_where(op, "csv_drop")
    kept, dropped = [], 0
    for row in data:
        if _row_matches(header, row, where):
            dropped += 1
        else:
            kept.append(row)
    if not dropped:
        raise CasegenError(f"csv_drop: 没有匹配行（where={where!r}）")
    _write_csv(path, bom, header, kept)


def op_csv_dup(path: Path, op: dict) -> None:
    bom, header, data = _read_csv(path)
    where = _require_where(op, "csv_dup")
    changes = {}
    for key in ("set", "changes", "values", "patch"):
        if key in op and op[key] is not None:
            if not isinstance(op[key], dict):
                raise CasegenError(f"csv_dup.{key} 必须是映射")
            changes.update(op[key])
    result: list[list[str]] = []
    duplicated = 0
    for row in data:
        result.append(row)
        if _row_matches(header, row, where):
            result.append(_apply_csv_changes(header, row, changes))
            duplicated += 1
    if not duplicated:
        raise CasegenError(f"csv_dup: 没有匹配行（where={where!r}）")
    _write_csv(path, bom, header, result)


def op_csv_append(path: Path, op: dict) -> None:
    bom, header, data = _read_csv(path)
    rows = op.get("rows")
    if rows is None:
        rows = [op.get("row")]
    if not isinstance(rows, list) or not rows or rows == [None]:
        raise CasegenError("csv_append 需要 row 或 rows")
    for item in rows:
        if isinstance(item, dict):
            unknown = [key for key in item if key not in header]
            if unknown:
                raise CasegenError(f"csv_append 未知列: {unknown}")
            data.append([_cell_text(item.get(col, "")) for col in header])
        elif isinstance(item, (list, tuple)):
            if len(item) != len(header):
                raise CasegenError(f"csv_append 行长度 {len(item)} != 表头列数 {len(header)}")
            data.append([_cell_text(cell) for cell in item])
        else:
            raise CasegenError(f"csv_append 行必须是映射或列表: {item!r}")
    _write_csv(path, bom, header, data)


# ---------------------------------------------------------------------------
# YAML 操作
# ---------------------------------------------------------------------------

def _load_rules_file(path: Path) -> tuple[object, bool]:
    if not path.is_file():
        raise CasegenError(f"找不到规则文件: {path}")
    yaml_lite = _yaml_lite()
    try:
        data = yaml_lite.loads(path.read_text(encoding="utf-8-sig"), str(path))
    except Exception as exc:
        raise CasegenError(f"读取 YAML 失败 {path}: {exc}") from exc
    return data, path.suffix.lower() == ".json"


def _save_rules_file(path: Path, data, is_json: bool) -> None:
    if is_json:
        text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    else:
        text = dump_yaml(data)
    yaml_lite = _yaml_lite()
    try:
        yaml_lite.loads(text, str(path))
    except Exception as exc:  # 防御性：自产文本必须可回读
        raise CasegenError(f"序列化后的 YAML 无法回读 {path}: {exc}") from exc
    path.write_text(text, encoding="utf-8")


def _path_segments(path) -> list:
    if path is None:
        return []
    if isinstance(path, (list, tuple)):
        return list(path)
    if isinstance(path, str):
        text = path.strip()
        if text in ("", "/", "."):
            return []
        if text.startswith("/"):
            text = text[1:]
        return [seg for seg in text.split(".") if seg != ""]
    raise CasegenError(f"非法 YAML 路径: {path!r}")


def _resolve_child(container, segment):
    if isinstance(container, dict):
        key = str(segment)
        if key not in container:
            raise CasegenError(f"YAML 键不存在: {key!r}")
        return key
    if isinstance(container, list):
        try:
            index = int(segment)
        except (TypeError, ValueError) as exc:
            raise CasegenError(f"YAML 列表索引非法: {segment!r}") from exc
        if not -len(container) <= index < len(container):
            raise CasegenError(f"YAML 列表索引越界: {index}")
        return index
    raise CasegenError(f"YAML 路径经过了非容器值（段 {segment!r}）")


def _resolve_parent(data, segments: list):
    node = data
    for segment in segments[:-1]:
        node = node[_resolve_child(node, segment)]
    if not segments:
        return None, None
    key = _resolve_child(node, segments[-1])
    return node, key


def op_yaml_patch(path: Path, op: dict) -> None:
    data, is_json = _load_rules_file(path)
    changes: list[tuple[object, object]] = []
    if "set" in op and "path" not in op:
        raw_set = op["set"]
        if isinstance(raw_set, dict):
            changes = [(k, v) for k, v in raw_set.items()]
        elif isinstance(raw_set, list):
            for item in raw_set:
                if not isinstance(item, dict) or "path" not in item:
                    raise CasegenError("yaml_patch.set 列表项需要 path/value")
                changes.append((item["path"], item.get("value")))
        else:
            raise CasegenError("yaml_patch.set 必须是映射或列表")
    else:
        if "path" not in op:
            raise CasegenError("yaml_patch 缺少 path")
        changes = [(op["path"], op.get("value"))]
    for raw_path, value in changes:
        segments = _path_segments(raw_path)
        if not segments:
            raise CasegenError("yaml_patch 路径不能为空")
        parent, key = _resolve_parent(data, segments)
        if isinstance(parent, list):
            if isinstance(key, int) and not isinstance(key, bool):
                parent[key] = copy.deepcopy(value)
                continue
            raise CasegenError("yaml_patch 列表目标需要整数索引")
        if isinstance(parent, dict):
            if key not in parent:
                raise CasegenError(f"yaml_patch 目标键不存在: {key!r}")
            parent[key] = copy.deepcopy(value)
        else:
            raise CasegenError(f"yaml_patch 无法定位路径: {raw_path!r}")
    _save_rules_file(path, data, is_json)


def op_yaml_delete(path: Path, op: dict) -> None:
    data, is_json = _load_rules_file(path)
    segments = _path_segments(op.get("path"))
    if not segments:
        raise CasegenError("yaml_delete 缺少 path")
    parent, key = _resolve_parent(data, segments)
    if isinstance(parent, dict) and key in parent:
        del parent[key]
    elif isinstance(parent, list) and isinstance(key, int):
        del parent[key]
    else:
        raise CasegenError(f"yaml_delete 目标不存在: {op.get('path')!r}")
    _save_rules_file(path, data, is_json)


def op_yaml_add(path: Path, op: dict) -> None:
    data, is_json = _load_rules_file(path)
    parent_path = op.get("path", op.get("parent"))
    segments = _path_segments(parent_path)
    node = data
    for segment in segments:
        node = node[_resolve_child(node, segment)]
    value = copy.deepcopy(op["value"] if "value" in op else op.get("item"))
    if isinstance(node, dict):
        key = op.get("key")
        if key is None or str(key) == "":
            raise CasegenError("yaml_add 向映射添加需要 key")
        key = str(key)
        if key in node:
            raise CasegenError(f"yaml_add 目标键已存在: {key!r}")
        node[key] = value
    elif isinstance(node, list):
        if op.get("key") is not None:
            raise CasegenError("yaml_add 向列表添加不需要 key")
        node.append(value)
    else:
        raise CasegenError(f"yaml_add 父节点不是容器: {parent_path!r}")
    _save_rules_file(path, data, is_json)


# ---------------------------------------------------------------------------
# Gerber / Excellon 文本操作
# ---------------------------------------------------------------------------

_FS_PATTERN = re.compile(r"%FS([LT])([AI])X(\d)(\d)Y(\d)(\d)\*%")
_ADD_PATTERN = re.compile(r"%ADD(\d+)([A-Za-z_.$][\w.$]*)(?:,([^*]+))?\*%")


class GerberFormat:
    def __init__(self, text: str) -> None:
        match = _FS_PATTERN.search(text)
        if not match:
            self.trailing = False
            self.x_whole, self.x_frac = 4, 6
            self.y_whole, self.y_frac = 4, 6
        else:
            self.trailing = match[1] == "T"
            self.x_whole, self.x_frac = int(match[3]), int(match[4])
            self.y_whole, self.y_frac = int(match[5]), int(match[6])
        if self.trailing:
            raise CasegenError("仅支持 FSLA（前导零省略）格式的 Gerber 写入")
        self.unit_mm = 25.4 if "%MOIN*%" in text else 1.0

    def encode_x(self, mm: float) -> str:
        return str(int(round(mm / self.unit_mm * 10 ** self.x_frac)))

    def encode_y(self, mm: float) -> str:
        return str(int(round(mm / self.unit_mm * 10 ** self.y_frac)))

    def decode_x(self, token: str) -> float:
        value = float(token) if "." in token else int(token) / 10 ** self.x_frac
        return value * self.unit_mm

    def decode_y(self, token: str) -> float:
        value = float(token) if "." in token else int(token) / 10 ** self.y_frac
        return value * self.unit_mm


def _fmt_gerber_num(value_mm: float) -> str:
    text = f"{float(value_mm):.6f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _gerber_layer_extension(layer) -> str:
    if isinstance(layer, int) and not isinstance(layer, bool):
        if layer == 1:
            return "GTL"
        if layer == 2:
            return "GBL"
        if 15 <= layer <= 46:
            return f"G{layer - 13}L"
        raise CasegenError(f"不支持的 Gerber 层号: {layer}")
    text = str(layer).strip().upper()
    aliases = {
        "TOP": "GTL", "BOTTOM": "GBL", "BOT": "GBL",
        "TOP_PASTE": "GTP", "BOTTOM_PASTE": "GBP",
        "TOP_SILK": "GTO", "BOTTOM_SILK": "GBO", "OUTLINE": "GKO",
    }
    if text in aliases:
        return aliases[text]
    if text.isdigit():
        return _gerber_layer_extension(int(text))
    return text


def _find_zip_entry(names, extension: str) -> str:
    ext = extension.upper()
    candidates = []
    for name in names:
        base = name.rsplit("/", 1)[-1].upper()
        if base == ext or base.endswith("." + ext) or base.split(".")[-1] == ext:
            candidates.append(name)
    if not candidates:
        raise CasegenError(f"Gerber ZIP 中找不到层 {extension}（现有: {sorted(names)}）")
    candidates.sort(key=lambda x: (len(x), x))
    return candidates[0]


def _drill_entry(names) -> str:
    candidates = []
    for name in names:
        base = name.rsplit("/", 1)[-1].upper()
        if base.endswith(".DRL") or base.endswith(".XLN") or "DRL" in base:
            candidates.append(name)
    if not candidates:
        raise CasegenError(f"Gerber ZIP 中找不到钻孔文件（现有: {sorted(names)}）")
    candidates.sort(key=lambda x: (len(x), x))
    return candidates[0]


def _next_d_code(text: str) -> int:
    codes = [int(m[1]) for m in _ADD_PATTERN.finditer(text)]
    return (max(codes) if codes else 9) + 1


def _insert_before_m02(text: str, block: str) -> str:
    idx = text.rfind("M02*")
    if idx < 0:
        raise CasegenError("Gerber 缺少结尾 M02*")
    prefix = text[:idx]
    if prefix and not prefix.endswith("\n"):
        prefix += "\n"
    if not block.endswith("\n"):
        block += "\n"
    return prefix + block + text[idx:]


def _gerber_pairs(text: str):
    """逐段解析非 % 扩展命令中的 D 码选择与 D03 闪绘坐标。"""
    fmt = GerberFormat(text)
    parts = re.split(r"(%[^%]*%)", text)
    active = None
    flashes: list[tuple[float, float, int | None]] = []
    for part in parts:
        if not part or part.startswith("%"):
            continue
        for match in re.finditer(r"D(\d+)\*|X(-?\d+)Y(-?\d+)D0?3\*", part):
            if match[1] is not None:
                active = int(match[1])
            else:
                flashes.append((fmt.decode_x(match[2]), fmt.decode_y(match[3]), active))
    return fmt, flashes


def _nearest_flash(text: str, xy: tuple[float, float], tol_mm: float) -> int:
    fmt, flashes = _gerber_pairs(text)
    if not flashes:
        raise CasegenError("Gerber 层中没有 D03 闪绘图元")
    best = min(
        ((math.hypot(x - xy[0], y - xy[1]), code) for x, y, code in flashes),
        key=lambda item: item[0],
    )
    if best[0] > tol_mm or best[1] is None:
        raise CasegenError(f"在 {xy} 附近 {tol_mm} mm 内找不到闪绘图元（最近 {best[0]:.3f} mm）")
    return int(best[1])


def _lookup_pad_xy(root: Path, ref: str, pin: str) -> list[tuple[float, float]]:
    try:
        pcb_path = _resolve_file(root, "pcb")
    except CasegenError:
        pcb_path = None
    if pcb_path is None:
        raise CasegenError("无法定位 PCB 文件以解析 ref/pin 焊盘坐标")
    try:
        from . import gerber_synth  # 延迟 import，缺失时给出清晰错误
    except Exception as exc:
        raise CasegenError(f"解析 ref/pin 需要 cases/_lib/gerber_synth.py: {exc}") from exc
    pads = gerber_synth.pad_world_positions(pcb_path)
    hits = [(p["x_mm"], p["y_mm"]) for p in pads
            if p.get("ref") == str(ref) and str(p.get("num")) == str(pin)]
    if not hits:
        raise CasegenError(f"找不到焊盘 {ref}.{pin} 的坐标")
    return hits


def _gerber_op(root: Path, path: Path, action: str, op: dict) -> None:
    entries = ziputil.read_entries(path)
    names = set(entries)
    layer = op.get("layer")

    if action == "drop_layer":
        if layer is None:
            raise CasegenError("drop_layer 缺少 layer")
        entry = _find_zip_entry(names, _gerber_layer_extension(layer))
        del entries[entry]
        ziputil.write_deterministic(path, entries)
        return

    if action == "add_flash":
        if layer is None:
            raise CasegenError("add_flash 缺少 layer")
        entry = _find_zip_entry(names, _gerber_layer_extension(layer))
        text = entries[entry].decode("utf-8-sig")
        fmt = GerberFormat(text)
        x = _require_float(op, "x_mm", "x")
        y = _require_float(op, "y_mm", "y")
        dcode = _next_d_code(text)
        if "w_mm" in op or "h_mm" in op:
            w = _require_float(op, "w_mm", "w")
            h = _number(op.get("h_mm", w), "h_mm")
            spec = f"R,{_fmt_gerber_num(w)}X{_fmt_gerber_num(h)}"
        else:
            diameter = _number(op.get("diameter_mm", op.get("dia_mm", op.get("d", 0.5))), "diameter_mm")
            spec = f"C,{_fmt_gerber_num(diameter)}"
        block = (f"%ADD{dcode}{spec}*%\nD{dcode}*\n"
                 f"X{fmt.encode_x(x)}Y{fmt.encode_y(y)}D03*\n")
        entries[entry] = _insert_before_m02(text, block).encode("utf-8")
        ziputil.write_deterministic(path, entries)
        return

    if action == "add_trace":
        if layer is None:
            raise CasegenError("add_trace 缺少 layer")
        entry = _find_zip_entry(names, _gerber_layer_extension(layer))
        text = entries[entry].decode("utf-8-sig")
        fmt = GerberFormat(text)
        points = op.get("points")
        if not isinstance(points, list) or len(points) < 2:
            raise CasegenError("gerber add_trace.points 至少需要两个 [x_mm, y_mm] 点")
        coords = []
        for i, point in enumerate(points):
            if not isinstance(point, (list, tuple)) or len(point) != 2:
                raise CasegenError(f"add_trace.points[{i}] 必须是 [x_mm, y_mm]")
            coords.append((_number(point[0], f"points[{i}][0]"), _number(point[1], f"points[{i}][1]")))
        width = _number(op.get("width_mm", op.get("w", 0.2)), "width_mm")
        dcode = _next_d_code(text)
        lines = [f"%ADD{dcode}C,{_fmt_gerber_num(width)}*%", f"D{dcode}*"]
        x0, y0 = coords[0]
        lines.append(f"X{fmt.encode_x(x0)}Y{fmt.encode_y(y0)}D02*")
        for x, y in coords[1:]:
            lines.append(f"X{fmt.encode_x(x)}Y{fmt.encode_y(y)}D01*")
        entries[entry] = _insert_before_m02(text, "\n".join(lines) + "\n").encode("utf-8")
        ziputil.write_deterministic(path, entries)
        return

    if action == "unmirror_gbo":
        target_layer = layer if layer is not None else "GBO"
        entry = _find_zip_entry(names, _gerber_layer_extension(target_layer))
        text = entries[entry].decode("utf-8-sig")
        parts = re.split(r"(%[^%]*%)", text)

        def collect(parts_list):
            xs = []
            for idx, part in enumerate(parts_list):
                if idx % 2 == 1 or not part:
                    continue
                stripped_lines = []
                for line in part.splitlines(keepends=True):
                    if line.lstrip().startswith("G04"):
                        stripped_lines.append(line)
                        continue
                    xs.extend(int(m[1]) for m in re.finditer(r"X(-?\d+)", line))
                    stripped_lines.append(line)
            return xs

        xs = collect(parts)
        if not xs:
            raise CasegenError(f"{entry}: 没有可镜像的 X 坐标")
        center2 = min(xs) + max(xs)

        def mirror(part: str) -> str:
            out = []
            for line in part.splitlines(keepends=True):
                if line.lstrip().startswith("G04"):
                    out.append(line)
                    continue
                out.append(re.sub(r"X(-?\d+)", lambda m: "X" + str(center2 - int(m[1])), line))
            return "".join(out)

        for idx in range(0, len(parts), 2):
            parts[idx] = mirror(parts[idx])
        entries[entry] = "".join(parts).encode("utf-8")
        ziputil.write_deterministic(path, entries)
        return

    if action == "shrink_paste":
        target_layer = layer if layer is not None else "GBP"
        entry = _find_zip_entry(names, _gerber_layer_extension(target_layer))
        text = entries[entry].decode("utf-8-sig")
        w = _require_float(op, "w_mm", "w")
        h = _number(op.get("h_mm", op.get("h", w)), "h_mm")
        dcode = op.get("dcode", op.get("aperture"))
        if dcode is None and ("xy_mm" in op or ("x_mm" in op and "y_mm" in op)):
            xy = op.get("xy_mm")
            if xy is not None:
                if not isinstance(xy, (list, tuple)) or len(xy) != 2:
                    raise CasegenError("shrink_paste.xy_mm 必须是 [x_mm, y_mm]")
                x, y = _number(xy[0], "xy_mm[0]"), _number(xy[1], "xy_mm[1]")
            else:
                x, y = _number(op["x_mm"], "x_mm"), _number(op["y_mm"], "y_mm")
            dcode = _nearest_flash(text, (x, y), _number(op.get("tol_mm", 0.5), "tol_mm"))
        if dcode is None and "ref" in op and "pin" in op:
            xy = _lookup_pad_xy(root, str(op["ref"]), str(op["pin"]))[0]
            dcode = _nearest_flash(text, xy, _number(op.get("tol_mm", 0.6), "tol_mm"))
        if dcode is None:
            raise CasegenError("shrink_paste 需要 dcode/aperture、xy_mm 或 ref+pin 之一")
        if isinstance(dcode, str):
            match = re.fullmatch(r"[Dd]?(\d+)", dcode.strip())
            if not match:
                raise CasegenError(f"shrink_paste.dcode 非法: {dcode!r}")
            code_num = int(match[1])
        else:
            code_num = int(dcode)
        pattern = re.compile(r"%ADD" + str(code_num) + r"([CRO]),([^*]+)\*%")
        found = pattern.search(text)
        if not found:
            raise CasegenError(f"{entry}: 找不到光圈 D{code_num} 的定义")
        shape = found[1]
        if shape == "C":
            spec = f"C,{_fmt_gerber_num(w)}"
        else:
            spec = f"{shape},{_fmt_gerber_num(w)}X{_fmt_gerber_num(h)}"
        replacement = f"%ADD{code_num}{spec}*%"
        entries[entry] = (text[:found.start()] + replacement + text[found.end():]).encode("utf-8")
        ziputil.write_deterministic(path, entries)
        return

    if action == "drop_slot" and "slot" in op:
        slot = op["slot"]
        if not isinstance(slot, str) or not re.fullmatch(r"SLOT_[A-Za-z0-9_]+", slot):
            raise CasegenError("drop_slot.slot 必须是 SLOT_ 开头的具名槽")
        entry = _find_zip_entry(names, "GKO")
        text = entries[entry].decode("ascii")
        pattern = rf"^G04 BEGIN {slot}\*\r?\n(?:X-?\d+Y-?\d+D0[12]\*\r?\n)+G04 END {slot}\*\r?\n"
        text, count = re.subn(pattern, "", text, flags=re.MULTILINE)
        if count != 1:
            raise CasegenError(f"{entry}: {slot} 匹配 {count} 次，期望 1 次")
        entries[entry] = text.encode("ascii")
        ziputil.write_deterministic(path, entries)
        return

    if action in ("drop_slot", "drop_drill", "shift_drill"):
        entry = _drill_entry(names)
        text = entries[entry].decode("utf-8-sig")
        lines = text.splitlines(keepends=True)
        if action == "drop_slot":
            kept = []
            removed = 0
            for line in lines:
                code = line.partition(";")[0]
                if re.search(r"G85", code, re.I):
                    removed += 1
                else:
                    kept.append(line)
            if not removed:
                raise CasegenError(f"{entry}: 没有 G85 槽孔可删除")
            entries[entry] = "".join(kept).encode("utf-8")
            ziputil.write_deterministic(path, entries)
            return
        coord_re = re.compile(r"^(X([+-]?[\d.]+))?(Y([+-]?[\d.]+))?(G85.*)?$")
        holes = []
        for line_index, line in enumerate(lines):
            code = line.partition(";")[0].strip().replace(" ", "")
            if not code or "G85" in code.upper():
                continue
            match = coord_re.match(code)
            if not match or not (match[2] or match[4]):
                continue
            if not (match[2] and match[4]):
                continue  # 仅处理完整 XY 坐标行
            if not match[1]:
                continue
            holes.append((line_index, float(match[2]), float(match[4])))
        if not holes:
            raise CasegenError(f"{entry}: 找不到完整的 XY 钻孔行")
        selected = None
        if "index" in op:
            idx = op["index"]
            if isinstance(idx, bool) or not isinstance(idx, int) or not -len(holes) <= idx < len(holes):
                raise CasegenError(f"{action}.index 越界: {idx!r}")
            selected = holes[idx]
        elif "ref" in op and "pin" in op:
            xy = _lookup_pad_xy(root, str(op["ref"]), str(op["pin"]))[0]
            tol = _number(op.get("tol_mm", 0.1), "tol_mm")
            best = min(holes, key=lambda item: math.hypot(item[1] - xy[0], item[2] - xy[1]))
            if math.hypot(best[1] - xy[0], best[2] - xy[1]) > tol:
                raise CasegenError(f"{action}: {op['ref']}.{op['pin']} 附近找不到钻孔")
            selected = best
        elif "x_mm" in op and "y_mm" in op:
            xy = (_number(op["x_mm"], "x_mm"), _number(op["y_mm"], "y_mm"))
            tol = _number(op.get("tol_mm", 0.05), "tol_mm")
            best = min(holes, key=lambda item: math.hypot(item[1] - xy[0], item[2] - xy[1]))
            dist = math.hypot(best[1] - xy[0], best[2] - xy[1])
            if dist > tol:
                raise CasegenError(f"{action}: 在 {xy} 附近 {tol} mm 内找不到钻孔（最近 {dist:.3f} mm）")
            selected = best
        elif action == "drop_drill" and len(holes) == 1:
            selected = holes[0]
        if selected is None:
            raise CasegenError(f"{action} 需要 index、x_mm/y_mm 或 ref+pin 定位钻孔")
        line_index, ox, oy = selected
        if action == "drop_drill":
            del lines[line_index]
        else:
            dx = dy = None
            if "shift_mm" in op or "delta_mm" in op:
                shift = op.get("shift_mm", op.get("delta_mm"))
                if not isinstance(shift, (list, tuple)) or len(shift) != 2:
                    raise CasegenError("shift_drill.shift_mm 必须是 [dx_mm, dy_mm]")
                dx, dy = _number(shift[0], "shift_mm[0]"), _number(shift[1], "shift_mm[1]")
            if "dx_mm" in op or "dx" in op:
                dx = _require_float(op, "dx_mm", "dx")
            if "dy_mm" in op or "dy" in op:
                dy = _require_float(op, "dy_mm", "dy")
            if dx is None and dy is None and ("to_x_mm" in op or "to_y_mm" in op):
                dx = (_number(op["to_x_mm"], "to_x_mm") - ox) if "to_x_mm" in op else 0.0
                dy = (_number(op["to_y_mm"], "to_y_mm") - oy) if "to_y_mm" in op else 0.0
            if dx is None and dy is None:
                raise CasegenError("shift_drill 需要 dx_mm/dy_mm、shift_mm 或 to_x_mm/to_y_mm")
            dx = 0.0 if dx is None else dx
            dy = 0.0 if dy is None else dy
            raw = lines[line_index]
            newline = ""
            for eol in ("\r\n", "\n", "\r"):
                if raw.endswith(eol):
                    newline = eol
                    break
            content = raw[:-len(newline)] if newline else raw
            new_x = ox + dx
            new_y = oy + dy
            def fmt_like(old_token: str, value: float) -> str:
                if "." in old_token:
                    digits = len(old_token.split(".", 1)[1])
                    return f"{value:.{digits}f}"
                return str(int(round(value)))
            match = re.search(r"X([+-]?[\d.]+)", content)
            old_x_token = match[1]
            match_y = re.search(r"Y([+-]?[\d.]+)", content)
            old_y_token = match_y[1]
            content = content[:match.start()] + "X" + fmt_like(old_x_token, new_x) + content[match.end():]
            match_y = re.search(r"Y([+-]?[\d.]+)", content)
            content = content[:match_y.start()] + "Y" + fmt_like(old_y_token, new_y) + content[match_y.end():]
            lines[line_index] = content + newline
        entries[entry] = "".join(lines).encode("utf-8")
        ziputil.write_deterministic(path, entries)
        return

    raise CasegenError(f"未知 gerber_op 动作: {action!r}")


def op_gerber_op(root: Path, path: Path, op: dict) -> None:
    action = None
    for key in ("action", "kind", "subop", "mode", "gerber_op"):
        if isinstance(op.get(key), str) and ("layer" in op or key == "action"):
            action = op[key]
            break
    if action is None:
        for key in ("action", "kind", "subop", "mode", "gerber_op"):
            if isinstance(op.get(key), str):
                action = op[key]
                break
    if not action or action == "gerber_op":
        raise CasegenError("gerber_op 缺少 action（add_flash/add_trace/drop_layer/unmirror_gbo/"
                           "shrink_paste/drop_slot/drop_drill/shift_drill）")
    _gerber_op(root, path, action, op)


def op_regen_gerber(root: Path, path: Path, op: dict) -> None:
    try:
        from . import gerber_synth  # 延迟 import
    except Exception as exc:
        raise CasegenError(
            "regen_gerber 需要 cases/_lib/gerber_synth.py（缺失或导入失败）: " + str(exc)
        ) from exc
    if not hasattr(gerber_synth, "write_package"):
        raise CasegenError("gerber_synth 缺少 write_package(project_dir, zip_path, pcb_path=...) 接口")
    pcb_spec = op.get("pcb", "pcb")
    pcb_path = _resolve_file(root, pcb_spec)
    gerber_synth.write_package(root / "good", path, pcb_path=pcb_path)


# ---------------------------------------------------------------------------
# 文件定位
# ---------------------------------------------------------------------------

def _resolve_file(root: Path, spec: str | Path) -> Path:
    if isinstance(spec, Path):
        text = str(spec)
    elif isinstance(spec, str):
        text = spec.strip()
    else:
        raise CasegenError(f"非法 file 字段: {spec!r}")
    text = text.replace("{case}", "").replace("{good}", "good/").lstrip("/\\")
    alias = text.lower()
    good = root / "good"
    rules = root / "rules"
    if alias in ("sch", "schematic", "esch2"):
        hits = sorted(good.rglob("*.esch2"))
        if len(hits) == 1:
            return hits[0]
        if not hits:
            raise CasegenError(f"{root}: 找不到 .esch2 文件")
        raise CasegenError(f"{root}: 存在多个 .esch2 文件: {[p.name for p in hits]}")
    if alias in ("pcb", "epcb2"):
        hits = sorted(good.rglob("*.epcb2"))
        if len(hits) == 1:
            return hits[0]
        if not hits:
            raise CasegenError(f"{root}: 找不到 .epcb2 文件")
        raise CasegenError(f"{root}: 存在多个 .epcb2 文件: {[p.name for p in hits]}")
    if alias in ("index", "eprj3", "project"):
        hits = sorted(good.glob("*.eprj3"))
        if hits:
            return hits[0]
        hits = sorted(good.rglob("*.eprj3"))
        if hits:
            return hits[0]
        raise CasegenError(f"{root}: 找不到 .eprj3 索引文件")
    if alias in ("rules", "yaml", "rules.yaml"):
        hits = sorted(rules.glob("*.yaml")) + sorted(rules.glob("*.yml")) + sorted(rules.glob("*.json"))
        if len(hits) == 1:
            return hits[0]
        if not hits:
            raise CasegenError(f"{root}: rules/ 下找不到规则文件")
        raise CasegenError(f"{root}: rules/ 下存在多个规则文件: {[p.name for p in hits]}")
    if alias in ("bom", "cpl", "bom_csv", "cpl_csv"):
        folder = good / "ext"
        hits = sorted(p for p in folder.glob("*.csv") if alias.startswith("bom") == ("bom" in p.name.lower())
                      and alias.startswith("cpl") == ("cpl" in p.name.lower()))
        if not hits:
            raise CasegenError(f"{root}: ext/ 下找不到 {alias} CSV")
        if len(hits) > 1 and alias in ("bom", "cpl"):
            # 优先 *_good.csv 或包含 good 的规范命名。
            good_named = [p for p in hits if "good" in p.name.lower()]
            if len(good_named) == 1:
                return good_named[0]
        if len(hits) != 1:
            raise CasegenError(f"{root}: ext/ 下 {alias} CSV 不唯一: {[p.name for p in hits]}")
        return hits[0]
    if alias == "gerber":
        hits = sorted(good.rglob("*.zip"))
        if len(hits) == 1:
            return hits[0]
        if not hits:
            candidate = good / "gerber" / "gerber.zip"
            if candidate.parent.is_dir():
                return candidate
            raise CasegenError(f"{root}: 找不到 Gerber ZIP")
        raise CasegenError(f"{root}: 存在多个 Gerber ZIP: {[p.name for p in hits]}")
    candidates = []
    for base in (root, good):
        candidate = (base / text).resolve()
        try:
            candidate.relative_to(root.resolve())
        except ValueError:
            raise CasegenError(f"文件路径越出物化目录: {spec!r}")
        candidates.append(candidate)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    # 允许 "ext/xxx.csv" 或 "gerber/xxx.zip" 这类相对 good 的写法（上一轮已覆盖）；
    # 对尚未存在的 gerber 目标仅返回 root/good 下的候选路径。
    if text.lower().startswith("gerber/") or text.lower().endswith(".zip"):
        return candidates[1]
    raise CasegenError(f"找不到文件: {spec!r}（已尝试 {[str(c) for c in candidates]}）")


# ---------------------------------------------------------------------------
# 变体定义与物化入口
# ---------------------------------------------------------------------------

def _variant_list(case_dir: Path) -> list[dict]:
    for candidate in (case_dir / "expected" / "variants.json", case_dir / "variants.json"):
        if candidate.is_file():
            try:
                data = json.loads(candidate.read_text(encoding="utf-8-sig"))
            except json.JSONDecodeError as exc:
                raise CasegenError(f"{candidate}: 不是合法 JSON: {exc}") from exc
            break
    else:
        raise CasegenError(f"{case_dir}: 找不到 expected/variants.json")
    if isinstance(data, dict):
        raw = data.get("variants", data.get("cases"))
    else:
        raw = data
    if isinstance(raw, dict):
        items = []
        for key, value in raw.items():
            if isinstance(value, dict):
                item = dict(value)
                item.setdefault("id", key)
                items.append(item)
        return items
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    raise CasegenError(f"{case_dir}: variants.json 结构不支持")


def _find_variant(case_dir: Path, variant_id: str) -> dict:
    variants = _variant_list(case_dir)
    for variant in variants:
        if str(variant.get("id", "")) == str(variant_id):
            return variant
    names = [str(v.get("id", "?")) for v in variants]
    raise CasegenError(f"{case_dir}: 找不到变体 {variant_id!r}（现有: {names[:20]}...）")


def _case_dir_for_meta(case_dir: Path) -> str:
    return case_dir.name


def apply_op(root: Path, op: dict) -> str:
    """执行单个 op，返回 op 名称；出错抛 CasegenError。"""
    if not isinstance(op, dict):
        raise CasegenError(f"op 必须是映射: {op!r}")
    name = str(op.get("op", "")).strip()
    if not name:
        raise CasegenError(f"op 缺少 op 字段: {op!r}")
    root = Path(root)
    if name in ("attr", "dup_component", "drop_component", "set_pad_net", "add_via",
                "add_line", "add_trace", "resize_line", "resize_trace", "drop_record",
                "move_pad", "dup_string"):
        if "file" not in op:
            raise CasegenError(f"{name} 缺少 file")
        path = _resolve_file(root, op["file"])
        fdoc = _load_lceda(path)
        doc_filter = _doc_filter_for(path, op.get("doc"))
        if name == "attr":
            op_attr(fdoc, op, doc_filter)
        elif name == "dup_component":
            op_dup_component(fdoc, op, doc_filter)
        elif name == "drop_component":
            op_drop_component(fdoc, op, doc_filter)
        elif name == "set_pad_net":
            op_set_pad_net(fdoc, op, doc_filter)
        elif name == "add_via":
            op_add_via(fdoc, op, doc_filter)
        elif name in ("add_line", "add_trace"):
            op_add_line(fdoc, op, doc_filter)
        elif name in ("resize_line", "resize_trace"):
            op_resize_line(fdoc, op, doc_filter)
        elif name == "drop_record":
            op_drop_record(fdoc, op, doc_filter)
        elif name == "dup_string":
            op_dup_string(fdoc, op, doc_filter)
        elif name == "move_pad":
            op_move_pad(fdoc, op, doc_filter)
        fdoc.save()
        return name
    if name in ("csv_patch", "csv_drop", "csv_dup", "csv_append"):
        if "file" not in op:
            raise CasegenError(f"{name} 缺少 file")
        path = _resolve_file(root, op["file"])
        if name == "csv_patch":
            op_csv_patch(path, op)
        elif name == "csv_drop":
            op_csv_drop(path, op)
        elif name == "csv_dup":
            op_csv_dup(path, op)
        else:
            op_csv_append(path, op)
        return name
    if name in ("yaml_patch", "yaml_delete", "yaml_add"):
        if "file" not in op:
            raise CasegenError(f"{name} 缺少 file")
        path = _resolve_file(root, op["file"])
        if name == "yaml_patch":
            op_yaml_patch(path, op)
        elif name == "yaml_delete":
            op_yaml_delete(path, op)
        else:
            op_yaml_add(path, op)
        return name
    if name == "gerber_op":
        path = _resolve_file(root, op.get("file", "gerber"))
        if "action" not in op and "kind" not in op and "subop" not in op and "mode" not in op:
            # 支持 op = "gerber_op" 且以 "gerber_op": "add_flash" 传子动作
            pass
        op_gerber_op(root, path, op)
        return name
    if name.startswith("gerber_") and name[7:] in (
        "add_flash", "add_trace", "drop_layer", "unmirror_gbo", "shrink_paste",
        "drop_slot", "drop_drill", "shift_drill",
    ):
        action = name[7:]
        extended = dict(op)
        extended["action"] = action
        path = _resolve_file(root, extended.get("file", "gerber"))
        _gerber_op(root, path, action, extended)
        return name
    if name == "regen_gerber":
        path = _resolve_file(root, op.get("file", "gerber"))
        op_regen_gerber(root, path, op)
        return name
    raise CasegenError(f"未知 op: {name!r}")


def apply_ops(root: Path, ops: list) -> list[str]:
    if ops is None:
        return []
    if not isinstance(ops, list):
        raise CasegenError("ops 必须是数组")
    executed: list[str] = []
    for index, op in enumerate(ops):
        try:
            executed.append(apply_op(root, op))
        except CasegenError as exc:
            raise CasegenError(f"op#{index} ({op.get('op') if isinstance(op, dict) else '?'}): {exc}") from exc
    return executed


def materialize(case_dir: str | Path, variant_id: str, dest: str | Path | None = None):
    """复制 good/ 与 rules/ 到临时目录并顺序执行变体的 ops。

    返回 ``(Path(dest_root), meta)``；``meta`` 含 id/title/ops/argv/expect/dest。
    不写入 ``case_dir``；若给出 ``dest`` 且目录非空则拒绝覆盖。
    """
    case_path = Path(case_dir).resolve()
    good = case_path / "good"
    if not good.is_dir():
        raise CasegenError(f"{case_path}: 缺少 good/ 目录")
    variant = _find_variant(case_path, str(variant_id))
    ops = variant.get("ops", [])
    if not isinstance(ops, list):
        raise CasegenError(f"变体 {variant_id}: ops 必须是数组")
    if dest is None:
        target = Path(tempfile.mkdtemp(prefix=f"eprj3-casegen-{case_path.name}-{variant_id}-"))
    else:
        target = Path(dest).resolve()
        if target.exists():
            if not target.is_dir():
                raise CasegenError(f"目标路径已存在且不是目录: {target}")
            if any(target.iterdir()):
                raise CasegenError(f"目标目录非空，拒绝覆盖: {target}")
        else:
            target.mkdir(parents=True, exist_ok=True)
    shutil.copytree(good, target / "good")
    rules = case_path / "rules"
    if rules.is_dir():
        shutil.copytree(rules, target / "rules")
    executed = apply_ops(target, ops)
    meta = {
        "case": _case_dir_for_meta(case_path),
        "id": str(variant.get("id", variant_id)),
        "title": str(variant.get("title", "")),
        "ops": executed,
        "op_count": len(executed),
        "argv": variant.get("argv"),
        "expect": variant.get("expect"),
        "dest": str(target),
    }
    return target, meta


__all__ = [
    "CasegenError", "LcedaFile", "apply_op", "apply_ops", "dump_yaml",
    "materialize", "parse_rule_token_compat",
]


def parse_rule_token_compat(token: str):  # pragma: no cover - 兼容占位，不参与物化
    from .assertions import parse_rule_token
    return parse_rule_token(token)