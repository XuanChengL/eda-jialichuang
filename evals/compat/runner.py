#!/usr/bin/env python3
"""Offline MCP self-check and optional JSON-lines host. No model SDK or HTTP."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

_COMPAT_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _COMPAT_DIR.parents[1]
for _p in (str(_REPO_ROOT / "src"), str(_COMPAT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import evaluate as ev
from eprj3_signoff.mcp_server import compact, estimate

PROMPT = Path(__file__).parent / "prompts" / "benchmark_prompt.md"
EXPOSED = ("check_board", "generate_fix_plan")
ARGS = {"project": "faulted", "rules": "rules/compat.yaml"}
MAX_TURNS = 4
MAX_COMPLETION = 600


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def elapsed(start):
    return round((time.monotonic() - start) * 1000)


def remaining(start):
    seconds = ev.TIMEOUT_MS / 1000 - (time.monotonic() - start)
    if seconds <= 0:
        raise TimeoutError
    return seconds


def stage(root):
    # Only stage the faulty project and the rules. No expected results, good
    # project, repository paths, vendor credentials, or arbitrary write tools.
    src = ev.BENCH / "faulted"
    if any(p.is_symlink() for p in (src, *src.rglob("*"), ev.BENCH / ARGS["rules"])):
        raise ValueError("基准不能含符号链接")
    shutil.copytree(src, root / "faulted")
    (root / "rules").mkdir()
    shutil.copyfile(ev.BENCH / ARGS["rules"], root / ARGS["rules"])
    before = ev.input_digest()
    if ev.input_digest(root) != before:
        raise ValueError("基准副本与输入不一致")
    return before


def rpc(root, start, method, **params):
    """One bounded stdio session. Include process startup in the tool latency."""
    messages = [
        dict(jsonrpc="2.0", id=1, method="initialize", params=dict(
            protocolVersion="2025-06-18", capabilities={}, clientInfo=dict(name="compat", version="1"))),
        dict(jsonrpc="2.0", method="notifications/initialized"),
        dict(jsonrpc="2.0", id=2, method=method, params=params),
    ]
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP", "TMPDIR")
           if k in os.environ}
    env.update(PYTHONPATH=str(ev.ROOT / "src"), PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.run([sys.executable, "-B", "-m", "eprj3_signoff", "mcp", "--root", "."],
                          cwd=root, env=env, capture_output=True, timeout=remaining(start),
                          input="".join(compact(m) + "\n" for m in messages).encode("utf-8"))
    rows = [ev.strict_json(line) for line in proc.stdout.splitlines()]
    if (proc.returncode or len(rows) != 2 or "result" not in rows[0] or
            [r.get("id") for r in rows] != [1, 2]):
        raise ValueError("MCP 初始化或帧格式错误")
    return rows[1]


def discover(root, start):
    tools = rpc(root, start, "tools/list")["result"]["tools"]
    by_name = {t["name"]: t for t in tools}
    schemas = [dict(type="function", function=dict(
        name=n, description=by_name[n]["description"], parameters=by_name[n]["inputSchema"]))
        for n in EXPOSED]
    return list(by_name), schemas


def tool_call(root, start, name, raw):
    tick = time.monotonic()
    valid, ok = False, False
    try:
        args = ev.strict_json(raw)
    except (ValueError, RecursionError):
        args = None
    if name not in EXPOSED or not isinstance(args, dict):
        text = compact(dict(error="unknown tool or invalid JSON object"))
    elif (set(args) - {"project", "rules", "max_issues", "max_items", "board"}
          or any(args.get(k) not in (v, "./" + v, v + "/" if k == "project" else v)
                 for k, v in ARGS.items())):
        text = compact(dict(error="use the benchmark project and rules only"))
    else:
        reply = rpc(root, start, "tools/call", name=name, arguments=args)
        valid = "result" in reply
        if valid:
            result = reply["result"]
            ok = not result["isError"]
            text = result["content"][0]["text"]
        else:
            text = compact(reply["error"])
    return dict(name=name, arguments=raw, valid=valid, ok=ok, latency_ms=elapsed(tick),
                output=text, output_estimate=estimate(text))


def reference_answer(calls):
    """Exercise the fix interface using ONLY observations, never the answer key."""
    report, plan = [ev.strict_json(c["output"]) for c in calls]
    actions = {i["rule_id"]: i for i in plan["items"]}
    defects, fixes = [], []
    for row in report["issues"]:
        rule = row["rule_id"]
        item = actions[rule]
        defects.append(dict(rule_id=rule, severity=row["severity"], confidence=row["confidence"],
                            designators=row.get("refs", []), nets=row["nets"],
                            xy_mm=row["xy"], key=row["key"]))
        target, params = item["target"], item["params"]
        if item["action"] == "add_copper":
            link, = params["connections"]
            layer, = target["layers"]
            op = "add_trace"
            geometry = dict(net=target["net"], layer=layer, points=[link["to_mm"], link["from_mm"]])
            width = target["source_trace_width_mm"]
        elif item["action"] == "widen_trace":
            op = "resize_trace"
            geometry = {"net": target["net"], "layer": target["layer_id"],
                        "from": target["from_mm"], "to": target["to_mm"]}
            width = params["recommended_width_mm"]
        else:
            raise ValueError("自检未识别的动作")
        fixes.append(dict(defect_rule_id=rule, action=op, target=geometry, parameters=dict(width_mm=width)))
    return compact(dict(defects=defects, fix_actions=fixes))


def self_check(root, start):
    calls = [tool_call(root, start, name, compact(ARGS)) for name in EXPOSED]
    if not all(c["valid"] and c["ok"] for c in calls):
        raise ValueError("本地 MCP 调用未成功")
    return calls, reference_answer(calls), [], None


def usage(response, request, message):
    data = response.get("usage")
    if data is None:
        return dict(prompt_tokens=estimate(compact(request)), completion_tokens=estimate(compact(message)),
                    estimated=True)
    if not isinstance(data, dict):
        raise ValueError("usage")
    p, c = data.get("prompt_tokens"), data.get("completion_tokens")
    if not all(type(n) is int and n >= 0 for n in (p, c)) or not p + c:
        raise ValueError("usage")
    if data.get("total_tokens", p + c) != p + c:
        raise ValueError("usage")
    return dict(prompt_tokens=p, completion_tokens=c, estimated=False)


def read_response(body, start):
    # The parent adapter owns the credentials and network. Only JSON lines
    # travel over these pipes. A stalled adapter must not extend the deadline.
    print(compact(dict(event="request", body=body)), flush=True)
    q = queue.Queue(maxsize=1)

    def read_line():
        q.put(sys.stdin.buffer.raw.readline(2_000_001))

    threading.Thread(target=read_line, daemon=True).start()
    try:
        line = q.get(timeout=remaining(start))
    except queue.Empty as exc:
        raise TimeoutError from exc
    if not line or len(line) > 2_000_000:
        raise ValueError("adapter frame")
    return ev.strict_json(line)


def attempt(root, start, schemas, receive=read_response):
    """Consume one attempt from an optional adapter. Never retry a failed turn."""
    messages = [dict(role="user", content=PROMPT.read_bytes().decode("utf-8"))]
    calls, turns, answer, total = [], [], "", 0
    for _ in range(MAX_TURNS):
        body = dict(messages=messages, tools=schemas, temperature=0, max_completion_tokens=MAX_COMPLETION)
        tick = time.monotonic()
        try:
            remaining(start)
            response = receive(body, start)
            remaining(start)
            if not isinstance(response, dict) or not all(
                    isinstance(response.get(k), str) and response[k].strip() for k in ("id", "model")):
                raise ValueError("response")
            if turns and response["model"] != turns[0]["model"]:
                raise ValueError("changed model")
            msg = response["choices"][0]["message"]
            if msg.get("role") != "assistant":
                raise ValueError("role")
            tokens = usage(response, body, msg)
            turns.append(dict(id=response["id"], model=response["model"], latency_ms=elapsed(tick),
                              request_sha256=hashlib.sha256(compact(body).encode()).hexdigest(), **tokens))
            total += tokens["prompt_tokens"] + tokens["completion_tokens"]
            requested = msg.get("tool_calls") if msg.get("tool_calls") is not None else []
            content = msg.get("content") if msg.get("content") is not None else ""
            if not isinstance(requested, list) or not isinstance(content, str):
                raise ValueError("message")
            turns[-1]["content"] = content
            turns[-1]["requested_tools"] = requested
            if total >= ev.BUDGET_TOKENS or (not tokens["estimated"] and
                                             tokens["completion_tokens"] > MAX_COMPLETION):
                return calls, content, turns, "budget"
            if not requested:
                return calls, content, turns, None
            if len(calls) + len(requested) > ev.MAX_TOOLS:
                turns[-1]["rejected_tool_count"] = len(requested)
                return calls, content, turns, "budget"
            messages.append(dict(role="assistant", content=content, tool_calls=requested))
            for call in requested:
                name, raw = call["function"]["name"], call["function"]["arguments"]
                if (call.get("type") != "function" or not all(isinstance(x, str) and x for x in (name, raw, call["id"]))
                        or any(c["id"] == call["id"] for c in calls)):
                    return calls, content, turns, "params"
                entry = tool_call(root, start, name, raw)
                calls.append(dict(id=call["id"], **entry))
                messages.append(dict(role="tool", tool_call_id=call["id"], content=entry["output"]))
        except (TimeoutError, subprocess.TimeoutExpired):
            return calls, answer, turns, "timeout"
        except (ValueError, AttributeError, TypeError, KeyError, IndexError, RecursionError):
            return calls, answer, turns, "provider_error"
    return calls, answer, turns, "budget"


def run(provider=None, receive=read_response):
    with tempfile.TemporaryDirectory(prefix="signoff-bench-") as tmp:
        root = Path(tmp)
        before = stage(root)
        started, start = now(), time.monotonic()
        found, schemas = discover(root, start)
        if provider:
            calls, answer, turns, stopped = attempt(root, start, schemas, receive)
        else:
            calls, answer, turns, stopped = self_check(root, start)
        latency = elapsed(start)
        if latency > ev.TIMEOUT_MS:
            stopped = "timeout"
        if before != ev.input_digest(root) or before != ev.input_digest():
            raise ValueError("原始工程或工具副本发生变化")
        answer_path = root / "response.txt"
        answer_path.write_bytes(answer.encode("utf-8"))
        meta = dict(provider=provider, tool_surface="mcp", attempt=1, tool_calls=len(calls),
                    elapsed_ms=latency, tool_discovery=any(c["ok"] for c in calls),
                    param_format_rate=sum(c["valid"] for c in calls) / len(calls) if calls else 0)
        if turns:
            meta.update(model=turns[0]["model"], provider_response_id=turns[-1]["id"],
                        prompt_tokens=sum(t["prompt_tokens"] for t in turns),
                        completion_tokens=sum(t["completion_tokens"] for t in turns),
                        tokens_estimated=any(t["estimated"] for t in turns), temperature=0)
        score = ev.evaluate(answer_path, meta)
        if stopped is not None:
            score.update(overall_pass=False, result="FAIL", failure_stage=stopped)
            if stopped in ("timeout", "budget"):
                score["budget_ok"] = False
        if not provider:
            # Report tool/geometry checks only. No fictitious model, usage or grade.
            passed = (score["json_valid"] and score["attribution_exact"] and score["fix_closure"]
                      and all(c["output_estimate"] <= 1100 for c in calls) and stopped is None)
            score = {k: score[k] for k in (
                "input_sha256", "prompt_sha256", "answer_sha256", "json_valid", "json_error",
                "attribution_correct", "attribution_total", "attribution_exact",
                "fix_closure", "fix_errors", "recheck", "raw_answer")}
            score.update(schema="eprj3-signoff/local-check@1", self_check_pass=passed,
                         vendor_status="NOT_RUN", tokens=None, elapsed_ms=latency)
        score.update(started_utc=started, python=platform.python_version(), os=platform.system(),
                     discovered=found, exposed=list(EXPOSED), calls=calls, turns=turns,
                     input_unchanged=ev.input_digest() == before, protocol="2025-06-18",
                     tools_sha256=hashlib.sha256(compact(schemas).encode()).hexdigest(),
                     limits=dict(tool_calls=ev.MAX_TOOLS, model_turns=MAX_TURNS,
                                 exclusive_tokens=ev.BUDGET_TOKENS, elapsed_ms=ev.TIMEOUT_MS,
                                 max_completion_tokens=MAX_COMPLETION, temperature=0))
        return score


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--self-test", action="store_true", help="离线自检，不调用模型")
    mode.add_argument("--stdio", action="store_true", help="由外部适配器收发 JSON 行")
    parser.add_argument("--provider", help="仅 --stdio 使用，真实厂商名称")
    parser.add_argument("--out", type=Path, help="新建本地 JSON 记录，不写入正式 runs/")
    args = parser.parse_args(argv)
    if (args.stdio and not (args.provider and args.provider.strip())) or (args.self_test and args.provider is not None):
        parser.error("--stdio 必须指定 --provider，自检不接受厂商名称")
    if args.stdio and not args.out:
        parser.error("--stdio 需要 --out 保存原始记录")
    if args.out:
        if args.out.exists() or args.out.resolve().is_relative_to(ev.RUNS.resolve()):
            parser.error("--out 必须为 runs/ 之外的新文件")
        args.out.parent.mkdir(parents=True, exist_ok=True)
    try:
        score = run(args.provider)
        if args.out:
            with args.out.open("x", encoding="utf-8", newline="\n") as output:
                json.dump(score, output, ensure_ascii=False, allow_nan=False, indent=2)
                output.write("\n")
        if args.self_test:
            print("MCP stdio | " + " / ".join(score["discovered"]))
            for c in score["calls"]:
                print(f"{c['name']}  ok={c['ok']}  estimate={c['output_estimate']}/1100"
                      f"  latency_ms={c['latency_ms']}")
            print(f"attribution={score['attribution_correct']}/{score['attribution_total']}"
                  f"  fix_closure={score['fix_closure']}  input_unchanged={score['input_unchanged']}")
            print("recheck=" + compact(score["recheck"]))
            print(f"LOCAL {'PASS' if score['self_check_pass'] else 'FAIL'} | vendor=NOT_RUN | usage=N/A")
            return 0 if score["self_check_pass"] else 1
        print(compact(dict(event="done", result=score["result"], stage=score["failure_stage"])), flush=True)
        return 0 if score["overall_pass"] else 1
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
        print(f"local host error: {type(exc).__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    raise SystemExit(main())
