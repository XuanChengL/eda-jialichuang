"""cases._lib.assertions 断言器单测（自包含，不依赖真实 cases/ 案例）。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "src")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from cases._lib import assertions  # noqa: E402


def make_issue(rule_id, severity="ERROR", confidence="CONFIRMED", **extra):
    issue = {"rule_id": rule_id, "severity": severity, "confidence": confidence,
             "designators": extra.pop("designators", ["U1"]),
             "nets": extra.pop("nets", ["SIG"]),
             "detail": extra.pop("detail", "detail"),
             "evidence": extra.pop("evidence", {})}
    issue.update(extra)
    return issue


def make_report(issues, *, errors=None, warnings=None, total=None, coverage=True, **extra):
    if errors is None:
        errors = sum(1 for item in issues if item.get("severity") == "ERROR")
    if warnings is None:
        warnings = sum(1 for item in issues if item.get("severity") == "WARN")
    report = {
        "schema": "eprj3-signoff/check@1",
        "status": "FAIL" if errors else ("WARN" if warnings else "PASS"),
        "summary": {"errors": errors, "warnings": warnings,
                    "total_issues": len(issues) if total is None else total},
        "issues": issues,
        "coverage": {"complete": coverage},
    }
    report.update(extra)
    return report


class AssertionsTest(unittest.TestCase):
    def assertPass(self, result, msg=None):
        self.assertTrue(result["passed"], msg or result)
        self.assertEqual(result["failed"], [], result)

    def assertFail(self, result, needle=None):
        self.assertFalse(result["passed"], result)
        self.assertTrue(result["failed"], result)
        if needle:
            self.assertTrue(any(needle in text for text in result["failed"]), result)

    # -- exit_code ---------------------------------------------------------
    def test_exit_code_positive_and_negative(self):
        self.assertPass(assertions.evaluate({"exit_code": 0}, exit_code=0))
        self.assertPass(assertions.evaluate({"exit_code": [0, 1]}, exit_code=1))
        self.assertFail(assertions.evaluate({"exit_code": 0}, exit_code=1), "exit_code")
        self.assertFail(assertions.evaluate({"exit_code": 0}), "缺少实际退出码")
        self.assertFail(assertions.evaluate({"exit_code": "0"}, exit_code=0), "int")

    # -- must_rules --------------------------------------------------------
    def test_must_rules_partial_tokens(self):
        report = make_report([
            make_issue("POWER_MUTEX_VIOLATION", "ERROR", "CONFIRMED"),
            make_issue("STENCIL_AREA_RATIO_LOW", "WARN", "INFERRED"),
        ])
        self.assertPass(assertions.evaluate({
            "must_rules": [
                "POWER_MUTEX_VIOLATION",
                "POWER_MUTEX_VIOLATION:ERROR",
                "STENCIL_AREA_RATIO_LOW:WARN:INFERRED",
            ],
        }, report))
        self.assertFail(assertions.evaluate({
            "must_rules": ["POWER_MUTEX_VIOLATION:WARN:CONFIRMED"],
        }, report), "POWER_MUTEX_VIOLATION:WARN:CONFIRMED")
        self.assertFail(assertions.evaluate({
            "must_rules": ["MISSING_RULE"],
        }, report), "MISSING_RULE")
        self.assertFail(assertions.evaluate({
            "must_rules": ["POWER_MUTEX_VIOLATION:BOGUS"],
        }, report), "配置错误")

    def test_must_rules_issue_without_confidence(self):
        report = make_report([{
            "rule_id": "SCH_ONLY_COMPONENT", "severity": "ERROR",
            "designators": ["U9"], "nets": [], "detail": "x", "evidence": {},
        }])
        self.assertPass(assertions.evaluate({"must_rules": ["SCH_ONLY_COMPONENT:ERROR"]}, report))
        self.assertFail(assertions.evaluate(
            {"must_rules": ["SCH_ONLY_COMPONENT:ERROR:CONFIRMED"]}, report), "未命中")

    # -- forbid_rules ------------------------------------------------------
    def test_forbid_rules(self):
        report = make_report([make_issue("CLEARANCE_VIOLATION")])
        self.assertPass(assertions.evaluate({"forbid_rules": ["IR_DROP_EXCEEDED"]}, report))
        self.assertFail(assertions.evaluate({"forbid_rules": ["CLEARANCE_VIOLATION"]}, report),
                        "CLEARANCE_VIOLATION")

    # -- exact_rules -------------------------------------------------------
    def test_exact_rules(self):
        report = make_report([
            make_issue("CLEARANCE_VIOLATION", "ERROR", "CONFIRMED"),
            make_issue("STENCIL_AREA_RATIO_LOW", "WARN", "INFERRED"),
        ])
        self.assertPass(assertions.evaluate({
            "exact_rules": ["CLEARANCE_VIOLATION:ERROR:CONFIRMED",
                            "STENCIL_AREA_RATIO_LOW:WARN:INFERRED"],
        }, report))
        self.assertFail(assertions.evaluate({
            "exact_rules": ["CLEARANCE_VIOLATION:ERROR:CONFIRMED"],
        }, report), "未列出规则")
        self.assertFail(assertions.evaluate({
            "exact_rules": ["CLEARANCE_VIOLATION", "STENCIL_AREA_RATIO_LOW",
                            "IR_DROP_EXCEEDED"],
        }, report), "缺少规则")
        self.assertFail(assertions.evaluate({
            "exact_rules": ["CLEARANCE_VIOLATION:WARN:CONFIRMED",
                            "STENCIL_AREA_RATIO_LOW:WARN:INFERRED"],
        }, report), "严重度/置信度")
        empty = make_report([])
        self.assertPass(assertions.evaluate({"exact_rules": []}, empty))
        self.assertFail(assertions.evaluate({"exact_rules": ["CLEARANCE_VIOLATION"]}, empty),
                        "缺少规则")

    # -- counts ------------------------------------------------------------
    def test_counts(self):
        report = make_report([
            make_issue("A_RULE_ONE", "ERROR", "CONFIRMED"),
            make_issue("A_RULE_TWO", "WARN", "INFERRED"),
        ])
        self.assertPass(assertions.evaluate({
            "counts": {"errors": 1, "warnings": 1, "total_issues": 2, "issues": 2,
                       "ERROR": 1, "WARN": 1},
        }, report))
        self.assertFail(assertions.evaluate({"counts": {"errors": 0}}, report), "errors")
        self.assertFail(assertions.evaluate({"counts": {"missing_key": 1}}, report), "缺失")
        self.assertFail(assertions.evaluate({"counts": [1]}, report), "映射")
        # summary 缺省时从 issues 计算
        bare = {"issues": [make_issue("X_RULE_ONE", "WARN", "INFERRED")]}
        self.assertPass(assertions.evaluate({"counts": {"errors": 0, "warnings": 1}}, bare))

    # -- coverage_complete -------------------------------------------------
    def test_coverage_complete(self):
        self.assertPass(assertions.evaluate({"coverage_complete": True}, make_report([], coverage=True)))
        self.assertFail(assertions.evaluate({"coverage_complete": True},
                                            make_report([], coverage=False)), "coverage.complete")
        self.assertFail(assertions.evaluate({"coverage_complete": False},
                                            {"issues": []}), "缺少 coverage.complete")
        self.assertFail(assertions.evaluate({"coverage_complete": "yes"},
                                            make_report([])), "bool")

    # -- evidence_contains -------------------------------------------------
    def test_evidence_contains_mapping_and_list(self):
        report = make_report([
            make_issue("ISO_BAND_INTRUSION", "ERROR", "CONFIRMED", evidence={
                "band_id": "B1", "witness_path": ["GND", "VBUS"], "gap_mm": 1.2500001,
                "nested": {"ok": True, "items": [{"k": "a", "v": 1}, {"k": "b", "v": 2}]},
            }),
        ])
        self.assertPass(assertions.evaluate({
            "evidence_contains": {
                "ISO_BAND_INTRUSION:ERROR:CONFIRMED": {
                    "band_id": "B1", "witness_path": ["VBUS"], "gap_mm": 1.25,
                    "nested": {"items": [{"k": "b"}]},
                },
            },
        }, report))
        self.assertPass(assertions.evaluate({
            "evidence_contains": [
                {"rule": "ISO_BAND_INTRUSION", "severity": "ERROR",
                 "confidence": "CONFIRMED", "evidence": {"band_id": "B1"}},
            ],
        }, report))
        self.assertFail(assertions.evaluate({
            "evidence_contains": {"ISO_BAND_INTRUSION": {"band_id": "B2"}},
        }, report), "evidence 未命中")
        self.assertFail(assertions.evaluate({
            "evidence_contains": {"ISO_BAND_INTRUSION": {"gap_mm": 9.0}},
        }, report), "evidence 未命中")
        self.assertFail(assertions.evaluate({"evidence_contains": 123}, report), "配置错误")

    # -- stderr_not_contains ----------------------------------------------
    def test_stderr_not_contains(self):
        self.assertPass(assertions.evaluate(
            {"stderr_not_contains": ["Traceback (most recent call last)"]}, {},
            exit_code=0, stderr="all good\n"))
        self.assertFail(assertions.evaluate(
            {"stderr_not_contains": "Traceback (most recent call last)"}, {},
            exit_code=1, stderr="Traceback (most recent call last):\n boom"), "stderr")

    # -- case4 错误包字段 --------------------------------------------------
    def test_error_envelope_fields(self):
        error = {
            "schema": "eprj3-signoff/error@1",
            "status": "ERROR",
            "code": "E_PARSE",
            "message": "第 7 行记录格式错误: header 缺少 type 字段",
            "file": "sch/demo.esch2",
            "line": 7,
            "column": 3,
        }
        self.assertPass(assertions.evaluate({
            "exit_code": 3,
            "error": {
                "schema": "eprj3-signoff/error@1",
                "status": "ERROR",
                "code": "E_PARSE",
                "message_contains": ["第 7 行", "header"],
                "file_line": 7,
                "file_contains": "demo.esch2",
            },
            "stderr_not_contains": ["Traceback (most recent call last)"],
        }, error, exit_code=3, stderr=""))
        self.assertPass(assertions.evaluate({
            "exit_code": 3,
            "error_code": "E_PARSE",
            "message_contains": "记录格式错误",
            "file_line": "demo.esch2:7",
            "schema": "eprj3-signoff/error@1",
            "status": "ERROR",
        }, error, exit_code=3))
        self.assertPass(assertions.evaluate({
            "file_line": ["sch/demo.esch2", 7],
            "line": 7,
        }, error, exit_code=3))
        self.assertPass(assertions.evaluate({
            "file_line": {"file": "demo.esch2", "line": 7},
        }, error, exit_code=3))
        self.assertFail(assertions.evaluate({"error": {"code": "E_USAGE"}}, error, exit_code=3),
                        "错误码")
        self.assertFail(assertions.evaluate({"message_contains": "不存在的内容"}, error, exit_code=3),
                        "缺少子串")
        self.assertFail(assertions.evaluate({"file_line": 8}, error, exit_code=3), "行号")
        self.assertFail(assertions.evaluate({"error_code": "E_PARSE"}, {}, exit_code=3), "错误码")

    # -- good.json cmd[] 风格与容错 ----------------------------------------
    def test_cmd_style_and_metadata(self):
        cmd_entry = {
            "name": "check_good",
            "argv": ["check", "--json", "--strict", "--require-coverage"],
            "timeout_s": 30,
            "expect": {
                "exit_code": 0,
                "forbid_rules": ["CLEARANCE_VIOLATION"],
                "counts": {"errors": 0, "warnings": 0},
                "coverage_complete": True,
            },
        }
        report = make_report([], coverage=True)
        self.assertPass(assertions.evaluate(cmd_entry, report, exit_code=0))
        self.assertFail(assertions.evaluate(cmd_entry, report, exit_code=1), "exit_code")
        # 未知断言字段必须报失败
        self.assertFail(assertions.evaluate({"exit_cod": 0}, report, exit_code=0), "未知断言字段")
        # 非映射 expected / 空期望不抛异常
        self.assertFail(assertions.evaluate(["bad"], report), "映射")
        self.assertFail(assertions.evaluate({}, report), "期望为空")

    def test_evaluate_cli_parses_stdout(self):
        report = make_report([make_issue("CLEARANCE_VIOLATION")])
        import json
        stdout = json.dumps(report, ensure_ascii=False)
        result = assertions.evaluate_cli(
            {"exit_code": 1, "must_rules": ["CLEARANCE_VIOLATION:ERROR:CONFIRMED"]},
            exit_code=1, stdout="log line\n" + stdout + "\n", stderr="")
        self.assertPass(result)

    def test_parse_rule_token(self):
        self.assertEqual(assertions.parse_rule_token("A_RULE"),
                         ("A_RULE", None, None))
        self.assertEqual(assertions.parse_rule_token("A_RULE:warn"),
                         ("A_RULE", "WARN", None))
        self.assertEqual(assertions.parse_rule_token("A_RULE:ERROR:INFERRED"),
                         ("A_RULE", "ERROR", "INFERRED"))
        with self.assertRaises(ValueError):
            assertions.parse_rule_token("A_RULE:ERROR:CONFIRMED:EXTRA")
        with self.assertRaises(ValueError):
            assertions.parse_rule_token("A_RULE:MAYBE")


if __name__ == "__main__":
    unittest.main()