"""从合成工程走 CLI，独立计算两面一脚的期望值。"""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from eprj3_signoff.cli import main
from eprj3_signoff.extract import extract_project

BOM = "Designator,Qty,Top,Bottom,Supplier Part,Package\n\"U1,U2\",2,1,1,C123,TEST\n"
HEAD = "Designator,Mid X,Mid Y,Ref X,Ref Y,Pad X,Pad Y,Layer,Rotation\n"
# 一脚局部坐标 (20,10) mil，旋转 90° 后，顶面 (-10,20)，底面 (10,20)。
TOP = "U1,100,200,100,200,90,220,T,90\n"
BOTTOM = "U2,300,400,300,400,310,420,B,90\n"


def record(kind, ident, **body):
    return json.dumps(dict(type=kind, id=ident)) + "||" + json.dumps(body) + "|\n"


def project(root, dnp=False, ambiguous=False, through=False, multi=False):
    (root / "example.eprj3").write_text("{}", encoding="utf-8")
    for ext, kind in (("esch2", "SCH_PAGE"), ("epcb2", "PCB")):
        rows = []
        for i in (1, 2):
            rows.append(record("DOCHEAD", "fp", docType="FOOTPRINT", uuid=f"f{i}"))
            rows.append(record("META", "meta", title="TEST"))
            rows.append(record("PAD", "pad", num="1", centerX=20, centerY=10,
                               layerId=12 if i == 2 and through else 1))
            if ambiguous and i == 2:
                rows.append(record("PAD", "other", num="1", centerX=-20, centerY=10, layerId=1))
        rows.append(record("DOCHEAD", "head", docType=kind))
        for i in (1, 2):
            props = {"Footprint": f"f{i}", "Designator": f"U{i}", "Supplier Part": "C123",
                     "DNP": dnp and i == 2}
            rows.append(record("COMPONENT", str(i), attrs=props, x=200*i-100, y=200*i,
                               layerId=i if kind == "PCB" else None, angle=90))
        if multi and kind == "PCB":
            rows.append(record("DOCHEAD", "extra", docType="PCB"))
        (root / f"example.{ext}").write_text("".join(rows), encoding="utf-8")


class ExternalTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bom = self.root / "parts.csv"
        self.cpl = self.root / "pick.csv"
        project(self.root)

    def cli(self, *args, bom=None, cpl=None, unit="mil", code=0, as_json=True):
        argv = ["reconcile", str(self.root)]
        if as_json:
            argv.append("--json")
        if bom is not None:
            self.bom.write_text(bom, encoding="utf-8")
            argv.extend(["--bom", str(self.bom)])
        if cpl is not None:
            self.cpl.write_text(cpl, encoding="utf-8")
            argv.extend(["--cpl", str(self.cpl)])
            if unit:
                argv.extend(["--cpl-unit", unit])
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            actual = main(argv + list(args))
        self.assertEqual(actual, code, (err.getvalue(), out.getvalue()[:600]))
        if code in (2, 3):
            return err.getvalue()
        return json.loads(out.getvalue()) if as_json else out.getvalue()

    def rules(self, **kwargs):
        return [i["rule_id"] for i in self.cli(code=1, **kwargs)["issues"]]

    def test_clean_four_sources(self):
        original = {p: p.read_bytes() for p in self.root.iterdir()}
        report = self.cli("--strict", bom=BOM, cpl=HEAD+TOP+BOTTOM)
        self.assertEqual((report["status"], report["schema"]), ("PASS", "eprj3-signoff/report@1"))
        self.assertEqual(report["summary"]["bom"]["matched"], 2)
        for side in ("TOP", "BOTTOM"):
            stats = report["summary"]["cpl"]["pin1"][side]
            self.assertEqual(stats["passed"], 1)
            self.assertAlmostEqual(stats["max_residual_mm"], 0)
        self.assertEqual(original, {p: p.read_bytes() for p in original})
        self.assertNotIn("schema", self.cli())
        self.assertIn("CPL", self.cli(bom=BOM, cpl=HEAD+TOP+BOTTOM, as_json=False))

    def test_quantity_and_side(self):
        for replacement, rules in (
            ("3,1,1", ["BOM_QTY_MISMATCH", "BOM_SIDE_QTY_MISMATCH"]),
            ("2,0,2", ["BOM_SIDE_QTY_MISMATCH"]),
        ):
            self.assertEqual(self.rules(bom=BOM.replace("2,1,1", replacement)), rules)

    def test_ccode_footprint_location(self):
        result = self.cli(bom="位号,Supplier,立创料号,封装\nU1,C123,C999,OTHER\nU2,C456,C123,TEST", code=1)
        a, b = result["issues"]
        self.assertEqual([a["rule_id"], b["rule_id"]], ["BOM_CCODE_MISMATCH", "BOM_FOOTPRINT_MISMATCH"])
        self.assertEqual(a["locations"][-1]["addresses"]["ccode"], "C2")
        self.assertEqual(a["evidence"]["expected"], "C123")
        self.assertNotIn(str(self.root), json.dumps(a))
        self.cli(bom="Ref,Supplier\nU1,C999\nU2,C999")

    def test_bom_membership(self):
        self.assertCountEqual(self.rules(bom="Ref\nU1\nU1\nU9"),
                              ["BOM_DUPLICATE_DESIGNATOR", "BOM_MISSING_COMPONENT", "BOM_EXTRA_COMPONENT"])

    def test_dnp(self):
        project(self.root, dnp=True)
        clean = "Ref,Qty,DNP\nU1,1,no\nU2,0,yes\n"
        self.cli("--strict", bom=clean, cpl=HEAD+TOP)
        self.assertCountEqual(self.rules(bom=BOM, cpl=HEAD+TOP+BOTTOM),
                              ["BOM_DNP_LEAK", "CPL_DNP_LEAK"])
        self.assertIn("BOM_DNP_CONFLICT", self.rules(bom=clean + "U2,1,no\n"))
        self.assertEqual(self.rules(bom=clean.replace("U2,0", "U2,1")), ["BOM_QTY_MISMATCH"])

    def test_bom_to_cpl_contradiction(self):
        self.assertCountEqual(self.rules(bom="Ref,Assembly\nU1,Fitted\nU2,DNP", cpl=HEAD+TOP+BOTTOM),
                              ["BOM_DNP_CONFLICT", "CPL_DNP_LEAK"])
        self.assertIn("BOM_DNP_CONFLICT", self.rules(bom="Ref,Assembly,DNP\nU1,Fitted,yes\nU2,yes,no"))

    def test_strict_warnings(self):
        bom = "位号,DNP\nU2-U1,maybe"
        result = self.cli(bom=bom)
        self.assertEqual(result["status"], "WARN")
        self.assertCountEqual([i["rule_id"] for i in result["issues"]],
                              ["BOM_DNP_UNKNOWN", "BOM_RANGE_REVERSED"])
        self.assertEqual(self.cli("--strict", bom=bom, code=1)["summary"]["errors"], 2)
        self.bom.write_bytes("位号\nU1\nU2".encode("gb18030"))
        self.assertEqual(self.cli("--bom", str(self.bom))["issues"][0]["rule_id"], "BOM_ENCODING_FALLBACK")

    def test_cpl_membership(self):
        self.assertCountEqual(self.rules(cpl=HEAD+TOP+TOP+BOTTOM.replace("U2", "U9")),
                              ["CPL_MISSING_COMPONENT", "CPL_DUPLICATE_DESIGNATOR", "CPL_EXTRA_COMPONENT"])

    def test_geometry_faults(self):
        for before, after, rule in [
            (",B,", ",T,", "CPL_LAYER_MISMATCH"), (",90\n", ",95\n", "CPL_ROTATION_DRIFT"),
            (",310,", ",290,", "CPL_PIN1_DRIFT"), ("U2,300", "U2,305", "CPL_POS_DRIFT"),
            (",300,400,310", ",301,405,310", "CPL_POS_DRIFT")
        ]:
            self.assertEqual(self.rules(cpl=HEAD+TOP+BOTTOM.replace(before, after)), [rule])

    def test_origin_compensation(self):
        shifted = HEAD + "U1,90,220,90,220,80,240,T,90\nU2,290,420,290,420,300,440,B,90"
        report = self.cli(cpl=shifted)
        issue, = report["issues"]
        self.assertEqual((issue["rule_id"], issue["severity"]), ("CPL_ORIGIN_OFFSET", "WARN"))
        self.assertEqual(issue["evidence"]["affected"], ["U1", "U2"])
        self.cli("--strict", "--origin-mm", "0.254", "-0.508", cpl=shifted)
        self.assertEqual(self.cli("--strict", cpl=shifted, code=1)["summary"]["errors"], 1)

    def test_single_drift_is_not_origin(self):
        project(self.root, dnp=True)
        self.assertEqual(self.rules(cpl=HEAD + TOP.replace("U1,100", "U1,150")), ["CPL_POS_DRIFT"])

    def test_tolerances_and_angles(self):
        cpl = HEAD + TOP.replace("U1,100", "U1,103").replace(",90,220", ",87,220") + BOTTOM.replace(",90\n", ",91\n")
        self.cli("--angle-tol-deg", "1", "--pos-tol-mm", "0.08", "--pin1-tol-mm", "0.08", cpl=cpl)
        self.cli(cpl=HEAD + TOP.replace(",90\n", ",-270\n") + BOTTOM)
        pcb = self.root / "example.epcb2"
        pcb.write_text(pcb.read_text().replace('"angle": 90', '"angle": 0'), encoding="utf-8")
        self.cli("--strict", cpl=HEAD + "U1,100,200,100,200,120,210,T,359.9\nU2,300,400,300,400,320,390,B,360")

    def test_tolerance_boundary(self):
        pick = "U1,2.59,5.08,2.54,5.08,2.336,5.588,T,90.5\n"
        project(self.root, dnp=True)
        self.cli("--strict", cpl=HEAD + pick, unit="mm")
        self.assertEqual(self.rules(cpl=HEAD + pick.replace("2.336", "2.33601"), unit="mm"),
                         ["CPL_PIN1_DRIFT"])

    def test_blank_side_counts(self):
        project(self.root, dnp=True)
        self.cli(bom="Ref,Qty,Top,Bottom\nU1,1,1,\n")
        self.assertEqual(self.rules(bom="Ref,Qty,Top,Bottom\nU1,1,,\n"), ["BOM_SIDE_QTY_MISMATCH"])
        self.cli(bom="Ref,Qty\nU1,\n", code=3)

    def test_smd_scope_from_board(self):
        project(self.root, through=True)
        self.assertEqual(self.rules(cpl=HEAD+TOP), ["CPL_MISSING_COMPONENT"])
        self.cli("--strict", "--cpl-scope", "smd-only", cpl=HEAD+TOP)
        self.cli("--strict", cpl=HEAD+TOP+BOTTOM)

    def test_ambiguous_pin_and_absent_columns(self):
        project(self.root, ambiguous=True)
        result = self.cli(cpl=HEAD+TOP+BOTTOM)
        self.assertEqual(result["coverage"]["pin1_checked"], 1)
        self.assertEqual(result["issues"][0]["rule_id"], "CPL_FRAME_UNRESOLVED")
        self.assertEqual(len(extract_project(self.root).footprint_pads["example.epcb2", "f2"]), 2)
        report = self.cli(cpl="Ref,X,Y,Layer,Rot\nU1,100,200,1,90\nU2,300,400,2,90")
        self.assertEqual(report["coverage"]["unresolved"], 2)

    def test_usage_errors(self):
        self.cli("--bom", str(self.bom), code=2)
        self.cli("--pos-tol-mm", "-1", cpl=HEAD, code=2)
        self.cli("--origin-mm", "nan", "0", cpl=HEAD, code=2)
        self.cli("--cpl-unit", "mm", code=2)
        self.cli("--encoding", "invalid_encoding", bom=BOM, code=2)
        project(self.root, multi=True)
        self.cli(bom=BOM, code=2)

    def test_parse_failures(self):
        self.cli(bom="Qty\n2", code=3)
        self.cli(cpl="Ref,X,Y\nU1,0,0", code=3)
        self.cli(cpl=HEAD+TOP, unit=None, code=3)
        self.cli(cpl=HEAD+TOP.replace("100", "100mm"), code=3)
        self.cli(bom="Ref\nR1-R2001", code=3)
        for ext in (".xlsx", ".xls"):
            path = self.bom.with_suffix(ext)
            path.write_bytes(b"bad zip")
            self.assertIn(ext, self.cli("--bom", str(path), code=3))

    def test_internal_error_redacted(self):
        with patch("eprj3_signoff.cli.read_bom", side_effect=RuntimeError("secret")):
            report = self.cli(bom=BOM, code=5)
        self.assertEqual(report["schema"], "eprj3-signoff/error@1")
        self.assertEqual(report["code"], "E_INTERNAL")
        self.assertNotIn("secret", str(report))

    def test_origin_offset_with_single_real_drift(self):
        # 4 颗器件：全板中心和一脚均平移 +100 mm，仅 U1 的中心额外真漂移 +0.5 mm。
        for ext, kind in (("esch2", "SCH_PAGE"), ("epcb2", "PCB")):
            rows = [
                record("DOCHEAD", "fp", docType="FOOTPRINT", uuid="f1"),
                record("META", "meta", title="SOIC-8"),
                record("PAD", "p1", num="1", centerX=100, centerY=50, layerId=1),
                record("DOCHEAD", "head", docType=kind),
            ]
            for i, (cx, cy, layer, ang) in enumerate([
                (1000, 1000, 1, 0), (2000, 1000, 2, 90),
                (3000, 1000, 2, 180), (4000, 1000, 2, 270),
            ], 1):
                props = {"Footprint": "f1", "Designator": f"U{i}", "Supplier Part": "C123"}
                rows.append(record("COMPONENT", str(i), attrs=props, x=cx, y=cy,
                                   layerId=layer if kind == "PCB" else None, angle=ang))
            (self.root / f"example.{ext}").write_text("".join(rows), encoding="utf-8")

        import math
        lines = ["Designator,Mid X (mm),Mid Y (mm),Layer,Rotation,Pad X (mm),Pad Y (mm)"]
        bad_lines = list(lines)
        for i, (cx, cy, side, ang) in enumerate([
            (1000, 1000, "T", 0), (2000, 1000, "B", 90),
            (3000, 1000, "B", 180), (4000, 1000, "B", 270),
        ], 1):
            mx, my = cx * 0.0254 + 100.0, cy * 0.0254 + 100.0
            lx, ly = 100.0, (-50.0 if side == "B" else 50.0)
            rad = math.radians(ang)
            px = mx + 0.0254 * (math.cos(rad) * lx - math.sin(rad) * ly)
            py = my + 0.0254 * (math.sin(rad) * lx + math.cos(rad) * ly)
            drift = 0.5 if i == 1 else 0.0
            lines.append(f"U{i},{mx + drift:.6f},{my:.6f},{side},{ang},{px:.6f},{py:.6f}")
            # 底面未翻转局部 Y 的错误公式
            wy = 50.0
            bpx = mx + 0.0254 * (math.cos(rad) * lx - math.sin(rad) * wy)
            bpy = my + 0.0254 * (math.sin(rad) * lx + math.cos(rad) * wy)
            bad_lines.append(f"U{i},{mx:.6f},{my:.6f},{side},{ang},{bpx:.6f},{bpy:.6f}")

        report = self.cli(cpl="\n".join(lines), unit=None, code=1)
        self.assertEqual([(i["rule_id"], i["designator"], i["severity"]) for i in report["issues"]],
                         [("CPL_ORIGIN_OFFSET", "", "WARN"), ("CPL_POS_DRIFT", "U1", "ERROR")])
        bad_report = self.cli(cpl="\n".join(bad_lines), unit=None, code=1)
        pin_drifts = [i["designator"] for i in bad_report["issues"] if i["rule_id"] == "CPL_PIN1_DRIFT"]
        self.assertEqual(pin_drifts, ["U2", "U3", "U4"])

    def test_case_insensitive_footprint_gb18030_and_json_errors(self):
        project(self.root, dnp=True)
        gb_bom = "位号,数量,封装,立创编号,是否不贴\r\nU1,1, test ,c123,否\r\nU2,0,TEST,C123,不贴装\r\n"
        self.bom.write_bytes(gb_bom.encode("gb18030"))
        report = self.cli("--bom", str(self.bom))
        self.assertEqual([i["rule_id"] for i in report["issues"]], ["BOM_ENCODING_FALLBACK"])
        self.assertEqual(self.cli("--strict", "--bom", str(self.bom), code=1)["summary"]["errors"], 1)

        # 验证 --json 下退出码 2/3 返回结构化 eprj3-signoff/error@1 且无 Traceback
        from zipfile import ZipFile
        empty_zip = self.root / "no_workbook.xlsx"
        with ZipFile(empty_zip, "w") as z:
            z.writestr("dummy.txt", "x")
        ole2 = self.root / "legacy.xls"
        ole2.write_bytes(b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1" + b"\x00" * 64)
        for extra, expected_code, err_code in (
            (["--bom", str(self.root / "missing.csv")], 2, "E_USAGE"),
            (["--bom", str(empty_zip)], 3, "E_PARSE"),
            (["--bom", str(ole2)], 3, "E_PARSE"),
        ):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = main(["reconcile", str(self.root), "--json", *extra])
            self.assertEqual(rc, expected_code)
            self.assertNotIn("Traceback", err.getvalue())
            payload = json.loads(out.getvalue())
            self.assertEqual((payload["schema"], payload["code"]), ("eprj3-signoff/error@1", err_code))
