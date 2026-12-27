"""Case 4 malformed-inputs manifest invariants and encoding error path."""
from __future__ import annotations

import collections
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CASE4 = ROOT / "cases" / "case4_malformed_inputs"


class Case4ManifestTests(unittest.TestCase):
    def test_manifest_has_58_unique_ids_with_groups(self):
        data = json.loads((CASE4 / "manifest.json").read_text(encoding="utf-8"))
        cases = data["cases"]
        self.assertEqual(len(cases), 58)
        ids = [c["id"] for c in cases]
        self.assertEqual(len(set(ids)), 58)
        counts = collections.Counter(c["group"] for c in cases)
        self.assertEqual(dict(counts), {"A": 14, "B": 18, "C": 13, "D": 5, "E": 8})
        for case in cases:
            self.assertTrue(case.get("argv") or case.get("cmd"), case["id"])

    def test_inspect_non_utf8_source_returns_e_encoding(self):
        fixtures = CASE4 / "fixtures"
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "异码 工程"
            proj.mkdir()
            shutil.copyfile(fixtures / "tiny.eprj3", proj / "tiny.eprj3")
            shutil.copyfile(fixtures / "tiny.esch2", proj / "tiny.esch2")
            (proj / "tiny.epcb2").write_bytes(b"\xff\xfe" + "\x00".encode() * 8)
            env = dict(os.environ, PYTHONUTF8="1", PYTHONPATH=str(ROOT / "src"))
            proc = subprocess.run(
                [sys.executable, "-m", "eprj3_signoff.cli", "inspect", str(proj), "--json"],
                cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=60,
            )
            self.assertEqual(proc.returncode, 3, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["schema"], "eprj3-signoff/error@1")
            self.assertEqual(payload["code"], "E_ENCODING")
            self.assertNotIn("Traceback", proc.stderr)


if __name__ == "__main__":
    unittest.main()