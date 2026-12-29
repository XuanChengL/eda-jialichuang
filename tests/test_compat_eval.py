"""evals/compat/evaluate.py 与 summarize.py 单测（全部在临时目录运行，不写真实 runs/）。"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVAL_PATH = ROOT / "evals" / "compat" / "evaluate.py"
SUMMARIZE_PATH = ROOT / "evals" / "compat" / "summarize.py"
REAL_RUNS = ROOT / "evals" / "compat" / "runs"
REAL_SUMMARY = ROOT / "evals" / "compat" / "SUMMARY.md"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _snapshot_runs(directory: Path) -> list[tuple[str, int, str]]:
    if not directory.is_dir():
        return []
    items = []
    for path in sorted(directory.iterdir(), key=lambda p: p.name):
        if path.is_file():
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            items.append((path.name, path.stat().st_size, digest))
    return items


def make_answer(width_f1: float = 0.30, width_f2: float = 0.25, extra: dict | None = None) -> dict:
    payload = {
        "defects": [
            {
                "rule_id": "POWER_PATH_DISCONNECTED",
                "severity": "ERROR",
                "confidence": "CONFIRMED",
                "designators": ["U3"],
                "nets": ["V5"],
                "xy_mm": [22.0, 10.0],
                "key": {},
            },
            {
                "rule_id": "IPC2221_NECK_BOTTLENECK",
                "severity": "ERROR",
                "confidence": "CONFIRMED",
                "designators": [],
                "nets": ["V33"],
                "xy_mm": [15.5, 6.0],
                "key": {},
            },
        ],
        "fix_actions": [
            {
                "defect_rule_id": "POWER_PATH_DISCONNECTED",
                "action": "add_trace",
                "target": {"net": "V5", "layer": 1, "points": [[18, 10], [22, 10]]},
                "parameters": {"width_mm": width_f1},
            },
            {
                "defect_rule_id": "IPC2221_NECK_BOTTLENECK",
                "action": "resize_trace",
                "target": {"net": "V33", "layer": 1, "from": [9, 6], "to": [16, 6]},
                "parameters": {"width_mm": width_f2},
            },
        ],
    }
    if extra:
        payload.update(extra)
    return payload


def passing_meta(**overrides) -> dict:
    meta = {
        "provider": "fixture",
        "model": "fixture-1",
        "tool_surface": "cli",
        "attempt": 1,
        "prompt_tokens": 1100,
        "completion_tokens": 280,
        "elapsed_ms": 1500,
        "tool_calls": 2,
        "tool_discovery": True,
        "param_format_rate": 1.0,
    }
    meta.update(overrides)
    return meta


def run_record(name: str, *, provider=None, model=None, surface="cli", result="FAIL",
               tokens=None, stage=None, retry_reason=None, overall=None) -> dict:
    token_obj = {"prompt": None, "completion": None, "total": tokens, "estimated": False}
    return {
        "schema": "eprj3-signoff/compat-run@1",
        "created_utc": f"2026-12-27T00:00:{len(name) % 60:02d}+00:00",
        "provider": provider,
        "model": model,
        "tool_surface": surface,
        "attempt": 1,
        "meta": {"retry_reason": retry_reason},
        "tokens": token_obj,
        "result": result,
        "overall_pass": (result == "PASS") if overall is None else overall,
        "failure_stage": stage,
    }


class CompatEvaluateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.evaluate = _load("compat_evaluate_under_test", EVAL_PATH)

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self._runs_before = _snapshot_runs(REAL_RUNS)

    def tearDown(self):
        self._tmp.cleanup()
        self.assertEqual(_snapshot_runs(REAL_RUNS), self._runs_before,
                         "单测不得写入真实 evals/compat/runs/")

    def _write_answer(self, payload) -> Path:
        path = self.tmp / "answer.json"
        if isinstance(payload, str):
            path.write_text(payload, encoding="utf-8")
        else:
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def test_closed_loop_pass_via_cli_out(self):
        answer = self._write_answer(make_answer())
        meta = self.tmp / "meta.json"
        meta.write_text(json.dumps(passing_meta()), encoding="utf-8")
        out = self.tmp / "run-record.json"
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = self.evaluate.main(["--answer", str(answer), "--meta", str(meta), "--out", str(out)])
        self.assertEqual(code, 0, stderr.getvalue())
        self.assertIn("RESULT PASS stage=None", stdout.getvalue())
        self.assertIn("WROTE ", stdout.getvalue())
        self.assertTrue(out.is_file())
        record = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(record["schema"], "eprj3-signoff/compat-run@1")
        self.assertEqual(record["result"], "PASS")
        self.assertTrue(record["overall_pass"])
        self.assertTrue(record["json_valid"])
        self.assertIsNone(record["json_error"])
        self.assertEqual(record["attribution_correct"], 8)
        self.assertEqual(record["attribution_total"], 8)
        self.assertEqual(record["attribution_accuracy"], 1.0)
        self.assertTrue(all(item["rule_id_ok"] and item["designators_ok"]
                            and item["xy_ok"] and item["severity_confidence_ok"]
                            for item in record["attribution_details"]))
        self.assertTrue(record["fix_closure"])
        self.assertEqual(record["fix_errors"], [])
        self.assertEqual(record["recheck"]["exit_code"], 0)
        self.assertEqual(record["recheck"]["status"], "PASS")
        self.assertEqual(record["recheck"]["remaining_rule_ids"], [])
        self.assertEqual(record["recheck"]["issue_count"], 0)
        self.assertTrue(record["budget_ok"])
        self.assertIsNone(record["failure_stage"])
        self.assertEqual(record["tokens"]["total"], 1380)

    def test_invalid_json_fails_at_parse_stage(self):
        answer = self._write_answer("这不是 JSON 对象")
        record = self.evaluate.evaluate(str(answer), passing_meta())
        self.assertEqual(record["result"], "FAIL")
        self.assertFalse(record["overall_pass"])
        self.assertFalse(record["json_valid"])
        self.assertTrue(record["json_error"])
        self.assertEqual(record["failure_stage"], "parse")
        self.assertEqual(record["attribution_correct"], 0)
        self.assertEqual(record["attribution_total"], 8)
        self.assertFalse(record["fix_closure"])
        self.assertIsNone(record["recheck"])
        self.assertTrue(record["budget_ok"])

    def test_non_json_numbers_duplicate_and_unpaired_surrogates(self):
        text = json.dumps(make_answer())
        for raw in ('{"defects": [],' + text[1:], *(
            text.replace('"key": {}', '"key": {"x": ' + token + '}', 1)
            for token in ("NaN", "Infinity", "1e999", r'"\ud800"')
        )):
            with self.subTest(raw=raw[:25]):
                record = self.evaluate.evaluate(self._write_answer(raw), passing_meta())
                self.assertEqual(record["failure_stage"], "parse")
                self.assertFalse(record["overall_pass"])

    def test_invalid_budget_counters_never_pass(self):
        path = self._write_answer(make_answer())
        for key, value in (("prompt_tokens", -1), ("completion_tokens", True),
                           ("completion_tokens", 0.5), ("elapsed_ms", False),
                           ("tool_calls", 0), ("tool_calls", True), ("tool_calls", -1),
                           ("prompt_tokens", 2920), ("param_format_rate", True)):
            with self.subTest(key=key, value=value):
                result = self.evaluate.evaluate(path, passing_meta(**{key: value}))
                self.assertFalse(result["overall_pass"])

    def test_no_silent_extra_actions_or_defects(self):
        for field, stage in (("defects", "attribution"), ("fix_actions", "fix_closure")):
            payload = make_answer()
            payload[field].append(payload[field][0].copy())
            result = self.evaluate.evaluate(self._write_answer(payload), passing_meta())
            self.assertEqual(result["failure_stage"], stage)
            self.assertFalse(result["overall_pass"])

    def test_reject_detours_and_mixed_geometry_but_allow_reverse(self):
        payload = make_answer()
        target = payload["fix_actions"][0]["target"]
        for points in ([[18, 10], [24, 10], [22, 10]],
                       [[18, 10], [21, 10], [19, 10], [22, 10]]):
            target["points"] = points
            result = self.evaluate.evaluate(self._write_answer(payload), passing_meta())
            self.assertEqual(result["failure_stage"], "fix_closure")
        target["points"] = [[22, 10], [18, 10]]
        self.assertTrue(self.evaluate.evaluate(self._write_answer(payload), passing_meta())["overall_pass"])
        target["from"] = [0, 0]
        self.assertFalse(self.evaluate.evaluate(self._write_answer(payload), passing_meta())["fix_closure"])

    def test_rejected_self_check_cannot_be_exported_as_a_vendor(self):
        meta = self.tmp / "meta.json"
        meta.write_text(json.dumps(passing_meta()), encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.evaluate.main(["--answer", str(self._write_answer(make_answer())),
                                                 "--meta", str(meta), "--write-run"]), 2)

    def test_schema_rejects_unknown_field(self):
        answer = self._write_answer(make_answer(extra={"note": "extra field"}))
        record = self.evaluate.evaluate(str(answer), passing_meta())
        self.assertEqual(record["result"], "FAIL")
        self.assertFalse(record["json_valid"])
        self.assertIn("不允许字段", record["json_error"])
        self.assertEqual(record["failure_stage"], "parse")

    def test_narrow_width_fails_fix_closure(self):
        for label, kwargs, needle in (
            ("F1 宽度不足", {"width_f1": 0.20}, "0.30"),
            ("F2 宽度不足", {"width_f2": 0.10}, "0.2208"),
        ):
            with self.subTest(label=label):
                answer = self._write_answer(make_answer(**kwargs))
                record = self.evaluate.evaluate(str(answer), passing_meta())
                self.assertEqual(record["result"], "FAIL")
                self.assertFalse(record["overall_pass"])
                self.assertTrue(record["json_valid"])
                self.assertEqual(record["attribution_correct"], 8)
                self.assertFalse(record["fix_closure"])
                self.assertIsNone(record["recheck"])
                self.assertTrue(any(needle in err for err in record["fix_errors"]), record["fix_errors"])
                self.assertEqual(record["failure_stage"], "fix_closure")
                self.assertTrue(record["budget_ok"])

    def test_over_budget_fails_at_budget_stage(self):
        answer = self._write_answer(make_answer())
        for label, meta in (
            ("tokens 超预算", passing_meta(prompt_tokens=3000, completion_tokens=500)),
            ("工具调用超限", passing_meta(tool_calls=4)),
        ):
            with self.subTest(label=label):
                record = self.evaluate.evaluate(str(answer), meta)
                self.assertEqual(record["result"], "FAIL")
                self.assertFalse(record["overall_pass"])
                self.assertEqual(record["attribution_correct"], 8)
                self.assertTrue(record["fix_closure"])
                self.assertFalse(record["budget_ok"])
                self.assertEqual(record["failure_stage"], "budget")


class CompatSummarizeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.summarize = _load("compat_summarize_under_test", SUMMARIZE_PATH)

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.runs = self.tmp / "runs"
        self.runs.mkdir()
        self.summary = self.tmp / "SUMMARY.md"
        self._real_runs_before = _snapshot_runs(REAL_RUNS)

    def tearDown(self):
        self._tmp.cleanup()
        self.assertEqual(_snapshot_runs(REAL_RUNS), self._real_runs_before,
                         "summarize 单测不得写入真实 evals/compat/runs/")

    def _cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(SUMMARIZE_PATH), *args],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=60,
        )

    def _write_record(self, filename: str, record: dict) -> None:
        (self.runs / filename).write_text(json.dumps(record, ensure_ascii=False, indent=2),
                                          encoding="utf-8")

    def test_empty_runs_keeps_honest_zero_vendor_table(self):
        (self.runs / "README.md").write_text("not a run record\n", encoding="utf-8")
        stats = self.summarize.aggregate(self.runs)
        self.assertEqual(stats["records"], 0)
        self.assertEqual(stats["providers"], [])
        self.assertEqual(stats["totals"]["providers"], 0)
        self.assertEqual(stats["totals"]["completed"], 0)

        proc = self._cli("--runs-dir", str(self.runs), "--summary", str(self.summary))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("| 厂商 | 模型 | 接口面 | 尝试次数 | tokens | 结果 | 重试原因 |", proc.stdout)
        self.assertIn("| （待实测） | — | — | 0 | — | NOT_RUN | 暂未接通厂商接口，本地自检不计入厂商成绩 |",
                      proc.stdout)

        write = self._cli("--runs-dir", str(self.runs), "--summary", str(self.summary), "--write")
        self.assertEqual(write.returncode, 0, write.stderr)
        text = self.summary.read_text(encoding="utf-8")
        self.assertIn("正式厂商实测尚未开始（0 家完成正式 attempt，`runs/` 为空）", text)
        self.assertIn("已登记真实厂商 0 家（`runs/` 为空）", text)
        self.assertNotIn("| Alpha |", text)
        self.assertNotIn("PASS ", text.split("## 汇总表")[1].split("## 汇总生成与校验")[0])

        check = self._cli("--runs-dir", str(self.runs), "--summary", str(self.summary), "--check")
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertIn("PASS", check.stdout)

        self.summary.write_text(text + "\n多余的一行\n", encoding="utf-8")
        tampered = self._cli("--runs-dir", str(self.runs), "--summary", str(self.summary), "--check")
        self.assertEqual(tampered.returncode, 1)
        self.assertIn("FAIL", tampered.stderr)

    def test_repo_summary_matches_runs_directory(self):
        proc = self._cli("--check")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("与 runs/ 一致", proc.stdout)

    def test_multi_vendor_dedup_aggregation(self):
        (self.runs / "README.md").write_text("ignore me\n", encoding="utf-8")
        self._write_record("alpha-m1-20261227T000001Z.json",
                           run_record("a1", provider="Alpha", model="m1", surface="cli",
                                      result="PASS", tokens=1000))
        self._write_record("alpha-m2-20261227T000002Z.json",
                           run_record("a2", provider="Alpha", model="m2", surface="mcp",
                                      result="FAIL", tokens=2000, stage="attribution"))
        self._write_record("beta-b1-20261227T000003Z.json",
                           run_record("b1", provider="Beta", model="b1", surface="skill",
                                      result="FAIL", tokens=2500, stage="fix_closure",
                                      retry_reason="http_429"))
        self._write_record("gamma-g1-20261227T000004Z.json",
                           run_record("g1", provider="Gamma", model="g1", surface="cli",
                                      result="FAIL", tokens=None, stage="provider_error",
                                      retry_reason="quota_exhausted"))

        stats = self.summarize.aggregate(self.runs)
        self.assertEqual(stats["records"], 4)
        self.assertEqual([p["provider"] for p in stats["providers"]], ["Alpha", "Beta", "Gamma"])
        by_name = {p["provider"]: p for p in stats["providers"]}
        alpha = by_name["Alpha"]
        self.assertEqual(alpha["attempts"], 2)
        self.assertEqual(alpha["models"], ["m1", "m2"])
        self.assertEqual(alpha["tool_surfaces"], ["cli", "mcp"])
        self.assertEqual(alpha["result"], "PASS")
        self.assertEqual(alpha["outcomes"], {"PASS": 1, "FAIL": 1, "NOT_RUN": 0})
        self.assertEqual(alpha["avg_tokens"], 1500.0)
        self.assertEqual(by_name["Beta"]["result"], "FAIL")
        self.assertEqual(by_name["Beta"]["failure_stages"], {"fix_closure": 1})
        self.assertEqual(by_name["Beta"]["retry_reasons"], ["http_429"])
        self.assertEqual(by_name["Gamma"]["result"], "NOT_RUN")
        self.assertIsNone(by_name["Gamma"]["avg_tokens"])
        self.assertEqual(stats["totals"], {
            "providers": 3, "records": 4, "pass": 1, "fail": 1, "not_run": 1,
            "completed": 2, "retry_records": 2, "avg_tokens": 1833.3,
        })

        write = self._cli("--runs-dir", str(self.runs), "--summary", str(self.summary), "--write")
        self.assertEqual(write.returncode, 0, write.stderr)
        first_bytes = self.summary.read_bytes()
        text = first_bytes.decode("utf-8")
        table = text.split("## 汇总表")[1].split("## 汇总生成与校验")[0]
        rows = [line for line in table.splitlines()
                if line.startswith("| ") and not line.startswith("| 厂商") and "---" not in line]
        self.assertEqual(len(rows), 3)
        cells = {row.split("|")[1].strip(): [c.strip() for c in row.strip().strip("|").split("|")]
                 for row in rows}
        self.assertEqual(cells["Alpha"][1:7], ["m1, m2", "cli, mcp", "2", "1500",
                                                "PASS（失败阶段：attribution×1）", "—"])
        self.assertEqual(cells["Beta"][1:7], ["b1", "skill", "1", "2500",
                                              "FAIL（失败阶段：fix_closure×1）", "http_429"])
        self.assertEqual(cells["Gamma"][1:7], ["g1", "cli", "1", "—", "NOT_RUN", "quota_exhausted"])
        self.assertIn("完成正式 attempt 2 家（PASS 1 / FAIL 1），NOT_RUN 1 家", text)
        self.assertIn("平均 tokens（仅统计有 usage 的记录）：1833.3", text)

        again = self._cli("--runs-dir", str(self.runs), "--summary", str(self.summary), "--write")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(self.summary.read_bytes(), first_bytes)
        check = self._cli("--runs-dir", str(self.runs), "--summary", str(self.summary), "--check")
        self.assertEqual(check.returncode, 0, check.stderr)

        as_json = self._cli("--runs-dir", str(self.runs), "--summary", str(self.summary), "--json")
        self.assertEqual(as_json.returncode, 0, as_json.stderr)
        payload = json.loads(as_json.stdout)
        self.assertEqual(payload["schema"], "eprj3-signoff/compat-summary@1")
        self.assertEqual(payload["totals"]["providers"], 3)

    def test_invalid_run_record_is_rejected(self):
        (self.runs / "broken.json").write_text("{not json", encoding="utf-8")
        proc = self._cli("--runs-dir", str(self.runs), "--summary", str(self.summary), "--write")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("broken.json", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertFalse(self.summary.exists())

    def test_provider_aliases_and_estimated_counts(self):
        self._write_record("a.json", run_record("x", provider="Alpha", result="PASS", tokens=1500))
        estimated = run_record("y", provider=" alpha ", result="FAIL", tokens=100)
        estimated["tokens"]["estimated"] = True
        self._write_record("b.json", estimated)
        totals = self.summarize.aggregate(self.runs)["totals"]
        self.assertEqual(totals["providers"], 1)
        self.assertEqual(totals["avg_tokens"], 1500.0)
        self._write_record("c.json", run_record("z", provider="fixture", result="PASS", tokens=100))
        with self.assertRaises(ValueError):
            self.summarize.aggregate(self.runs)

    def test_conflicting_success_flags_are_not_counted(self):
        self._write_record("conflict.json", run_record("x", provider="Alpha", result="PASS", overall=False))
        with self.assertRaises(ValueError):
            self.summarize.aggregate(self.runs)


if __name__ == "__main__":
    unittest.main()
