"""M4 用例断言器：纯函数，不打印、不退出，返回 {passed, details, failed}。

``evaluate(expected, result=None, *, exit_code=None, stdout=None, stderr=None)``

支持字段（expected 中出现的键；未出现的键不检查）：
- ``exit_code``: int 或 int 列表（命中任一即通过）
- ``must_rules``: 规则 token 列表；token 为 ``RULE``、``RULE:SEVERITY`` 或
  ``RULE:SEVERITY:CONFIDENCE``（大小写不敏感），每个 token 至少匹配一条 issue
- ``forbid_rules``: 规则 token/ID 列表；issues 中不得出现这些 rule_id
- ``exact_rules``: 规则 token 列表；issues 的 rule_id 集合必须与 token 集合完全相等，
  且每个 token（含级别/置信度）都至少匹配一条 issue
- ``counts``: 映射，如 ``{"errors": 0, "warnings": 0, "total_issues": 3}``；
  键支持 errors/warnings/ERROR/WARN/total_issues/issues，或 summary 中的任意计数键
- ``coverage_complete``: bool，对比 result["coverage"]["complete"]
- ``evidence_contains``: 规则 → evidence 子集条件。支持两种写法：
  1) 映射 ``{"RULE:SEV:CONF": {"key": value, ...}}``
  2) 列表 ``[{"rule": "RULE", "evidence": {...}}, ...]``（rule 也可写成含级别/置信度的 token）
  值按“包含”语义：dict 子集、list 元素包含（无序）、数值近似相等（1e-6 相对误差）
- ``stderr_not_contains``: str 或 str 列表；stderr 不得包含任一子串
- Case4 错误包字段（扁平或嵌套在 ``error`` 映射下均可）：
  ``error_code`` / ``error.code``、``message_contains``（str 或列表）、
  ``file_contains``、``line``、``file_line``（int / "file:line" / [file, line] / {file,line}）、
  ``schema``、``status``
- ``expect``: good.json cmd[] 风格条目 ``{"name":..., "argv":[...], "expect": {...}}``
  存在时只对该嵌套 expect 求值

非断言元数据键（argv/cmd/command/name/id/title/description/notes/timeout_s）自动忽略；
其余未知键记为失败，便于发现拼写错误。

规则 token 解析失败、字段类型错误均转为 failed 条目，不抛异常。
"""
from __future__ import annotations

import json
import math
from typing import Any, Mapping

METADATA_KEYS = {
    "argv", "cmd", "command", "name", "id", "title", "description", "notes",
    "timeout_s", "expect", "shell", "cwd", "env",
}
ASSERTION_KEYS = {
    "exit_code", "must_rules", "forbid_rules", "exact_rules", "counts",
    "coverage_complete", "evidence_contains", "stderr_not_contains",
    "error", "error_code", "message_contains", "file_contains", "line",
    "file_line", "schema", "status",
}
SEVERITIES = {"ERROR", "WARN"}
CONFIDENCES = {"CONFIRMED", "INFERRED"}


class _BadToken(ValueError):
    pass


def parse_rule_token(token: Any) -> tuple[str, str | None, str | None]:
    """解析 ``RULE[:SEVERITY[:CONFIDENCE]]``，返回 (rule_id, severity, confidence)。"""
    if isinstance(token, Mapping):
        rule = str(token.get("rule_id") or token.get("rule") or "").strip()
        sev = token.get("severity")
        conf = token.get("confidence")
        if not rule:
            raise _BadToken(f"规则 token 缺少 rule_id: {token!r}")
        return (
            rule,
            str(sev).strip().upper() if sev else None,
            str(conf).strip().upper() if conf else None,
        )
    if not isinstance(token, str):
        raise _BadToken(f"规则 token 必须是字符串或映射: {token!r}")
    parts = [part.strip() for part in token.split(":")]
    if not parts or not parts[0] or len(parts) > 3 or any(part == "" for part in parts):
        raise _BadToken(f"规则 token 格式错误: {token!r}")
    rule = parts[0]
    sev = parts[1].upper() if len(parts) >= 2 else None
    conf = parts[2].upper() if len(parts) == 3 else None
    if sev is not None and sev not in SEVERITIES:
        raise _BadToken(f"未知级别 {parts[1]!r}（允许 ERROR/WARN）")
    if conf is not None and conf not in CONFIDENCES:
        raise _BadToken(f"未知置信度 {parts[2]!r}（允许 CONFIRMED/INFERRED）")
    return rule, sev, conf


def _token_text(token: Any) -> str:
    if isinstance(token, str):
        return token
    rule, sev, conf = parse_rule_token(token)
    return ":".join(x for x in (rule, sev, conf) if x)


def _as_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return list(value)
    return [value]


def _issue_matches(issue: Mapping, token: Any) -> bool:
    rule, sev, conf = parse_rule_token(token)
    if str(issue.get("rule_id", "")) != rule:
        return False
    if sev is not None and str(issue.get("severity", "")).upper() != sev:
        return False
    if conf is not None and str(issue.get("confidence", "")).upper() != conf:
        return False
    return True


def _issue_rule(issue: Mapping) -> str:
    return str(issue.get("rule_id", ""))


def _get_issues(result: Any) -> list:
    if isinstance(result, Mapping):
        issues = result.get("issues")
        if isinstance(issues, list):
            return [item for item in issues if isinstance(item, Mapping)]
    return []


def _contains(actual: Any, expected: Any) -> bool:
    if isinstance(expected, Mapping):
        if not isinstance(actual, Mapping):
            return False
        return all(key in actual and _contains(actual[key], value) for key, value in expected.items())
    if isinstance(expected, list):
        if not isinstance(actual, list):
            return False
        return all(any(_contains(item, want) for item in actual) for want in expected)
    if isinstance(expected, bool) or isinstance(actual, bool):
        return actual is expected or actual == expected
    if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
        return math.isclose(float(actual), float(expected), rel_tol=1e-6, abs_tol=1e-9)
    return actual == expected


def _fmt(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        return repr(value)


class _Evaluator:
    def __init__(self) -> None:
        self.details: list[dict] = []
        self.failed: list[str] = []

    def add(self, field: str, ok: bool, message: str) -> None:
        self.details.append({"field": field, "ok": bool(ok), "message": message})
        if not ok:
            self.failed.append(message)

    def fail(self, field: str, message: str) -> None:
        self.add(field, False, message)

    def ok(self, field: str, message: str) -> None:
        self.add(field, True, message)


def _check_exit(ev: _Evaluator, expected: Any, exit_code: Any) -> None:
    allowed = _as_list(expected)
    if not allowed or not all(isinstance(item, int) and not isinstance(item, bool) for item in allowed):
        ev.fail("exit_code", f"exit_code 期望值必须是 int 或 int 列表: {expected!r}")
        return
    if exit_code is None:
        ev.fail("exit_code", f"缺少实际退出码（期望 {allowed}）")
    elif isinstance(exit_code, bool) or exit_code not in allowed:
        ev.fail("exit_code", f"exit_code 实际={exit_code!r} 期望={allowed}")
    else:
        ev.ok("exit_code", f"exit_code={exit_code}")


def _check_rules(ev: _Evaluator, expected: Mapping, issues: list) -> None:
    for field in ("must_rules", "forbid_rules", "exact_rules"):
        if field not in expected:
            continue
        raw = _as_list(expected[field])
        try:
            tokens = [parse_rule_token(item) for item in raw]
        except _BadToken as exc:
            ev.fail(field, f"{field} 配置错误: {exc}")
            continue
        if field == "must_rules":
            missing = []
            for item, parsed in zip(raw, tokens):
                if not any(_issue_matches(issue, item) for issue in issues):
                    missing.append(_token_text(item))
            if missing:
                ev.fail(field, f"must_rules 未命中: {', '.join(missing)}")
            else:
                ev.ok(field, f"must_rules 全部命中（{len(tokens)} 条）")
        elif field == "forbid_rules":
            forbidden = {rule for rule, _, _ in tokens}
            hits = sorted({_issue_rule(issue) for issue in issues if _issue_rule(issue) in forbidden})
            if hits:
                ev.fail(field, f"forbid_rules 出现禁止规则: {', '.join(hits)}")
            else:
                ev.ok(field, f"forbid_rules 0 命中（{len(forbidden)} 条）")
        else:  # exact_rules
            want_ids = {rule for rule, _, _ in tokens}
            got_ids = {_issue_rule(issue) for issue in issues}
            problems = []
            extra = sorted(got_ids - want_ids)
            absent = sorted(want_ids - got_ids)
            if extra:
                problems.append(f"出现未列出规则 {', '.join(extra)}")
            if absent:
                problems.append(f"缺少规则 {', '.join(absent)}")
            unmatched = [
                _token_text(item) for item, item in zip(raw, raw)
                if not any(_issue_matches(issue, item) for issue in issues)
            ]
            if unmatched:
                problems.append(f"严重度/置信度未匹配 {', '.join(unmatched)}")
            if problems:
                ev.fail(field, "exact_rules 不匹配: " + "；".join(problems))
            else:
                ev.ok(field, f"exact_rules 精确匹配（{len(got_ids)} 条）")


def _count_value(key: str, result: Mapping, issues: list) -> tuple[bool, Any]:
    summary = result.get("summary")
    summary = summary if isinstance(summary, Mapping) else {}
    errors = sum(1 for issue in issues if str(issue.get("severity", "")).upper() == "ERROR")
    warns = sum(1 for issue in issues if str(issue.get("severity", "")).upper() == "WARN")
    if key in ("errors", "error", "ERROR"):
        return True, summary.get("errors", errors)
    if key in ("warnings", "warns", "warning", "WARN"):
        return True, summary.get("warnings", warns)
    if key in ("issues", "issue_count"):
        return True, len(issues)
    if key == "total_issues":
        return True, summary.get("total_issues", len(issues))
    if key in summary:
        return True, summary[key]
    return False, None


def _check_counts(ev: _Evaluator, expected: Any, result: Any, issues: list) -> None:
    if not isinstance(expected, Mapping):
        ev.fail("counts", f"counts 必须是映射: {expected!r}")
        return
    result = result if isinstance(result, Mapping) else {}
    problems = []
    for key, want in expected.items():
        found, actual = _count_value(str(key), result, issues)
        if not found:
            problems.append(f"{key} 缺失")
        elif actual != want:
            problems.append(f"{key} 实际={actual!r} 期望={want!r}")
    if problems:
        ev.fail("counts", "counts 不符: " + "；".join(problems))
    else:
        ev.ok("counts", f"counts 匹配（{len(expected)} 项）")


def _check_coverage(ev: _Evaluator, expected: Any, result: Any) -> None:
    if not isinstance(expected, bool):
        ev.fail("coverage_complete", f"coverage_complete 期望值必须是 bool: {expected!r}")
        return
    result = result if isinstance(result, Mapping) else {}
    coverage = result.get("coverage")
    actual: Any = None
    found = False
    if isinstance(coverage, Mapping) and "complete" in coverage:
        actual, found = coverage.get("complete"), True
    elif "coverage_complete" in result:
        actual, found = result.get("coverage_complete"), True
    if not found:
        ev.fail("coverage_complete", f"结果缺少 coverage.complete（期望 {expected}）")
    elif actual is not expected and actual != expected:
        ev.fail("coverage_complete", f"coverage.complete 实际={actual!r} 期望={expected!r}")
    else:
        ev.ok("coverage_complete", f"coverage.complete={actual}")


def _normalise_evidence(expected: Any) -> list[tuple[str, dict]]:
    pairs: list[tuple[str, dict]] = []
    if isinstance(expected, Mapping):
        for key, cond in expected.items():
            if not isinstance(cond, Mapping):
                raise _BadToken(f"evidence_contains[{key!r}] 条件必须是映射")
            pairs.append((str(key), dict(cond)))
        return pairs
    if isinstance(expected, list):
        for idx, item in enumerate(expected):
            if not isinstance(item, Mapping):
                raise _BadToken(f"evidence_contains[{idx}] 必须是映射")
            token = item.get("rule_id") or item.get("rule")
            cond = item.get("evidence")
            if cond is None:
                reserved = {"rule", "rule_id", "severity", "confidence"}
                cond = {k: v for k, v in item.items() if k not in reserved}
                token = token or item.get("rule_id") or item.get("rule")
            if not token:
                raise _BadToken(f"evidence_contains[{idx}] 缺少 rule/rule_id")
            if not isinstance(cond, Mapping):
                raise _BadToken(f"evidence_contains[{idx}] evidence 必须是映射")
            if "severity" in item or "confidence" in item:
                token, sev, conf = parse_rule_token(str(token))
                token = ":".join(x for x in (token, item.get("severity"), item.get("confidence")) if x)
            pairs.append((str(token), dict(cond)))
        return pairs
    raise _BadToken(f"evidence_contains 必须是映射或列表: {expected!r}")


def _check_evidence(ev: _Evaluator, expected: Any, issues: list) -> None:
    try:
        pairs = _normalise_evidence(expected)
    except _BadToken as exc:
        ev.fail("evidence_contains", f"evidence_contains 配置错误: {exc}")
        return
    missing = []
    for token, cond in pairs:
        try:
            parse_rule_token(token)
        except _BadToken as exc:
            missing.append(f"{token}（token 错误: {exc}）")
            continue
        matched = False
        for issue in issues:
            if _issue_matches(issue, token) and _contains(issue.get("evidence") or {}, cond):
                matched = True
                break
        if not matched:
            missing.append(f"{token} {_fmt(cond)}")
    if missing:
        ev.fail("evidence_contains", "evidence 未命中: " + "；".join(missing))
    else:
        ev.ok("evidence_contains", f"evidence 全部命中（{len(pairs)} 条）")


def _check_error_fields(ev: _Evaluator, expected: Mapping, result: Any, stderr: str) -> None:
    result_map = result if isinstance(result, Mapping) else {}
    nested = expected.get("error")
    checks: dict[str, Any] = {}
    if isinstance(nested, str):
        checks["code"] = nested
    elif isinstance(nested, Mapping):
        checks.update(nested)
    elif nested is not None and "error" in expected:
        ev.fail("error", f"error 期望必须是字符串或映射: {nested!r}")
    if "error_code" in expected:
        checks["code"] = expected["error_code"]
    if "message_contains" in expected:
        checks["message_contains"] = expected["message_contains"]
    if "file_contains" in expected:
        checks["file_contains"] = expected["file_contains"]
    if "line" in expected:
        checks["line"] = expected["line"]
    if "file_line" in expected:
        checks["file_line"] = expected["file_line"]
    if "schema" in expected:
        checks["schema"] = expected["schema"]
    if "status" in expected:
        checks["status"] = expected["status"]

    for key, want in checks.items():
        field = f"error.{key}" if key not in expected or "error" in expected else key
        if key == "code":
            actual = result_map.get("code")
            if actual is None:
                actual = result_map.get("error_code")
            if actual != want:
                ev.fail(field, f"错误码实际={actual!r} 期望={want!r}")
            else:
                ev.ok(field, f"code={actual}")
        elif key == "status":
            actual = result_map.get("status")
            if actual != want:
                ev.fail(field, f"status 实际={actual!r} 期望={want!r}")
            else:
                ev.ok(field, f"status={actual}")
        elif key == "schema":
            actual = result_map.get("schema")
            if actual != want:
                ev.fail(field, f"schema 实际={actual!r} 期望={want!r}")
            else:
                ev.ok(field, f"schema={actual}")
        elif key == "message_contains":
            message = result_map.get("message")
            if not isinstance(message, str):
                ev.fail(field, f"结果缺少 message 字段（期望包含 {want!r}）")
                continue
            wants = [str(x) for x in _as_list(want)]
            missing = [x for x in wants if x not in message]
            if missing:
                ev.fail(field, f"message 缺少子串: {_fmt(missing)}；实际={message[:120]!r}")
            else:
                ev.ok(field, f"message 包含 {len(wants)} 个子串")
        elif key == "file_contains":
            actual = result_map.get("file")
            if not isinstance(actual, str) or str(want) not in actual:
                ev.fail(field, f"file 实际={actual!r} 期望包含 {want!r}")
            else:
                ev.ok(field, f"file 包含 {want!r}")
        elif key == "line":
            actual = result_map.get("line")
            if isinstance(actual, bool) or actual != want:
                ev.fail(field, f"line 实际={actual!r} 期望={want!r}")
            else:
                ev.ok(field, f"line={actual}")
        elif key == "file_line":
            _check_file_line(ev, field, want, result_map)
        else:
            ev.fail(field, f"未知 error 字段: {key!r}")


def _check_file_line(ev: _Evaluator, field: str, want: Any, result: Mapping) -> None:
    actual_file = result.get("file")
    actual_line = result.get("line")
    if isinstance(want, int) and not isinstance(want, bool):
        if actual_line != want:
            ev.fail(field, f"file_line 行号实际={actual_line!r} 期望={want!r}")
        else:
            ev.ok(field, f"line={actual_line}")
        return
    if isinstance(want, Mapping):
        want_file = want.get("file")
        want_line = want.get("line")
    elif isinstance(want, (list, tuple)) and len(want) == 2:
        want_file, want_line = want
    elif isinstance(want, str):
        head, sep, tail = want.rpartition(":")
        if sep and tail.isdigit():
            want_file, want_line = head, int(tail)
        else:
            want_file, want_line = want, None
    else:
        ev.fail(field, f"file_line 期望格式不支持: {want!r}")
        return
    problems = []
    if want_file is not None and (not isinstance(actual_file, str) or str(want_file) not in actual_file):
        problems.append(f"file 实际={actual_file!r} 期望包含 {want_file!r}")
    if want_line is not None and actual_line != want_line:
        problems.append(f"line 实际={actual_line!r} 期望={want_line!r}")
    if problems:
        ev.fail(field, "file_line 不符: " + "；".join(problems))
    else:
        ev.ok(field, f"file={actual_file!r} line={actual_line!r}")


def _check_stderr(ev: _Evaluator, expected: Any, stderr: str) -> None:
    wants = [str(x) for x in _as_list(expected)]
    text = stderr if isinstance(stderr, str) else ""
    hits = [x for x in wants if x in text]
    if hits:
        ev.fail("stderr_not_contains", f"stderr 出现禁止子串: {_fmt(hits)}")
    else:
        ev.ok("stderr_not_contains", f"stderr 未出现 {len(wants)} 个禁止子串")


def _evaluate(expected: Mapping, result: Any, exit_code: Any, stderr: str) -> dict:
    ev = _Evaluator()
    issues = _get_issues(result)

    if "exit_code" in expected:
        _check_exit(ev, expected["exit_code"], exit_code)
    elif exit_code is not None and not any(k in expected for k in ASSERTION_KEYS):
        # 没有任何断言字段时只默认要求 exit_code == 0，避免空期望静默通过。
        _check_exit(ev, 0, exit_code)

    for field in ("must_rules", "forbid_rules", "exact_rules"):
        if field in expected:
            _check_rules(ev, {field: expected[field]}, issues)
    if "counts" in expected:
        _check_counts(ev, expected["counts"], result, issues)
    if "coverage_complete" in expected:
        _check_coverage(ev, expected["coverage_complete"], result)
    if "evidence_contains" in expected:
        _check_evidence(ev, expected["evidence_contains"], issues)
    if "stderr_not_contains" in expected:
        _check_stderr(ev, expected["stderr_not_contains"], stderr)

    error_keys = {"error", "error_code", "message_contains", "file_contains", "line",
                  "file_line", "schema", "status"}
    if any(key in expected for key in error_keys):
        _check_error_fields(ev, expected, result, stderr)

    unknown = sorted(
        key for key in expected
        if key not in ASSERTION_KEYS and key not in METADATA_KEYS
    )
    if unknown:
        ev.fail("expected", f"未知断言字段: {', '.join(unknown)}")

    if not ev.details:
        ev.fail("expected", "期望为空，未执行任何断言")
    return {"passed": not ev.failed, "details": ev.details, "failed": list(ev.failed)}


def evaluate(
    expected: Mapping[str, Any],
    result: Any = None,
    *,
    exit_code: int | None = None,
    stdout: str | None = None,
    stderr: str | None = None,
) -> dict[str, Any]:
    """按 expected 断言实际结果；返回 ``{"passed": bool, "details": [...], "failed": [...]}``。

    - ``expected``: 断言字典；good.json cmd[] 条目（含 ``expect`` 映射）会自动取嵌套 expect。
    - ``result``: 已解析的 JSON 对象（check/fix-plan 报告或错误包）；若为 None 且给了
      ``stdout``，尝试解析 stdout 中的 JSON（整段或最后一个 ``{`` 开头的非空行）。
    - ``exit_code``: 进程退出码。
    - ``stderr``: 进程 stderr 文本。
    """
    if not isinstance(expected, Mapping):
        return {
            "passed": False,
            "details": [{"field": "expected", "ok": False, "message": f"expected 必须是映射: {type(expected).__name__}"}],
            "failed": [f"expected 必须是映射: {type(expected).__name__}"],
        }
    if "expect" in expected and isinstance(expected["expect"], Mapping):
        expected = expected["expect"]

    parsed = result
    if parsed is None and isinstance(stdout, str) and stdout.strip():
        parsed = _parse_stdout_json(stdout)

    return _evaluate(expected, parsed, exit_code, stderr or "")


def _parse_stdout_json(stdout: str) -> Any:
    text = stdout.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        pass
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except (ValueError, TypeError):
                continue
    return None


def evaluate_cli(
    expected: Mapping[str, Any],
    *,
    exit_code: int | None,
    stdout: str = "",
    stderr: str = "",
) -> dict[str, Any]:
    """便捷入口：从 CLI 的 stdout/stderr 解析 JSON 并交给 :func:`evaluate`。"""
    return evaluate(expected, None, exit_code=exit_code, stdout=stdout, stderr=stderr)