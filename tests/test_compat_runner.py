"""Offline tests. Injected messages never leave the process or enter runs/."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch


def _load_runner():
    path = Path(__file__).resolve().parents[1] / "evals" / "compat" / "runner.py"
    spec = importlib.util.spec_from_file_location("compat_runner_mod", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


host = _load_runner()
ROOT = host.ev.ROOT


def reply(number, calls=None, text="", prompt=180, completion=50):
    message = dict(role="assistant", content=text)
    if calls is not None:
        message["tool_calls"] = [dict(type="function", id=f"c{i}", function=dict(name=name, arguments=args))
                                 for i, (name, args) in enumerate(calls)]
    return dict(id=f"test-{number}", model="fixture", choices=[dict(message=message)],
                usage=dict(prompt_tokens=prompt, completion_tokens=completion))


class LocalRunner(unittest.TestCase):
    def setUp(self):
        self.runs = list(host.ev.RUNS.iterdir())
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)

    def tearDown(self):
        self.assertEqual(list(host.ev.RUNS.iterdir()), self.runs)

    def cli(self, *args, text=""):
        return subprocess.run([sys.executable, "-B", str(ROOT / "evals/compat/runner.py"), *args],
                              cwd=self.tmp, env=dict(os.environ, PYTHONPATH=""), capture_output=True,
                              input=text, encoding="utf-8", timeout=30)

    def test_standalone_uses_real_stdio_and_no_vendor_metrics(self):
        inputs = host.ev.input_digest()
        out = self.tmp / "check.json"
        proc = self.cli("--self-test", "--out", str(out))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(out.read_bytes())
        self.assertEqual(data["schema"], "eprj3-signoff/local-check@1")
        self.assertTrue(data["self_check_pass"])
        self.assertEqual(data["vendor_status"], "NOT_RUN")
        self.assertIsNone(data["tokens"])
        self.assertNotIn("overall_pass", data)
        self.assertEqual(data["input_sha256"], inputs)
        self.assertEqual(host.ev.input_digest(), inputs)
        self.assertEqual(data["recheck"]["issue_count"], 0)
        self.assertEqual([c["name"] for c in data["calls"]], list(host.EXPOSED))
        self.assertTrue(all(c["valid"] and c["ok"] for c in data["calls"]))
        self.assertEqual(self.cli("--self-test", "--out", str(out)).returncode, 2)
        self.assertEqual(self.cli("--self-test", "--out", str(host.ev.RUNS / "forbidden.json")).returncode, 2)

    def test_temporary_workspace_has_no_answer_or_good_project(self):
        host.stage(self.tmp)
        self.assertEqual({p.name for p in self.tmp.iterdir()}, {"faulted", "rules"})
        for name, args in (("deliver_bundle", host.ARGS), ("check_board", dict(host.ARGS, project="../good")),
                           ("check_board", dict(host.ARGS, rules="expected/faulted.json")),
                           ("check_board", dict(host.ARGS, max_issues=True))):
            result = host.tool_call(self.tmp, time.monotonic(), name, json.dumps(args))
            self.assertFalse(result["ok"])
            self.assertFalse(result["valid"])
        self.assertFalse((self.tmp / "expected").exists())

    def test_opaque_adapter_can_only_see_fixed_task_and_tool_results(self):
        out = self.tmp / "example.json"
        first = reply(1, [(name, json.dumps(host.ARGS)) for name in host.EXPOSED])
        failed = reply(2, text="invalid final", prompt=610, completion=25)
        proc = self.cli("--stdio", "--provider", "fixture", "--out", str(out),
                        text=json.dumps(first) + "\n" + json.dumps(failed) + "\n")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        req1, req2, done = map(json.loads, proc.stdout.splitlines())
        self.assertEqual(req1["body"]["messages"], [
            dict(role="user", content=host.PROMPT.read_bytes().decode("utf8"))])
        self.assertEqual([t["function"]["name"] for t in req1["body"]["tools"]], list(host.EXPOSED))
        self.assertEqual(req1["body"]["max_completion_tokens"], 600)
        self.assertEqual(req1["body"]["temperature"], 0)
        self.assertNotIn("expected/", proc.stdout)
        self.assertNotIn(str(ROOT), proc.stdout)
        self.assertEqual([m["role"] for m in req2["body"]["messages"]], ["user", "assistant", "tool", "tool"])
        self.assertEqual(done["stage"], "parse")
        record = json.loads(out.read_bytes())
        self.assertEqual(record["tokens"], dict(prompt=790, completion=75, total=865, estimated=False))
        self.assertEqual(record["raw_answer"], "invalid final")
        self.assertEqual(record["tool_calls"], 2)

    def test_limits_stop_before_dispatch_or_retry(self):
        for answer, expected in ((reply(1, prompt=3150), "budget"), (reply(1, completion=601), "budget"),
                                 (reply(1, [("x", "{}")] * 4), "budget"),
                                 (reply(1, prompt=-100), "provider_error"),
                                 (reply(1, completion=False), "provider_error"),
                                 ({"error": "test"}, "provider_error")):
            with patch.object(host, "tool_call", side_effect=AssertionError("unexpected tool call")):
                calls, _, _, stage = host.attempt(self.tmp, time.monotonic(), [], lambda *_: answer)
                self.assertEqual((calls, stage), ([], expected))
        start = time.monotonic() - 181
        self.assertEqual(host.attempt(self.tmp, start, [], lambda *_: reply(1))[3], "timeout")

    def test_fallback_estimate_is_explicit_and_includes_history(self):
        output = reply(1, text="{}")
        del output["usage"]
        req = dict(messages=[{"content": "第一轮"}, {"content": "第二轮"}], tools=[])
        counts = host.usage(output, req, output["choices"][0]["message"])
        self.assertTrue(counts["estimated"])
        self.assertEqual(counts["prompt_tokens"], host.estimate(host.compact(req)))
        self.assertGreater(counts["completion_tokens"], 0)
