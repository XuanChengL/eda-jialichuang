"""Exercise the real stdio entry point in both wire formats."""
import io
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from eprj3_signoff.deliver import FILES
from eprj3_signoff.fix_plan import ACTIONS, RULES
from eprj3_signoff.mcp_server import TOOLS, compact, estimate, explain, fit
from test_netlist import BoardTest
from test_power_check import DUAL, MUX


def rpc(n, method, **params):
    return dict(jsonrpc="2.0", id=n, method=method, params=params)


def call(n, name, **args):
    return rpc(n, "tools/call", name=name, arguments=args)


def encode(msg, legacy):
    b = msg if isinstance(msg, bytes) else compact(msg).encode()
    return b"Content-Length: %d\r\n\r\n"%len(b)+b if legacy else b+b"\n"


class Protocol(BoardTest):
    def setUp(self):
        super().setUp()
        self.base = self.root
        self.root = self.base/"board"
        self.root.mkdir()
        self.pcb = self.root/"test.epcb2"
        self.sch = self.root/"test.esch2"
        (self.root/"test.eprj3").write_text("{}")
        self.make(DUAL)
        (self.base/"rules.json").write_text(json.dumps(dict(schema_version=1, mutex=MUX)))

    def exchange(self, requests, legacy=False):
        p = subprocess.run([sys.executable, "-m", "eprj3_signoff", "mcp", "--root", str(self.base)],
                           input=b"".join(encode(q, legacy) for q in requests),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        stream = io.BytesIO(p.stdout)
        results = []
        while line := stream.readline():
            if legacy:
                self.assertRegex(line, rb"^Content-Length: [0-9]+\r\n$")
                self.assertEqual(stream.readline(), b"\r\n")
                line = stream.read(int(line.split(b":")[1]))
            else:
                self.assertTrue(line.endswith(b"\n"))
            obj = json.loads(line)
            self.assertEqual(obj["jsonrpc"], "2.0")
            if "content" in obj.get("result", {}):
                text = obj["result"]["content"][0]["text"]
                self.assertLessEqual(max(len(text), (len(text.encode())+2)//3), 1100)
                obj["body"] = json.loads(text)
            results.append(obj)
        self.assertEqual(len(results), sum(not isinstance(q, dict) or "id" in q for q in requests))
        return results

    def workflow(self, legacy):
        opts = dict(project="board", rules="rules.json")
        messages = [
            rpc(0, "ping"), rpc(1, "tools/list"), rpc(2, "initialize", protocolVersion="unknown"),
            dict(jsonrpc="2.0", method="notifications/initialized"), rpc(3, "tools/list"),
            call(4, "inspect_project", project="board"), call(5, "check_board", **opts),
            call(6, "generate_fix_plan", **opts), call(7, "deliver_bundle", **opts, out="结果"),
            call(8, "explain_rule", rule_id="POWER_MUTEX_VIOLATION"), call(9, "missing"),
            call(10, "check_board", **opts, max_issues=True), rpc(11, "bad/method"),
            call(12, "explain_rule", rule_id="POWER_MUTEX_VIOLATON"), b"{", rpc(14, "ping")]
        r = self.exchange(messages, legacy)
        self.assertEqual(r[0]["result"], {})
        self.assertEqual(r[1]["error"]["code"], -32002)
        self.assertEqual(r[2]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(r[3]["result"]["tools"], TOOLS)
        for i in range(4, 9):
            self.assertFalse(r[i]["result"]["isError"], r[i])
        self.assertEqual(r[4]["body"]["counts"]["components"], 2)
        self.assertEqual(r[4]["body"]["files"], dict(rules=None, gerber=None, bom=None, cpl=None))
        self.assertEqual(r[5]["body"]["exit_code"], 1)
        self.assertEqual(r[6]["body"]["items"][0]["rule_id"], "POWER_MUTEX_VIOLATION")
        self.assertTrue(r[7]["body"]["delivered"])
        self.assertFalse(r[7]["body"]["ok"])
        self.assertEqual({p.name for p in (self.base/"结果").iterdir()}, set(FILES))
        self.assertEqual(r[8]["body"]["severity"], "ERROR")
        self.assertEqual([r[n]["error"]["code"] for n in (9, 10, 11, 13)], [-32602, -32602, -32601, -32700])
        self.assertEqual(r[12]["body"]["code"], "UNKNOWN_RULE_ID")
        self.assertEqual(r[-1]["result"], {})

    def test_ndjson(self):
        self.workflow(False)

    def test_content_length(self):
        self.workflow(True)

    def test_warn_and_recheck(self):
        self.make(DUAL, dnp=DUAL)
        args = [rpc(0, "initialize"), call(1, "check_board", project="board", rules="rules.json")]
        self.assertEqual(self.exchange(args)[1]["body"]["status"], "WARN")
        self.make(DUAL, dnp=["R2"])
        r = self.exchange(args, True)[1]["body"]
        self.assertEqual((r["status"], r["exit_code"], r["counts"]["total"]), ("PASS", 0, 0))

    def test_root_and_invalid_arguments(self):
        opts = dict(project="board", rules="rules.json")
        messages = [rpc(0, "initialize"),
                    call(1, "inspect_project", project="../"),
                    call(2, "inspect_project", project=str(self.base.parent)),
                    call(3, "deliver_bundle", **opts, out="../forbidden"),
                    call(4, "deliver_bundle", **opts, out="board/inside"),
                    call(5, "check_board", **opts, gerber="../wrong.zip"),
                    call(6, "check_board", project="board", rules="\0bad"),
                    call(7, "check_board", **opts, other=True),
                    call(8, "check_board", **opts, max_issues=21),
                    call(9, "generate_fix_plan", **opts, max_items=0),
                    call(10, "deliver_bundle", **opts, out="out", mcu="missing")]
        r = self.exchange(messages)
        for i in (1, 2, 3, 4, 5, 6, 10):
            self.assertTrue(r[i]["result"]["isError"], r[i])
        for i in (7, 8, 9):
            self.assertEqual(r[i]["error"]["code"], -32602)
        self.assertFalse((self.base/"out").exists())

    def test_oversized_payload_keeps_verdict(self):
        self.make({f"R{i}": ["A", "B"] for i in range(1, 51)})
        groups = [dict(refs=[f"R{i}", f"R{i+1}"], max_fitted=1) for i in range(1, 50, 2)]
        (self.base/"rules.json").write_text(json.dumps(dict(schema_version=1, mutex=groups)))
        opts = dict(project="board", rules="rules.json")
        r = self.exchange([rpc(0, "initialize"), call(1, "check_board", **opts, max_issues=20),
                           call(2, "generate_fix_plan", **opts, max_items=10)])
        body = r[1]["body"]
        self.assertEqual(body["counts"]["total"], 25)
        self.assertTrue(body["counts"]["truncated"])
        self.assertEqual(body["counts"]["shown"], len(body["issues"]))
        self.assertTrue(r[2]["body"]["truncated"])
        self.assertEqual(r[2]["body"]["blocking"], ["POWER_MUTEX_VIOLATION"])

    def test_protocol_handle_isolated_from_print(self):
        from eprj3_signoff import mcp_server
        stdin, stdout = io.BytesIO(), io.BytesIO()
        for msg in (rpc(0, "initialize"), call(1, "inspect_project", project="board")):
            stdin.write(encode(msg, False))
        stdin.seek(0)

        def noisy(*args):
            print("debug")
            return dict(ok=True)

        with patch.object(sys, "stdin", io.TextIOWrapper(stdin)), patch.object(
                sys, "stdout", io.TextIOWrapper(stdout)) as writer, patch.object(
                mcp_server, "execute", side_effect=noisy), patch.object(sys, "stderr", io.StringIO()) as log:
            mcp_server.serve(self.base, "warn")
            frames = writer.buffer.getvalue().splitlines()
            self.assertEqual(len(frames), 2)
            self.assertIn("debug", log.getvalue())
            self.assertNotIn(b"debug", frames[-1])

    def test_budget_and_dictionary(self):
        huge = "界😀"*2000
        for key in ("issues", "items", "skipped", "boards"):
            data = {key: [{"rule_id": "X", "refs": [huge]*8, "nets": [huge]*2}]*20,
                    "blocking": list(RULES), "coverage": {"gaps": [huge]}, "status": "FAIL"}
            s = fit(data)
            self.assertLessEqual(estimate(s), 1100)
            self.assertEqual(json.loads(s)["status"], "FAIL")
        self.assertIn("coords_mm", explain("IPC2221_NECK_BOTTLENECK")["evidence_keys"])
        self.assertTrue({"resistor", "pad_coords_mm", "sense_coords_mm"} <=
                        set(explain("KELVIN_SENSE_ERROR")["evidence_keys"]))
        for code in RULES:
            for lang in ("zh", "en"):
                self.assertEqual(explain(code, lang)["rule_id"], code)
                self.assertLessEqual(estimate(compact(explain(code, lang))), 350)

    def test_skill(self):
        path = Path(__file__).resolve().parents[1]/"skills/eprj3-signoff/SKILL.md"
        s = path.read_text("utf8")
        desc = s.splitlines()[2]
        for phrase in ("PCB 签核", "嘉立创EDA 签核", "防烧板", "上电 SOP", "IR Drop", "LVS Gerber",
                       "hand_solder_map", "MCP signoff", "Kelvin 采样", "拼接过孔/回流路径", "手焊定位图"):
            self.assertIn(phrase, desc)
        for phrase in ("name: eprj3-signoff", "未复检不得报 PASS", "禁止编造", "lceda-pro format validate",
                       "复检闭环", "改文件边界", "非 3D FEM/CFD", *ACTIONS, *(t["name"] for t in TOOLS)):
            self.assertIn(phrase, s)
        for n in range(1, 7):
            self.assertIn(f"{n}. **", s)
