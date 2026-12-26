"""Manufacturing fault injections on tiny constructed boards."""
import json
import math
import unittest
from types import SimpleNamespace

from eprj3_signoff.manufacturing import creepage, lvs
from eprj3_signoff.manufacturing.drill import Hole
from eprj3_signoff.manufacturing.gerber import Package, parse_gerber
from eprj3_signoff.manufacturing.geometry import Shape
from eprj3_signoff.manufacturing.source import paths
from eprj3_signoff.rules.schema import validate
from test_gerber_drill import CIRCLE, gerber
from test_netlist import BoardTest, record


def run_lvs(data, nets=("A", "A"), bottom=None, holes=()):
    pkg = Package(copper={1: parse_gerber(gerber(data))}, holes=holes)
    if bottom:
        pkg.copper[2] = parse_gerber(gerber(bottom))
    pads = {i: dict(x_mm=i*4., y_mm=0., layer="BOTTOM" if i and bottom else "TOP",
                    ref=f"J{i}", net=net, line=i) for i, net in enumerate(nets)}
    issues = []
    stats, _ = lvs.analyze(pkg, SimpleNamespace(physical=pads), issues)
    return stats, issues


TRACE = CIRCLE+"X0Y0D02*X4.0Y0D01*"
PADS = CIRCLE+"X0Y0D03*X4.0Y0D03*"
SLOT = [[1.8, -1], [2.2, -1], [2.2, 1], [1.8, 1]]
BAND = dict(id="gap", x_min=1, x_max=3, y_min=-2, y_max=2, layers=["TOP"],
            domain_a_nets=["A"], domain_b_nets=["B"], min_clearance_mm=4, min_creepage_mm=5)


class LVSTests(unittest.TestCase):
    def test_thin_bridge_short(self):
        stats, issues = run_lvs(PADS+"%ADD11C,.012*%D11*X.09Y0D02*X3.91Y0D01*", ("A", "B"))
        self.assertEqual(stats["shorts"], 1)
        self.assertEqual(issues[0]["rule_id"], "GERBER_LVS_SHORT")
        self.assertEqual(issues[0]["nets"], ["A", "B"])

    def test_missing_and_disconnected(self):
        for data, n in ((PADS, 2), (CIRCLE+"X0Y0D03*", 1)):
            stats, issues = run_lvs(data)
            self.assertEqual(stats["anchored_pads"], n)
            self.assertEqual(issues[0]["rule_id"], "GERBER_LVS_OPEN")

    def test_clear_polarity_splits_and_repaint_connects(self):
        cut = TRACE+"%LPC*%%ADD11R,.03X1*%D11*X2.0Y0D03*"
        self.assertEqual(run_lvs(cut)[0]["opens"], 1)
        self.assertFalse(run_lvs(cut+"%LPD*%D10*X2.0Y0D03*")[1])
        self.assertFalse(run_lvs(TRACE+"%LPC*%%ADD11C,.05*%D11*X2.0Y0D03*")[1])

    def test_g36_cut_and_thin_gap(self):
        fill = "G36*X-.5Y-.5D02*X4.5D01*Y.5D01*X-.5D01*Y-.5D01*G37*"
        self.assertFalse(run_lvs(fill)[1])
        self.assertEqual(run_lvs(fill+"%LPC*%%ADD10R,.15X2*%D10*X2.0Y0D03*")[0]["opens"], 1)
        self.assertFalse(run_lvs(CIRCLE+"X0Y0D02*X1.825D01*X2.175D02*X4.0D01*", ("A", "B"))[1])

    def test_plated_and_nonplated_bridge(self):
        for pth, end, count in ((True, None, 0), (True, (2.1, 0.), 0), (False, None, 1)):
            hole = Hole((2., 0.), .15, pth, end, [], 1)
            self.assertEqual(run_lvs(TRACE, bottom=TRACE, holes=[hole])[0]["opens"], count)
        self.assertEqual(run_lvs(TRACE, bottom=TRACE)[0]["opens"], 1)

    def test_disjoint_contours_one_region(self):
        shapes = ("G36*X-.5Y-.5D02*X.5D01*Y.5D01*X-.5D01*Y-.5D01*"
                  "X3.5Y-.5D02*X4.5D01*Y.5D01*X3.5D01*Y-.5D01*G37*")
        self.assertEqual(run_lvs(shapes)[0]["opens"], 1)
        self.assertFalse(run_lvs(shapes, ("A", "B"))[1])

    def test_crossing_without_shared_endpoint(self):
        cross = CIRCLE+"X0Y-1.0D02*Y1.0D01*X-.5Y0D02*X4.0Y0D01*"
        self.assertEqual(run_lvs(cross, ("A", "B"))[0]["shorts"], 1)


class IsolationTests(BoardTest):
    def setUp(self):
        super().setUp()
        self.make({})
        self.add("PAD", "left", centerX=0, centerY=0, netName="A", layerId=1, width=20)
        self.add("PAD", "right", centerX=4/.0254, centerY=0, netName="B", layerId=1, width=20)

    def add(self, kind, key, **body):
        with self.pcb.open("a", encoding="utf-8") as f:
            f.write(record(kind, key, **body))

    def check(self, band, code=1):
        return self.cli(rules=dict(schema_version=1, isolation_bands=[band]), code=code)

    def test_visibility_and_prohibit(self):
        self.add("REGION", "zone", regionType="PROHIBIT", layerId=1,
                 path=[[70, -80, "L", 70, 80, 90, 80, 90, -80, 70, -80]])
        direct = self.check(BAND)["summary"]["manufacturing"]["isolation_bands"][0]
        self.assertAlmostEqual(direct["clearance_mm"], 4-.508)
        self.assertEqual(direct["creepage_mm"], direct["clearance_mm"])
        report = self.check(dict(BAND, slots=[SLOT]))
        metrics = report["summary"]["manufacturing"]["isolation_bands"][0]
        self.assertEqual(len(metrics["creepage_path_mm"]), 4)
        self.assertAlmostEqual(metrics["creepage_mm"], 2*math.hypot(1.8, 1)+.4-.508)
        self.assertEqual({i["rule_id"] for i in report["issues"]},
                         {"CLEARANCE_VIOLATION", "CREEPAGE_VIOLATION"})

    def test_outline_and_slot_files(self):
        path = "X1.8Y-1.0D02*X2.2D01*Y1.0D01*X1.8D01*Y-1.0D01*"
        outer = "X-2.0Y-2.0D02*X6.0D01*Y2.0D01*X-2.0D01*Y-2.0D01*"
        for layer, art in (("GKO", outer+path), ("GM1", path)):
            pkg = Package(outline={layer: parse_gerber(gerber(CIRCLE+art))})
            obstacle, = creepage.slots(pkg)
            self.assertFalse(creepage.visible((0, 0), (4, 0), [obstacle]))
            self.assertTrue(creepage.visible((0, 1), (4, 1), [obstacle]))

    def test_poured_with_hole_and_thermal(self):
        self.add("POUR", "p", netName="A", layerId=1, path=[[0, 0, "L", 100, 100]])
        self.assertIn("POUR_RESULT_UNVERIFIED", {i["rule_id"] for i in self.cli()["issues"]})
        rings = [[0, 0, "L", 20, 0, 20, 20, 0, 20], [5, 5, "L", 15, 5, 15, 15, 5, 15]]
        self.add("POURED", json.dumps(["POURED", "p"]), pourFill=[
            dict(fill=True, path=rings), dict(fill=False, strokeWidth=1, path=[[6, 10, "L", 9, 10]])])
        band = dict(polygon=[[2, 2], [3, 2], [3, 2.1], [2.2, 2.1], [2.2, 2.2], [2, 2.2]])
        self.check(band, code=0)
        for x, y in ((2.0, 2.65), (4.5, 4.5)):
            report = self.check(dict(x_min=x, x_max=x+.01, y_min=y, y_max=y+.01))
            issue, = report["issues"]
            self.assertEqual(issue["rule_id"], "ISO_BAND_INTRUSION")
            self.assertEqual(issue["evidence"]["kind"], "POURED")
            self.assertEqual(issue["nets"], ["A"])

    def test_via_and_line_layer_filter(self):
        self.add("VIA", "v", centerX=90, centerY=10, viaDiameter=20, holeDiameter=10)
        self.add("LINE", "l", startX=60, startY=10, endX=100, endY=20, width=8, layerId=2)
        report = self.check(dict(x_min_mm=1, x_max_mm=3, y_min_mm=0, y_max_mm=2, layers=["TOP"]))
        self.assertEqual([i["evidence"]["kind"] for i in report["issues"]], ["VIA"])

    def test_export_count_and_copper_only_intrusion(self):
        self.add("POUR", "p", netName="A", layerId=1)
        self.add("POURED", json.dumps(["POURED", "p"]), pourFill=[
            dict(fill=True, path=[[0, 0, "L", 1, 0, 1, 1, 0, 1]])])
        (self.root/"top.GTL").write_text(gerber(PADS+"X2.0Y0D03*"))
        report = self.cli("--gerber", self.root, code=1,
                          rules={"schema_version": 1, "isolation_bands": [
                              dict(x_min=1.8, x_max=2.2, y_min=-1, y_max=1)]})
        findings = {i["rule_id"]: i for i in report["issues"]}
        self.assertEqual(findings["POUR_RESULT_UNVERIFIED"]["confidence"], "INFERRED")
        self.assertEqual(findings["ISO_BAND_INTRUSION"]["evidence"]["kind"], "Gerber")

    def test_no_distance_with_missing_domain_geometry(self):
        report = self.check(dict(BAND, layers=["BOTTOM"]), code=0)
        self.assertEqual(report["coverage"]["creepage_checked"], 0)
        self.assertTrue(any("gap" in item for item in report["coverage"]["gaps"]))

    def test_arc_units(self):
        ring, = paths([[1, 0, "ARC", 90, 0, 1, 90, -1, 0]], .254)
        self.assertGreater(len(ring), 4)
        self.assertTrue(all(abs(math.hypot(*p)-.254) < 1e-8 for p in ring))

    def test_schema(self):
        for v in (dict(BAND, layers="TOP"), dict(BAND, x_max=0), dict(BAND, min_creepage_mm=-1),
                  dict(BAND, slots=[[[1, 1]]]), dict(BAND, domain_a_nets=["B"]),
                  dict(polygon=[[0, 0], [1, 1], [1, 0], [0, 1]])):
            with self.assertRaises(ValueError):
                validate(dict(schema_version=1, isolation_bands=[v]))
        with self.assertRaises(ValueError):
            validate(dict(schema_version=1, manufacturing={"stencil_thickness_mm": 0}))

    def test_yaml_domains(self):
        rules = """schema_version: 1
isolation_bands:
  - id: cut
    layers: [L1_TOP, L2_INNER, L3_INNER, L4_BOTTOM]
    polygon: [[1,-1], [3,-1], [3,1], [1,1]]
    domain_a: {name: a, anchor_net: A, x_max_mm: 1}
    domain_b: {name: b, anchor_net: B, x_min_mm: 3}
    min_clearance_mm: 3
"""
        self.assertEqual(self.cli(rules=rules)["coverage"]["creepage_checked"], 1)

    def test_exact_flat_slot_creepage_and_dedup_intrusion(self):
        self.make({})
        self.add("PAD", "ha", centerX=0, centerY=0, netName="HV_A", layerId=1, width=0.01)
        self.add("PAD", "hb", centerX=3/.0254, centerY=0, netName="HV_B", layerId=1, width=0.01)
        slot = [[1.4, -2.5], [1.6, -2.5], [1.6, 2.5], [1.4, 2.5]]
        base = dict(id="hv", x_min=1, x_max=2, y_min=-3, y_max=3, layers=["TOP"],
                    domain_a_nets=["HV_A"], domain_b_nets=["HV_B"], slots=[slot])
        ok = self.check(dict(base, min_clearance_mm=2.5, min_creepage_mm=5.0), code=0)
        m = ok["summary"]["manufacturing"]["isolation_bands"][0]
        self.assertAlmostEqual(m["clearance_mm"], 3.0, delta=.01)
        self.assertAlmostEqual(m["creepage_mm"], 2*math.hypot(1.4, 2.5)+.2, delta=.01)
        self.assertEqual(len(m["creepage_path_mm"]), 4)
        c_fail = self.check(dict(base, min_clearance_mm=3.5, min_creepage_mm=5.0), code=1)
        self.assertEqual([i["rule_id"] for i in c_fail["issues"]], ["CLEARANCE_VIOLATION"])
        k_fail = self.check(dict(base, min_clearance_mm=2.5, min_creepage_mm=6.5), code=1)
        self.assertEqual([i["rule_id"] for i in k_fail["issues"]], ["CREEPAGE_VIOLATION"])
        # Same VIA in source and Gerber must emit one ISO_BAND_INTRUSION, not duplicate flashes.
        self.add("VIA", "v9", centerX=1.5/.0254, centerY=0, viaDiameter=20, holeDiameter=10, netName="HV_A")
        (self.root/"top.GTL").write_text(gerber(CIRCLE+"X0Y0D03*X3.0Y0D03*X1.5Y0D03*"))
        dup = self.cli("--gerber", self.root, code=1,
                       rules=dict(schema_version=1, isolation_bands=[dict(x_min=1, x_max=2, y_min=-1, y_max=1)]))
        intrusions = [i for i in dup["issues"] if i["rule_id"] == "ISO_BAND_INTRUSION"]
        self.assertEqual(len(intrusions), 1)
        self.assertEqual(intrusions[0]["evidence"]["kind"], "VIA")

    def test_stencil_exact_boundary_no_false_warn(self):
        self.make({})
        (self.root/"exact.GTP").write_text(gerber("%ADD10R,0.3168X0.3168*%D10*X1.0Y1.0D03*"))
        report = self.cli("--gerber", self.root, code=0)
        self.assertEqual(report["summary"]["manufacturing"]["stencil"]["low"], 0)
        self.assertFalse(report["issues"])


class AuxiliaryTests(BoardTest):
    def test_stencil_both_openings(self):
        self.make({})
        (self.root/"mask.GTP").write_text(gerber(CIRCLE+"X0Y0D03*"
            "G36*X1.0Y0D02*X1.1D01*Y.1D01*X1.0D01*Y0D01*G37*"))
        for settings, level in (({}, "INFERRED"), ({"stencil_thickness_mm": .15}, "CONFIRMED")):
            report = self.cli("--gerber", self.root, rules={"schema_version": 1, "manufacturing": settings})
            self.assertEqual(len(report["issues"]), 2)
            for item in report["issues"]:
                self.assertEqual(item["confidence"], level)
                self.assertEqual(item["rule_id"], "STENCIL_AREA_RATIO_LOW")

    def text(self, value, mirror=False):
        with self.pcb.open("a", encoding="utf-8") as f:
            f.write(record("STRING", value, layerId=4, text=value, x=0, y=0, angle=0,
                           fontSize=50, mirror=mirror, origin="CENTER_MIDDLE"))

    def test_mixed_flags_only(self):
        self.make({})
        self.text("L")
        self.assertFalse(self.cli()["issues"])
        self.text("F", True)
        self.assertEqual(self.cli()["issues"][0]["rule_id"], "SILK_SOURCE_MIRROR_SUSPECT")

    def test_x_reflection_and_symmetric_unknown(self):
        self.make({})
        self.text("F")
        self.text("HOX")
        strokes = [(-.4, -.5, 2), (-.4, .5, 1), (.4, .5, 1), (-.4, 0, 2), (.2, 0, 1)]
        for sign in (-1, 1):
            draw = "".join(f"X{sign*x:.2f}Y{y:.2f}D0{d}*" for x, y, d in strokes)
            (self.root/"bottom.GBO").write_text(gerber(CIRCLE+draw))
            report = self.cli("--gerber", self.root, code=int(sign > 0))
            self.assertEqual(report["summary"]["manufacturing"]["silkscreen"]["unknown"], 1)
            if sign > 0:
                issue, = report["issues"]
                self.assertEqual(issue["rule_id"], "SILK_EXPORT_ORIENTATION_MISMATCH")
                self.assertEqual(issue["confidence"], "CONFIRMED")
                self.assertEqual(issue["evidence"]["text"], "F")
