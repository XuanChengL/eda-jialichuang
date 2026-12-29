#!/usr/bin/env python3
"""Offline evaluator for one compat_bench attempt (pure standard library)."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT), str(ROOT / "src")]
_prev = sys.dont_write_bytecode
try:
    sys.dont_write_bytecode = True
    from cases._lib import casegen
finally:
    sys.dont_write_bytecode = _prev

BENCH = ROOT / "cases" / "compat_bench"
BUDGET_TOKENS = 3200
MAX_TOOLS = 3
TIMEOUT_MS = 180_000
RUNS = ROOT / "evals" / "compat" / "runs"


def strict_json(text):
    """Reject silently overwritten fields and non-interoperable JSON values."""
    def pairs(items):
        obj = {}
        for key, value in items:
            if key in obj:
                raise ValueError("JSON 字段重复")
            obj[key] = value
        return obj

    def number(value):
        result = float(value)
        if not math.isfinite(result):
            raise ValueError("数值超出有限范围")
        return result

    value = json.loads(text, object_pairs_hook=pairs, parse_constant=number, parse_float=number)
    json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return value


def input_digest(directory=BENCH):
    """Hash only the inputs made available to the host, including their paths."""
    directory = Path(directory)
    files = [p for p in (directory / "faulted").rglob("*") if p.is_file()]
    files.append(directory / "rules" / "compat.yaml")
    digest = hashlib.sha256()
    for path in sorted(files, key=lambda p: p.relative_to(directory).as_posix()):
        digest.update(path.relative_to(directory).as_posix().encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def finite(value):
    return type(value) in (int, float) and -sys.float_info.max <= value <= sys.float_info.max


# ----------------------------- minimal JSON Schema -----------------------------
def validate(value, schema, path="$"):
    """Return list of human-readable errors for the supported subset."""
    errs = []
    types = schema.get("type")
    if types:
        opts = types if isinstance(types, list) else [types]
        ok = False
        for t in opts:
            if t == "object" and isinstance(value, dict): ok = True
            elif t == "array" and isinstance(value, list): ok = True
            elif t == "string" and isinstance(value, str): ok = True
            elif t == "integer" and isinstance(value, int) and not isinstance(value, bool): ok = True
            elif t == "number" and finite(value): ok = True
            elif t == "boolean" and isinstance(value, bool): ok = True
            elif t == "null" and value is None: ok = True
        if not ok:
            return [f"{path}: 期望类型 {types}，实际 {type(value).__name__}"]
    if "enum" in schema and value not in schema["enum"]:
        errs.append(f"{path}: 不在枚举 {schema['enum']}")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errs.append(f"{path}: 长度 < {schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errs.append(f"{path}: 长度 > {schema['maxLength']}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errs.append(f"{path}: < minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errs.append(f"{path}: > maximum {schema['maximum']}")
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            errs.append(f"{path}: <= exclusiveMinimum {schema['exclusiveMinimum']}")
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errs.append(f"{path}: 元素数 < {schema['minItems']}")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errs.append(f"{path}: 元素数 > {schema['maxItems']}")
        if "items" in schema:
            for i, item in enumerate(value):
                errs.extend(validate(item, schema["items"], f"{path}[{i}]"))
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                errs.append(f"{path}: 缺少必填 {key}")
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            for key in value:
                if key not in props:
                    errs.append(f"{path}: 不允许字段 {key}")
        for key, sub in props.items():
            if key in value:
                errs.extend(validate(value[key], sub, f"{path}.{key}"))
    return errs


def load_json(path, label):
    try:
        obj = strict_json(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError(f"{label} 无法解析: {exc}") from exc
    return obj


# ----------------------------- scoring helpers -----------------------------
def norm_point(p):
    return [float(p[0]), float(p[1])]


def near(a, b, tol=0.05):
    return math.dist(a, b) <= tol


def check_action(action, defect_rule):
    """Validate one proposed fix action; return (ok, op_for_casegen|None, reason)."""
    if not isinstance(action, dict):
        return False, None, "action 非对象"
    target = action.get("target")
    params = action.get("parameters")
    if not isinstance(target, dict) or not isinstance(params, dict):
        return False, None, "target/parameters 非对象"
    net, layer = target.get("net"), target.get("layer")
    width = params.get("width_mm")
    if not isinstance(width, (int, float)) or isinstance(width, bool) or not math.isfinite(width) or width <= 0:
        return False, None, "width_mm 非法"
    if defect_rule == "POWER_PATH_DISCONNECTED":
        if action.get("action") != "add_trace" or net != "V5" or layer != 1:
            return False, None, "F1 需 add_trace V5 layer 1"
        if width < 0.30 - 1e-6:
            return False, None, f"F1 宽度 {width} < 0.30"
        if "points" in target and ("from" in target or "to" in target):
            return False, None, "F1 不能同时给出 points 和 from/to"
        pts = target.get("points") or ([target.get("from"), target.get("to")] if target.get("from") and target.get("to") else None)
        if not isinstance(pts, list) or len(pts) < 2:
            return False, None, "F1 缺少 points"
        pts = [norm_point(p) for p in pts]
        if not (near(pts[0], [18, 10]) and near(pts[-1], [22, 10]) or near(pts[0], [22, 10]) and near(pts[-1], [18, 10])):
            return False, None, "F1 端点须为 (18,10) 与 (22,10)"
        if any(abs(y - 10.0) > 1e-6 for _, y in pts):
            return False, None, "F1 需沿 y=10 直线"
        xs = [x for x, _ in pts]
        if any((b - a) * (xs[-1] - xs[0]) <= 0 for a, b in zip(xs, xs[1:])):
            return False, None, "F1 点序列需单调且不重复"
        op = {"op": "add_trace", "file": "pcb", "net": "V5", "layer": 1, "points": pts, "width_mm": width}
        return True, op, "ok"
    if defect_rule == "IPC2221_NECK_BOTTLENECK":
        if action.get("action") != "resize_trace" or net != "V33" or layer != 1:
            return False, None, "F2 需 resize_trace V33 layer 1"
        if width < 0.2208 - 1e-4:
            return False, None, f"F2 宽度 {width} < 0.2208"
        frm, to = target.get("from"), target.get("to")
        if "points" in target:
            return False, None, "F2 仅接受 from/to"
        if not (isinstance(frm, list) and isinstance(to, list)):
            return False, None, "F2 缺少 from/to"
        frm, to = norm_point(frm), norm_point(to)
        if not ((near(frm, [9, 6]) and near(to, [16, 6])) or (near(frm, [16, 6]) and near(to, [9, 6]))):
            return False, None, "F2 端点须为 (9,6) 与 (16,6)"
        op = {"op": "resize_trace", "file": "pcb", "net": "V33", "layer": 1,
              "from": frm, "to": to, "width_mm": width}
        return True, op, "ok"
    return False, None, f"未知 defect_rule {defect_rule}"


def canonical_resize(root, op):
    """Pin resize predicate to the exact LINE body, like run_cases.canonical_op."""
    from eprj3_signoff.records import iter_records

    def same(body, a, b):
        p = [[body["startX"] * 0.0254, body["startY"] * 0.0254], [body["endX"] * 0.0254, body["endY"] * 0.0254]]
        return (near(p[0], a, 1e-3) and near(p[1], b, 1e-3)
                or near(p[0], b, 1e-3) and near(p[1], a, 1e-3))
    pcb = next(Path(root).rglob("*.epcb2"))
    matches = [rec.body for rec in iter_records(pcb)
               if rec.type == "LINE" and rec.body and rec.body.get("netName") == "V33"
               and rec.body.get("layerId") == 1 and same(rec.body, op["from"], op["to"])]
    if len(matches) != 1:
        raise ValueError(f"F2 定位到 {len(matches)} 条 LINE，期望 1")
    out = dict(op)
    out["pred"] = {k: matches[0][k] for k in ("netName", "layerId", "startX", "startY", "endX", "endY")}
    return out


def run_check(work):
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHONUTF8="1")
    argv = [sys.executable, "-m", "eprj3_signoff.cli", "check", str(work / "good"),
            "--rules", str(work / "rules" / "compat.yaml"), "--json", "--compact"]
    proc = subprocess.run(argv, cwd=ROOT, env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)
    data = None
    try:
        data = json.loads(proc.stdout.strip())
    except ValueError:
        pass
    return proc.returncode, data, proc.stderr[-500:]


def closure(spec, answer_actions):
    """Apply whitelisted model actions to a temp copy and recheck."""
    defects = [d["rule_id"] for d in spec["defects"]]
    chosen, errors = {}, []
    if len(answer_actions) != len(defects):
        return dict(fix_closure=False, fix_errors=["每个缺陷只接受一个修复动作"], recheck=None)
    for rule in defects:
        candidates = [a for a in answer_actions if isinstance(a, dict) and a.get("defect_rule_id") == rule]
        if len(candidates) != 1:
            errors.append(f"{rule} 应有且仅有一个修复动作")
            continue
        good, op, why = check_action(candidates[0], rule)
        if good:
            chosen[rule] = op
        else:
            errors.append(f"{rule}: {why}")
    if len(chosen) != len(defects):
        return dict(fix_closure=False, fix_errors=errors, recheck=None)
    with tempfile.TemporaryDirectory(prefix="eprj3-compat-eval-") as td:
        work = Path(td)
        shutil.copytree(BENCH / "faulted", work / "good")
        (work / "rules").mkdir()
        shutil.copyfile(BENCH / "rules" / "compat.yaml", work / "rules" / "compat.yaml")
        try:
            for rule in defects:
                op = chosen[rule]
                if op["op"] == "resize_trace":
                    op = canonical_resize(work, op)
                casegen.apply_op(work, op)
            code, data, err = run_check(work)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"应用/复检异常: {exc}")
            return dict(fix_closure=False, fix_errors=errors, recheck=None)
    issues = (data or {}).get("issues", [])
    remaining = sorted({i.get("rule_id") for i in issues if i.get("rule_id")})
    ok = code == 0 and data is not None and data.get("status") == "PASS" and not issues and not any(r in remaining for r in defects)
    if not ok:
        errors.append(f"复检 exit={code} remaining={remaining}")
    return dict(fix_closure=bool(ok), fix_errors=errors,
                recheck=dict(exit_code=code, status=(data or {}).get("status"), remaining_rule_ids=remaining,
                             issue_count=len(issues), stderr_tail=err if code not in (0, 1) else ""))


def attribution(spec, answer_defects):
    total = len(spec["defects"]) * 4
    correct = 0
    details = []
    for want in spec["defects"]:
        cands = [d for d in answer_defects if isinstance(d, dict) and d.get("rule_id") == want["rule_id"]]
        got = cands[0] if cands else {}
        c_rule = 1 if cands else 0
        c_refs = 1 if isinstance(got.get("designators"), list) and sorted(map(str, got["designators"])) == sorted(want.get("designators", [])) else 0
        xy = got.get("xy_mm")
        c_xy = 0
        if isinstance(xy, list) and len(xy) == 2 and all(isinstance(v, (int, float)) and math.isfinite(v) for v in xy):
            c_xy = 1 if math.dist(xy, want["xy_mm"]) <= want.get("xy_tol_mm", 0.5) else 0
        c_sc = 1 if got.get("severity") == want["severity"] and got.get("confidence") == want["confidence"] else 0
        score = c_rule + c_refs + c_xy + c_sc
        correct += score
        details.append(dict(rule_id=want["rule_id"], matched=bool(cands), rule_id_ok=c_rule,
                            designators_ok=c_refs, xy_ok=c_xy, severity_confidence_ok=c_sc))
    return correct / total, correct, total, details


def evaluate(answer_path, meta):
    spec = load_json(BENCH / "expected" / "faulted.json", "faulted.json")
    schema = load_json(BENCH / "expected" / "fix_actions.schema.json", "fix_actions.schema.json")
    raw = Path(answer_path).read_bytes().decode("utf-8-sig")
    record = {
        "schema": "eprj3-signoff/compat-run@1",
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "provider": meta.get("provider"), "model": meta.get("model"),
        "tool_surface": meta.get("tool_surface"), "attempt": meta.get("attempt"),
        "meta": {k: meta.get(k) for k in ("prompt_tokens", "completion_tokens", "elapsed_ms", "tool_calls",
                                          "provider_response_id", "endpoint", "temperature", "tokens_estimated",
                                          "retry_reason")},
        "answer_sha256": hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest(),
        "prompt_sha256": hashlib.sha256((ROOT / "evals/compat/prompts/benchmark_prompt.md").read_bytes()).hexdigest(),
        "case_commit": meta.get("case_commit"),
        "input_sha256": input_digest(),
    }
    answer, json_valid, json_error = None, False, None
    try:
        answer = strict_json(raw)
        if not isinstance(answer, dict):
            raise ValueError("顶层必须是 JSON 对象")
        json_valid = True
    except (ValueError, RecursionError) as exc:
        json_error = str(exc)
    if json_valid:
        schema_errors = validate(answer, schema)
        if schema_errors:
            json_valid = False
            json_error = "; ".join(schema_errors[:5])
    answer_defects = answer.get("defects", []) if json_valid and isinstance(answer.get("defects"), list) else []
    answer_actions = answer.get("fix_actions", []) if json_valid and isinstance(answer.get("fix_actions"), list) else []
    if json_valid:
        acc, correct, total, attr_details = attribution(spec, answer_defects)
        clos = closure(spec, answer_actions)
    else:
        acc, correct, total, attr_details = 0.0, 0, len(spec["defects"]) * 4, []
        clos = dict(fix_closure=False, fix_errors=["JSON/结构非法，未执行闭环"], recheck=None)
    meta_tool = meta.get("tool_discovery")
    meta_rate = meta.get("param_format_rate")
    tool_calls = meta.get("tool_calls")
    ptok, ctok = meta.get("prompt_tokens"), meta.get("completion_tokens")
    tokens = ptok + ctok if all(type(n) is int and n >= 0 for n in (ptok, ctok)) else None
    elapsed = meta.get("elapsed_ms")
    has_calls = type(tool_calls) is int and tool_calls > 0
    budget_ok = bool(tokens is not None and 0 < tokens < BUDGET_TOKENS
                     and has_calls and tool_calls <= MAX_TOOLS
                     and finite(elapsed) and 0 <= elapsed <= TIMEOUT_MS)
    tool_disc_ok = meta_tool is True and has_calls
    param_ok = finite(meta_rate) and meta_rate == 1.0
    exact = correct == total and len(answer_defects) == len(spec["defects"])
    overall = bool(json_valid and tool_disc_ok and param_ok and exact and clos["fix_closure"] and budget_ok)
    stage = None
    if not overall:
        if meta.get("retry_reason") and tokens is None:
            stage = "provider_error"
        elif isinstance(elapsed, (int, float)) and elapsed > TIMEOUT_MS:
            stage = "timeout"
        elif not tool_disc_ok:
            stage = "discovery"
        elif not param_ok:
            stage = "params"
        elif not json_valid:
            stage = "parse"
        elif not exact:
            stage = "attribution"
        elif not clos["fix_closure"]:
            stage = "fix_closure"
        else:
            stage = "budget"
    record.update(dict(
        tokens=dict(prompt=ptok, completion=ctok, total=tokens, estimated=meta.get("tokens_estimated")),
        tool_calls=tool_calls, elapsed_ms=elapsed,
        json_valid=json_valid, json_error=json_error,
        tool_discovery=tool_disc_ok, param_format_rate=meta_rate,
        attribution_accuracy=acc, attribution_exact=exact, attribution_correct=correct, attribution_total=total, attribution_details=attr_details,
        fix_closure=clos["fix_closure"], fix_errors=clos["fix_errors"], recheck=clos["recheck"],
        budget_ok=budget_ok, overall_pass=overall, result="PASS" if overall else "FAIL", failure_stage=stage,
        raw_answer=raw,
    ))
    return record


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--answer", required=True)
    ap.add_argument("--meta")
    ap.add_argument("--write-run", action="store_true")
    ap.add_argument("--out", help="显式指定 run 记录输出路径")
    args = ap.parse_args(argv)
    try:
        meta = load_json(args.meta, "meta") if args.meta else {}
        if not isinstance(meta, dict):
            raise ValueError("meta 必须是 JSON 对象")
        if args.out and (args.write_run or Path(args.out).resolve().is_relative_to(RUNS.resolve())):
            raise ValueError("本地 --out 不能写入 runs/ 或与 --write-run 同用")
        if args.write_run:
            for key in ("provider", "model", "tool_surface"):
                val = meta.get(key)
                if not isinstance(val, str) or val.strip().casefold() in ("", "fixture", "local", "mock", "unknown"):
                    raise ValueError(f"正式存档需要真实的 {key}")
            if meta["tool_surface"] not in ("mcp", "cli", "skill"):
                raise ValueError("未知的工具接口")
            if not meta.get("provider_response_id") and not meta.get("retry_reason"):
                raise ValueError("缺少实际响应 ID 或基础设施故障说明")
        record = evaluate(args.answer, meta)
    except (OSError, ValueError) as exc:
        print(f"评测失败: {exc}", file=sys.stderr)
        return 2
    text = json.dumps(record, ensure_ascii=False, indent=2) + "\n"
    if args.out or args.write_run:
        if args.out:
            target = Path(args.out)
        else:
            provider, model = (re.sub(r"[^\w-]", "_", meta[k])[:64] for k in ("provider", "model"))
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            target = RUNS / f"{provider}-{model}-{stamp}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("x" if args.write_run else "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
        try:
            shown = target.resolve().relative_to(ROOT)
        except ValueError:
            shown = target
        print(f"WROTE {shown}")
    print(f"RESULT {record['result']} stage={record['failure_stage']} attribution={record['attribution_correct']}/{record['attribution_total']} closure={record['fix_closure']} budget_ok={record['budget_ok']}")
    return 0 if record["overall_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
