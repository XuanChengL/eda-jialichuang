"""Exercise the synthetic four-layer fixture through both sides of the CAM round trip."""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "src")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from cases._lib import casegen, gerber_synth, ziputil
from eprj3_signoff.cli import main
from eprj3_signoff.manufacturing import creepage, gerber


CASE = ROOT / "cases" / "case3_mcu_iso_4layer"
PACKAGE = Path("good/gerber/case3_gerber.zip")


class FourLayerFixtureTests(unittest.TestCase):
    def test_pours_keep_voids_and_npth_stays_off_copper(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / "generated.zip"
            gerber_synth.write_package(CASE / "good", archive)
            self.assertEqual(archive.read_bytes(), (CASE / PACKAGE).read_bytes())
            board = gerber.load_package(archive, [15, 16])
        self.assertEqual(set(board.copper), {1, 15, 16, 2})
        ground, = board.copper[15]
        self.assertTrue(ground.inside((12, 26)))
        self.assertFalse(ground.inside((14.4, 26)))  # logic slot
        self.assertFalse(ground.inside((8, 39)))  # 3V3 via clearance
        self.assertTrue(board.copper[16][0].inside((8, 14)))
        self.assertEqual(len([h for h in board.holes if h.pth]), 6)
        mounts = [h for h in board.holes if not h.pth]
        self.assertEqual({h.xy for h in mounts}, {(x, y) for x in (2.5, 67.5) for y in (2.5, 47.5)})
        for hole in mounts:
            self.assertAlmostEqual(hole.diameter, 3.2)
            self.assertFalse(any(s.inside(hole.xy) for layer in board.copper.values() for s in layer))
        self.assertFalse(any(s.kind == "flash" for s in board.outline["GKO"]))

    def test_named_slot_removal_does_not_touch_other_geometry(self):
        original = ziputil.read_entries(CASE / PACKAGE)
        for index, remaining in [(3, (14, 22, 14.8, 30)), (10, (35.25, 12, 37.75, 36))]:
            with self.subTest(index=index), tempfile.TemporaryDirectory() as folder:
                dest, _ = casegen.materialize(CASE, f"F3-{index:02}", dest=Path(folder) / "copy")
                archive = dest / PACKAGE
                changed = ziputil.read_entries(archive)
                self.assertEqual(original.keys(), changed.keys())
                self.assertEqual([k for k in original if original[k] != changed[k]], ["PCB_1.GKO"])
                slots = list(creepage.slots(gerber.load_package(archive, [15, 16])))
                self.assertEqual(len(slots), 5)  # four round mounting holes and one slot
                self.assertIn(remaining, [s.box for s in slots])

    def test_drop_slot_requires_one_named_cutout(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / "test.zip"
            entries = ziputil.read_entries(CASE / PACKAGE)
            for slot in ("OUTLINE", "SLOT_.*", "SLOT_MISSING", "SLOT_ISO"):
                with self.subTest(slot=slot):
                    if slot == "SLOT_ISO":
                        entries["PCB_1.GKO"] *= 2
                    ziputil.write_deterministic(archive, entries)
                    before = archive.read_bytes()
                    with self.assertRaises(casegen.CasegenError):
                        casegen.op_gerber_op(Path(folder), archive, dict(action="drop_slot", slot=slot))
                    self.assertEqual(archive.read_bytes(), before)

    def test_invalid_contours_are_not_silently_closed(self):
        for path in ([0, 0, 1, 0, 1, 1, 0, 1], [0, 0, "ARC", 2, 2, 1, 0, 0]):
            with self.subTest(path=path), self.assertRaises(ValueError):
                gerber_synth._contour(path, 1)

    def check_case(self, root):
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as folder, redirect_stdout(output):
            physics = Path(folder) / "physics.json"
            code = main(["check", str(root / "good"), "--rules", str(root / "rules/case3.yaml"),
                         "--gerber", str(root / PACKAGE), "--json", "--compact", "--require-coverage",
                         "--physics-out", str(physics)])
            fields = json.loads(physics.read_text(encoding="utf-8"))
        return code, json.loads(output.getvalue()), fields

    def test_baseline_has_a_physical_detour_and_balanced_vias(self):
        code, report, fields = self.check_case(CASE)
        self.assertEqual(code, 0)
        self.assertEqual([i["rule_id"] for i in report["issues"]], ["INTERLOCK_DYNAMIC_UNVERIFIED"])
        self.assertTrue(report["coverage"]["complete"])
        fab = report["summary"]["manufacturing"]
        self.assertEqual(fab["silkscreen"]["verified"], 20)
        band, = fab["isolation_bands"]
        self.assertAlmostEqual(band["clearance_mm"], 7, places=5)
        self.assertAlmostEqual(band["creepage_mm"], 26.03423, places=4)
        self.assertGreaterEqual(len(band["creepage_path_mm"]), 4)
        vias = fields["networks"]["5V_SYS"]["vias"]
        self.assertEqual(len(vias), 4)
        for via in vias:
            self.assertAlmostEqual(via["current_a"], 0.75, places=5)
            self.assertLess(via["current_a"], via["limit_a"])
        stages = report["power_sequence"]
        self.assertEqual([stage["id"] for stage in stages], ["S0", "S1", "S2", "S3"])
        self.assertEqual(len({ref for stage in stages for ref in stage["fit"]}), 42)
        probes = {p["ref"] for stage in stages for p in stage["testpoints"]}
        self.assertTrue({f"TP{i}" for i in range(1, 9)} <= probes)

    def test_missing_clamp_is_a_coverage_gap(self):
        with tempfile.TemporaryDirectory() as folder:
            dest, _ = casegen.materialize(CASE, "F3-12", dest=Path(folder) / "copy")
            code, report, _ = self.check_case(dest)
        self.assertEqual(code, 4)
        self.assertEqual(report["summary"]["errors"], 0)
        self.assertEqual(report["coverage"]["gaps"], ["D_Z2 联锁钳位未核实"])
