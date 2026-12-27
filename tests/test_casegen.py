"""cases._lib.{ziputil,casegen,gerber_synth} 单测（自包含临时夹具，不污染仓库）。"""
import csv
import io
import json
import math
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "src")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from cases._lib import casegen, gerber_synth, ziputil  # noqa: E402
from eprj3_signoff.rules import yaml_lite  # noqa: E402


# ---------------------------------------------------------------------------
# 自包含夹具
# ---------------------------------------------------------------------------

def record(header: dict, body: dict | None) -> str:
    head = json.dumps(header, ensure_ascii=False, separators=(",", ":"))
    tail = "" if body is None else json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    return head + "||" + tail + "|"


def parse_lines(text: str) -> list[tuple[dict, dict | None]]:
    rows = []
    for line in text.splitlines():
        if not line.strip():
            continue
        header, rest = line.split("||", 1)
        body_text = rest[:-1] if rest.endswith("|") else rest
        rows.append((json.loads(header), json.loads(body_text) if body_text else None))
    return rows


def gerber_header() -> str:
    return "%FSLAX46Y46*%\n%MOMM*%\n%LPD*%\n"


def make_gerber_zip(path: Path) -> None:
    gtl = (
        "%TF.GenerationSoftware,test,1*%\n" + gerber_header()
        + "%ADD10C,0.5*%\nD10*\nX1000000Y2000000D03*\nM02*\n"
    )
    gbl = (
        "%TF.GenerationSoftware,test,1*%\n" + gerber_header()
        + "%ADD10C,0.5*%\nD10*\nX2000000Y2000000D03*\nM02*\n"
    )
    gbp = (
        "%TF.GenerationSoftware,test,1*%\n" + gerber_header()
        + "%ADD10R,0.9X0.8*%\nD10*\nX1000000Y2000000D03*\nM02*\n"
    )
    gto = (
        "%TF.GenerationSoftware,test,1*%\n" + gerber_header()
        + "%ADD10C,0.15*%\nD10*\nX1000000Y2000000D03*\nM02*\n"
    )
    gbo = (
        "%TF.GenerationSoftware,test,1*%\n" + gerber_header()
        + "%ADD10C,0.15*%\nD10*\nX1000000Y2000000D03*\n"
        + "X3000000Y2000000D03*\nM02*\n"
    )
    gko = (
        "%TF.GenerationSoftware,test,1*%\n" + gerber_header()
        + "%ADD10C,0.1*%\nD10*\nX0Y0D02*\nX50000000Y50000000D01*\nM02*\n"
    )
    drl = (
        "M48\n; test drill\nMETRIC\nT1C0.800\n%\nG90\nG05\nT1\n"
        "X10.000Y20.000\nG85X12.000Y20.000\nX12.000Y40.000\nM30\n"
    )
    entries = {
        "demo.GTL": gtl, "demo.GBL": gbl, "demo.GBP": gbp, "demo.GTO": gto,
        "demo.GBO": gbo, "demo.GKO": gko, "demo.DRL": drl,
    }
    ziputil.write_deterministic(path, {k: v.encode("utf-8") for k, v in entries.items()})


def make_case(base: Path) -> Path:
    case_dir = base / "demo_case"
    good = case_dir / "good"
    (good / "sch").mkdir(parents=True)
    (good / "pcb").mkdir(parents=True)
    (good / "ext").mkdir(parents=True)
    (good / "gerber").mkdir(parents=True)
    (case_dir / "rules").mkdir(parents=True)
    (case_dir / "expected").mkdir(parents=True)

    # 索引文件（_resolve_file 的 index 别名）
    (good / "demo.eprj3").write_text("{\"schema\":\"eprj3/index@1\"}\n", encoding="utf-8")

    # 原理图：U1（含多个 ATTR）+ R1
    sch_lines = [
        record({"type": "DOCHEAD", "ticket": 1, "id": "doc-sch"}, {"docType": "SCH_PAGE", "uuid": "sch1"}),
        record({"type": "COMPONENT", "ticket": 2, "id": "sch-u1"},
               {"rotation": 0, "partId": "part-u1", "attrs": {"Unique ID": "u1"}}),
        record({"type": "ATTR", "ticket": 3, "id": "sch-u1-des"},
               {"parentId": "sch-u1", "key": "Designator", "value": "U1"}),
        record({"type": "ATTR", "ticket": 4, "id": "sch-u1-part"},
               {"parentId": "sch-u1", "key": "Supplier Part", "value": "C1"}),
        record({"type": "ATTR", "ticket": 5, "id": "sch-u1-fp"},
               {"parentId": "sch-u1", "key": "Footprint", "value": "fp1"}),
        record({"type": "COMPONENT", "ticket": 6, "id": "sch-r1"},
               {"rotation": 90, "partId": "part-r1", "attrs": {"Unique ID": "r1"}}),
        record({"type": "ATTR", "ticket": 7, "id": "sch-r1-des"},
               {"parentId": "sch-r1", "key": "Designator", "value": "R1"}),
        record({"type": "ATTR", "ticket": 8, "id": "sch-r1-part"},
               {"parentId": "sch-r1", "key": "Supplier Part", "value": "C2"}),
    ]
    (good / "sch" / "demo.esch2").write_text("\n".join(sch_lines) + "\n", encoding="utf-8")

    # PCB：FOOTPRINT 文档在 PCB 文档之前；U1 位于 (10mm, 20mm)
    pcb_lines = [
        record({"type": "DOCHEAD", "ticket": 1, "id": "doc-fp"},
               {"docType": "FOOTPRINT", "uuid": "fp1"}),
        record({"type": "PAD", "ticket": 2, "id": "p1"},
               {"layerId": "1", "netName": "", "num": "1", "centerX": 0, "centerY": 0,
                "padAngle": 0, "hole": None, "defaultPad": ["ELLIPSE", 40, 40],
                "plated": False, "padType": "NORMAL", "padLen": 0}),
        record({"type": "PAD", "ticket": 3, "id": "p2"},
               {"layerId": "1", "netName": "", "num": "2", "centerX": 100, "centerY": 0,
                "padAngle": 0, "hole": None, "defaultPad": ["ELLIPSE", 40, 40],
                "plated": False, "padType": "NORMAL", "padLen": 0}),
        record({"type": "PAD", "ticket": 4, "id": "p3"},
               {"layerId": "2", "netName": "", "num": "3", "centerX": 0, "centerY": 100,
                "padAngle": 0, "hole": None, "defaultPad": ["RECT", 30, 30],
                "plated": False, "padType": "NORMAL", "padLen": 0}),
        record({"type": "DOCHEAD", "ticket": 5, "id": "doc-pcb"},
               {"docType": "PCB", "uuid": "pcb1"}),
        record({"type": "COMPONENT", "ticket": 10, "id": "comp-u1"},
               {"x": 393.700787, "y": 787.401575, "angle": 0, "layerId": "1",
                "attrs": {"Unique ID": "u1"}}),
        record({"type": "ATTR", "ticket": 11, "id": "pcb-u1-des"},
               {"parentId": "comp-u1", "key": "Designator", "value": "U1"}),
        record({"type": "ATTR", "ticket": 12, "id": "pcb-u1-fp"},
               {"parentId": "comp-u1", "key": "Footprint", "value": "fp1"}),
        record({"type": "PAD_NET", "ticket": 13, "id": "[\"PAD_NET\",\"comp-u1\",\"1\",\"p1\"]"},
               {"padNet": "SIG", "padLen": 0}),
        record({"type": "PAD_NET", "ticket": 14, "id": "[\"PAD_NET\",\"comp-u1\",\"2\",\"p2\"]"},
               {"padNet": "GND", "padLen": 0}),
        record({"type": "LINE", "ticket": 20, "id": "line-vin"},
               {"layerId": 1, "netName": "VIN", "startX": 0, "startY": 0,
                "endX": 100, "endY": 0, "width": 10}),
        record({"type": "LINE", "ticket": 21, "id": "line-gnd"},
               {"layerId": 1, "netName": "GND", "startX": 0, "startY": 50,
                "endX": 100, "endY": 50, "width": 10}),
        record({"type": "LINE", "ticket": 22, "id": "line-bot"},
               {"layerId": 2, "netName": "GND", "startX": 0, "startY": 0,
                "endX": 50, "endY": 0, "width": 10}),
    ]
    (good / "pcb" / "demo.epcb2").write_text("\n".join(pcb_lines) + "\n", encoding="utf-8")

    # CSV（BOM 前缀测试保留）
    bom_csv = "Designator,Qty,Top,Bottom,Supplier Part\nU1,1,1,0,C1\nR1,2,2,0,C2\n"
    (good / "ext" / "bom_good.csv").write_bytes(b"\xef\xbb\xbf" + bom_csv.encode("utf-8"))
    cpl_csv = "Designator,Mid X,Mid Y,Layer,Rotation\nU1,10mm,20mm,Top,0\nR1,30mm,10mm,Top,90\n"
    (good / "ext" / "cpl_good.csv").write_text(cpl_csv, encoding="utf-8")

    make_gerber_zip(good / "gerber" / "demo_gerber.zip")

    # YAML 规则文件
    initial_rules = {
        "schema_version": 1,
        "meta": {"name": "demo", "keep": True},
        "rails": [{"id": "5V", "voltage_v": 5}],
    }
    (case_dir / "rules" / "case.yaml").write_text(casegen.dump_yaml(initial_rules), encoding="utf-8")

    variants = {"variants": [
        {
            "id": "v_lceda",
            "title": "lceda 记录类 ops",
            "argv": ["check", "--json"],
            "expect": {"exit_code": 1, "must_rules": ["FOOTPRINT_MISMATCH"]},
            "ops": [
                {"op": "attr", "file": "sch", "ref": "U1", "set": {"Supplier Part": "C99"}},
                {"op": "dup_component", "file": "sch", "ref": "U1", "set": {"Supplier Part": "C88"}},
                {"op": "drop_component", "file": "sch", "ref": "R1"},
                {"op": "set_pad_net", "file": "pcb", "ref": "U1", "pin": "1", "net": "SIG2"},
                {"op": "add_via", "file": "pcb", "x_mm": 5, "y_mm": 6, "hole_mm": 0.3,
                 "dia_mm": 0.6, "net": "GND"},
                {"op": "drop_record", "file": "pcb", "kind": "LINE", "pred": {"netName": "VIN"}},
                {"op": "move_pad", "file": "pcb", "ref": "U1", "dx_mm": 2.54, "dy_mm": -1.27},
                {"op": "add_line", "file": "pcb", "net": "VOUT", "layer": "TOP",
                 "points": [[0, 0], [10, 0]], "width_mm": 0.25},
                {"op": "resize_line", "file": "pcb", "pred": {"netName": "VOUT"}, "nth": 0,
                 "width_mm": 0.15},
            ],
        },
        {
            "id": "v_csv_yaml",
            "title": "CSV 与 YAML 类 ops",
            "ops": [
                {"op": "csv_patch", "file": "ext/bom_good.csv", "where": {"Designator": "U1"},
                 "set": {"Supplier Part": "C99"}},
                {"op": "csv_dup", "file": "ext/bom_good.csv", "where": {"Designator": "R1"},
                 "set": {"Designator": "R2"}},
                {"op": "csv_append", "file": "ext/bom_good.csv",
                 "row": {"Designator": "U9", "Qty": 1, "Top": 1, "Bottom": 0, "Supplier Part": "C9"}},
                {"op": "csv_drop", "file": "ext/bom_good.csv", "where": {"Designator": "U1"}},
                {"op": "yaml_patch", "file": "rules", "path": "rails.0.voltage_v", "value": 3.3},
                {"op": "yaml_delete", "file": "rules", "path": "meta.keep"},
                {"op": "yaml_add", "file": "rules", "path": "meta", "key": "added", "value": "yes"},
                {"op": "yaml_add", "file": "rules", "path": "rails",
                 "value": {"id": "3V3", "voltage_v": 3.3}},
            ],
        },
        {
            "id": "v_gerber",
            "title": "Gerber/Excellon 文本 ops",
            "ops": [
                {"op": "gerber_op", "action": "add_flash", "layer": "GTL", "x_mm": 1.5,
                 "y_mm": 1.5, "diameter_mm": 0.4},
                {"op": "gerber_op", "action": "add_trace", "layer": "GTL",
                 "points": [[0, 0], [2, 0]], "width_mm": 0.2},
                {"op": "gerber_op", "action": "unmirror_gbo"},
                {"op": "gerber_op", "action": "shrink_paste", "layer": "GBP", "dcode": 10,
                 "w_mm": 0.2, "h_mm": 0.2},
                {"op": "gerber_op", "action": "drop_layer", "layer": "GTO"},
                {"op": "gerber_op", "action": "drop_slot"},
                {"op": "gerber_op", "action": "shift_drill", "index": 0, "dx_mm": 0.5, "dy_mm": 0},
                {"op": "gerber_op", "action": "drop_drill", "index": 1},
            ],
        },
        {
            "id": "v_regen",
            "title": "regen_gerber 从 .epcb2 重生成制造包",
            "ops": [
                {"op": "add_via", "file": "pcb", "x_mm": 5, "y_mm": 6, "hole_mm": 0.3,
                 "dia_mm": 0.6, "net": "GND"},
                {"op": "move_pad", "file": "pcb", "ref": "U1", "dx_mm": 5},
                {"op": "regen_gerber", "file": "gerber"},
            ],
        },
    ]}
    (case_dir / "expected" / "variants.json").write_text(
        json.dumps(variants, ensure_ascii=False, indent=2), encoding="utf-8")
    return case_dir


class ZipUtilTest(unittest.TestCase):
    def test_deterministic_bytes_and_metadata(self):
        entries = {"b.txt": b"beta", "a.txt": b"alpha", "dir/c.bin": bytes(range(256))}
        first = ziputil.build_deterministic_bytes(entries)
        second = ziputil.build_deterministic_bytes(list(reversed(list(entries.items()))))
        self.assertEqual(first, second)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "out.zip"
            ziputil.write_deterministic(path, entries)
            self.assertEqual(path.read_bytes(), first)
            with zipfile.ZipFile(path) as book:
                infos = book.infolist()
                self.assertEqual([info.filename for info in infos], ["a.txt", "b.txt", "dir/c.bin"])
                for info in infos:
                    self.assertEqual(info.date_time, (1980, 1, 1, 0, 0, 0))
                    self.assertEqual(info.create_system, 3)
                    self.assertEqual(info.external_attr, 0o644 << 16)
                    self.assertEqual(info.compress_type, zipfile.ZIP_DEFLATED)
            self.assertEqual(ziputil.read_entries(path), entries)
            self.assertEqual(len(ziputil.sha256_file(path)), 64)
            self.assertEqual(ziputil.sha256_tree(Path(tmp)), ziputil.sha256_tree(Path(tmp)))

    def test_rejects_unsafe_names(self):
        for bad in ("../evil", "a/../b", "/abs.txt", "C:/win.txt", "a\\b.txt", "a//b", ""):
            with self.assertRaises(ziputil.ZipSecurityError):
                ziputil.validate_name(bad)
        with self.assertRaises(ziputil.ZipSecurityError):
            ziputil.build_deterministic_bytes({"../x": b"1"})
        with self.assertRaises(ziputil.ZipSecurityError):
            ziputil.build_deterministic_bytes([("a.txt", b"1"), ("a.txt", b"2")])

    def test_read_rejects_unsafe_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.zip"
            with zipfile.ZipFile(path, "w") as book:
                book.writestr("../escape.txt", "x")
            with self.assertRaises(ziputil.ZipSecurityError):
                ziputil.read_entries(path)


class CasegenTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.case_dir = make_case(self.tmp)
        self.case_hash_before = ziputil.sha256_tree(self.case_dir)

    def tearDown(self):
        # 物化目录若写在 tmp 内会被一并清理；dest=None 的临时目录单独清理。
        self._tmp.cleanup()

    def _materialize(self, variant_id, dest=None):
        dest_path, meta = casegen.materialize(self.case_dir, variant_id, dest=dest)
        if dest is None:
            self.addCleanup(shutil.rmtree, dest_path, True)
        return Path(dest_path), meta

    def test_lceda_ops_and_untouched_lines(self):
        dest, meta = self._materialize("v_lceda")
        self.assertEqual(meta["id"], "v_lceda")
        self.assertEqual(meta["ops"], ["attr", "dup_component", "drop_component", "set_pad_net",
                                       "add_via", "drop_record", "move_pad", "add_line",
                                       "resize_line"])
        self.assertEqual(meta["op_count"], 9)
        self.assertEqual(meta["argv"], ["check", "--json"])
        self.assertEqual(meta["expect"]["exit_code"], 1)
        self.assertEqual(meta["dest"], str(dest))

        sch_before = (self.case_dir / "good" / "sch" / "demo.esch2").read_text(encoding="utf-8").splitlines()
        sch_after_path = dest / "good" / "sch" / "demo.esch2"
        sch_after = sch_after_path.read_text(encoding="utf-8").splitlines()
        # 仅改动被修改的 ATTR 行，其余原始行保持原字节
        unchanged = [line for line in sch_before
                     if '"id":"sch-u1-part"' not in line and '"id":"sch-r1"' not in line]
        for line in unchanged:
            self.assertIn(line, sch_after)
        changed_line = next(line for line in sch_after if '"id":"sch-u1-part"' in line)
        self.assertIn('"value":"C99"', changed_line)
        self.assertNotIn(changed_line, sch_before)
        self.assertFalse(any('"id":"sch-r1"' in line for line in sch_after))
        # dup_component 新增 COMPONENT/ATTR 行，Supplier Part=C88
        self.assertIn('"Supplier Part","value":"C88"', "\n".join(sch_after))
        self.assertIn("sch-u1-component-1", "\n".join(sch_after))
        rows = parse_lines("\n".join(sch_after))
        comps = [h for h, _ in rows if h.get("type") == "COMPONENT"]
        self.assertEqual(len(comps), 2)  # U1 + 复制件；R1 已删
        kinds = [h.get("type") for h, _ in rows]
        self.assertEqual(kinds.count("ATTR"), 8)  # 原有 5 + 复制 3
        # R1 COMPONENT 删除后其 ATTR 仍保留
        self.assertIn('"parentId":"sch-r1"', "\n".join(sch_after))

        pcb_before = (self.case_dir / "good" / "pcb" / "demo.epcb2").read_text(encoding="utf-8").splitlines()
        pcb_after = (dest / "good" / "pcb" / "demo.epcb2").read_text(encoding="utf-8").splitlines()
        # 未改动原始行保持字节一致（按集合计数）
        removed_expected = {
            next(line for line in pcb_before if '"id":"comp-u1"' in line),
            next(line for line in pcb_before if '"id":"line-vin"' in line),
            next(line for line in pcb_before if '"PAD_NET"' in line and '\\"1\\"' in line),
        }
        after_set = list(pcb_after)
        for line in pcb_before:
            if line in removed_expected:
                continue
            self.assertIn(line, after_set)
        pcb_rows = parse_lines("\n".join(pcb_after))
        # set_pad_net
        pad_nets = {}
        for header, body in pcb_rows:
            if header.get("type") == "PAD_NET":
                pad_nets[header["id"]] = body
        self.assertEqual(pad_nets['["PAD_NET","comp-u1","1","p1"]']["padNet"], "SIG2")
        self.assertEqual(pad_nets['["PAD_NET","comp-u1","2","p2"]']["padNet"], "GND")
        # add_via
        vias = [body for header, body in pcb_rows if header.get("type") == "VIA"]
        self.assertEqual(len(vias), 1)
        self.assertAlmostEqual(vias[0]["centerX"], 5 / 0.0254, places=5)
        self.assertAlmostEqual(vias[0]["centerY"], 6 / 0.0254, places=5)
        self.assertAlmostEqual(vias[0]["holeDiameter"], 0.3 / 0.0254, places=5)
        self.assertAlmostEqual(vias[0]["viaDiameter"], 0.6 / 0.0254, places=5)
        self.assertEqual(vias[0]["netName"], "GND")
        # drop_record
        lines = [body for header, body in pcb_rows if header.get("type") == "LINE"]
        self.assertFalse(any(body.get("netName") == "VIN" for body in lines))
        self.assertEqual(sum(1 for body in lines if body.get("netName") == "GND"), 2)
        vout_lines = [body for body in lines if body.get("netName") == "VOUT"]
        self.assertEqual(len(vout_lines), 1)
        # resize_line 覆盖 add_line 的宽度
        self.assertAlmostEqual(vout_lines[0]["width"], 0.15 / 0.0254, places=5)
        self.assertEqual(vout_lines[0]["layerId"], 1)
        self.assertAlmostEqual(vout_lines[0]["endX"], 10 / 0.0254, places=5)
        # move_pad
        comps_pcb = [body for header, body in pcb_rows if header.get("type") == "COMPONENT"]
        self.assertEqual(len(comps_pcb), 1)
        self.assertAlmostEqual(comps_pcb[0]["x"], 12.54 / 0.0254, places=4)
        self.assertAlmostEqual(comps_pcb[0]["y"], 18.73 / 0.0254, places=4)
        self.assertEqual(ziputil.sha256_tree(self.case_dir), self.case_hash_before)

    def test_csv_and_yaml_ops(self):
        dest, meta = self._materialize("v_csv_yaml")
        self.assertEqual(meta["op_count"], 8)
        bom_path = dest / "good" / "ext" / "bom_good.csv"
        raw = bom_path.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "CSV 写入应保留 BOM")
        rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline="")))
        by_des = {}
        for row in rows:
            by_des.setdefault(row["Designator"], []).append(row)
        self.assertNotIn("U1", by_des)
        self.assertEqual(set(by_des), {"R1", "R2", "U9"})
        self.assertEqual(len(by_des["R1"]), 1)
        self.assertEqual(by_des["R2"][0]["Supplier Part"], "C2")
        self.assertEqual(by_des["R2"][0]["Qty"], "2")
        self.assertEqual(by_des["R1"][0]["Supplier Part"], "C2")
        self.assertEqual(by_des["U9"][0]["Supplier Part"], "C9")
        self.assertEqual(by_des["U9"][0]["Qty"], "1")

        rules_path = dest / "rules" / "case.yaml"
        text = rules_path.read_text(encoding="utf-8")
        self.assertTrue(text.endswith("\n"))
        self.assertIn('"schema_version": 1', text)
        self.assertIn('"meta":\n  "name": "demo"', text)
        self.assertIn('  - {"id": "5V", "voltage_v": 3.3}', text)
        data = yaml_lite.loads(text, "case.yaml")
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["meta"], {"name": "demo", "added": "yes"})
        self.assertEqual(data["rails"], [{"id": "5V", "voltage_v": 3.3},
                                         {"id": "3V3", "voltage_v": 3.3}])

    def test_gerber_text_ops(self):
        dest, meta = self._materialize("v_gerber")
        self.assertEqual(meta["op_count"], 8)
        zip_path = dest / "good" / "gerber" / "demo_gerber.zip"
        entries = ziputil.read_entries(zip_path)
        self.assertNotIn("demo.GTO", entries)
        self.assertTrue({"demo.GTL", "demo.GBL", "demo.GBP", "demo.GBO", "demo.GKO",
                         "demo.DRL"} <= set(entries))
        gtl = entries["demo.GTL"].decode("utf-8")
        self.assertIn("%ADD11C,0.4*%", gtl)
        self.assertIn("X1500000Y1500000D03*", gtl)
        self.assertIn("%ADD12C,0.2*%", gtl)
        self.assertIn("X0Y0D02*", gtl)
        self.assertIn("X2000000Y0D01*", gtl)
        gbp = entries["demo.GBP"].decode("utf-8")
        self.assertIn("%ADD10R,0.2X0.2*%", gbp)
        gbo_lines = [line for line in entries["demo.GBO"].decode("utf-8").splitlines()
                     if line.startswith("X")]
        self.assertEqual(gbo_lines, ["X3000000Y2000000D03*", "X1000000Y2000000D03*"])
        drl = entries["demo.DRL"].decode("utf-8")
        self.assertNotIn("G85", drl)
        self.assertIn("X10.500Y20.000", drl)
        self.assertNotIn("X12.000Y40.000", drl)

    def test_regen_gerber_and_determinism(self):
        dest, meta = self._materialize("v_regen")
        self.assertEqual(meta["ops"], ["add_via", "move_pad", "regen_gerber"])
        zip_path = dest / "good" / "gerber" / "demo_gerber.zip"
        entries = ziputil.read_entries(zip_path)
        self.assertEqual(set(entries),
                         {"demo.GTL", "demo.GBL", "demo.GBP", "demo.GTP", "demo.GKO", "demo.DRL"})
        gtl = entries["demo.GTL"].decode("utf-8")
        self.assertIn("%FSLAX46Y46*%", gtl)
        self.assertIn("X15000000Y20000000D03*", gtl)  # U1 移到 x=15mm 后焊盘 1 闪绘
        drl = entries["demo.DRL"].decode("utf-8")
        self.assertIn("T1C0.300", drl)
        self.assertIn("X5.000Y6.000", drl)
        pcb_path = dest / "good" / "pcb" / "demo.epcb2"
        pads = gerber_synth.pad_world_positions(pcb_path)
        pad_u1 = [p for p in pads if p["ref"] == "U1" and p["num"] == "1"]
        self.assertEqual(len(pad_u1), 1)
        self.assertAlmostEqual(pad_u1[0]["x_mm"], 15.0, places=4)
        self.assertAlmostEqual(pad_u1[0]["y_mm"], 20.0, places=4)
        self.assertEqual(ziputil.sha256_tree(self.case_dir), self.case_hash_before)

        # 两次物化整棵目录树 SHA-256 一致
        dest2, _ = self._materialize("v_regen")
        self.assertEqual(ziputil.sha256_tree(dest), ziputil.sha256_tree(dest2))
        dest_l1, _ = self._materialize("v_lceda")
        dest_l2, _ = self._materialize("v_lceda")
        self.assertEqual(ziputil.sha256_tree(dest_l1), ziputil.sha256_tree(dest_l2))

    def test_gerber_synth_deterministic_package(self):
        pcb_path = self.case_dir / "good" / "pcb" / "demo.epcb2"
        entries = gerber_synth.synthesize(pcb_path)
        self.assertIn("demo.GTL", entries)
        self.assertIn("demo.GBL", entries)
        self.assertIn("demo.GBP", entries)
        self.assertIn("demo.GKO", entries)
        self.assertNotIn("demo.DRL", entries)  # 夹具 pcb 无 VIA
        out1 = self.tmp / "synth1.zip"
        out2 = self.tmp / "synth2.zip"
        gerber_synth.write_package(self.case_dir / "good", out1, pcb_path=pcb_path)
        gerber_synth.write_package(self.case_dir / "good", out2, pcb_path=pcb_path)
        self.assertEqual(ziputil.sha256_file(out1), ziputil.sha256_file(out2))
        self.assertEqual(set(ziputil.read_entries(out1)),
                         {"demo.GTL", "demo.GBL", "demo.GBP", "demo.GTP", "demo.GKO"})

    def test_bottom_placement_swaps_pad_layers(self):
        path = self.case_dir / "good" / "pcb" / "demo.epcb2"
        rows = parse_lines(path.read_text("utf-8"))
        for header, body in rows:
            if header["type"] == "COMPONENT":
                body["layerId"] = 2
        path.write_text("".join(record(h, b) + "\n" for h, b in rows), encoding="utf-8")
        pads = gerber_synth.pad_world_positions(path)
        self.assertEqual({p["num"]: p["layer"] for p in pads},
                         {"1": "BOTTOM", "2": "BOTTOM", "3": "TOP"})
        layers = gerber_synth.synthesize(path)
        self.assertEqual(layers["demo.GBP"].count(b"D03*"), 2)
        self.assertEqual(layers["demo.GTP"].count(b"D03*"), 1)

    def test_gbo_direction_and_missing_layer(self):
        from eprj3_signoff.manufacturing import gerber, stencil_silk
        path = self.case_dir / "good" / "pcb" / "demo.epcb2"
        body = dict(layerId=4, text="PCB REV12", mirror=True, origin="CENTER_MIDDLE",
                    angle=0, x=400, y=500, fontSize=50, strokeWidth=5)
        with path.open("a", encoding="utf8") as f:
            f.write(record(dict(type="STRING", ticket=30, id="revision"), body) + "\n")
        archive = self.case_dir / "good" / "gerber" / "demo_gerber.zip"
        gerber_synth.write_package(path.parent, archive)
        digest = ziputil.sha256_file(archive)
        gerber_synth.write_package(path.parent, archive)
        self.assertEqual(ziputil.sha256_file(archive), digest)

        from types import SimpleNamespace
        doc = SimpleNamespace(records=lambda kind: [SimpleNamespace(body=body, line_no=1)])

        def scan():
            issues = []
            stats = stencil_silk.silkscreen(doc, gerber.load_package(archive), issues)
            return stats["verified"], [i["rule_id"] for i in issues]

        self.assertEqual(scan(), (1, []))
        casegen.apply_op(self.case_dir, dict(op="gerber_op", action="unmirror_gbo"))
        self.assertEqual(scan(), (1, ["SILK_EXPORT_ORIENTATION_MISMATCH"]))
        casegen.apply_op(self.case_dir, dict(op="gerber_op", action="drop_layer", layer="GBO"))
        self.assertEqual(scan(), (0, []))

    def test_dup_string_requires_unambiguous_source_and_boolean(self):
        path = self.case_dir / "good" / "pcb" / "demo.epcb2"
        body = dict(layerId=4, text="J3", mirror=True, x=15, y=40)
        op = dict(op="dup_string", file="pcb", text="J3", mirror=False)
        with self.assertRaises(casegen.CasegenError):
            casegen.apply_op(self.case_dir, op)
        with path.open("a", encoding="utf8") as f:
            f.write(record(dict(type="STRING", ticket=30, id="label"), body) + "\n")
        with self.assertRaises(casegen.CasegenError):
            casegen.apply_op(self.case_dir, dict(op, mirror="false"))
        casegen.apply_op(self.case_dir, op)
        labels = [(h["id"], b) for h, b in parse_lines(path.read_text("utf8")) if h["type"] == "STRING"]
        self.assertEqual([b for _, b in labels], [body, dict(body, mirror=False)])
        self.assertNotEqual(labels[0][0], labels[1][0])
        with self.assertRaises(casegen.CasegenError):
            casegen.apply_op(self.case_dir, op)

    def test_materialize_dest_and_errors(self):
        explicit = self.tmp / "explicit_dest"
        dest, _ = casegen.materialize(self.case_dir, "v_csv_yaml", dest=explicit)
        self.assertEqual(Path(dest), explicit.resolve())
        with self.assertRaises(casegen.CasegenError):
            casegen.materialize(self.case_dir, "v_csv_yaml", dest=explicit)  # 非空拒绝覆盖
        with self.assertRaises(casegen.CasegenError):
            casegen.materialize(self.case_dir, "no_such_variant")
        with self.assertRaises(casegen.CasegenError):
            casegen.apply_ops(self.tmp, [{"op": "attr", "file": "sch", "ref": "NOPE",
                                          "set": {"x": "y"}}])
        with self.assertRaises(casegen.CasegenError):
            casegen.apply_ops(self.tmp, [{"op": "no_such_op"}])
        with self.assertRaises(casegen.CasegenError):
            casegen.apply_ops(self.tmp, [{"op": "add_via", "file": "pcb", "x_mm": "bad",
                                          "y_mm": 0, "hole_mm": 0.3, "dia_mm": 0.6}])

    def test_dump_yaml_roundtrip(self):
        data = {
            "schema_version": 1,
            "name": "测试 \"quoted\"",
            "flag": True,
            "none": None,
            "empty_map": {},
            "empty_list": [],
            "nested": {"list": [1, 2.5, "x", {"a": False}]},
        }
        text = casegen.dump_yaml(data)
        self.assertIn('"name": "测试 \\"quoted\\""', text)
        self.assertEqual(yaml_lite.loads(text, "roundtrip.yaml"), data)


if __name__ == "__main__":
    unittest.main()