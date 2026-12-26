"""用临时工程经过完整 check 命令验证安全判据与退出码。"""

from eprj3_signoff.rules.circuit_safety import resistance
from eprj3_signoff.rules.interlock import evaluate, parse
from test_netlist import BoardTest, record


def name_pins(path, ref, names, *, extra=""):
    text = path.read_text(encoding="utf8")
    start = text.index('{"type": "DOCHEAD", "id": "'+ref+'"}')
    end = text.index('{"type": "DOCHEAD"', start+1)
    attrs = "".join(record("ATTR", "name"+str(i), parentId=f"p{i}", key="Pin Name", value=name)
                    for i, name in enumerate(names))
    path.write_text(text[:end]+attrs+extra+text[end:], encoding="utf8")


class SafetyTests(BoardTest):
    def test_units(self):
        for value, expected in {"1k": 1000, "100R": 100, "100Ω": 100, "4.7k": 4700, "2k2": 2200,
                                "4R7": 4.7, "1M": 1e6, "510": 510, "10kΩ": 1e4, "100mR": .1,
                                "0R0": 0, "1e3!": None, "10mΩ": .01, "4k7Ω": 4700}.items():
            with self.subTest(value=value):
                self.assertEqual(resistance(value), expected)

    def test_polarity_no_guess_and_override(self):
        self.make({"D1": ["GND", "A_OUT"]})
        row = dict(ref="D1", positive_net="A_OUT", negative_net="GND")
        rules = dict(schema_version=1, polarity=[row])
        self.assertTrue(any("极性" in g for g in self.cli(rules=rules)["coverage"]["gaps"]))
        name_pins(self.sch, "D1", ["ANODE", "K"])
        issue, = self.cli(rules=rules, code=1)["issues"]
        self.assertEqual(issue["rule_id"], "POLARITY_REVERSED")
        self.assertEqual(issue["evidence"]["anode_pin"], "1")
        row.update(anode_pin=2, cathode_pin=1)
        self.assertFalse(self.cli(rules=rules)["issues"])

    def test_reverse_bias(self):
        self.make({"D1": ["VHIGH", "GND"]})
        pd = dict(ref="D1", anode_net="VHIGH", cathode_net="GND", anode_pin=1, bias_mode="reverse_bias")
        rules = dict(schema_version=1, rails=[dict(net="VHIGH", voltage_v=3)], afe=dict(photodiode=pd))
        self.assertEqual(self.cli(rules=rules, code=1)["issues"][0]["rule_id"], "POLARITY_REVERSED")
        pd["bias_mode"] = "photovoltaic"
        self.assertFalse(self.cli(rules=rules)["issues"])

    def lamp(self, value, *, dnp=(), drive="OUT_555", reverse=False):
        self.make({"D1": ["GND", "LED_A"] if reverse else ["LED_A", "GND"],
                   "R_LED": [drive, "LED_A"], "U2": ["VSYS", "OUT_555", "GND"]},
                  values={"R_LED": value}, dnp=dnp)
        name_pins(self.sch, "D1", ["A", "K"])
        return dict(schema_version=1, rails=[dict(net="VSYS", voltage_v=5)],
                    led_overcurrent=[dict(ref="D1", resistor="R_LED", anode_net="LED_A", cathode_net="GND",
                                          supply_net="VSYS", vf_v=2, max_current_a=.02)])

    def test_led_high_level(self):
        for drive in ("OUT_555", "VSYS"):
            issue, = self.cli(rules=self.lamp("100R", drive=drive), code=1)["issues"]
            self.assertEqual(issue["rule_id"], "LED_OVERCURRENT")
            self.assertEqual(issue["evidence"]["calculated_current_a"], .03)
            self.assertEqual(issue["evidence"]["min_required_ohm"], 150)
            self.assertIn("≥150 Ω", issue["fix_hint"])
        self.assertFalse(self.cli(rules=self.lamp("150"))["issues"])
        self.assertFalse(self.cli(rules=self.lamp("1k"))["issues"])
        # C05 临界 149R 与 3.3V/47R 反硬编码最小阻值（≥65 Ω）
        self.assertIn("≥150 Ω", self.cli(rules=self.lamp("149R"), code=1)["issues"][0]["fix_hint"])
        rules_3v3 = self.lamp("47R")
        rules_3v3["rails"][0]["voltage_v"] = 3.3
        self.assertIn("≥65 Ω", self.cli(rules=rules_3v3, code=1)["issues"][0]["fix_hint"])

    def test_led_zero_reverse_dnp_invalid(self):
        report = self.cli(rules=self.lamp("0R", reverse=True), code=1)
        self.assertEqual({i["rule_id"] for i in report["issues"]}, {"LED_OVERCURRENT", "POLARITY_REVERSED"})
        for value, kwargs in (("10R", dict(dnp={"R_LED"})), ("?", {}), ("1R", dict(drive="NC"))):
            rules = self.lamp(value, **kwargs)
            self.assertTrue(any("led_overcurrent" in g for g in self.cli(rules=rules)["coverage"]["gaps"]))

    def test_driver_input_is_not_a_power_output(self):
        rules = self.lamp("1R")
        attr = record("ATTR", "direction", parentId="p1", key="Pin Type", value="Input")
        name_pins(self.sch, "U2", ["VCC", "IN", "GND"], extra=attr)
        result = self.cli(rules=rules)
        self.assertTrue(any("驱动输出" in g for g in result["coverage"]["gaps"]))

    def test_enable_known_driver_default(self):
        self.make({"U1": ["ENA"], "U2": ["ENA"]})
        rules = dict(schema_version=1, enable_pins=[dict(ref="U1", pin=1, active="high", safe_default="off")])
        with self.sch.open("a", encoding="utf8") as f:
            f.write(record("ATTR", "init", parentId="U2-p0", key="Default State", value="high"))
        issue, = self.cli(rules=rules, code=1)["issues"]
        self.assertEqual(issue["rule_id"], "EN_DEFAULT_STATE_UNSAFE")
        self.assertEqual(issue["evidence"]["drivers"], {"U2.1": "high"})
        self.assertEqual(issue["evidence"]["active"], "high")

    def test_enable(self):
        row = dict(ref="U1", pin="1", active="high", safe_default="off")
        rules = dict(schema_version=1, enable_pins=[row])
        self.make({"U1": ["EN"], "R1": ["EN", "GND"]}, dnp={"R1"})
        self.assertEqual(self.cli(rules=rules, code=1)["issues"][0]["rule_id"], "EN_FLOATING")
        row["internal_pull"] = "unknown"
        result = self.cli(rules=rules)
        self.assertEqual(result["issues"][0]["confidence"], "INFERRED")
        self.assertTrue(any("上下拉" in g for g in result["coverage"]["gaps"]))
        row["internal_pull"] = "down"
        self.assertFalse(self.cli(rules=rules)["issues"])
        row["active"] = "low"
        self.assertEqual(self.cli(rules=rules, code=1)["issues"][0]["rule_id"], "EN_DEFAULT_STATE_UNSAFE")

    def test_enable_zero_chain(self):
        row = dict(ref="U1", pin=1, active="high", safe_default="off")
        rules = dict(schema_version=1, enable_pins=[row])
        self.make({"U1": ["ENA"], "R1": ["ENA", "B"], "R2": ["B", "3V3"]}, values={"R2": "4k7"})
        issue, = self.cli(rules=rules, code=1)["issues"]
        self.assertEqual(issue["evidence"]["level"], "high")
        self.make({"U1": ["GND"]})
        row["active"] = "low"
        self.assertEqual(self.cli(rules=rules, code=1)["issues"][0]["rule_id"], "EN_DEFAULT_STATE_UNSAFE")
        self.make({"U1": ["ENA"], "U2": ["ENA"]})
        self.assertFalse(self.cli(rules=rules)["issues"])

    def test_guard(self):
        self.make({"U1": ["IN"], "U2": ["GUARD", "AGND"]})
        row = dict(net="GUARD", protected_net="IN", driver_ref="U2", driver_pin=1,
                   driver_output_net="GUARD", copper_layer="TOP")
        rules = dict(schema_version=1, afe=dict(guard_ring=row))
        self.assertEqual(self.cli(rules=rules, code=1)["issues"][0]["rule_id"], "AFE_GUARD_RING_WRONG_NET")
        board = self.pcb.read_text(encoding="utf8")
        coords = [(70, 200), (110, 200), (110, 240), (70, 240)]
        for net in ("GUARD", "AGND"):
            text = board+record("LINE", "outside", netName="GUARD", layerId=1,
                                startX=500, startY=200, endX=600, endY=200)
            for i, (a, b) in enumerate(zip(coords, coords[1:]+coords[:1])):
                text += record("LINE", str(i), netName=net, layerId=1,
                               startX=a[0], startY=a[1], endX=b[0], endY=b[1])
            self.pcb.write_text(text, encoding="utf8")
            if net == "GUARD":
                self.assertFalse(self.cli(rules=rules)["issues"])
                row["driver_pin"] = 2
                self.assertEqual(self.cli(rules=rules, code=1)["issues"][0]["evidence"]["actual_driver_net"], "AGND")
                row["driver_pin"] = 1
            else:
                evidence = self.cli(rules=rules, code=1)["issues"][0]["evidence"]
                self.assertEqual(evidence["copper"][0]["net"], "AGND")
                self.assertTrue(evidence["protected_pads"][0]["x_mm"])
        for layer, name, code in [(1, "GUARD", 0), (1, "AGND", 1), (3, "GUARD", 1)]:
            copper = record("POLY", "ring", layerId=layer, netName=name, points=coords)
            self.pcb.write_text(board+copper, encoding="utf8")
            report = self.cli(rules=rules, code=code)
            if name == "AGND":
                self.assertTrue(any(p.get("type") == "POLY" for p in report["issues"][0]["locations"]))

    def test_clamp_feedback(self):
        parts = {"U1": ["OUT", "IN"], "Rf": ["IN", "OUT"], "Cf": ["OUT", "IN"], "D1": ["IN", "REF"]}
        tia = dict(opamp="U1", inverting_net="IN", output_net="OUT",
                   feedback=dict(resistor="Rf", capacitor="Cf", from_net="OUT", to_net="IN"))
        clamp = dict(ref="D1", anode_net="IN", cathode_net="REF", anode_pin=1, cathode_pin=2)
        rules = dict(schema_version=1, afe=dict(tia=tia, clamps=[clamp]))
        self.make(parts, values={"Rf": "1M"})
        self.assertFalse(self.cli(rules=rules)["issues"])
        self.make(parts, dnp={"Cf", "D1"})
        self.assertEqual({i["rule_id"] for i in self.cli(rules=rules, code=1)["issues"]},
                         {"AFE_CLAMP_MISSING", "AFE_TIA_FEEDBACK_MISSING"})
        parts["D1"].reverse()
        self.make(parts)
        self.assertEqual(self.cli(rules=rules, code=1)["issues"][0]["rule_id"], "POLARITY_REVERSED")
        self.make({**parts, "D1": ["REF", "OUT"], "Rf": ["IN", "REF"]})
        self.assertEqual(len(self.cli(rules=rules, code=1)["issues"]), 2)

    def test_rc_chain(self):
        parts = {"R1": ["IN", "MID"], "C1": ["MID", "AGND"], "R2": ["MID", "OUT"], "C2": ["OUT", "AGND"]}
        elements = [dict(ref=r, kind="series_r" if r.startswith("R") else "shunt_c",
                         from_net=a, to_net=b) for r, (a, b) in reversed(list(parts.items()))]
        rules = dict(schema_version=1, afe=dict(rc_filter=dict(input_net="IN", output_net="OUT",
                                                               stages=2, elements=elements)))
        for value, dnp, count in (("10k", (), 2), ("0R", (), 1), ("10k", {"C1"}, 1), ("10k", {"R2"}, 0)):
            self.make(parts, values={"R1": "10k", "R2": value}, dnp=dnp)
            result = self.cli(rules=rules, code=int(count != 2))
            if count != 2:
                issue, = result["issues"]
                self.assertEqual(issue["rule_id"], "AFE_RC_STAGE_COUNT")
                self.assertEqual(issue["evidence"]["actual_stages"], count)
                self.assertTrue(issue["evidence"]["bypassed"] or issue["evidence"]["missing"])

    def lock_rules(self):
        return dict(schema_version=1, rails=[dict(net="VCC", voltage_v=5)], interlocks=[dict(
            id="safe", controlled_ref="U1", enable_pin="1", enable_net="EN", enable_active="high",
            forbid_enable_tie=["VCC"], boolean_expr="NOT estop_open AND mcu_ok",
            required_inputs=[dict(ref="J1", id="estop_open", pins=[1, 2], safe_state=False, fault_state=True),
                             dict(ref="U2", id="mcu_ok", pin=1, safe_state="high", fault_state="low")])])

    def lock_parts(self):
        return {"U1": ["EN"], "U2": ["ARM"], "J1": ["STOP", "GND"], "U3": ["EN", "STOP", "ARM", "VCC"]}

    def test_dynamic_separate_from_gaps(self):
        self.make(self.lock_parts())
        rules = self.lock_rules()
        report = self.cli("--require-coverage", rules=rules)
        issue, = report["issues"]
        self.assertEqual((issue["rule_id"], issue["severity"]), ("INTERLOCK_DYNAMIC_UNVERIFIED", "WARN"))
        self.assertTrue(report["coverage"]["complete"])
        self.assertTrue(report["coverage"]["bench_tests"])
        self.cli("--strict", rules=rules, code=1)
        self.cli("--strict", "--require-coverage", rules=rules, code=1)
        rules["interlocks"].append(dict(rules["interlocks"][0], id="second"))
        self.assertEqual(len(self.cli(rules=rules)["issues"]), 1)

    def test_fault_counterexample_and_unknown(self):
        self.make(self.lock_parts())
        rules = self.lock_rules()
        rules["interlocks"][0]["boolean_expr"] = "(NOT estop_open) OR mcu_ok"
        issue = self.cli(rules=rules, code=1)["issues"][0]
        self.assertEqual(issue["rule_id"], "INTERLOCK_BYPASSED")
        self.assertEqual(issue["evidence"]["counterexample"]["mcu_ok"], "FALSE")
        for expr, value in (("UNKNOWN AND TRUE", None), ("FALSE AND UNKNOWN", False),
                            ("NOT UNKNOWN", None), ("TRUE OR UNKNOWN", True)):
            self.assertIs(evaluate(parse(expr, set()), {}), value)

    def test_bypass_variants(self):
        for change in ({"U1": ["VCC"]}, {"R1": ["EN", "VCC"]}, {"J1": ["DISCONNECTED", "GND"]},
                       {"R2": ["STOP", "GND"]}):
            self.make({**self.lock_parts(), **change})
            issue = self.cli(rules=self.lock_rules(), code=1)["issues"][0]
            self.assertEqual(issue["rule_id"], "INTERLOCK_BYPASSED")
            if "R1" in change:
                self.assertEqual(issue["evidence"]["witness_path"], ["EN", "R1", "VCC"])
        self.make({**self.lock_parts(), "R1": ["EN", "VCC"]}, dnp={"R1"})
        self.cli(rules=self.lock_rules())

    def test_unconditional_and_unsafe_truth_table(self):
        self.make(self.lock_parts())
        rules = self.lock_rules()
        lock = rules["interlocks"][0]
        lock["truth_table"] = [dict(estop_open=False, mcu_ok=True, allow=True),
                               dict(estop_open="UNKNOWN", mcu_ok=True, allow=False)]
        self.cli(rules=rules)
        lock["truth_table"][1]["allow"] = True
        issue, dynamic = self.cli(code=1, rules=rules)["issues"]
        self.assertEqual(issue["evidence"]["counterexample"], {"estop_open": "UNKNOWN", "mcu_ok": "TRUE"})
        self.assertEqual(dynamic["rule_id"], "INTERLOCK_DYNAMIC_UNVERIFIED")
        del lock["truth_table"][1]["mcu_ok"]
        self.cli(code=3, rules=rules)
        lock.update(truth_table=[], required_inputs=[], boolean_expr="TRUE")
        issue, dynamic = self.cli(code=1, rules=rules)["issues"]
        self.assertEqual(issue["rule_id"], "INTERLOCK_BYPASSED")
        self.assertTrue(issue["evidence"]["counterexample"]["unconditional"])

    def test_series_contacts_and_forbidden_tie(self):
        self.make({"U1": ["EN"], "J1": ["EN", "MID"], "J2": ["MID", "VCC"]})
        rules = self.lock_rules()
        inputs = [dict(ref="J1", pins=[1, 2]), dict(ref="J2", pins=[1, 2])]
        rules["interlocks"][0].update(required_inputs=inputs, boolean_expr="J1 AND J2")
        self.cli(rules=rules)
        self.make({"U1": ["VCC"], "J1": ["EN", "MID"], "J2": ["MID", "VCC"]})
        issue, dynamic = self.cli(code=1, rules=rules)["issues"]
        self.assertEqual(issue["evidence"]["forbidden_tie"], "VCC")
        self.assertTrue({"VCC", "EN"} <= set(issue["nets"]))
        self.assertEqual(dynamic["evidence"]["measurements"][0]["net"], "VCC")

    def test_pin_level_precedence(self):
        self.make({"D1": ["GND", "A_OUT"]})
        name_pins(self.sch, "D1", ["A", "K"])
        row = dict(ref="D1", anode_net="A_OUT", cathode_net="GND", anode_pin=2)
        rules = dict(schema_version=1, polarity=[row])
        report = self.cli(rules=rules)
        self.assertFalse(any("极性" in g for g in report["coverage"]["gaps"]))

    def test_clamps_missing_grouped_by_endpoints(self):
        self.make({"D1": ["IN", "REF"], "D2": ["REF", "IN"]}, dnp={"D1", "D2"})
        clamps = [dict(ref="D1", anode_net="IN", cathode_net="REF"),
                  dict(ref="D2", anode_net="REF", cathode_net="IN")]
        issue, = self.cli(code=1, rules=dict(schema_version=1, afe=dict(clamps=clamps)))["issues"]
        self.assertEqual(issue["rule_id"], "AFE_CLAMP_MISSING")
        self.assertEqual(issue["designators"], ["D1", "D2"])

    def test_switch_alias_and_qualified_names(self):
        self.make({"U4": ["PWR_EN"], "J6": ["PWR_EN", "GND"], "R_PU": ["3V3", "PWR_EN"],
                   "U1": ["PWR_EN"]}, values={"R_PU": "100k"})
        name_pins(self.sch, "U4", ["EN"])
        rules = """schema_version: 1
interlocks:
  - id: dry
    switch_ref: U4
    enable_pin: U4.EN
    enable_net: PWR_EN
    enable_polarity: active_low
    pull_ref: R_PU
    pull_pin_supply: R_PU.1
    pull_supply_net: 3V3
    pull_pin_enable: R_PU.2
    pull_value_ohm: 100000
    contact_ref: J6
    contact_pin_enable: J6.1
    contact_pin_return: J6.2
    contact_return_net: GND
    contact_closed_means: allow
    readback_pin: U1.1
    readback_net: PWR_EN
    readback_active_low: true
    readback_gpio_mode: floating_input
    forbid_enable_tie: [3V3, GND]
    truth_table:
      - {gate: open, enable_level: high, switch_state: "off"}
    dynamic_verified: false
"""
        self.assertEqual(self.cli(rules=rules)["issues"][0]["rule_id"], "INTERLOCK_DYNAMIC_UNVERIFIED")
        self.cli(rules=rules.replace("level: high", "level: low"), code=1)

    def test_error_contract(self):
        self.make(self.lock_parts())
        for update in (dict(enable_pin="9"), dict(enable_net="missing"), dict(forbid_enable_tie=["typo"]),
                       dict(boolean_expr="__import__('os')"), dict(boolean_expr="NOT missing"),
                       dict(required_inputs=[dict(ref="J1", pins=[1, 9])]), dict(enable_active=[])):
            rules = self.lock_rules()
            rules["interlocks"][0].update(update)
            self.assertEqual(self.cli(rules=rules, code=3)["schema"], "eprj3-signoff/error@1")
        for section in (dict(connectors=[dict(ref="J1", reversible="yes")]),
                        dict(connectors=[dict(ref="J1", pins=[dict(pin="U2.1")])]),
                        dict(afe=dict(guard_ring=dict(driver_ref="U1", driver_pin=99, net="EN"))),
                        dict(enable_pins=[dict(ref="U1", pin=1, active="high", safe_default=1)]),
                        dict(polarity=[dict(ref="U1", anode_pin=8, anode_net="EN", cathode_net="GND")])):
            self.cli(rules=dict(schema_version=1, **section), code=3)
