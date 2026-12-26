"""用自造的双源选通、隔离和转换电路注入故障。"""

from unittest.mock import patch

from eprj3_signoff.rules.power import ConductiveGraph
from eprj3_signoff.rules.power_sequence import cycles
from test_netlist import BoardTest

DUAL = {"R1": ["A", "OUT"], "R2": ["B", "OUT"]}
SOURCES = [{"net": "A", "id": "a"}, {"net": "B", "id": "b"}]
MUX = [{"refs": ["R1", "R2"], "min_fitted": 1, "max_fitted": 1}]
CHAIN = {"U1": ["A", "B"], "R1": ["B", "C"], "TP1": ["C"]}
CONFIG = {"schema_version": 1, "sources": SOURCES[:1],
          "converters": [{"ref": "U1", "input": "A", "output": "B"}],
          "links": [{"ref": "R1", "from": "B", "to": "C"}]}


def findings(report):
    return {issue["rule_id"]: issue for issue in report["issues"]}


class PowerTests(BoardTest):
    def test_zero_values(self):
        good = ["0", "0R", "0R0", "0.0R", "0Ω", "0.00Ω", "0 ohm", "0 欧", "0r"]
        bad = ["10mΩ", "0.01Ω", "0R1", "0.1R", "0.05R", "", "10R"]
        values = {f"R{i}": v for i, v in enumerate(good+bad)}
        values.update(FB1="0Ω", L2="0R", F3="0", C4="0")
        self.make({r: ["A", "B"] for r in values}, values=values)
        power = self.cli()["summary"]["power"]
        self.assertEqual(set(power["zero_ohm_refs"]), {f"R{i}" for i in range(len(good))})

    def test_excluded_categories(self):
        for category in ("磁珠", "Bead", "电感", "Inductor", "采样电阻", "检流", "保险丝", "Fuse"):
            self.make({"R1": ["A", "B"]})
            self.pcb.write_text(self.pcb.read_text().replace('"Value":', f'"Name": "{category}", "Value":'),
                                encoding="utf-8")
            self.assertEqual(self.cli()["summary"]["power"]["zero_ohm_count"], 0)

    def test_explicit_link(self):
        self.make({"JP1": ["A", "B"]})
        rule = {"schema_version": 1, "links": [{"ref": "JP1", "from": "A", "to": "B"}],
                "sources": SOURCES}
        self.assertIn("POWER_SOURCE_COLLISION", findings(self.cli(rules=rule, code=1)))

    def test_mutex_and_source(self):
        self.make(DUAL)
        result = self.cli(rules={"schema_version": 1, "sources": SOURCES, "mutex": MUX}, code=1)
        issues = findings(result)
        for rule in ("POWER_MUTEX_VIOLATION", "POWER_SOURCE_COLLISION"):
            item = issues[rule]
            self.assertEqual(item["evidence"]["witness_path"], ["A", "R1", "OUT", "R2", "B"])
            self.assertEqual(item["confidence"], "CONFIRMED")
            self.assertTrue(item["fix_target"])
            self.assertTrue(item["locations"])
        self.assertFalse(result["power_sequence"])

    def test_allowed_parallel(self):
        self.make(DUAL)
        config = [dict(s, parallel_allowed=True) for s in SOURCES]
        self.assertFalse(self.cli(rules={"schema_version": 1, "sources": config})["issues"])

    def test_missing_selection(self):
        self.make(DUAL, dnp=DUAL)
        rules = {"schema_version": 1, "mutex": MUX}
        item = self.cli(rules=rules)["issues"][0]
        self.assertEqual((item["rule_id"], item["severity"], item["confidence"]),
                         ("POWER_SELECTION_MISSING", "WARN", "CONFIRMED"))
        self.assertEqual(self.cli("--strict", rules=rules, code=1)["status"], "FAIL")

    def test_zero_config_candidate(self):
        self.make({"R1": ["+9V", "SYS"], "R2": ["3V3", "SYS"]})
        item = self.cli()["issues"][0]
        self.assertEqual((item["rule_id"], item["severity"], item["confidence"]),
                         ("POWER_SOURCE_COLLISION", "WARN", "INFERRED"))

    def test_forbidden_and_ground(self):
        self.make({"R1": ["VREF", "VDDA"], "R2": ["VDDA", "GND"]})
        self.assertFalse(self.cli()["issues"])
        for mode, rule in (("dc_short", "POWER_VREF_VDDA_SHORT"),
                           ("vref_vdda", "POWER_VREF_VDDA_SHORT"),
                           ("reverse_feed", "POWER_BATTERY_BACKFEED"),
                           ("battery_backfeed", "POWER_BATTERY_BACKFEED")):
            config = {"schema_version": 1, "rails": [{"net": "VREF"}],
                      "forbidden_paths": [{"from": "VREF", "to": "VDDA", "mode": mode}]}
            issues = findings(self.cli(rules=config, code=1))
            self.assertEqual(set(issues), {rule, "POWER_RAIL_GND_SHORT"})
            self.assertEqual(issues["POWER_RAIL_GND_SHORT"]["evidence"]["witness_path"],
                             ["VREF", "R1", "VDDA", "R2", "GND"])

    def test_direct_ground(self):
        self.make({"J1": ["AGND"]})
        result = self.cli(rules={"schema_version": 1, "rails": [{"net": "AGND"}]}, code=1)
        self.assertEqual(result["issues"][0]["evidence"]["witness_path"], ["AGND"])

    def test_shortest_path(self):
        links = {"R1": ("A", "B"), "R2": ("B", "C"), "R3": ("C", "A")}
        self.assertEqual(ConductiveGraph(links, links).path("A", "C"), ["A", "R3", "C"])

    def test_dnp_uncertainty(self):
        self.make(DUAL, sch_dnp={"R1"})
        report = self.cli(rules={"schema_version": 1, "sources": SOURCES}, code=1)
        self.assertEqual(set(findings(report)), {"DNP_MISMATCH", "POWER_ASSEMBLY_UNKNOWN"})
        self.assertFalse(report["power_sequence"])

    def test_grouped_bom_unknown(self):
        self.make(DUAL)
        bom = self.root / "bom.csv"
        bom.write_text("Designator,Qty,DNP\nR1-R2,2,uncertain\n")
        result = self.cli("--bom", bom)
        self.assertEqual(result["summary"]["power"]["unknown"], ["R1", "R2"])

    def test_bom_conflict(self):
        self.make(DUAL)
        bom = self.root / "bom.csv"
        bom.write_text("Designator,Qty,DNP\nR1,0,yes\nR2,1,no\n")
        issues = findings(self.cli("--bom", bom, code=1))
        self.assertIn("POWER_ASSEMBLY_UNKNOWN", issues)


class SequenceTests(BoardTest):
    def test_automatic(self):
        self.make(CHAIN)
        report = self.cli(rules=CONFIG)
        start, end = report["power_sequence"]
        self.assertEqual(start["target_rails"], ["A", "B"])
        self.assertEqual(start["do_not_fit"], ["R1"])
        self.assertEqual(end["fit"], ["R1"])
        self.assertEqual(end["target_rails"], ["C"])
        self.assertEqual(end["testpoints"][0]["source"], "TP")
        self.assertEqual(end["expected_values"]["C"]["current_limit_a"], "待人工确认")
        self.assertEqual(self.cli(rules=CONFIG), report)

    def test_explicit_stages(self):
        self.make(CHAIN)
        rule = dict(CONFIG, sequence=[{"id": "a", "after": ["b"], "fit": ["R1"], "verify": ["C"]},
                                      {"id": "b", "require": ["A"], "verify": ["B"]}],
                    rails=[{"net": "C", "voltage_v": 2.5, "current_a": .01}])
        first, second = self.cli(rules=rule)["power_sequence"]
        self.assertEqual([first["id"], second["id"]], ["b", "a"])
        self.assertEqual(second["expected_values"]["C"]["voltage_v"], 2.5)
        self.assertEqual(second["expected_values"]["C"]["current_limit_a"], "待人工确认")
        self.assertTrue(second["stop_on_fail"])

    def test_stage_injects_conflict(self):
        self.make(DUAL, dnp={"R2"})
        rules = {"schema_version": 1, "sources": SOURCES, "mutex": MUX,
                 "sequence": [{"id": "bad", "fit": ["R2"]}]}
        result = self.cli(rules=rules, code=1)
        self.assertFalse(result["power_sequence"])
        self.assertEqual(findings(result)["POWER_MUTEX_VIOLATION"]["evidence"]["stage"], "bad")

    def test_cycle(self):
        self.make(CHAIN)
        for config in (dict(CONFIG, sequence=[{"id": "a", "after": ["b"]}, {"id": "b", "after": ["a"]}]),
                       dict(CONFIG, converters=[{"ref": "U1", "input": "C", "output": "B"}])):
            result = self.cli(rules=config, code=1)
            self.assertIn("POWER_DEPENDENCY_CYCLE", findings(result))
            self.assertFalse(result["power_sequence"])

    def test_scc(self):
        self.assertEqual(list(cycles({"a": ["b"], "b": ["a"], "c": ["a"], "d": ["d"]})),
                         [["a", "b"], ["d"]])

    def test_probe_priority(self):
        parts = {"U1": ["A"], "J1": ["A"], "X1": ["A"], "TP1": ["A"]}
        config = {"schema_version": 1, "sources": SOURCES[:1]}
        for ref, source in (("TP1", "TP"), ("X1", "probe_pad"), ("J1", "connector"), ("U1", "pad")):
            self.make(parts, probe={"X1"})
            probe = self.cli(rules=config)["power_sequence"][0]["testpoints"][0]
            self.assertEqual((probe["ref"], probe["source"]), (ref, source))
            self.assertEqual(probe["manual_confirm_required"], source == "pad")
            del parts[ref]

    def test_explicit_probe_location(self):
        self.make({"J1": ["A"], "TP1": ["A"]}, bottom={"J1"})
        config = {"schema_version": 1, "sources": SOURCES[:1],
                  "testpoints": [{"ref": "J1", "pin": "1", "net": "A"}]}
        probe = self.cli("--require-coverage", rules=config)["power_sequence"][0]["testpoints"][0]
        self.assertEqual(probe["source"], "rules")
        self.assertAlmostEqual(probe["x_mm"], 110*.0254)
        self.assertEqual(probe["layer"], "BOTTOM")


    def test_unreachable_link(self):
        self.make(CHAIN)
        result = self.cli(rules=dict(CONFIG, converters=[]))
        self.assertFalse(result["power_sequence"])
        self.assertTrue(result["coverage"]["gaps"])

    def test_explicit_input_without_sources(self):
        self.make(CHAIN)
        rule = {"schema_version": 1, "sequence": [{"id": "first", "require": ["A"]}]}
        report = self.cli(rules=rule)
        self.assertEqual(report["power_sequence"][0]["target_rails"], ["A"])
        self.assertTrue(report["coverage"]["gaps"])

    def test_unknown_layer(self):
        self.make({"TP1": ["A"]})
        self.pcb.write_text(self.pcb.read_text().replace('"layerId": 1', '"layerId": 99'))
        probe = self.cli(rules={"schema_version": 1, "sources": SOURCES[:1]})["power_sequence"][0]
        self.assertTrue(probe["testpoints"][0]["manual_confirm_required"])


class CheckTests(BoardTest):
    def test_compact_and_truncate(self):
        self.make(DUAL)
        rules = {"schema_version": 1, "sources": SOURCES, "mutex": MUX}
        result = self.cli("--compact", "--max-issues", 1, rules=rules, code=1)
        self.assertFalse({"sch", "pcb", "probe_pads"}.intersection(result))
        self.assertEqual(result["summary"]["total_issues"], 2)
        self.assertTrue(result["summary"]["truncated"])
        self.assertEqual(len(result["issues"]), 1)
        self.assertEqual(self.cli("--max-issues", 0, rules=rules, code=1)["issues"], [])

    def test_require_coverage(self):
        self.make(CHAIN)
        result = self.cli("--require-coverage", code=4)
        self.assertFalse(result["coverage"]["power_rules"])
        self.assertEqual(result["summary"]["errors"], 0)

    def test_usage_errors(self):
        self.make(CHAIN)
        for args in (("--max-issues", -1), ("--max-issues", "x"), ("--rules", "missing"), ("--xyz",)):
            self.assertEqual(self.cli(*args, code=2)["schema"], "eprj3-signoff/error@1")

    def test_internal_error(self):
        self.make(CHAIN)
        with patch("eprj3_signoff.cli.extract_project", side_effect=RuntimeError("secret")):
            result = self.cli(code=5)
        self.assertEqual(result["code"], "E_INTERNAL")
        self.assertNotIn("secret", str(result))

    def test_jp_zero_ohm_three_hop_and_parallel_voltage_mismatch(self):
        # M06 + M08：JP* 零欧自动识别、3 跳最短路径忽略死胡同 R_STUB、同允许但异压报 WARN。
        self.make(
            {"JP1": ["VIN_A", "VSYS_A"], "R_BRIDGE": ["VSYS_A", "VSYS_B"],
             "JP2": ["VIN_B", "VSYS_B"], "R_STUB": ["VSYS_B", "VSYS_C"],
             "JP3": ["VIN_A", "VSYS_C"]},
            values={"JP1": "0R", "R_BRIDGE": "0Ω", "JP2": "0 ohm", "R_STUB": "0R", "JP3": ""},
        )
        # 3 跳冲突（JP3 无阻值不应成边）
        rules_bad = {
            "schema_version": 1,
            "sources": [
                {"id": "a", "net": "VIN_A", "voltage_v": 5.0, "parallel_allowed": False},
                {"id": "b", "net": "VIN_B", "voltage_v": 3.7, "parallel_allowed": False},
            ],
        }
        rep = self.cli(rules=rules_bad, code=1)
        self.assertEqual(set(rep["summary"]["power"]["zero_ohm_refs"]),
                         {"JP1", "JP2", "R_BRIDGE", "R_STUB"})
        col = findings(rep)["POWER_SOURCE_COLLISION"]
        self.assertEqual(col["evidence"]["witness_path"],
                         ["VIN_A", "JP1", "VSYS_A", "R_BRIDGE", "VSYS_B", "JP2", "VIN_B"])
        self.assertTrue(rep["summary"]["power"]["blocked"])
        # 允许并联但电压不同（5.0 V vs 3.7 V）→ WARN；同压 5.0 V → 0 issue。
        rules_diff_v = {
            "schema_version": 1,
            "sources": [
                {"id": "a", "net": "VIN_A", "voltage_v": 5.0, "parallel_allowed": True},
                {"id": "b", "net": "VIN_B", "voltage_v": 3.7, "parallel_allowed": True},
            ],
        }
        warn_rep = self.cli(rules=rules_diff_v, code=0)
        self.assertEqual((warn_rep["issues"][0]["rule_id"], warn_rep["issues"][0]["severity"]),
                         ("POWER_SOURCE_COLLISION", "WARN"))
        self.cli("--strict", rules=rules_diff_v, code=1)
        rules_same_v = {
            "schema_version": 1,
            "sources": [
                {"id": "a", "net": "VIN_A", "voltage_v": 5.0, "parallel_allowed": True},
                {"id": "b", "net": "VIN_B", "voltage_v": 5.0, "parallel_allowed": True},
            ],
        }
        self.assertFalse(self.cli(rules=rules_same_v)["issues"])

    def test_require_coverage_precedence_and_complete_flag(self):
        # M12c + M15：无缺口退出 0；仅缺口退出 4；同时有 ERROR 和缺口退出 1（ERROR 优先）。
        self.make({"R1": ["A", "B"], "TP1": ["A"], "TP2": ["B"]})
        clean_rule = {
            "schema_version": 1,
            "sources": [{"id": "a", "net": "A", "voltage_v": 5.0, "tolerance_v": 0.25, "current_limit_a": 0.5}],
            "rails": [{"net": "B", "voltage_v": 5.0, "tolerance_v": 0.25, "current_limit_a": 0.5}],
            "links": [{"ref": "R1", "from": "A", "to": "B"}],
        }
        ok = self.cli("--require-coverage", rules=clean_rule, code=0)
        self.assertTrue(ok["coverage"]["complete"])
        # BOM 标 maybe 触发 POWER_ASSEMBLY_UNKNOWN → 无 ERROR 退出 4，且 coverage.gaps 含 R1。
        bom = self.root / "bom.csv"
        bom.write_text("Designator,Qty,DNP\nR1,1,maybe\nTP1,1,no\nTP2,1,no\n", encoding="utf-8")
        cov_fail = self.cli("--bom", bom, "--require-coverage", rules=clean_rule, code=4)
        self.assertFalse(cov_fail["coverage"]["complete"])
        self.assertTrue(any("R1" in g for g in cov_fail["coverage"]["gaps"]))
        self.assertTrue(cov_fail["summary"]["power"]["blocked"])
        # 再叠加 --strict（WARN 触发 1，优先于 4）
        self.cli("--bom", bom, "--require-coverage", "--strict", rules=clean_rule, code=1)
