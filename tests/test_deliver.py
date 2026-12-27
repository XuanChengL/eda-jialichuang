"""Synthetic handoff, safety, C99 and rollback regressions."""
from contextlib import redirect_stdout, redirect_stderr
import hashlib
import html
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from unittest.mock import patch

from eprj3_signoff import __version__
from eprj3_signoff.cli import main
from eprj3_signoff.deliver import FILES
from eprj3_signoff.fix_plan import build_fix_plan
from eprj3_signoff.manufacturing.common import finding
from test_netlist import BoardTest, record
from test_physics_ir_thermal import PhysicsFixture, rect
from test_power_check import DUAL, MUX

BAD = dict(schema_version=1, mutex=MUX)
FORBIDDEN = r"https?://|cdn|@import|innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(|new Function|<script src|<link rel=|XMLHttpRequest|WebSocket|EventSource"


class Bundle(BoardTest):
    def setUp(self):
        super().setUp()
        self.base = self.root
        self.root = self.base/"design"
        self.root.mkdir()
        self.sch = self.root/"toy.esch2"
        self.pcb = self.root/"toy.epcb2"
        (self.root/"toy.eprj3").write_text("{}", encoding="utf8")
        self.rules = self.base/"rules.json"
        self.out = self.base/"bundle"
        self.make(DUAL)

    def command(self, *args, code=0, rules=None, cmd="deliver", out=None):
        argv = [cmd, str(self.root), "--json", *map(str, args)]
        if cmd == "deliver":
            argv += ["--out", str(out or self.out)]
        if rules is not None:
            self.rules.write_text(json.dumps(rules), encoding="utf8")
            argv.extend(["--rules", str(self.rules)])
        buf = io.StringIO()
        with redirect_stdout(buf), redirect_stderr(io.StringIO()):
            status = main(argv)
        self.assertEqual(status, code, buf.getvalue()[:500])
        return json.loads(buf.getvalue())

    def read(self, name):
        return (self.out/name).read_text("utf8")

    def data(self):
        page = self.read("signoff_report.html")
        self.assertLess(len(page.encode()), 1_000_000)
        self.assertNotRegex(page, re.compile(FORBIDDEN, re.I))
        blocks = re.findall(r'<script type="application/json" id="signoff-data">(.*?)</script>', page, re.S)
        self.assertEqual(len(blocks), 1)
        self.assertIn("Content-Security-Policy", page)
        self.assertIn("connect-src 'none'", page)
        self.assertIn("window.__SIGNOFF_READY__=true", page)
        for view in ("overview", "physics", "manufacturing", "hand-solder", "powerup"):
            for prefix in ("tab-", "view-"):
                self.assertIn(f'id="{prefix}{view}"', page)
        d = json.loads(blocks[0])
        self.assertEqual(d["schema"], "eprj3-signoff/workbench@1")
        self.assertEqual(d["physics"], json.loads(self.read("physics.json")))
        self.assertEqual(len(d["issues"]), len(json.loads(self.read("report.json"))["issues"]))
        return d

    def test_cli_module_entry_point(self):
        cli = [sys.executable, "-m", "eprj3_signoff.cli"]
        version = subprocess.run([*cli, "--version"], capture_output=True, timeout=15)
        self.assertEqual(version.returncode, 0, version.stderr)
        self.assertEqual(version.stdout.decode().strip(), "eprj3-signoff "+__version__)
        # Exceptions raised inside pins/deliver must retain the CLI usage exit code.
        invalid = subprocess.run([*cli, "deliver", str(self.root), "--out", str(self.out),
                                  "--mcu", "missing", "--json"], capture_output=True, timeout=15)
        self.assertEqual(invalid.returncode, 2, invalid.stderr)
        self.assertEqual(json.loads(invalid.stdout)["code"], "E_USAGE")
        self.assertFalse(self.out.exists())

    def test_plan_deterministic_limit_and_codes(self):
        rules = dict(BAD, sources=[dict(id="a", net="A"), dict(id="b", net="B")])
        args = ("--max-items", "1")
        a = self.command(*args, cmd="fix-plan", rules=rules)
        self.assertEqual(a["schema"], "eprj3-signoff/fix-plan@1")
        self.assertEqual(a, self.command(*args, "--fail-on-issues", cmd="fix-plan", rules=rules, code=1))
        self.assertTrue(a["summary"]["truncated"])
        self.assertEqual(a["plan"][0]["id"], "FP001")
        self.assertEqual(len(a["blocking_rule_ids"]), 2)
        for n in (0, 101):
            self.command("--max-items", n, cmd="fix-plan", code=2)
        self.assertFalse(self.out.exists())

    def test_plan_strict_is_opt_in(self):
        self.make(DUAL, dnp=DUAL)
        self.command("--strict", cmd="fix-plan", rules=BAD)
        self.command("--strict", "--fail-on-issues", cmd="fix-plan", rules=BAD, code=1)

    def test_physics_actions(self):
        mapping = dict(STACKUP_UNIT_AMBIGUOUS="edit_rules", VIA_PLATING_UNKNOWN="declare_process",
                       POWER_PATH_DISCONNECTED="add_copper", IPC2221_NECK_BOTTLENECK="widen_trace",
                       IR_DROP_EXCEEDED="widen_or_add_parallel_path",
                       VIA_CURRENT_OVERLOAD="add_parallel_via_or_enlarge_drill",
                       THERMAL_HOTSPOT_EXCEEDED="spread_heat", RETURN_PATH_SPLIT_CROSSING="add_stitching_vias",
                       KELVIN_SENSE_ERROR="reroute_kelvin_sense", HOT_LOOP_AREA_LARGE="shrink_hot_loop")
        items = [finding(k, "test", "fix", width_mm=.16, required_width_mm=.2208, current_a=.8,
                         limit_a=.4, capacity_a=.6334, stitching_candidates=[dict(pair_id=1)]) for k in reversed(mapping)]
        result = dict(issues=items+[items[0]], summary=dict(errors=11, warnings=0))
        a = build_fix_plan(result)
        result["issues"].reverse()
        self.assertEqual(a, build_fix_plan(result))
        actions = {r["rule_id"]: r["fix_action"] for r in a["plan"]}
        self.assertEqual(len(a["plan"]), 10)
        self.assertEqual({k: v["kind"] for k, v in actions.items()}, mapping)
        self.assertTrue(all(v["apply_by"] == "manual|lceda-pro" for v in actions.values()))
        self.assertEqual(actions["IPC2221_NECK_BOTTLENECK"]["parameters"]["recommended_width_mm"], .25)
        self.assertEqual(actions["VIA_CURRENT_OVERLOAD"]["parameters"]["required_parallel_count"], 3)
        neck = actions["IPC2221_NECK_BOTTLENECK"]["parameters"]
        via = actions["VIA_CURRENT_OVERLOAD"]["parameters"]
        self.assertEqual((neck["current_a"], neck["capacity_a"]), (.8, .6334))
        self.assertEqual((via["current_a"], via["limit_a"]), (.8, .4))
        result["issues"] = [finding("RETURN_PATH_SPLIT_CROSSING", "", "", stitching_candidates=[])]
        self.assertEqual(build_fix_plan(result)["plan"][0]["fix_action"]["kind"], "manual_reroute")

    def test_failure_bundle_and_hashes(self):
        payload = self.command("--max-issues", "0", "--compact", rules=BAD, code=1)
        self.assertEqual(payload["schema"], "eprj3-signoff/deliver@1")
        self.assertEqual(set(p.name for p in self.out.iterdir()), set(FILES))
        self.assertEqual(len(payload["artifacts"]), 6)
        manifest = json.loads(self.read("manifest.json"))
        for a in payload["artifacts"]:
            b = Path(a["path"]).read_bytes()
            self.assertEqual(len(b), a["bytes"])
            self.assertEqual(hashlib.sha256(b).hexdigest(), a["sha256"])
            if a["name"] != "manifest.json":
                self.assertEqual(a["sha256"], manifest["artifacts"][a["name"]]["sha256"])
        d = self.data()
        self.assertTrue(d["power_up"]["blocked"])
        self.assertFalse(d["manufacturing"]["gerber_present"])
        self.assertEqual(d["meta"]["status"], "FAIL")
        self.assertIn("防烧板阻断", self.read("power_up_sop.md"))
        self.assertIn("POWER_MUTEX_VIOLATION", self.read("power_up_sop.md"))

    def test_coverage_exit_still_delivers(self):
        r = self.command("--require-coverage", code=4)
        self.assertEqual(r["status"], "FAIL")
        self.assertFalse(self.data()["coverage"]["complete"])
        self.assertIn("覆盖不足", self.read("power_up_sop.md"))

    def test_path_and_parse_failures(self):
        for path in (self.root, self.root/"nested", self.sch, self.base/"toy.eprj3"):
            self.assertEqual(self.command(out=path, code=2)["code"], "E_OUTPUT")
        self.command("--mcu", "U0", code=2)
        self.command("--physics-out", self.root/"bad.json", code=2)
        self.command("--physics-out", self.out/"manifest.json", code=2)
        self.command(rules={"schema_version": 1, "rails": [{"net": "MISSING"}]}, code=3)
        self.assertFalse(self.out.exists())

    def test_reproducible_delivery_and_extra(self):
        extra = self.base/"extra.json"
        with patch.dict(os.environ, SOURCE_DATE_EPOCH="10000"):
            first = self.command("--physics-out", extra)
            self.assertEqual(first, self.command("--physics-out", extra))
        self.assertEqual(extra.read_bytes(), (self.out/"physics.json").read_bytes())

    def test_reproducible_across_output_directories_and_flags(self):
        other = self.base/"second output"
        extra = self.base/"fields.json"
        cli = [sys.executable, "-m", "eprj3_signoff.cli", "deliver", str(self.root)]
        env = dict(os.environ, SOURCE_DATE_EPOCH="0", PYTHONUTF8="1")
        for folder, flags in [(self.out, []), (other, ["--json", "--compact", "--physics-out", str(extra)])]:
            run = subprocess.run([*cli, "--out", str(folder), *flags], env=env, capture_output=True, timeout=15)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual({p.name for p in folder.iterdir()}, set(FILES))
        first = {name: hashlib.sha256((self.out/name).read_bytes()).hexdigest() for name in FILES}
        second = {name: hashlib.sha256((other/name).read_bytes()).hexdigest() for name in FILES}
        self.assertEqual(first, second)
        self.assertEqual(extra.read_bytes(), (other/"physics.json").read_bytes())
        self.assertEqual(json.loads(run.stdout)["out_dir"], str(other.resolve()))
        manifest = json.loads(self.read("manifest.json"))
        self.assertEqual(manifest["inputs"]["project"], "toy.eprj3")
        self.assertEqual(manifest["generated_at"], "1970-01-01T00:00:00+00:00")
        sop = html.unescape(self.read("power_up_sop.md"))
        self.assertIn("--out <OUT_DIR>", sop)
        self.assertNotRegex(sop, r"--(json|compact|physics-out)")

    def test_mid_publish_failure_restores_previous_files(self):
        self.command()
        (self.out/"keep").write_bytes(b"untouched")
        old = {p: p.read_bytes() for p in self.out.iterdir()}
        original = os.replace

        def fail_once(src, dest):
            if Path(dest).name == "report.json":
                raise PermissionError("locked")
            original(src, dest)

        with patch("eprj3_signoff.deliver.os.replace", side_effect=fail_once):
            self.assertEqual(self.command("--title", "changed", rules=BAD, code=2)["code"], "E_OUTPUT")
        self.assertEqual(old, {p: p.read_bytes() for p in self.out.iterdir()})

    def test_html_hostile_input(self):
        text = '</script><img src=x onerror=alert(1)>&\u2028\u2029https://cdn.innerHTML'
        self.make({text: [text], "U1": ["X"]}, values={"U1": text})
        self.command("--title", text)
        d = self.data()
        self.assertEqual(d["meta"]["title"], text)
        page = self.read("signoff_report.html")
        self.assertNotIn("<img", page)
        self.assertEqual(page.count("</script>"), 2)
        for code in ("003c", "003e", "0026", "2028", "2029"):
            self.assertIn("\\u"+code, page)
        self.assertNotIn("<img", self.read("power_up_sop.md"))

    def test_sop_and_stage_values(self):
        self.make({"TP1": ["A"], "C1": ["B"]}, dnp=["C1"], bottom=["C1"])
        rule = dict(schema_version=1, sources=[dict(id="one", net="A")],
                    rails=[dict(net="A", current_a=7.6543, voltage_v=2.875, tolerance_v=.0123)])
        self.command(rules=rule)
        sop = self.read("power_up_sop.md")
        self.assertNotRegex(sop, r"None|null|NaN|undefined|7\.6543")
        self.assertIn("必须实板动态复测", sop)
        self.assertIn("2.875", sop)
        self.assertIn("0.0123", sop)
        self.assertGreater(sop.count("待人工确认"), 3)
        positions = [sop.index("## S"+str(n)) for n in range(4)]
        self.assertEqual(positions, sorted(positions))
        d = self.data()
        c = d["hand_solder"]["components"][0]
        self.assertEqual((c["side"], c["dnp"]), ("BOTTOM", True))
        self.assertIsNone(d["power_up"]["stages"][1]["current_limit_a"])
        rule["sources"][0]["current_limit_a"] = .1234
        self.command(rules=rule)
        self.assertIn("0.1234", self.read("power_up_sop.md"))
        self.assertEqual(self.data()["power_up"]["stages"][1]["current_limit_a"], .1234)

    def compile(self):
        gcc = shutil.which("gcc") or r"D:\cygwin64\bin\gcc.exe"
        if not Path(gcc).exists():
            self.skipTest("gcc unavailable")
        env = dict(os.environ, PATH=str(Path(gcc).parent)+os.pathsep+os.environ["PATH"])
        (self.out/"minimal.c").write_text('#include "board_pins.h"\n#include "board_pins.h"\n'
                                          'int main(void) { return 0; }\n', encoding="utf8")
        for name in ("board_pins.h", "minimal.c"):
            p = subprocess.run([gcc, "-std=c99", "-Wall", "-Wextra", "-pedantic", "-Werror",
                                "-fsyntax-only", name], cwd=self.out, env=env, capture_output=True, timeout=20)
            self.assertEqual((p.returncode, p.stderr), (0, b""))

    def test_polygon_and_routed_slot_are_not_bounding_boxes(self):
        from test_lvs_creepage import BAND, SLOT
        self.make({})
        with self.pcb.open("a", encoding="utf8") as f:
            f.write(record("PAD", "left", centerX=0, centerY=0, netName="A", layerId=1, width=20))
            f.write(record("PAD", "right", centerX=4/.0254, centerY=0, netName="B", layerId=1, width=20))
            f.write(record("REGION", "keep", layerId=1, regionType="PROHIBIT",
                           path=[[60, 0, 90, 0, 90, 30, 80, 30, 80, 10, 60, 10]]))
        self.command(rules=dict(schema_version=1, isolation_bands=[dict(BAND, slots=[SLOT])]), code=1)
        m = self.data()["manufacturing"]
        self.assertEqual(len(m["isolation_bands"][0]["polygon_mm"]), 6)
        self.assertEqual(len(m["creepage_paths"][0]["polyline_mm"]), 4)
        self.assertAlmostEqual(m["creepage_paths"][0]["slot_width_mm"], .4)
        self.assertNotIn("None", self.read("power_up_sop.md"))

    def test_gerber_short_has_copper_and_contacts(self):
        from test_gerber_drill import CIRCLE, gerber
        self.make({})
        with self.pcb.open("a", encoding="utf8") as f:
            for x, net in [(0, "A"), (4, "B")]:
                f.write(record("PAD", net, centerX=x/.0254, centerY=0, netName=net, layerId=1, width=20))
        package = self.base/"fab"
        package.mkdir()
        content = gerber(CIRCLE+"X0Y0D02*X4.0Y0D01*")
        (package/"layer.GTL").write_bytes(content if isinstance(content, bytes) else content.encode())
        self.command("--gerber", package, code=1)
        m = self.data()["manufacturing"]
        self.assertEqual(m["lvs"]["shorts"], 1)
        self.assertEqual(m["copper_islands"][0]["nets"], ["A", "B"])
        self.assertEqual(len(m["shorts"][0]["clusters"][0]), 2)

    def test_bad_mcu_with_physics_out_leaves_no_files(self):
        extra = self.base/"audit.json"
        self.command("--physics-out", extra, "--mcu", "unknown", code=2)
        self.assertFalse(extra.exists())
        self.assertFalse(self.out.exists())

    def test_header_identifiers_and_auto(self):
        nets = ["GND", "GND", "GND_P2", "SPI/SCK", "SPI-SCK", "中文网", "A__B",
                "3V3", "z"*88, "*/ #error\n/*", "A??/B", "z"*88]
        self.make({"U1": ["A"], "U2": nets, "U3": nets*2, "J4": nets*3}, dnp=["U3"])
        result = self.command()
        expected = dict(ref="U2", selection="auto-max-pins", pin_count=len(nets))
        self.assertEqual(result["mcu_selection"], expected)
        manifest = json.loads(self.read("manifest.json"))
        self.assertEqual(manifest["mcu_selection"], expected)
        self.assertEqual(manifest["skipped_pins"], [])
        self.assertNotIn("mcu", manifest)
        header = self.read("board_pins.h")
        self.assertNotIn("_Static_assert", header)
        pairs = re.findall(r"/\* source: .*?, pin (\d+) \*/\n#define (PIN_NET_[A-Z0-9_]+) \1$", header, re.M)
        self.assertEqual(len(set(m for _, m in pairs)), len(nets))
        self.assertTrue(all(len(m) <= 63 for _, m in pairs))
        for suffix in ("GND_P2_2", "SPI_SCK_2", "NET", "3V3", "A_B"):
            self.assertIn("PIN_NET_"+suffix+" ", header)
        self.compile()
        self.assertEqual(self.command("--mcu", "U1")["mcu_selection"]["pin_count"], 1)
        self.compile()

    def test_no_mcu_header(self):
        self.assertEqual(self.command()["skipped"][0]["reason"], "NO_MCU")
        self.assertIn("BOARD_PINS_MCU_PIN_COUNT 0", self.read("board_pins.h"))
        self.compile()

    def test_pin_conflict_and_invalid_numbers(self):
        self.make({"U1": ["A", "B", "C", "D"]})
        for path in (self.pcb,):
            content = path.read_text("utf8")
            for old, new in [("2", "1"), ("3", "1000"), ("4", "A1")]:
                content = content.replace('"num": "'+old+'"', '"num": "'+new+'"')
                content = content.replace('\\"'+old+'\\", \\"p', '\\"'+new+'\\", \\"p')
            path.write_text(content, "utf8")
        r = self.command("--mcu", "U1")
        self.assertEqual(r["skipped"][0]["reason"], "MCU_PIN_NET_CONFLICT")
        self.assertEqual(r["mcu_selection"]["pin_count"], 0)
        manifest = json.loads(self.read("manifest.json"))
        self.assertEqual(manifest["skipped_pins"], r["skipped_pins"])
        self.assertCountEqual(manifest["skipped_pins"], [
            dict(ref="U1", pin=1, reason="MCU_PIN_NET_CONFLICT", nets=["A", "B"]),
            dict(ref="U1", pin="1000", reason="MCU_PIN_OUT_OF_RANGE", nets=["C"]),
            dict(ref="U1", pin="A1", reason="MCU_PIN_NON_DECIMAL", nets=["D"]),
        ])
        self.assertFalse(r["summary"]["coverage"]["complete"])
        self.compile()


class PhysicsView(PhysicsFixture):
    def test_stitching_matches_evidence(self):
        self.setup_board({"X1": ["CLK", "REF"], "X2": ["CLK", "REF"]})
        self.line("CLK", (1., 6.), (15., 6.), width=.2)
        self.fill("REF", 2, [rect(0, 0, 16, 12), rect(7, 3, 9, 9)])
        self.rules = dict(schema_version=1, return_path=dict(reference_net="REF", critical_nets=["CLK"]))
        r = self.solve(code=1)
        from eprj3_signoff.workbench import manufacturing
        m = manufacturing(r, {"rules": self.rules}, False)
        evidence = next(i["evidence"] for i in r["issues"] if i["rule_id"] == "RETURN_PATH_SPLIT_CROSSING")
        self.assertEqual(m["stitching"][0]["stitching_candidates"], evidence["stitching_candidates"])
