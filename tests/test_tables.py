"""全部输入由测试生成，含 OPC 关系、共享字符串和非连续单元格。"""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from eprj3_signoff.tables.bom import read_bom
from eprj3_signoff.tables.common import TableRow, expand_refs, header
from eprj3_signoff.tables.cpl import read_cpl

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml."
HEAD = (
    '<row r="3"><c r="A3" t="s"><v>0</v></c>'
    '<c r="C3" t="inlineStr"><is><t>Quantity</t></is></c>'
    '<c r="E3" t="str"><v>Supplier Part</v></c>'
    '<c r="F3" t="str"><v>DNP</v></c></row>'
)
DATA = (
    '<row r="7"><c r="A7" t="str"><v>U7</v></c><c r="C7"><v>1</v></c>'
    '<c r="E7" t="s"><v>1</v></c><c r="F7" t="b"><v>0</v></c></row>'
)


def workbook(path, data=DATA, target="/xl/worksheets/custom.xml", mode="Internal",
             head=HEAD, name_main="BOM"):
    with ZipFile(path, "w", ZIP_DEFLATED) as z:
        sheets = [("背面手焊", "aux", DATA), (name_main, "custom", data),
                  ("DNP", "skip", '<row r="8"><c r="A8" t="str"><v>U8</v></c>'
                   '<c r="C8" t="n"><v>0</v></c></row>')]
        types = ['<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
                 '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
                 f'<Override PartName="/xl/workbook.xml" ContentType="{MIME}sheet.main+xml"/>',
                 f'<Override PartName="/xl/words.xml" ContentType="{MIME}sharedStrings+xml"/>']
        z.writestr("_rels/.rels", f'<Relationships xmlns="{PKG}"><Relationship Id="r0" '
                   f'Type="{REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr("xl/words.xml", f'<sst xmlns="{MAIN}"><si><r><t>Desig</t></r>'
                   '<r><t>nator</t></r></si><si><t>C123456789</t></si></sst>')
        book = [f'<workbook xmlns="{MAIN}" xmlns:r="{REL}"><sheets>']
        rels = [f'<Relationships xmlns="{PKG}"><Relationship Id="str" '
                f'Type="{REL}/sharedStrings" Target="words.xml"/>']
        for i, (name, stem, body) in enumerate(sheets, 1):
            state = "hidden" if stem == "skip" else "visible"
            book.append(f'<sheet name="{name}" sheetId="{i}" state="{state}" r:id="s{i}"/>')
            filename = f"worksheets/{stem}.xml"
            part = target if stem == "custom" else filename
            rels.append(f'<Relationship Id="s{i}" Type="{REL}/worksheet" '
                        f'TargetMode="{mode}" Target="{part}"/>')
            types.append(f'<Override PartName="/xl/{filename}" ContentType="{MIME}worksheet+xml"/>')
            z.writestr("xl/" + filename, f'<worksheet xmlns="{MAIN}"><sheetData>{head}{body}'
                       '</sheetData></worksheet>')
        z.writestr("xl/workbook.xml", "".join(book) + "</sheets></workbook>")
        z.writestr("xl/_rels/workbook.xml.rels", "".join(rels) + "</Relationships>")
        z.writestr("[Content_Types].xml", "".join(types) + "</Types>")


class TableTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temp.cleanup)
        self.csv = Path(temp.name) / "input.csv"
        self.book = self.csv.with_suffix(".xlsx")

    def test_aliases(self):
        for name, key in [("元件位号", "ref"), (" Supplier  Part ", "ccode"),
                          ("LCSC Part #", "ccode"), ("Supplier", ""), ("ＭＰＮ", "mpn"),
                          ("装配", "assembly"), ("装配状态", "assembly"), ("是否不贴", "dnp"),
                          ("是否不贴装", "dnp"), ("一脚 X", "pad_x"), ("参考点Y", "ref_y")]:
            self.assertEqual(header(name), (key, ""))
        self.assertEqual(header("中心 Ｘ（ＭＭ）"), ("mid_x", "mm"))

    def test_ranges(self):
        warnings = []
        row = TableRow("a", "", 5, {"ref": "R01-R03，C4~C5；J1-1;U3–U1,R9 — R10,L1～L2"}, {})
        self.assertEqual(expand_refs(row, warnings),
                         ("R01", "R02", "R03", "C4", "C5", "J1-1", "U1", "U2", "U3", "R9", "R10", "L1", "L2"))
        self.assertEqual([w.rule for w in warnings], ["BOM_RANGE_REVERSED"])
        for bad in ("R1-C2", "R1-R2001", ",;;"):
            with self.assertRaises(ValueError):
                expand_refs(TableRow("a", "", 1, {"ref": bad}, {}), [])

    def test_bom_encodings_and_physical_lines(self):
        for encoding in ("utf-8-sig", "utf-16", "utf-8", "gb18030"):
            text = '# 注释\r\n\r\n位号;数量;备注\r\n"U1,U2";2;"a\r\nb"\r\nU3;1;\r\n'
            self.csv.write_bytes(text.encode(encoding))
            groups, notes = read_bom(self.csv)
            self.assertEqual(groups[0].refs, ("U1", "U2"))
            self.assertEqual([g.row.row for g in groups], [4, 6])
            self.assertEqual([n.rule for n in notes],
                             ["BOM_ENCODING_FALLBACK"] if encoding == "gb18030" else [])
            self.assertFalse(read_bom(self.csv, encoding=encoding)[1])

    def test_tsv_and_duplicate_headers(self):
        path = self.csv.with_suffix(".tsv")
        path.write_text("位号\tRefDes\tQty\nU1\tU1\t2.0\n", encoding="utf-8")
        self.assertEqual(read_bom(path)[0][0].qty, 2)
        path.write_text("位号\tRefDes\tQty\nU1\tU2\t1\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "重复列"):
            read_bom(path)

    def test_dnp_variants(self):
        for key, values in (("DNP", ["YES", "1", "true", "不贴", "DNI"]),
                            ("Assembly", ["NO", "0", "false", "Not Fitted", "不装配", "DNP"])):
            for value in values:
                self.csv.write_text(f"Designator,{key},Qty\nR1,{value},0\n", encoding="utf-8")
                groups, notes = read_bom(self.csv)
                self.assertTrue(groups[0].dnp)
                self.assertFalse(notes)
        self.csv.write_text("Ref,DNP\nU1,maybe\nU2,no\n", encoding="utf-8")
        groups, notes = read_bom(self.csv)
        self.assertFalse(any(g.dnp for g in groups))
        self.assertEqual([n.rule for n in notes], ["BOM_DNP_UNKNOWN"])

    def test_xlsx_sparse_cells_and_sheets(self):
        workbook(self.book)
        groups, notes = read_bom(self.book, dnp_sheet="DNP")
        self.assertEqual(len(groups), 2)
        self.assertFalse(notes)
        a, b = groups
        self.assertEqual((a.refs, a.qty, a.dnp), (("U7",), 1, False))
        self.assertEqual((a.row.sheet, a.row.row, a.row.cells["ccode"]), ("BOM", 7, "C123456789"))
        self.assertEqual(a.row.addresses["ccode"], "E7")
        self.assertEqual((b.refs, b.qty, b.dnp), (("U8",), 0, True))
        with self.assertRaisesRegex(ValueError, "工作表"):
            read_bom(self.book, sheet="missing")
        with self.assertRaisesRegex(ValueError, "相同"):
            read_bom(self.book, dnp_sheet="BOM")

    def test_xlsx_pick_and_place(self):
        titles = ["Rotation (°)", "Designator", "Mid Y", "Layer", "Mid X", "Pad X", "Pad Y"]
        values = ["90", "U1", "2mm", "B", "1mm", "0.4mm", "2.3mm"]

        def row(index, items):
            cells = "".join(f'<c r="{col}{index}" t="str"><v>{v}</v></c>'
                            for col, v in zip("ACEFGHI", items))
            return f'<row r="{index}">{cells}</row>'

        workbook(self.book, row(2, values), head=row(1, titles), name_main="PickAndPlace")
        pick = read_cpl(self.book)[0][0]
        self.assertEqual((pick.mid, pick.pin1, pick.side), ((1, 2), (0.4, 2.3), "BOTTOM"))
        self.assertEqual(pick.row.addresses["ref"], "C2")

    def test_xlsx_untrusted_cells(self):
        for bad in ('<c r="C7"><f>2-1</f><v>1</v></c>', '<c r="C7" t="e"><v>#REF!</v></c>',
                    '<c r="C7" t="s"><v>99</v></c>', '<c r="ZZZ7"><v>1</v></c>'):
            workbook(self.book, DATA.replace('<c r="C7"><v>1</v></c>', bad))
            with self.assertRaises(ValueError):
                read_bom(self.book)

    def test_xlsx_safety_limits(self):
        for target in ("../../../x", "/etc/x", "file:x", "https://invalid"):
            workbook(self.book, target=target)
            with self.assertRaisesRegex(ValueError, "路径"):
                read_bom(self.book)
        workbook(self.book, mode="External")
        with self.assertRaisesRegex(ValueError, "外部关系"):
            read_bom(self.book)
        for data in ("<x>" * 66 + "</x>" * 66, "<x>" + "a" * 32768 + "</x>"):
            workbook(self.book, data)
            with self.assertRaisesRegex(ValueError, "超限|过长"):
                read_bom(self.book)

    def test_cpl_units_layers_angles(self):
        for label, side in [("T TOP 顶层 正面 F.Cu 1", "TOP"), ("B BOTTOM 底层 背面 B.Cu 2", "BOTTOM")]:
            for raw in label.split():
                self.csv.write_text(f"位号,X (mil),Y [mil],层面,角度\nU1,100,200mil,{raw},-90\n",
                                    encoding="utf-8")
                pick = read_cpl(self.csv)[0][0]
                self.assertEqual((pick.side, pick.rotation, pick.mid), (side, 270, (2.54, 5.08)))
        for value, angle in (("90°", 90), ("360", 0)):
            self.csv.write_text(f"Ref,X,Y,Side,Angle\nU1,1inch,2inch,T,{value}\n", encoding="utf-8")
            pick = read_cpl(self.csv)[0][0]
            self.assertEqual((pick.mid, pick.rotation), ((25.4, 50.8), angle))

    def test_invalid_cpl(self):
        for row in ("1,2,T,90", "1mm,2mil,T,90", "1mm,2mm,U,90", "1mm,2mm,B,nan", "1e999mm,2mm,B,90"):
            self.csv.write_text("Ref,X,Y,Side,Angle\nU1," + row, encoding="utf-8")
            with self.assertRaises(ValueError):
                read_cpl(self.csv)
        self.csv.write_text("Ref,X(mm),Y(mm),Side,Angle\nU1,1,2,T,90", encoding="utf-8")
        with self.assertRaises(ValueError):
            read_cpl(self.csv, unit="inch")
