import io
import json
import shutil
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from eprj3_signoff.cli import main
from eprj3_signoff.extract import extract_project, iter_documents
from eprj3_signoff.reconcile import reconcile

DEMO = Path(__file__).parent / "fixtures" / "demo"


class ReconcileTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temp.cleanup)
        self.root = shutil.copytree(DEMO, Path(temp.name) / "demo")
        self.sch = self.root / "sch/demo.esch2"
        self.pcb = self.root / "pcb/demo.epcb2"

    def cli(self, *args, path=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["reconcile", str(path or self.root), "--json", *args])
        return code, json.loads(out.getvalue()) if code < 2 else err.getvalue()

    def append(self, path, kind, ident, body=None):
        header = json.dumps({"type": kind, "id": ident})
        with path.open("a", encoding="utf-8") as f:
            f.write(header + "||" + (json.dumps(body) if body is not None else "") + "|\n")

    def override(self, path, n, key, value):
        self.append(path, "ATTR", f"override{n}-{key}",
                    {"key": key, "value": value, "parentId": f"{n:016x}"})

    def test_clean_multidoc(self):
        self.assertEqual([d.kind for d in iter_documents(self.sch)],
                         ["SYMBOL", "FOOTPRINT", "DEVICE", "SCH_PAGE", "SCH_PAGE"])
        code, result = self.cli("--strict", path=self.root / "demo.eprj3")
        self.assertEqual((code, result["issues"]), (0, []))
        s = result["summary"]
        self.assertEqual((s["nets"], s["pad_nets"], s["standalone_pads"]), (1, 2, 0))
        self.assertEqual(s["sch"]["multi_part"], {"U7": 5})
        for side in ("sch", "pcb"):
            self.assertEqual(s[side]["components"], 2)
            self.assertEqual(s[side]["fitted"], 1)
            self.assertEqual(s[side]["dnp"], ["U8"])
            self.assertEqual(s[side]["unique_ccodes"], 1)
        parts = result["sch"]["U7"]
        self.assertEqual({p["source"]["page"] for p in parts}, {"Page 1", "Page 2"})
        self.assertEqual(len({p["source"]["part_id"] for p in parts}), 5)
        self.assertEqual(parts[0]["model"], "DEMO5")
        self.assertEqual(parts[0]["footprint"], "TEST-2")
        bottom = result["pcb"]["U8"][0]["source"]
        self.assertEqual((bottom["layer"], bottom["rotation"], bottom["x"]), ("BOTTOM", 90, 20))

    def test_deleted_component_and_pad_net(self):
        self.append(self.pcb, "COMPONENT", "0000000000000002")
        self.append(self.pcb, "PAD_NET", '["PAD_NET","0000000000000002","1","p1"]')
        code, result = self.cli()
        self.assertEqual(code, 1)
        self.assertEqual(result["summary"]["pad_nets"], 1)
        issue, = result["issues"]
        self.assertEqual((issue["rule_id"], issue["designator"]), ("SCH_ONLY_COMPONENT", "U8"))
        self.assertEqual(issue["sources"][0]["page"], "Page 2")

    def test_pcb_only_and_convert_flag(self):
        self.override(self.sch, 6, "Convert to PCB", "no")
        code, result = self.cli()
        self.assertEqual(code, 1)
        self.assertEqual(result["issues"][0]["rule_id"], "PCB_ONLY_COMPONENT")
        self.append(self.pcb, "COMPONENT", "0000000000000002")
        self.assertEqual(self.cli()[0], 0)

    def test_renamed_component(self):
        self.override(self.pcb, 2, "Designator", "U99")
        code, result = self.cli()
        self.assertEqual(code, 1)
        self.assertEqual({(i["rule_id"], i["designator"]) for i in result["issues"]},
                         {("SCH_ONLY_COMPONENT", "U8"), ("PCB_ONLY_COMPONENT", "U99")})

    def test_mismatches(self):
        self.override(self.pcb, 1, "Supplier Part", "C111")
        self.override(self.pcb, 1, "Footprint", "OTHER")
        self.override(self.pcb, 1, "Add into BOM", "no")
        code, result = self.cli()
        self.assertEqual(code, 1)
        self.assertEqual({i["rule_id"] for i in result["issues"]},
                         {"CCODE_MISMATCH", "FOOTPRINT_MISMATCH", "DNP_MISMATCH"})
        for issue in result["issues"]:
            self.assertEqual((issue["severity"], issue["designator"]), ("ERROR", "U7"))
            self.assertEqual(len(issue["sources"]), 6)
            self.assertEqual(issue["sources"][-1]["layer"], "TOP")

    def test_multi_part_attribute_conflicts(self):
        self.override(self.sch, 4, "Supplier Part", "C111")
        self.override(self.sch, 4, "Add into BOM", "no")
        self.override(self.sch, 5, "Footprint", "DIFFERENT")
        code, result = self.cli()
        self.assertEqual(code, 1)
        issue, = result["issues"]
        self.assertEqual(issue["rule_id"], "MULTI_PART_SPLIT")
        for key in ("ccode", "add_into_bom", "footprint"):
            self.assertIn(key, issue["detail"])

    def test_split_identity(self):
        self.override(self.sch, 4, "Designator", "U9")
        code, result = self.cli()
        self.assertEqual(code, 1)
        self.assertIn(("MULTI_PART_SPLIT", "U7, U9"),
                      [(i["rule_id"], i["designator"]) for i in result["issues"]])

    def test_complementary_parts_without_shared_identity(self):
        self.append(self.sch, "COMPONENT", "0000000000000006")
        self.override(self.sch, 4, "Designator", "U8")
        self.override(self.sch, 4, "Unique ID", "demo-U8")
        result = reconcile(extract_project(self.root))
        self.assertIn(("MULTI_PART_SPLIT", "WARN"),
                      [(i["rule_id"], i["severity"]) for i in result["issues"]])

    def test_missing_ccode_and_strict(self):
        self.override(self.pcb, 2, "Supplier Part", "")
        self.assertEqual(self.cli()[1]["issues"], [])  # DNP
        self.override(self.pcb, 1, "Supplier Part", "unknown")
        for args, status, severity in [((), 0, "WARN"), (("--strict",), 1, "ERROR")]:
            code, result = self.cli(*args)
            self.assertEqual(code, status)
            issue, = result["issues"]
            self.assertEqual((issue["rule_id"], issue["severity"]), ("MISSING_CCODE", severity))

    def test_symbol_types_library_and_attr_order(self):
        for n, kind in enumerate([18, 19, 20, 21, 22], 1):
            self.append(self.sch, "DOCHEAD", "head", {"docType": "SYMBOL", "uuid": str(n)})
            self.append(self.sch, "META", "META", {"docType": kind})
            self.append(self.sch, "COMPONENT", "lib", {"attrs": {"Designator": "X1"}})
            self.append(self.sch, "DOCHEAD", "head", {"docType": "SCH_PAGE"})
            self.override(self.sch, 1, "Designator", "TP1")
            self.override(self.sch, 1, "Symbol", str(n))
            self.append(self.sch, "COMPONENT", "0000000000000001", {"x": 1})
        p = extract_project(self.root)
        self.assertEqual(sum(p.excluded.values()), 5)
        self.assertEqual(set(p.sch), {"U7", "U8"})
        self.assertEqual(len(p.sch["U7"]), 5)

    def test_path_and_parse_errors(self):
        self.assertEqual(self.cli(path=self.root / "missing")[0], 2)
        self.assertEqual(self.cli(path=self.sch.parent)[0], 2)
        self.sch.write_text('{"type":"ATTR"}||{}|', encoding="utf-8")
        code, message = self.cli()
        self.assertEqual(code, 3)
        self.assertIn("demo.esch2:1", message)
        self.sch.write_text("bad json", encoding="utf-8")
        self.assertEqual(self.cli()[0], 3)

    def test_probe_pad_exclusion_requires_both_sides_and_no_bom(self):
        self.override(self.sch, 6, "Assembly", "Probe pad only")
        self.assertEqual(self.cli()[1]["summary"]["probe_pads"], 0)
        self.override(self.pcb, 2, "Assembly", "Probe pad only")
        code, result = self.cli()
        self.assertEqual(code, 0)
        self.assertEqual(result["summary"]["probe_pads"], 1)
        self.assertEqual(len(result["probe_pads"]["U8"]), 2)
        self.assertNotIn("U8", result["sch"])
        self.override(self.pcb, 2, "Add into BOM", "yes")
        code, result = self.cli()
        self.assertEqual(code, 1)
        self.assertEqual(result["issues"][0]["rule_id"], "DNP_MISMATCH")

    def test_same_uuid_different_footprint_title(self):
        self.pcb.write_text(self.pcb.read_text(encoding="utf-8").replace("TEST-2", "OTHER"),
                            encoding="utf-8")
        code, result = self.cli()
        self.assertEqual(code, 1)
        self.assertEqual([i["rule_id"] for i in result["issues"]], ["FOOTPRINT_MISMATCH"] * 2)

    def test_explicit_dnp_and_duplicate_designator(self):
        self.override(self.pcb, 1, "DNP", True)
        self.assertEqual(self.cli()[1]["issues"][0]["rule_id"], "DNP_MISMATCH")
        self.override(self.pcb, 2, "Designator", "U7")
        self.assertIn("DUPLICATE_PCB_COMPONENT", [i["rule_id"] for i in self.cli()[1]["issues"]])

    def test_null_attribute_inherits_and_overrides_are_document_local(self):
        self.override(self.sch, 5, "Footprint", None)
        self.override(self.sch, 1, "Supplier Part", "C111")
        self.assertEqual(self.cli()[0], 0)

    def test_invalid_component_attribute(self):
        self.override(self.sch, 5, "Add into BOM", "invalid")
        self.assertEqual(self.cli()[0], 3)


if __name__ == "__main__":
    unittest.main()
