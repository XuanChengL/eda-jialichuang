"""Synthetic RS-274X and Excellon fixtures only."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from eprj3_signoff.manufacturing.drill import deduplicate, parse_drill
from eprj3_signoff.manufacturing.gerber import layer, load_package, parse_gerber
from eprj3_signoff.manufacturing.geometry import Shape, contact
from eprj3_signoff.manufacturing.stencil_silk import area_perimeter
from test_netlist import BoardTest, record

HEADER = "%FSLAX45Y45*%%MOMM*%"
CIRCLE = "%ADD10C,0.2*%G54D10*"
DRILL = "M48\nMETRIC,LZ,0000.00000\nT01C0.3\n%\nG05\nT01\n"


def gerber(content):
    return HEADER+content+"M02*"


class ArtworkTests(unittest.TestCase):
    def test_inches_and_default_dark(self):
        s, = parse_gerber(gerber(CIRCLE+"X100000Y50000D03*").replace("MOMM", "MOIN"))
        self.assertEqual(s.a, (25.4, 12.7))
        self.assertTrue(s.dark)
        self.assertAlmostEqual(s.r, 2.54)

    def test_trailing_incremental_modal(self):
        s, = parse_gerber("%FSTIX34Y34*%%MOMM*%"+CIRCLE+"X001Y001D02*X002D01*M02*")
        self.assertEqual(s.b, (3., 1.))

    def test_multi_and_single_quadrant(self):
        for g in ("G75", "G74"):
            curves = parse_gerber(gerber(CIRCLE+g+"*X1.0Y0D02*G03X0Y1.0I-1.0J0D01*"
                                         "G02X1.0Y0I0J-1.0D01*"))
            self.assertGreater(len(curves), 4)
            self.assertEqual(curves[-1].b, (1., 0.))
            self.assertTrue(all(s.a[0] >= 0 and s.a[1] >= 0 for s in curves))

    def test_region_arc(self):
        area, = parse_gerber(gerber("G75*G36*X1.0Y0D02*G03X1.0Y0I-1.0J0D01*G37*"))
        self.assertAlmostEqual(area_perimeter(area)[0], 3.14, delta=.06)

    def test_keyhole(self):
        pts = [(0, 0), (8, 0), (8, 8), (0, 8), (0, 4), (2, 4), (2, 6),
               (6, 6), (6, 2), (2, 2), (2, 4), (0, 4), (0, 0)]
        path = "".join(f"X{x}.0Y{y}.0D0{1 if i else 2}*" for i, (x, y) in enumerate(pts))
        s, = parse_gerber(gerber("G36*"+path+"G37*"))
        self.assertTrue(contact(s, Shape((1, 1))))
        self.assertFalse(contact(s, Shape((4, 4), r=.5)))
        self.assertEqual(area_perimeter(s), (48., 48.))

    def test_macros(self):
        shapes = parse_gerber(gerber(
            "%AMPolygonMacro1*4,1,3,0,0,1,0,0,1,0,0,0*%%ADD10PolygonMacro1*%"
            "%AMRoundRect*$3=$1x2*1,1,$1,$2,0*20,1,$1,0,0,$2,0,0*21,1,$3,$1,0,0,0*%"
            "%ADD11RoundRect,0.4X1*%D10*X0Y0D03*D11*X2.0Y0D03*"))
        self.assertEqual(len(shapes), 4)
        self.assertTrue(shapes[0].inside((.2, .2)))
        self.assertAlmostEqual(shapes[1].r, .2)
        self.assertEqual(shapes[-1].box, (1.6, -.2, 2.4, .2))
        octa, = parse_gerber("%MOIN*%%FSLAX24Y24*%%AMPolygonMacroOct*5,1,8,0,0,0.080,0*%"
                             "%ADD11PolygonMacroOct*%G54D11*X3000Y3000D03*M02*")
        self.assertEqual(len(octa.segments), 8)
        self.assertAlmostEqual(octa.box[2]-octa.box[0], 2.032, places=3)
        self.assertTrue(octa.inside((7.62, 7.62)))

    def test_rectangular_sweep(self):
        shape, = parse_gerber(gerber("%ADD10R,.4X.2*%D10*X0Y0D02*X2.0Y2.0D01*"))
        self.assertTrue(shape.inside((1.2, 1.)))
        self.assertFalse(shape.inside((1.4, 1.)))

    def test_regular_polygon_and_aperture_hole(self):
        polygon, = parse_gerber(gerber("%ADD10P,2X6X30*%D10*X0Y0D03*"))
        self.assertEqual(len(polygon.segments), 6)
        parts = parse_gerber(gerber("%ADD10C,2X1*%D10*X0Y0D03*"))
        self.assertFalse(any(contact(s, Shape((0, 0))) for s in parts))
        self.assertTrue(any(contact(s, Shape((.7, 0))) for s in parts))

    def test_layer_mapping(self):
        for ext, index in (("G1", 15), ("G2L", 15), ("G3L", 16), ("GL2", 16)):
            self.assertEqual(layer("a."+ext, ""), ("copper", index))
        self.assertEqual(layer("a.G1", "G04 Layer: InnerLayer2*"), ("copper", 16))
        for ext in ("GDL", "GDD", "json", "txt"):
            self.assertIsNone(layer("a."+ext, "G04 Layer: TopLayer*"))

    def test_zip_traversal_and_exclusions(self):
        with TemporaryDirectory(dir=Path(__file__).parent) as tmp:
            path = Path(tmp)/"test.zip"
            with ZipFile(path, "w") as z:
                z.writestr("fab/a.GTL", gerber(CIRCLE+"X0Y0D03*"))
                z.writestr("fab/b.GDL", "malformed")
                z.writestr("fab/data.json", "ignored")
            self.assertEqual(len(load_package(path).copper[1]), 1)
            self.assertEqual(list(Path(tmp).iterdir()), [path])
            with ZipFile(path, "a") as z:
                z.writestr("../bad.txt", "")
            with self.assertRaises(ValueError):
                load_package(path)


class DrillTests(BoardTest):
    def test_slot_and_duplicate_sources(self):
        a = parse_drill(DRILL+"X1.23Y2.0\nX3.0Y4.0G85X5.0Y6.0\nM30", "PTH.DRL")
        b = parse_drill(DRILL.replace("T01", "T03")+"X1.23Y2.0\nM30", "Via.DRL")
        c = parse_drill(DRILL+"X1.23Y2.0\nM30", "NPTH.XLN")
        result = deduplicate(a+b+c)
        self.assertEqual(len(result), 3)
        self.assertEqual(result[0].sources, ["PTH.DRL", "Via.DRL"])
        self.assertEqual(result[1].end, (5., 6.))
        self.assertFalse(result[2].pth)

    def test_excellon_zero_suppression(self):
        for mode, x in (("TZ", "10000"), ("LZ", "01")):
            h, = parse_drill(f"M48\nINCH,{mode},00.0000\nT1C.02\n%\nT1\nX{x}Y0\nM30", "d.XLN")
            self.assertEqual(h.xy, (25.4, 0))
            self.assertAlmostEqual(h.diameter, .508)

    def test_via_tolerance_and_extra(self):
        self.make({"U1": ["A"]})
        with self.pcb.open("a", encoding="utf-8") as f:
            f.write(record("VIA", "v", centerX=100, centerY=200, holeDiameter=12, netName="A"))
        drill = self.root/"PTH.DRL"
        drill.write_text(DRILL+"X2.55Y5.08\nM30")
        report = self.cli("--gerber", self.root)
        self.assertEqual(report["summary"]["manufacturing"]["drill"]["matched_vias"], 1)
        drill.write_text(DRILL+"X2.7Y5.08\nM30")
        result = self.cli("--gerber", self.root, code=1)
        self.assertEqual([i["rule_id"] for i in result["issues"]], ["DRILL_VIA_MISMATCH"]*2)

    def test_cli_errors(self):
        self.make({"U1": ["A"]})
        self.assertEqual(self.cli("--gerber", self.root/"none", code=2)["code"], "E_USAGE")
        for name, data in (("bad.zip", "bad"), ("bad.GTL", HEADER+"G36*M02*"),
                           ("empty.GTL", HEADER+"%LPD*%G04 empty*M02*"),
                           ("bad.DRL", DRILL+"X1Ybad\nM30")):
            path = self.root/name
            path.write_text(data)
            error = self.cli("--gerber", path if name.endswith("zip") else self.root, code=3)
            self.assertEqual(error["schema"], "eprj3-signoff/error@1")
            self.assertEqual(error["code"], "E_PARSE")
            path.unlink()
        bomb = self.root/"bomb.zip"
        with ZipFile(bomb, "w", compression=ZIP_DEFLATED) as z:
            z.writestr("Gerber_TopLayer.GTL", "0"*(2*1024**2))
        error = self.cli("--gerber", bomb, code=3)
        self.assertEqual(error["schema"], "eprj3-signoff/error@1")
        self.assertEqual(error["code"], "E_PARSE")
        bomb.unlink()
