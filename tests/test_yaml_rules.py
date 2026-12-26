"""受限 YAML 和 JSON 共用存在性校验。"""

import unittest

from eprj3_signoff.rules.yaml_lite import RuleError, loads
from test_netlist import BoardTest


class ParserTests(unittest.TestCase):
    def test_flow_and_quotes(self):
        result = loads("""x: [1, -0.5, 2e-4, true, false, null, ~, 'I''m', "A # *"] # ignored
y: {key: {z: [a, b]}, quoted: "&test"}
""")
        self.assertEqual(result["x"], [1, -.5, 2e-4, True, False, None, None, "I'm", "A # *"])
        self.assertEqual(result["y"]["key"]["z"], ["a", "b"])

    def test_nested_list(self):
        self.assertEqual(loads("a:\n  - item:\n      - 1\n      - 2\n    x: b"),
                         {"a": [{"item": [1, 2], "x": "b"}]})

    def test_json_duplicate_and_nonfinite(self):
        for text in ('{"a":{"x":4,"x":3}}', '{"x":1e999}', '{"x":NaN}', '{"x":Infinity}'):
            with self.subTest(text=text), self.assertRaisesRegex(RuleError, r"r.json:\d+:\d+:"):
                loads(text, "r.json")

    def test_yaml_errors(self):
        for bad in ("a: {'x': 1, x: 2}", "a: [1, 2", "a: .NaN", "a: -.Inf", "a: 1e999",
                    "a: 'unfinished", "a: [!tag 4]", "a: [*x]", "a: {<<: b}", "a: |\n  x"):
            with self.subTest(bad=bad), self.assertRaisesRegex(RuleError, r"r.yml:\d+:\d+:"):
                loads(bad, "r.yml")


class RulesTests(BoardTest):
    def setUp(self):
        super().setUp()
        self.make({"R1": ["VIN", "OUT"], "TP1": ["OUT"], "U1": ["VIN", "OUT"],
                   "D1": ["OUT", "GND"], "C1": ["VIN", "GND"]}, probe={"TP1"})

    def test_lamp_contract(self):
        report = self.cli(rules="""schema_version: 1
board: toy
variant: normal
stackup: {layer_count: 2, unit: auto}
thermal: {delta_t_c: 12, copper_oz: 1}
sources:
  - id: input
    net: VIN
    voltage_v: 4.5
    parallel_allowed: false
links:
  - ref: R1
    from: VIN
    to: OUT
    role: power_select
mutex:
  - id: select
    refs: [R1]
    min_fitted: 1
    max_fitted: 1
led_overcurrent:
  - ref: D1
    resistor: R1
    anode_net: OUT
    cathode_net: GND
    max_current_a: 0.01
testpoints:
  - {ref: TP1, pin: "1", net: OUT}
sequence:
  - id: step
    fit: [R1]
    require: [VIN]
    verify: [OUT]
""")
        self.assertTrue(report["coverage"]["power_rules"])
        self.assertTrue(any("led_overcurrent" in gap for gap in report["coverage"]["gaps"]))

    def test_afe_contract(self):
        self.cli(rules="""schema_version: 1
grounding:
  - {net: GND, reference_net: GND, unique_zero_ohm_bridge: R1}
afe:
  tia:
    opamp: U1
    feedback: {resistor: R1, capacitor: C1}
  guard_ring: {driver_ref: U1, driver_pin: "1", net: VIN}
  clamps:
    - {ref: D1, cathode_net: GND}
  rc_filter:
    stages: 1
    elements:
      - kind: series_r
        ref: R1
        from_net: VIN
        to_net: OUT
""")

    def test_reject_syntax_and_unknown_keys(self):
        for text in ("", "\tkey: 1", "schema_version: &v 1", "schema_version: *v",
                     "<<: {}", "schema_version: 1\nschema_version: 1", "---\nschema_version: 1",
                     "schema_version: 1\nother: []", "schema_version: true", "a:\n   b: c",
                     "schema_version: !custom 1", "schema_version: 1\nrails: .inf"):
            with self.subTest(text=text):
                error = self.cli(rules=text, code=3)
                self.assertRegex(error["message"], r"rules.yaml:\d+:\d+:")
                self.assertEqual(error["schema"], "eprj3-signoff/error@1")

    def test_json_duplicates_cli(self):
        path = self.root / "bad.json"
        path.write_text('{"schema_version": 1, "schema_version": 1}')
        self.assertEqual(self.cli("--rules", path, code=3)["code"], "E_PARSE")

    def test_reject_unknown_references(self):
        for item in ("converters: [{ref: BAD, input: VIN, output: OUT}]",
                     "links: [{ref: BAD, from: VIN, to: OUT}]",
                     "mutex: [{refs: [BAD]}]",
                     "grounding: [{net: VIN, reference_net: OUT, unique_zero_ohm_bridge: BAD}]",
                     "testpoints: [{ref: BAD, net: OUT}]",
                     "testpoints: [{ref: TP1, pin: 8, net: OUT}]",
                     "testpoints: [{ref: TP1, pin: 1, net: VIN}]",
                     "sequence: [{id: s, fit: [BAD]}]",
                     "sequence: [{id: s, require: [BAD]}]",
                     "sequence: [{id: s, verify: [BAD]}]",
                     "sources: [{id: vin, net: BAD}]", "rails: [{net: BAD}]",
                     "forbidden_paths: [{from: BAD, to: OUT, mode: dc_short}]",
                     "led_overcurrent: [{ref: D1, resistor: BAD}]",
                     "afe: {tia: {feedback: {capacitor: BAD}}}"):
            with self.subTest(item=item):
                self.cli(rules="schema_version: 1\n" + item, code=3)

    def test_reject_invalid_ranges_and_shapes(self):
        for item in ("mutex: [{refs: [R1, R1]}]",
                     "mutex: [{refs: [R1], min_fitted: 1, max_fitted: 0}]",
                     "sequence: [{id: a, after: [b]}]", "rails: [{net: OUT, current_a: -2}]",
                     "sources: [{id: a, net: VIN, parallel_allowed: yes}]",
                     "rails: [{net: OUT, tolrance_v: 2}]", "converters: {}", "links: [R1]",
                     "forbidden_paths: [{from: VIN, to: OUT, mode: unknown}]"):
            with self.subTest(item=item):
                self.cli(rules="schema_version: 1\n" + item, code=3)

    def test_error_envelope_location_and_ground_net(self):
        err = self.cli(rules="schema_version: 1\nrails:\n  - net: VBUS_TYPO\n", code=3)
        self.assertEqual((err["schema"], err["code"], err["line"]), ("eprj3-signoff/error@1", "E_PARSE", 3))
        self.assertGreaterEqual(err["column"], 1)
        self.assertIn("rules.yaml", err["file"])
        self.cli(rules="schema_version: 1\nrails:\n  - {net: OUT, ground_net: GND}\n")
        self.cli(rules="schema_version: 1\nrails:\n  - {net: OUT, ground_net: BAD_GND}\n", code=3)
