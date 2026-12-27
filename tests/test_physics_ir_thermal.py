"""Synthetic strip, hole, spoke and solver checks. No external board assets."""
import json
import math
import unittest
from unittest.mock import patch

from eprj3_signoff.physics import MODEL, ir_drop, mesh, network, stackup, thermal
from eprj3_signoff.physics.pcg import solve_pcg
from eprj3_signoff.rules.schema import validate
from test_netlist import BoardTest, record

MIL = .0254


def rect(x, y, r, t, scale=.254):
    return [v/scale for v in (x, y, r, y, r, t, x, t)]


def ids(report):
    return {i["rule_id"]: i for i in report["issues"]}


class NumericTests(unittest.TestCase):
    def test_sheet_barrel_and_ipc(self):
        t = 1.378*MIL
        self.assertAlmostEqual(10*stackup.rho()*1e6/t, 4.9256, delta=.0001)
        self.assertAlmostEqual(stackup.rho(60)/stackup.rho(), 1.1572)
        self.assertAlmostEqual(stackup.rho(config={"copper_resistivity_20c_ohm_m": 1.68e-8}), 1.68e-8, 14)
        a = network.barrel_area(.31, .025)
        self.assertAlmostEqual(1.529199*stackup.rho()*1e6/a, 1.1778, delta=.00005)
        for value, expected in [(ir_drop.capacity(a), .865),
                                (ir_drop.capacity(.16*t, .048), .633),
                                (ir_drop.capacity(.16*.5984*MIL), .173)]:
            self.assertAlmostEqual(value, expected, delta=.0005)

    def test_uniform_heat(self):
        sheet = {(i, j): .04 for i in range(14) for j in range(14)}
        result, cells = thermal.diffuse(sheet, dict.fromkeys(sheet, 2/196), 20*.007**2, tol=1e-9)
        self.assertTrue(result.converged)
        self.assertLess(max(abs(t-2/(20*.098**2)) for t in cells.values()), 1e-6)

    def test_pcg_true_residual(self):
        r = solve_pcg([[(0, 2), (1, -1)], [(0, -1), (1, 2)]], [2, 2], [1, 0], [0, 0])
        self.assertTrue(r.converged)
        self.assertAlmostEqual(r.x[0], 2/3)
        self.assertAlmostEqual(r.rel_residual, math.hypot(1-2*r.x[0]+r.x[1], r.x[0]-2*r.x[1]))

    def test_numeric_failure(self):
        for x in (0, -1, math.nan, math.inf):
            r = solve_pcg([[(0, x)]], [1.], [1.], [0.])
            self.assertFalse(r.converged)
        self.assertFalse(solve_pcg([[(0, 0)]], [0], [1], [0]).converged)

    def test_dda_length_and_corner(self):
        grid = mesh.Grid((0, 0, 10, 10), .5)
        for p in [(0, 0), (10, 5), (5, 4.1), (3, 3)]:
            parts = list(grid.walk((5, 5), p))
            self.assertAlmostEqual(sum(r[-1] for r in parts), math.dist((5, 5), p))
            self.assertTrue(all(r[-1] > 0 for r in parts))

    def test_strict_rules(self):
        for values in ({"power_integrity": {"via_plating_mm": 0}},
                       {"stackup": {"unit": "mm"}}, {"thermal": {"convection_faces": 3}},
                       {"thermal": {"electro_thermal_iterations": 4}},
                       {"return_path": {"critical_nets": ["A"], "stitching": {"enabled": 1}}}):
            with self.assertRaises(ValueError):
                validate(dict(values, schema_version=1))


class PhysicsFixture(BoardTest):
    def add(self, kind, key, **body):
        with self.pcb.open("a", encoding="utf8") as f:
            f.write(record(kind, key, **body))

    def setup_board(self, parts, bottom=()):
        self.make(parts, bottom=bottom, values={"R7": "0.02"})
        self.add("POLY", "edge", layerId=11, path=rect(0, 0, 16, 12, MIL))
        for layer, z, value in ((2, 9, 1.378), (361, 2, 60.), (1, 1, 1.378), (5, 0, .5)):
            self.add("LAYER_PHYS", json.dumps(["LAYER_PHYS", layer]), zIndex=z, thickness=value)
        self.pin = {key: (pp[0]["x_mm"], pp[0]["y_mm"]) for key, pp in self.graph().pins.items()}

    def line(self, net, a, b, layer=1, width=.16):
        self.add("LINE", str((net, a, b, layer)), netName=net, layerId=layer, width=width/MIL,
                 startX=a[0]/MIL, startY=a[1]/MIL, endX=b[0]/MIL, endY=b[1]/MIL)

    def fill(self, net, layer, rings, extra=()):
        key = f"{net}:{layer}"
        self.add("POUR", key, layerId=layer, netName=net)
        self.add("POURED", json.dumps(["POURED", key]), pourFill=[dict(fill=True, path=rings), *extra])

    def solve(self, **opts):
        return self.cli(rules=self.rules, **opts)


class Electrical(PhysicsFixture):
    def setUp(self):
        super().setUp()
        self.setup_board({"X1": ["BUS"], "X2": ["BUS"]})
        self.a, self.b = self.pin["X1.1"], self.pin["X2.1"]
        self.cfg = dict(via_plating_mm=.025, sources=[dict(ref="X1", pin=1, net="BUS", voltage_v=5)],
                        loads=[dict(ref="X2", pin=1, net="BUS", current_a=1)])
        self.rules = dict(schema_version=1, stackup={"unit": "auto"}, power_integrity=self.cfg)

    def test_strip_steps_and_output(self):
        self.line("BUS", self.a, self.b, width=1)
        out = self.root/"grid.json"
        for step in (.5, 1.):
            self.cfg["grid_step_mm"] = step
            r = self.cli("--physics-out", out, "--compact", rules=self.rules)
            self.assertTrue(r["coverage"]["power_integrity_checked"])
            d = json.loads(out.read_text("utf8"))
            self.assertEqual(d["schema"], "eprj3-signoff/physics@1")
            self.assertEqual(d["description"], MODEL)
            self.assertEqual(d["layers"], [1, 2])
            net = d["networks"]["BUS"]
            self.assertAlmostEqual(net["max_drop_mv"], math.dist(self.a, self.b)*1.724e-2/(1.378*MIL))
            self.assertLess(net["current_balance_error_a"], 1e-6)
            self.assertAlmostEqual(net["total_power_mw"], net["max_drop_mv"])
            self.assertEqual(net["voltage_cells"]["2"], [])
            self.assertEqual(max(c[2] for c in net["voltage_cells"]["1"]), 50000)
            self.assertTrue(all(type(v) is int for row in net["current_density_cells"]["1"] for v in row))

    def test_grid_strip_ten_squares(self):
        for h in (.5, 1.):
            self.setup_board({"X1": ["BUS"], "X2": ["BUS"]})
            self.fill("BUS", 1, [rect(0, 0, 11*h, h)])
            from eprj3_signoff.extract import extract_project
            project = extract_project(self.root, electrical=True)
            doc = next(d for _, d, _ in project.documents if d.kind == "PCB")
            board = mesh.Board(project, self.graph(), stackup.resolve(doc, {}))
            g = network.Network(board, "BUS", mesh.Grid(board.box, h), .025, 6000)
            edges = [e for e in g.edges if e.kind == "grid"]
            self.assertEqual(len(edges), 10)
            self.assertAlmostEqual(sum(stackup.rho()*e.length*1e6/e.area for e in edges),
                                   4.9256, delta=.0001)

    def test_drop_neck_and_heat(self):
        self.line("BUS", self.a, self.b)
        self.cfg.update(max_drop_v=.001, max_drop_pct=100)
        self.rules["thermal"] = dict(max_temp_rise_c=.00001)
        out = self.root/"heat.json"
        r = self.cli("--physics-out", out, rules=self.rules, code=1)
        d = ids(r)
        self.assertEqual(len(r["issues"]), 3)
        self.assertEqual(d["IR_DROP_EXCEEDED"]["confidence"], "CONFIRMED")
        self.assertGreater(d["IPC2221_NECK_BOTTLENECK"]["evidence"]["required_width_mm"], .16)
        self.assertEqual(d["THERMAL_HOTSPOT_EXCEEDED"]["confidence"], "INFERRED")
        cells = json.loads(out.read_text("utf8"))["thermal"]["delta_t_cells"]
        self.assertTrue(cells and all(type(c[2]) is int for c in cells))
        self.cfg.update(max_drop_v=.1, neck_min_current_a=2)
        self.rules["thermal"] = {"max_temp_rise_c": 1000, "max_temp_c": 1000}
        self.assertFalse(ids(self.solve()))

    def test_inferred_load_and_source_conflict(self):
        self.line("BUS", self.a, self.b)
        self.cfg.pop("loads")
        self.rules["rails"] = [dict(net="BUS", current_a=1)]
        self.assertEqual(ids(self.solve(code=1))["IPC2221_NECK_BOTTLENECK"]["confidence"], "INFERRED")
        self.cfg["sources"].append(dict(net="BUS", ref="X2", pin=1, voltage_v=3))
        self.assertIn("SOURCE_VOLTAGE_UNRESOLVED:BUS", self.solve()["coverage"]["gaps"])

    def test_via_overload_plating(self):
        self.setup_board({"X1": ["BUS"], "X2": ["BUS"]}, bottom=["X2"])
        center = (3.6, 5.58)
        self.line("BUS", self.pin["X1.1"], center, width=1.)
        self.line("BUS", center, self.pin["X2.1"], layer=2, width=1.)
        self.add("VIA", "v", centerX=center[0]/MIL, centerY=center[1]/MIL, holeDiameter=.31/MIL,
                 viaDiameter=.52/MIL, netName="BUS")
        self.cfg.pop("via_plating_mm")
        d = ids(self.solve(code=1))
        self.assertIn("VIA_PLATING_UNKNOWN", d)
        self.assertEqual(d["VIA_CURRENT_OVERLOAD"]["confidence"], "INFERRED")
        self.assertAlmostEqual(d["VIA_CURRENT_OVERLOAD"]["evidence"]["current_a"], 1.)
        self.cfg["via_plating_mm"] = .025
        self.assertEqual(ids(self.solve(code=1))["VIA_CURRENT_OVERLOAD"]["confidence"], "CONFIRMED")
        self.cfg["via_current_limit_a"] = 1.
        self.assertFalse(ids(self.solve()))

    def test_spoke_and_disconnect(self):
        x, y = self.a
        rings = [rect(1, 4, 6, 7), rect(x-.85, y-.85, x+.85, y+.85)]
        spoke = dict(fill=False, strokeWidth=1, path=[[x/.254, y/.254, "L", 3.8/.254, y/.254]])
        self.fill("BUS", 1, rings, [spoke])
        self.cfg["loads"][0]["current_a"] = 1.2
        e = ids(self.solve(code=1))["IPC2221_NECK_BOTTLENECK"]["evidence"]
        self.assertEqual((e["edge_kind"], e["width_mm"]), ("spoke", .254))
        self.fill("BUS", 1, rings)
        d = ids(self.solve(code=1))
        self.assertEqual(list(d), ["POWER_PATH_DISCONNECTED"])
        self.assertGreater(d["POWER_PATH_DISCONNECTED"]["evidence"]["min_gap_to_source_mm"], 0)

    def test_spoke_tip_touches_pour_without_center_overlap(self):
        x, y = self.a
        rings = [rect(3.5, 4, 6, 7)]
        for end, code in [(3.4, 0), (3.35, 1)]:
            spoke = dict(fill=False, strokeWidth=1, path=[[x/.254, y/.254, "L", end/.254, y/.254]])
            self.fill("BUS", 1, rings, [spoke])
            self.cfg["loads"][0]["current_a"] = .2
            self.assertEqual("POWER_PATH_DISCONNECTED" in ids(self.solve(code=code)), bool(code))

    def test_coupling(self):
        self.line("BUS", self.a, self.b, width=1)
        self.cfg["loads"][0]["current_a"] = .2
        first = self.solve()["summary"]["power_integrity"]["networks"]["BUS"]
        self.rules["thermal"] = dict(electro_thermal_iterations=3, ambient_c=60)
        report = self.solve()["summary"]["power_integrity"]
        self.assertTrue(report["thermal"]["solve"]["converged"])
        self.assertEqual(report["electro_thermal_iterations"], 2)
        ratio = report["networks"]["BUS"]["max_drop_mv"]/first["max_drop_mv"]
        self.assertAlmostEqual(ratio, 1.1572, delta=.002)

    def test_ambiguous_auto_and_explicit(self):
        self.add("LAYER_PHYS", json.dumps(["LAYER_PHYS", 361]), zIndex=2, thickness=20.)
        issue = ids(self.solve())["STACKUP_UNIT_AMBIGUOUS"]
        self.assertEqual(issue["evidence"]["reason"], "multiple_feasible_units")
        self.line("BUS", self.a, self.b, width=1.)
        self.rules["stackup"]["unit"] = "mil"
        self.assertTrue(self.solve()["coverage"]["power_integrity_checked"])

    def test_missing_load(self):
        self.cfg.pop("loads")
        self.assertIn("LOAD_CURRENT_UNSPECIFIED:BUS", self.solve()["coverage"]["gaps"])

    def test_block_writing_source_and_no_implicit_solve(self):
        before = self.pcb.read_bytes()
        self.cli("--physics-out", self.pcb, code=2)
        self.assertEqual(self.pcb.read_bytes(), before)
        out = self.root/"blank.json"
        report = self.cli("--physics-out", out)
        self.assertFalse(report["coverage"]["power_integrity_checked"])
        self.assertFalse(json.loads(out.read_text("utf8"))["networks"])

    def test_two_islands_in_one_cell(self):
        # Coarsening cannot bridge an empty vertical strip inside the cell.
        self.cfg["grid_step_mm"] = 1.25
        self.fill("BUS", 1, [rect(1, 4, 3, 8), rect(3.3, 4, 7, 8)])
        self.assertIn("POWER_PATH_DISCONNECTED", ids(self.solve(code=1)))

    def test_pending_pour_is_not_disconnect(self):
        self.add("POUR", "pending", layerId=1, netName="BUS")
        r = self.solve()
        self.assertNotIn("POWER_PATH_DISCONNECTED", ids(r))
        self.assertIn("POUR_RESULT_UNVERIFIED:BUS", r["coverage"]["gaps"])

    def test_non_finite_coefficient_is_a_gap(self):
        self.line("BUS", self.a, self.b)
        self.rules["stackup"]["copper_resistivity_20c_ohm_m"] = 1e-318
        r = self.solve()
        self.assertFalse(r["summary"]["power_integrity"]["solve"]["converged"])
        self.assertFalse(r["issues"])
        json.dumps(r, allow_nan=False)

    def test_l_keepout(self):
        self.fill("BUS", 1, [rect(0, 0, 7, 9)])
        self.add("REGION", "L", regionType="PROHIBIT", layerId=1, prohibitType=["COPPER"],
                 path=[[v/MIL for v in (1, 3, 6, 3, 6, 4, 2, 4, 2, 7, 1, 7)]])
        self.assertTrue(self.solve()["coverage"]["power_integrity_checked"])

    def test_ambiguous_blocks(self):
        self.rules["stackup"]["unit"] = "decimm"
        d = self.cli("--require-coverage", rules=self.rules, code=4)
        self.assertFalse(d["coverage"]["power_integrity_checked"])
        self.assertEqual(ids(d)["STACKUP_UNIT_AMBIGUOUS"]["evidence"]["reason"], "declared_unit_implausible")
        self.rules["stackup"]["unit"] = "unknown"
        self.assertEqual(self.cli("--strict", rules=self.rules, code=1)["issues"][0]["severity"], "WARN")

    def test_nonconvergence(self):
        self.line("BUS", self.a, self.b)
        self.cfg["pcg_max_iter"] = 1
        r = self.solve()
        self.assertIn("PCG_NOT_CONVERGED:BUS", r["coverage"]["gaps"])
        self.assertFalse(r["summary"]["power_integrity"]["networks"]["BUS"]["solve"]["converged"])
        self.assertFalse(r["issues"])
        self.assertEqual(r["status"], "WARN")
        with patch.object(ir_drop, "solve_network", side_effect=ZeroDivisionError):
            self.assertFalse(self.solve()["coverage"]["power_integrity_checked"])

    def test_bad_pin_and_net(self):
        for key, value in (("ref", "MISSING"), ("net", "MISS"), ("pin", 8)):
            self.cfg["sources"] = [dict({"ref": "X1", "pin": 1, "net": "BUS"}, **{key: value})]
            self.assertEqual(self.solve(code=3)["code"], "E_PARSE")
