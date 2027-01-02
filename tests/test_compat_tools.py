"""Verify how a host can recover editable geometry from real MCP evidence."""
import json
import unittest
from pathlib import Path

from eprj3_signoff.mcp_server import call, estimate, triage


class TriageTests(unittest.TestCase):
    def test_blocking_issues_lead_and_keep_report_numbers(self):
        warn = [dict(rule_id="MISSING_CCODE", severity="WARN") for _ in range(6)]
        err = dict(rule_id="IPC2221_NECK_BOTTLENECK", severity="ERROR")
        gate = dict(rule_id="INTERLOCK_BYPASSED", severity="WARN", evidence=dict(blocks_current_pass=True))
        ordered = triage(warn + [err] + warn[:2] + [gate])
        self.assertEqual([n for n, _ in ordered[:2]], [7, 10])
        self.assertIs(ordered[0][1], err)
        self.assertEqual([n for n, _ in ordered[2:]], [1, 2, 3, 4, 5, 6, 8, 9])
        self.assertEqual(triage([]), [])


class CompatToolTests(unittest.TestCase):
    def evidence(self, name):
        root = Path(__file__).resolve().parents[1] / "cases" / "compat_bench"
        data = call(root, name, {"project": "faulted", "rules": "rules/compat.yaml"})
        self.assertFalse(data["isError"])
        text = data["content"][0]["text"]
        self.assertLessEqual(estimate(text), 1100)
        return json.loads(text)

    def test_report_separates_hotspot_from_editable_segment(self):
        report = self.evidence("check_board")
        self.assertFalse(report["counts"]["truncated"])
        issues = {row["nets"][0]: row for row in report["issues"]}
        neck = issues["V33"]
        self.assertAlmostEqual(neck["xy"][0], 15.5, places=4)
        self.assertEqual(neck["layer"], 1)
        self.assertAlmostEqual(neck["key"]["from_mm"][0], 9, places=4)
        self.assertAlmostEqual(neck["key"]["to_mm"][0], 16, places=4)
        gap = issues["V5"]
        self.assertEqual(gap["refs"], ["U3"])
        self.assertEqual(gap["key"]["layers"], [1])
        self.assertAlmostEqual(gap["key"]["nearest_source_mm"][0][0], 18, places=4)
        self.assertAlmostEqual(gap["key"]["source_trace_width_mm"], .5, places=4)

    def test_plan_contains_both_repairs_and_original_line_endpoints(self):
        plan = self.evidence("generate_fix_plan")
        self.assertFalse(plan["truncated"])
        items = {item["action"]: item for item in plan["items"]}
        target = items["widen_trace"]["target"]
        self.assertAlmostEqual(target["from_mm"][0], 9, places=4)
        self.assertAlmostEqual(target["to_mm"][0], 16, places=4)
        self.assertEqual(items["widen_trace"]["params"]["recommended_width_mm"], .25)
        link = items["add_copper"]["params"]["connections"][0]
        self.assertAlmostEqual(link["from_mm"][0], 22, places=4)
        self.assertAlmostEqual(link["to_mm"][0], 18, places=4)
