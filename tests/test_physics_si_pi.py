"""Geometry and signed potential witnesses on constructed nets."""
import math

from test_physics_ir_thermal import MIL, PhysicsFixture, ids, rect


class ReturnTests(PhysicsFixture):
    def setUp(self):
        super().setUp()
        self.setup_board({"X1": ["CLK", "REF"], "X2": ["CLK", "REF"]})
        self.line("CLK", (1., 6.), (15., 6.), width=.2)
        self.outer = rect(0, 0, 16, 12)
        self.cut = rect(7, 3, 9, 9)
        self.cfg = dict(reference_net="REF", critical_nets=["CLK"])
        self.rules = dict(schema_version=1, return_path=self.cfg)

    def test_split_witness_and_clearance(self):
        self.fill("REF", 2, [self.outer, self.cut])
        self.add("VIA", "obstacle", netName="CLK", centerX=6.75/MIL, centerY=6.75/MIL,
                 viaDiameter=.6/MIL, holeDiameter=.3/MIL)
        e = ids(self.solve(code=1))["RETURN_PATH_SPLIT_CROSSING"]["evidence"]
        self.assertGreater(e["detour_ratio"], 2)
        self.assertGreater(e["loop_area_increment_mm2"], 5)
        pairs = e["stitching_candidates"]
        self.assertEqual(len(pairs), 2)
        self.assertEqual(pairs, ids(self.solve(code=1))["RETURN_PATH_SPLIT_CROSSING"]["evidence"]
                         ["stitching_candidates"])
        for pair in pairs:
            self.assertLessEqual(pair["side_a"]["x_mm"], 7-.55+1e-6)
            self.assertGreaterEqual(pair["side_b"]["x_mm"], 9+.55-1e-6)
            self.assertGreaterEqual(pair["distance_to_seam_mm"], .55-1e-6)
            self.assertGreaterEqual(pair["clearance_margin_mm"], -1e-6)
            for side in ("side_a", "side_b"):
                x, y = pair[side]["x_mm"], pair[side]["y_mm"]
                self.assertGreater(abs(y-6), .65)
                self.assertGreaterEqual(math.dist((x, y), (6.75, 6.75)), .85)

    def test_solid_and_min_gap(self):
        self.fill("REF", 2, [self.outer])
        self.assertFalse(ids(self.solve()))
        self.fill("REF", 2, [self.outer, self.cut])
        self.cfg["min_gap_mm"] = 4
        self.assertFalse(ids(self.solve()))
        self.cfg["max_detour_ratio"] = 1.5
        self.assertIn("RETURN_PATH_SPLIT_CROSSING", ids(self.solve(code=1)))

    def test_prohibit_and_no_site(self):
        self.fill("REF", 2, [self.outer])
        self.add("REGION", "keep", layerId=2, regionType="PROHIBIT", prohibitType=["PLANE"],
                 path=[rect(7, 0, 9, 12, MIL)])
        self.cfg["stitching"] = dict(edge_clearance_mm=10)
        self.cfg["critical_nets"] = [dict(net="CLK", layers=[1], reference_layer=2)]
        r = self.solve(code=1)
        e = ids(r)["RETURN_PATH_SPLIT_CROSSING"]["evidence"]
        self.assertIsNone(e["detour_length_mm"])
        self.assertEqual(e["stitching_candidates"], [])
        self.assertEqual(e["stitching_reason"], "NO_VALID_STITCHING_SITE")
        self.assertIn("RETURN_DETOUR_UNRESOLVED:CLK", r["coverage"]["gaps"])

    def test_nominal_boundary_never_used(self):
        self.add("POUR", "empty", netName="REF", layerId=2, path=rect(0, 0, 16, 12, MIL))
        report = self.solve()
        self.assertNotIn("RETURN_PATH_SPLIT_CROSSING", ids(report))
        self.assertIn("REFERENCE_PLANE_UNRESOLVED:CLK", report["coverage"]["gaps"])

    def test_unknown_net(self):
        self.cfg["critical_nets"] = ["UNDECLARED"]
        self.solve(code=3)


class PathTests(PhysicsFixture):
    def test_kelvin(self):
        self.setup_board({"X1": ["HI", "LO"], "R7": ["HI", "LO"]})
        self.line("HI", self.pin["X1.1"], self.pin["R7.1"], width=.16)
        self.line("LO", self.pin["X1.2"], self.pin["R7.2"], width=.4)
        sense = dict(id="sense", resistor="R7", high_net="HI", low_net="LO", max_error_mv=.1,
                     sense_high=dict(ref="X1", pin=1), sense_low=dict(ref="X1", pin=2))
        cfg = dict(via_plating_mm=.025,
                   sources=[dict(net="HI", ref="X1", pin=1, voltage_v=2.5),
                            dict(net="LO", ref="X1", pin=2, voltage_v=2.4)],
                   loads=[dict(net="HI", ref="R7", pin=1, current_a=.4),
                          dict(net="LO", ref="R7", pin=2, current_a=.4)])
        self.rules = dict(schema_version=1, kelvin_sense=[sense], power_integrity=cfg)
        d = ids(self.solve(code=1))["KELVIN_SENSE_ERROR"]
        self.assertEqual((d["severity"], d["confidence"]), ("ERROR", "INFERRED"))
        e = d["evidence"]
        self.assertAlmostEqual(e["sensed_mv"], 100)
        self.assertAlmostEqual(e["error_mv"], .4*.01724*2.54/(MIL*1.378)*(1/.16-1/.4))
        self.assertAlmostEqual(e["error_ohm"], e["error_mv"]/400)
        self.assertAlmostEqual(e["shared_path_mm"], 5.08)
        self.assertAlmostEqual(e["shared_edge_max_current_a"], .4)
        sense["max_error_mv"] = 100
        self.assertFalse(ids(self.solve()))
        sense["max_error_pct"] = .1
        cfg.pop("loads")
        self.rules["rails"] = [dict(net=n, current_a=.4) for n in ("HI", "LO")]
        self.assertEqual(ids(self.solve())["KELVIN_SENSE_ERROR"]["severity"], "WARN")
        sense["sense_low"]["pin"] = 1
        self.solve(code=3)

    def test_loop(self):
        self.setup_board({"C1": ["IN", "RET"], "X1": ["IN", "RET", "SW"]})
        row = dict(id="stage", input_cap="C1", converter="X1", vin_net="IN", gnd_net="RET",
                   vin_pin=1, gnd_pin=2, switch_pin=3, cap_pos_pin=1, cap_neg_pin=2, max_area_mm2=1.)
        self.rules = dict(schema_version=1, hot_loops=[row])
        self.line("IN", self.pin["C1.1"], self.pin["X1.1"])
        self.assertIn("HOT_LOOP_PATH_UNRESOLVED:stage", self.solve()["coverage"]["gaps"])
        self.line("RET", self.pin["C1.2"], self.pin["X1.2"])
        d = ids(self.solve())["HOT_LOOP_AREA_LARGE"]
        self.assertEqual(d["severity"], "WARN")
        self.assertAlmostEqual(d["evidence"]["area_mm2"], 2.54*.508)
        row["max_area_mm2"] = 2
        self.assertFalse(ids(self.solve()))
        row["switch_pin"] = "99"
        self.solve(code=3)
