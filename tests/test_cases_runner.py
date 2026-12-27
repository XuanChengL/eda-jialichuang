"""Runner integration tests against temporary boards only. No compiler required."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import run_cases as runner
import gen_gerber

DEMO = ROOT / "tests" / "fixtures" / "demo"


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf8")


def line(key, net, start, end, width):
    body = dict(layerId=1, netName=net, startX=start[0]/.0254, startY=start[1]/.0254,
                endX=end[0]/.0254, endY=end[1]/.0254, width=width/.0254)
    return json.dumps(dict(type="LINE", id=key))+"||"+json.dumps(body)+"|\n"


class CaseRunnerTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name).resolve()
        self.case = self.repo / "cases" / runner.CASES["case1"]
        shutil.copytree(DEMO, self.case / "good")
        save(self.case/"rules/case1.yaml", {"schema_version": 1})
        self.baseline = dict(cmd=[
            dict(name="reconcile", cmd=["reconcile", "{good}", "--strict", "--json"],
                 expect=dict(exit_code=0, exact_rules=[])),
            dict(name="check", argv=["check", "$"+"{GOOD}", "--rules", "$"+"{RULES}", "--json", "--compact"],
                 expect=dict(exit_code=0, counts={"errors": 0}, coverage_complete=False)),
            dict(name="deliver", argv=["deliver", "{proj}", "--out", "{out}", "--json"],
                 expect=dict(exit_code=0))])
        save(self.case/"expected/good.json", self.baseline)
        self.variants = [
            dict(id="mutate", ops=[dict(op="attr", file="pcb", ref="U7", set={"DNP": "yes"})],
                 argv=["check", "{proj}", "--json", "--compact"],
                 expect=dict(exit_code=1, must_rules=["DNP_MISMATCH:ERROR:CONFIRMED"],
                             forbid_rules=["PCB_ONLY_COMPONENT"], stderr_not_contains="Traceback")),
            dict(id="control", ops=[], argv=["check", ".", "--rules", "rules/case1.yaml", "--json"],
                 expect=dict(exit_code=0, exact_rules=[]))]
        save(self.case/"expected/variants.json", dict(variants=self.variants))
        self.out = self.repo / "output with spaces"

    def cli(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = runner.main(["--out", str(self.out), *map(str, args)], repo_root=self.repo)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_selectors(self):
        self.assertEqual(runner.parse_cases(["case2,case1", "case2", "compat"]), ["case1", "case2", "compat"])
        self.assertEqual(runner.parse_cases(), list(runner.CASES))
        self.assertEqual(self.cli("--case", "missing")[0], 2)
        self.assertEqual(self.cli("--timeout", "-1")[0], 2)
        with self.assertRaises(SystemExit) as cm:
            self.cli("--update-expected")
        self.assertEqual(cm.exception.code, 2)

    def test_summary_determinism_and_readonly(self):
        before = runner.snapshot(self.repo)
        target = self.out/"summary.json"
        code, table, errors = self.cli("--case", "case1", "--selfcheck", "--no-deliver",
                                       "--json", target, "--md", self.out/"summary.md")
        self.assertEqual(code, 0, table+errors)
        self.assertEqual(table, (self.out/"summary.md").read_text("utf8"))
        self.assertIn("coverage: 1/69", table)
        self.assertIn("result=PASS", table)
        text = target.read_text("utf8")
        self.assertNotRegex(text, "timestamp|hostname|generated_at")
        self.assertNotIn(str(self.repo), text)
        summary = json.loads(text)
        self.assertEqual(summary["schema"], "eprj3-signoff/cases-summary@1")
        self.assertEqual(summary["budget_ms"], 15000)
        self.assertEqual(summary["budget_ok"], summary["total_elapsed_ms"] < 15000)
        self.assertTrue(summary["readonly_ok"])
        self.assertEqual(runner.snapshot(self.repo), before)
        case = summary["cases"][0]
        self.assertEqual(case["good"]["check"]["exit"], 0)
        self.assertEqual(case["good"]["deliver"]["skipped"], "--no-deliver")
        self.assertEqual(case["variants"]["passed"], 2)
        self.assertEqual(case["variants"]["selfchecked"], 2)
        self.assertFalse(case["variants"]["failed"])

    def test_short_command_forms_and_skipped_variants(self):
        self.baseline["cmd"] = [
            dict(name="check", argv=["."], expect={"coverage_complete": False}),
            dict(name="strict", cmd="reconcile", argv=["good", "--strict"], expect={"exit_code": 0})]
        save(self.case/"expected/good.json", self.baseline)
        save(self.case/"expected/variants.json", [
            dict(id="bundle", ops=[], argv=["deliver", ".", "--out", "{out}"], expect={"exit_code": 0})])
        summary = runner.run_all(self.repo, "case1", no_deliver=True)
        self.assertEqual(summary["result"], "PASS", summary["failures"])
        variants = summary["cases"][0]["variants"]
        self.assertEqual(variants["skipped"], ["bundle"])
        self.assertEqual(variants["passed"], 0)

    def test_assertion_failure(self):
        self.variants[0]["expect"]["exit_code"] = 0
        save(self.case/"expected/variants.json", self.variants)
        code, table, _ = self.cli("--case", "case1", "--no-deliver")
        self.assertEqual(code, 1)
        self.assertIn("mutate", table)
        self.assertIn("exit_code", table)

    def test_detect_changes_between_snapshots(self):
        def simulate_edit(*args):
            (self.case/"unexpected").write_bytes(b"changed")
            return dict(id="changed", failures=[]), set()

        with patch.object(runner, "run_case", side_effect=simulate_edit):
            summary = runner.run_all(self.repo, "case1", no_deliver=True)
        self.assertFalse(summary["readonly_ok"])
        self.assertEqual(summary["result"], "FAIL")
        self.assertIn("READONLY_VIOLATION", summary["failures"][0])

    def test_output_cannot_touch_fixtures(self):
        before = runner.snapshot(self.repo)
        self.assertEqual(self.cli("--json", self.case/"overwrite.json")[0], 2)
        self.assertEqual(self.cli("--out", self.case/"build")[0], 2)
        self.assertEqual(before, runner.snapshot(self.repo))

    def test_missing_case_is_reported(self):
        code, table, err = self.cli("--case", "case2")
        self.assertEqual(code, 1)
        self.assertIn("case2_afe_tia_2layer", table)
        self.assertNotIn("Traceback", table+err)

    def test_case4_manifest_and_error_envelope(self):
        case = self.repo/"cases"/runner.CASES["case4"]
        shutil.copytree(DEMO, case/"fixtures")
        save(case/"manifest.json", dict(cases=[
            dict(id="A04", group="index", ops=[dict(op="write", file="demo.eprj3", text="{bad")],
                 argv=["check", "{proj}", "--json"],
                 expect=dict(exit_code=3, error_code="E_PARSE", stdout_json_pointer_ok="/message")),
            dict(id="E03", group="output", ops=[],
                 argv=["deliver", "{proj}", "--out", "{proj}/forbidden", "--json"],
                 expect=dict(exit_code=2, error={"code": "E_OUTPUT"}))]))
        summary = runner.run_all(self.repo, "case4", selfcheck=True, no_deliver=True)
        self.assertEqual(summary["result"], "PASS", summary["failures"])
        self.assertEqual(summary["case4"]["passed"], 2)
        self.assertEqual(summary["case4"]["exit5"], 0)
        self.assertEqual(summary["case4"]["tracebacks"], 0)

    def test_forbid_internal_errors_even_if_expected(self):
        result = subprocess.CompletedProcess([], 5, "{}", "Traceback")
        _, failed = runner.evaluate(result, ["check", "--json"], {"exit_code": 5}, True)
        self.assertTrue(failed)

    def test_missing_gcc_fails_delivery(self):
        with patch.object(runner.shutil, "which", return_value=None):
            summary = runner.run_all(self.repo, "case1")
        self.assertEqual(summary["result"], "FAIL")
        stats = summary["cases"][0]["good"]["deliver"]
        self.assertEqual(stats["gcc"], "MISSING")
        self.assertEqual(stats["files"], 6)
        self.assertTrue(stats["sop_ok"])
        self.assertLess(stats["html_bytes"], 1_000_000)

    def test_gerber_generate_check_drift(self):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(gen_gerber.main(["--case", "case1"], repo_root=self.repo), 0)
            path = self.case/"good/gerber/case1_gerber.zip"
            self.assertTrue(runner.ziputil.read_entries(path))
            before = runner.snapshot(self.repo)
            self.assertEqual(gen_gerber.main(["case1", "--check"], repo_root=self.repo), 0)
            self.assertEqual(before, runner.snapshot(self.repo))
            path.write_bytes(b"drift")
            self.assertEqual(gen_gerber.main(["--check", "--case", "case1"], repo_root=self.repo), 1)
            self.assertEqual(path.read_bytes(), b"drift")
            self.assertEqual(gen_gerber.main(["--check", "--all"], repo_root=self.repo), 1)

    def test_compat_delta_and_targeted_repair(self):
        good, bad = self.case/"good", self.case/"faulted"
        shutil.copytree(good, bad)
        first = line("1", "V5", (18, 10), (22, 10), .3)
        narrow = line("2", "V33", (9, 6), (16, 6), .16)
        wide = line("2", "V33", (9, 6), (16, 6), .3)
        other = line("3", "V33", (16, 6), (17, 6), .3)
        for project, lines in ((good, first+wide+other), (bad, narrow+other)):
            with runner.pcb_file(project).open("a", encoding="utf8") as stream:
                stream.write(lines)
        self.assertTrue(runner.diff_compat(good, bad))
        dest = self.repo/"fixed"
        runner.copy_base(self.case, dest, "faulted")
        action = {"action": "resize_trace", "net": "V33", "layer": 1, "from": [9, 6],
                  "to": [16, 6], "width_mm": .25}
        runner.casegen.apply_op(dest, runner.canonical_op(dest, action))
        self.assertIn(other.strip(), runner.pcb_file(dest).read_text("utf8"))
        defects = [
            dict(rule_id="POWER_PATH_DISCONNECTED", nets=["V5"], designators=["U3"],
                 xy_mm=[22, 10], key={"min_gap_to_source_mm": 3.8}),
            dict(rule_id="IPC2221_NECK_BOTTLENECK", nets=["V33"], designators=["U2"],
                 xy_mm=[12.5, 6], key={"width_mm": .16})]
        actions = [dict(action="add_trace", net="V5", layer=1, points=[[18, 10], [22, 10]], width_mm=.3),
                   action]
        save(self.case/"expected/faulted.json", dict(defects=defects, canonical_fix_actions=actions))
        observed = []

        def response(options, paths, args):
            from eprj3_signoff.records import iter_records
            board = runner.pcb_file(paths["good"])
            traces = [rec.body for rec in iter_records(board)
                      if rec.type == "LINE" and rec.body.get("netName") in ("V5", "V33")]
            observed.append(sorted((b["netName"], round(b["width"]*.0254, 2)) for b in traces))
            issues = [dict(d, locations=[dict(x_mm=d["xy_mm"][0]+.1, y_mm=d["xy_mm"][1])],
                           evidence=d["key"]) for d in defects] if len(observed) == 1 else []
            return subprocess.CompletedProcess(args, int(bool(issues)), json.dumps(dict(issues=issues)), "")

        with patch.object(runner, "run_cli", side_effect=response):
            stats, failures = runner.compat_check(runner.Options(self.repo, self.out), self.case,
                                                   {"check": {"exit": 0}})
        self.assertFalse(failures)
        self.assertEqual(stats["faulted_detected"], 2)
        self.assertEqual(stats["fix_recheck_exit"], 0)
        self.assertEqual(observed[-1], [("V33", .25), ("V33", .3), ("V5", .3)])
        (bad/"unexpected").write_text("extra")
        with self.assertRaises(ValueError):
            runner.diff_compat(good, bad)


if __name__ == "__main__":
    unittest.main()
