import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from eprj3_signoff.cli import main
from eprj3_signoff.records import RecordParseError, parse_line, summarize_file

FIXTURE = Path(__file__).parent / "fixtures" / "minimal_project"


class ParseLineTests(unittest.TestCase):
    def test_header_and_body(self):
        rec = parse_line('{"type":"META","id":"META"}||{"title":"a||b"}|', Path("x"), 1)
        self.assertEqual(rec.type, "META")
        self.assertEqual(rec.body, {"title": "a||b"})

    def test_empty_body(self):
        rec = parse_line('{"type":"ATTR","id":"e1"}|||', Path("x"), 1)
        self.assertIsNone(rec.body)

    def test_last_line_without_trailing_pipe(self):
        # 官方 4.1.128 保存的 .epan2 末行没有结尾 '|'，format validate 仍判定合法
        rec = parse_line('{"type":"META","id":"META"}||{"title":"Panel1","zIndex":null}',
                         Path("x"), 2)
        self.assertEqual(rec.body, {"title": "Panel1", "zIndex": None})
        self.assertIsNone(parse_line('{"type":"ATTR"}||', Path("x"), 1).body)

    def test_bad_body_json(self):
        with self.assertRaises(RecordParseError):
            parse_line('{"type":"META"}||{"title":}|', Path("x"), 3)

    def test_missing_separator(self):
        with self.assertRaises(RecordParseError):
            parse_line('{"type":"ATTR"}{"a":1}|', Path("x"), 7)

    def test_missing_type(self):
        with self.assertRaises(RecordParseError):
            parse_line('{"id":"e1"}|||', Path("x"), 1)


class SummaryTests(unittest.TestCase):
    def test_schematic_summary(self):
        s = summarize_file(FIXTURE / "sch" / "Schematic1" / "P1.esch2")
        self.assertEqual(s.records, 6)
        self.assertEqual(s.documents, ["SCH_PAGE"])
        self.assertEqual(s.type_counts["ATTR"], 2)

    def test_inspect_json(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["inspect", str(FIXTURE), "--json"])
        self.assertEqual(code, 0)
        report = json.loads(buf.getvalue())
        self.assertEqual(report["project"], "minimal_project")
        self.assertEqual([f["file"] for f in report["files"]],
                         ["pcb/PCB1.epcb2", "sch/Schematic1/P1.esch2"])

    def test_inspect_missing_index(self):
        code = main(["inspect", str(FIXTURE / "sch")])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
