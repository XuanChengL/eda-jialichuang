"""只使用本文件构造的引脚、线段和焊盘。"""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from eprj3_signoff.cli import main
from eprj3_signoff.extract import extract_project
from eprj3_signoff.netlist.pcb import build_pcb
from eprj3_signoff.netlist.sch import build_sch


def record(kind, ident, **body):
    return json.dumps(dict(type=kind, id=ident)) + "||" + json.dumps(body) + "|\n"


def wire(group, a, b, name=None):
    text = record("WIRE", group)
    text += record("LINE", group, lineGroup=group, startX=a[0], startY=a[1], endX=b[0], endY=b[1])
    if name:
        text += record("ATTR", group, parentId=group, key="NET", value=name)
    return text


def symbol(key, count=1, kind=2):
    text = record("DOCHEAD", key, docType="SYMBOL", uuid=key)
    text += record("META", key, docType=kind)
    text += record("CANVAS", key, yAxisDirection="up")
    text += record("PART", "part")
    for i in range(count):
        pid = f"p{i}"
        text += record("PIN", pid, partId="part", x=i*20, y=0, length=10, rotation=0)
        text += record("ATTR", pid, parentId=pid, key="Pin Number", value=str(i+1))
    return text


def component(ref, x, y, symbol_id="sym", **attrs):
    return record("COMPONENT", ref, x=x, y=y, partId="part",
                  attrs={"Symbol": symbol_id, "Designator": ref, **attrs})


def page():
    return (record("DOCHEAD", "page", docType="SCH_PAGE") +
            record("CANVAS", "page", yAxisDirection="up"))


class BoardTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "toy.eprj3").write_text("{}", encoding="utf-8")
        self.sch = self.root / "toy.esch2"
        self.pcb = self.root / "toy.epcb2"

    def make(self, parts, *, dnp=(), probe=(), values=None, bottom=(), sch_dnp=None):
        lib = ""
        board = record("DOCHEAD", "board", docType="PCB") + record("META", "b", title="Alpha")
        schematic = page()
        for n, (ref, nets) in enumerate(parts.items()):
            lib += symbol(ref, len(nets))
            lib += record("DOCHEAD", ref, docType="FOOTPRINT", uuid=ref)
            props = {"Designator": ref, "Footprint": ref, "Symbol": ref, "Supplier Part": "C456",
                     "DNP": ref in dnp, "Add into BOM": ref not in probe,
                     "Assembly": "Probe pad only" if ref in probe else "",
                     "Value": (values or {}).get(ref, "0R" if ref.startswith("R") else "")}
            board += record("COMPONENT", ref, x=100+n*100, y=200, layerId=2 if ref in bottom else 1,
                            angle=90, attrs=props)
            if sch_dnp is not None:
                props["DNP"] = ref in sch_dnp
            schematic += record("COMPONENT", ref, partId="part", x=0, y=n*100, attrs=props)
            for i, net in enumerate(nets):
                num, pid = str(i+1), f"p{i}"
                lib += record("PAD", pid, num=num, centerX=20+i*20, centerY=10, layerId=1)
                board += record("PAD_NET", json.dumps(["PAD_NET", ref, num, pid]), padNet=net)
                if net:
                    schematic += wire(ref+pid, (i*20, n*100), (i*20, n*100+5), net)
                else:
                    schematic += record("ATTR", ref+pid, parentId=f"{ref}-{pid}",
                                        key="NO_CONNECT", value="yes")
        self.sch.write_text(lib+schematic, encoding="utf-8")
        self.pcb.write_text(lib+board, encoding="utf-8")

    def cli(self, *args, rules=None, code=0):
        argv = ["check", str(self.root), "--json", *map(str, args)]
        if rules is not None:
            is_yaml = isinstance(rules, str)
            path = self.root / ("rules.yaml" if is_yaml else "rules.json")
            path.write_text(rules if is_yaml else json.dumps(rules), encoding="utf-8")
            argv.extend(["--rules", str(path)])
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            actual = main(argv)
        self.assertEqual(actual, code, (err.getvalue(), out.getvalue()[:900]))
        return json.loads(out.getvalue())

    def graph(self):
        return build_pcb(extract_project(self.root, electrical=True))

    def geometry(self, text):
        self.sch.write_text(text, encoding="utf-8")
        self.pcb.write_text(record("DOCHEAD", "b", docType="PCB"), encoding="utf-8")
        return build_sch(extract_project(self.root, electrical=True))


class NetlistTests(BoardTest):
    def test_header_and_empty_nets(self):
        self.make({"J1": ["A", "", None]})
        graph = self.graph()
        self.assertEqual(set(graph.nets), {"A"})
        self.assertEqual(len(graph.physical), 3)
        self.assertEqual(graph.physical["Alpha", "J1", "1", "p0"]["net"], "A")
        self.assertEqual(self.cli()["summary"]["netlist"]["unconnected_matched"], 2)

    def test_independent_pad_and_net(self):
        self.make({"J1": ["A"]})
        with self.pcb.open("a", encoding="utf-8") as f:
            f.write(record("PAD", "free", centerX=100, centerY=15, netName="B", layerId=12))
            f.write(record("NET", json.dumps(["NET", "C"])))
        graph = self.graph()
        self.assertEqual(set(graph.nets), {"A", "B", "C"})
        self.assertEqual(graph.nets["B"][0]["layer"], "MULTI")

    def test_wrong_local_pad(self):
        self.make({"J1": ["A"]})
        self.pcb.write_text(self.pcb.read_text().replace('"num": "1"', '"num": "2"'))
        self.assertFalse(self.graph().pins)
        self.assertTrue(self.cli("--require-coverage", code=4)["coverage"]["gaps"])

    def test_multi_board(self):
        self.make({"J1": ["A"]})
        with self.pcb.open("a", encoding="utf-8") as f:
            f.write(record("DOCHEAD", "b", docType="PCB")+record("META", "b", title="Beta"))
        msg = self.cli(code=2)["message"]
        self.assertIn("Alpha", msg)
        self.assertIn("Beta", msg)
        self.assertEqual(self.cli("--board", "Alpha")["summary"]["netlist"]["matched"], 1)
        self.assertEqual(self.cli("--board", "missing", code=2)["code"], "E_USAGE")

    def test_bottom_transform(self):
        self.make({"J1": ["A"]}, bottom={"J1"})
        pad = self.graph().pins["J1.1"][0]
        self.assertEqual(pad["layer"], "BOTTOM")
        self.assertAlmostEqual(pad["x_mm"], 110*0.0254)
        self.assertAlmostEqual(pad["y_mm"], 220*0.0254)

    def test_mirror_and_angle(self):
        text = symbol("sym", 2) + page()
        text += record("COMPONENT", "u", x=50, y=100, isMirror=True, rotation=90,
                       attrs={"Designator": "U1", "Symbol": "sym"})
        text += wire("a", (50, 80), (70, 80), "SIG")
        pin = self.geometry(text).pins["U1.2"][0]
        self.assertEqual((pin["rotation"], pin["net"]), (90, "SIG"))

    def test_crossing(self):
        text = symbol("sym") + page() + component("U1", 0, 5) + component("U2", 5, 0)
        text += wire("h", (0, 5), (10, 5), "A") + wire("v", (5, 0), (5, 10), "B")
        sch = self.geometry(text)
        self.assertEqual(dict(sch.nets), {"A": ["U1.1"], "B": ["U2.1"]})

    def test_junction_and_tee(self):
        for end in (5, 10):
            text = symbol("sym") + page() + component("U1", 5, 0)
            text += wire("h", (0, 5), (10, 5), "A") + wire("v", (5, 0), (5, end))
            if end == 10:
                text += record("JUNCTION", "dot", x=5, y=5)
            self.assertEqual(self.geometry(text).nets["A"], ["U1.1"])

    def test_special_symbols(self):
        for kind in (18, 19):
            text = symbol("sym") + symbol("port", kind=kind) + symbol("tie", 2, 22) + page()
            text += component("#label", 0, 0, "port", _NETLABEL_="RAIL")
            text += component("#short", 0, 0, "tie") + component("J1", 20, 0)
            self.assertEqual(self.geometry(text).nets["RAIL"], ["J1.1"])

    def test_anonymous_bus_gap(self):
        text = symbol("sym") + page() + component("J1", 0, 0) + record("BUS", "bus")
        self.assertGreaterEqual(len(self.geometry(text).gaps), 2)

    def test_network_mismatch(self):
        self.make({"J1": ["A"]})
        self.pcb.write_text(self.pcb.read_text().replace('"padNet": "A"', '"padNet": "B"'))
        issue = self.cli(code=1)["issues"][0]
        self.assertEqual(issue["rule_id"], "NETLIST_SCH_PCB_MISMATCH")
        self.assertEqual(issue["evidence"], {"expected_sch_net": "A", "observed_pcb_net": "B"})
        self.assertEqual(issue["confidence"], "CONFIRMED")
        self.assertIn("page", issue["locations"][0])
        self.assertIn("x_mm", issue["locations"][1])

    def test_named_net_across_pages(self):
        text = symbol("sym") + page() + component("U1", 0, 0)
        text += wire("w", (0, 0), (5, 0), "SYS") + page() + component("U2", 10, 0)
        text += wire("w", (10, 0), (15, 0), "SYS")
        self.assertEqual(self.geometry(text).nets["SYS"], ["U1.1", "U2.1"])

    def test_opposite_axes(self):
        text = symbol("sym", 2).replace('"x": 20, "y": 0', '"x": 20, "y": 5')
        text += page().replace('"up"', '"down"')
        text += component("U1", 0, 50) + wire("w", (20, 45), (30, 45), "SYS")
        self.assertEqual(self.geometry(text).nets["SYS"], ["U1.2"])

    def test_board_scopes(self):
        self.make({"J1": ["A"]})
        body = self.pcb.read_text(encoding="utf-8").replace('"Alpha"', '"Alpha", "board": "A"')
        body += record("DOCHEAD", "extra", docType="PCB")+record("META", "m", board="B", title="Beta")
        self.pcb.write_text(body, encoding="utf-8")
        with self.sch.open("a", encoding="utf-8") as file:
            file.write(page()+record("META", "m", board="B")+component("J2", 0, 0, "J1"))
        report = self.cli("--board", "Alpha")
        self.assertEqual(set(report["sch"]), {"J1"})

    def test_missing_net_field(self):
        self.make({"J1": ["A"]})
        self.pcb.write_text(self.pcb.read_text().replace("padNet", "invalid"))
        self.assertEqual(self.cli(code=3)["code"], "E_PARSE")

    def test_floating_pin_disconnect_and_unconnected_match(self):
        # M03a：无 NO_CONNECT 的悬浮引脚与 PCB 空网匹配，不报假缺口。
        self.make({"U1": ["A", ""]})
        self.sch.write_text("\n".join(line for line in self.sch.read_text().splitlines()
                                      if '"NO_CONNECT"' not in line) + "\n", encoding="utf-8")
        ok = self.cli()
        self.assertEqual((ok["summary"]["netlist"]["unconnected_matched"], ok["summary"]["netlist"]["unresolved"]),
                         (1, 0))
        # M01 隐藏探针：原理图导线脱开 1 单位，PCB 仍连 NET_V，必须报 NETLIST_SCH_PCB_MISMATCH。
        self.make({"R1": ["NET_V"]})
        self.sch.write_text(self.sch.read_text().replace('"startX": 0, "startY": 0', '"startX": 0, "startY": 1'),
                            encoding="utf-8")
        bad = self.cli(code=1)
        self.assertEqual(bad["issues"][0]["rule_id"], "NETLIST_SCH_PCB_MISMATCH")
        self.assertEqual(bad["issues"][0]["evidence"], {"expected_sch_net": "", "observed_pcb_net": "NET_V"})
        # 无网络名的真实连线仍保留匿名网缺口，不误判为空网。
        anon = symbol("sym") + page() + component("R1", 0, 0) + component("R2", 10, 0) + wire("w", (0, 0), (10, 0))
        sch = self.geometry(anon)
        self.assertIsNone(sch.pins["R1.1"][0]["net"])
        self.assertTrue(sch.gaps)
