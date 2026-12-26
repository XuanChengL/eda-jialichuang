"""自造同封装接口和局部焊盘排列。"""

import json

from eprj3_signoff.rules.connectors import classify
from test_netlist import BoardTest, record


class ConnectorTests(BoardTest):
    def paired(self, left, right, **kwargs):
        self.make({"J1": left, "CN2": right}, **kwargs)
        for path in (self.sch, self.pcb):
            text = path.read_text(encoding="utf8").replace('"Footprint": "CN2"', '"Footprint": "J1"')
            path.write_text(text, encoding="utf8")

    def test_zero_config_swap(self):
        self.paired(["5V", "GND"], ["GND", "VBAT"])
        report = self.cli(code=1)
        finding, = report["issues"]
        self.assertEqual((finding["rule_id"], finding["confidence"]), ("CONNECTOR_POWER_GND_SWAP", "CONFIRMED"))
        self.assertEqual(len(finding["evidence"]["contacts"]), 2)
        self.assertTrue(report["coverage"]["connectors_checked"])
        self.assertEqual(report["summary"]["connectors"]["pairs_checked"], 1)

    def test_signals(self):
        names = ["GND_SENSE", "VIN_MON", "VREF_IN", "VCC_ADC", "VBUS_DET", "5V_PG",
                 "3V3_EN", "VIN_FB", "24V_FAULT", "SOME_5V"]
        for net in names:
            self.assertEqual(classify(net), ("SIGNAL", None))
        self.paired(names, ["GND", "VIN"]*5)
        self.assertFalse(self.cli()["issues"])

    def test_voltage_confidence_and_compatibility(self):
        self.paired(["24V_IN", "GND"], ["5V_SYS", "GND"])
        issue, = self.cli()["issues"]
        self.assertEqual((issue["rule_id"], issue["confidence"]), ("CONNECTOR_VOLTAGE_CONFLICT", "INFERRED"))
        rules = dict(schema_version=1, rails=[dict(net="24V_IN", voltage_v=24), dict(net="5V_SYS", voltage_v=5)])
        self.assertEqual(self.cli(code=1, rules=rules)["issues"][0]["confidence"], "CONFIRMED")
        rules["connectors"] = [dict(ref="J1", compatible=["CN2"])]
        self.assertFalse(self.cli(rules=rules)["issues"])

    def test_explicit_group_qualified_pins_and_actual_swap(self):
        self.make({"A1": ["SRC", "RET"], "B1": ["RET", "SRC"]})
        rules = """schema_version: 1
connectors:
  - ref: A1
    footprint_group: two
    pins:
      - {pin: A1.1, net: SRC, role: power}
      - {pin: A1.2, net: RET, role: ground}
  - ref: B1
    footprint_group: two
    pins:
      - {pin: B1.1, net: SRC, role: power}
      - {pin: B1.2, net: RET, role: ground}
"""
        self.assertEqual(self.cli(rules=rules, code=1)["issues"][0]["rule_id"], "CONNECTOR_POWER_GND_SWAP")

    def test_exclusions(self):
        self.paired(["VIN", "GND"], ["GND", "VIN"], dnp={"CN2"})
        self.assertEqual(self.cli()["summary"]["connectors"]["candidates"], 1)
        self.make({r: ["VIN", "GND"] for r in ["JP1", "TP1", "P1", "X_2", "CON3"]}, probe={"P1"})
        self.assertEqual(self.cli()["summary"]["connectors"]["candidates"], 2)

    def layout(self, coords, gnd, description="Header"):
        self.make({"J1": ["VIN" if i == 0 else "GND" if i == gnd else f"S{i}"
                          for i in range(len(coords))]}, bottom={"J1"})
        text = self.pcb.read_text(encoding="utf8")
        for i, (x, y) in enumerate(coords):
            text = text.replace(f'"centerX": {20+i*20}, "centerY": 10,',
                                f'"centerX": {x}, "centerY": {y},')
        text = text.replace('"Value": ""', '"Name": '+json.dumps(description))
        self.pcb.write_text(text, encoding="utf8")

    def test_header_and_keyed(self):
        coords = [(0, 0), (100, 0), (200, 0)]
        self.layout(coords, 2)
        issue, = self.cli()["issues"]
        self.assertEqual((issue["rule_id"], issue["severity"]), ("CONNECTOR_REVERSE_SHORT", "WARN"))
        self.layout(coords, 2, "JST-XH Header")
        self.assertFalse(self.cli()["issues"])
        self.assertEqual(self.cli(code=1, rules=dict(schema_version=1, connectors=[
            dict(ref="J1", reversible=True)]))["issues"][0]["confidence"], "CONFIRMED")

    def test_double_row_u_numbering(self):
        row = [(i*100, 0) for i in range(4)]+[(i*100, 100) for i in reversed(range(4))]
        self.layout(row, 4)
        pair, = self.cli()["issues"][0]["evidence"]["contacts"]
        self.assertEqual([p["pin"] for p in pair], ["1", "5"])
        self.layout(row, 7)
        self.assertFalse(self.cli()["issues"])

    def test_double_row_interleaved_and_asymmetry(self):
        row = [(x, y) for x in (0, 100, 200) for y in (0, 100)]
        self.layout(row, 5)
        self.assertEqual(self.cli()["issues"][0]["rule_id"], "CONNECTOR_REVERSE_SHORT")
        row[-1] = (215, 100)
        self.layout(row, 5)
        self.assertTrue(any("180" in g for g in self.cli()["coverage"]["gaps"]))

    def test_shell_does_not_change_centroid(self):
        self.layout([(0, 0), (100, 0)], 1)
        text = self.pcb.read_text(encoding="utf8")
        pos = text.index('{"type": "DOCHEAD", "id": "board"}')
        text = text[:pos]+record("PAD", "sh", num="S1", layerId=1, centerX=20, centerY=60)+text[pos:]
        self.pcb.write_text(text+record("PAD_NET", json.dumps(["PAD_NET", "J1", "S1", "sh"]),
                                        padNet="GND"), encoding="utf8")
        self.assertEqual(self.cli()["issues"][0]["rule_id"], "CONNECTOR_REVERSE_SHORT")

    def test_numeric_mount_hole_and_unkeyed_header(self):
        self.layout([(0, 0), (100, 0), (160, 20)], 1, "Unkeyed Header")
        text = self.pcb.read_text(encoding="utf8")
        self.pcb.write_text(text.replace('"num": "3"', '"num": "3", "padType": "NPTH"'), encoding="utf8")
        issue, = self.cli()["issues"]
        self.assertEqual(issue["rule_id"], "CONNECTOR_REVERSE_SHORT")
        self.assertEqual([p["pin"] for p in issue["locations"]], ["1", "2"])
