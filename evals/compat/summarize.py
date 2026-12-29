#!/usr/bin/env python3
"""Aggregate real compat attempt records into evals/compat/SUMMARY.md.

Pure standard library. Reads only `evals/compat/runs/*.json` records written
by `evaluate.py` (`eprj3-signoff/compat-run@1`), deduplicates by provider and
never fabricates vendor data: an empty `runs/` keeps the honest 0-vendor
NOT_RUN row.

CLI::

    python evals/compat/summarize.py                       # print summary table
    python evals/compat/summarize.py --check               # SUMMARY.md == runs/
    python evals/compat/summarize.py --write               # deterministic rewrite
    python evals/compat/summarize.py --json                # machine-readable stats
    python evals/compat/summarize.py --runs-dir DIR --summary FILE ...  # tests
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RUNS = ROOT / "evals" / "compat" / "runs"
DEFAULT_SUMMARY = ROOT / "evals" / "compat" / "SUMMARY.md"
RUN_SCHEMA = "eprj3-signoff/compat-run@1"
STATUS_DATE = "2026-12-29"

EMPTY_ROW = "| （待实测） | — | — | 0 | — | NOT_RUN | 暂未接通厂商接口，本地自检不计入厂商成绩 |"
TABLE_HEAD = (
    "| 厂商 | 模型 | 接口面 | 尝试次数 | tokens | 结果 | 重试原因 |\n"
    "|---|---|---:|---:|---:|---|---|"
)
STATUS_EMPTY = "**正式厂商实测尚未开始（0 家完成正式 attempt，`runs/` 为空）**"

_TEMPLATE = """# 多厂商 Agent 兼容实测汇总

> @@DATE@@ · @@STATUS@@。基准见 [兼容案例](../../cases/compat_bench/README.md)，离线运行方法见 [评测说明](README.md)。表中只登记真实运行记录，保留失败、重试及 `NOT_RUN` 的原因。

## 统一协议

- 基准：`cases/compat_bench/faulted/`（30×20 mm 四层双电源域，恰含 2 个缺陷：`POWER_PATH_DISCONNECTED` + `IPC2221_NECK_BOTTLENECK`），输入只含 `faulted/`、`rules/compat.yaml` 与 Skill/MCP/CLI 文档；`expected/` 仅评测器可读。
- 固定提示词：[`prompts/benchmark_prompt.md`](prompts/benchmark_prompt.md)。
- 三个接口面：`CLI`、`MCP`（`inspect_project → check_board → generate_fix_plan → explain_rule → deliver_bundle`）、`Skill`（`skills/eprj3-signoff/SKILL.md`）。
- 单次任务预算：工具调用 `≤ 3` 次，`prompt + completion < 3200 tokens`，`temperature = 0`，`elapsed_ms ≤ 180000`。
- 评测闭环：`evaluate.py` 校验模型最终 JSON（严格 schema）→ 逐项比对归因（`rule_id`、`designators`、`xy_mm ±0.5 mm`、`severity+confidence`，共 8 项）→ 将白名单 `add_trace`/`resize_trace` 动作应用到 `faulted/` 临时副本 → 复跑 `check` 须 `exit 0 / PASS / 0 issue`；任一步失败写 `failure_stage`。
- 仅基础设施错误（超时、限流、网络）允许重试，语义失败不选择性重跑。
- 同一厂商的多个模型只计为 1 家；`NOT_RUN` 需写明原因。
- 原始 JSON 存档于 `evals/compat/runs/`（按 `厂商-模型-UTC时间` 命名）。

## 汇总表

@@TABLE@@

@@TOTALS@@

## 汇总生成与校验

- `python evals/compat/summarize.py --write` 按 `runs/*.json` 确定性重写本文件；`python evals/compat/summarize.py --check` 校验本文件与 `runs/` 一致。
- 只读取 `eprj3-signoff/compat-run@1` 记录，忽略 `runs/README.md` 等非 JSON 文件；`runs/` 为空时固定输出上方 0 家 `NOT_RUN` 行。
- 同一厂商多个模型去重为 1 家；失败阶段、重试原因与平均 tokens（仅统计有 usage 的记录）均从原始记录计算，不可手填。

## 评测器自检（非厂商记录）

- `python evals/compat/runner.py --self-test` 通过真实 MCP 进程获取证据，在工程副本上应用修复，归因 8/8，复检 exit 0、PASS、0 issue。该命令不调用模型，也不产生厂商用量或成绩。
- 失败路径由 `tests/test_compat_eval.py` 在临时目录覆盖：JSON/schema 非法、宽度不足、超预算等均判 `FAIL` 并给出阶段。

## 统计口径

- 基线通过率 = 正式 PASS 的厂商数 / 完成正式 attempt 的厂商数（按厂商去重，不按模型）。
- 平均 tokens 统计成功或失败且有真实用量的记录。估算用量和 `NOT_RUN` 不计入均值。
- 本表数据回填后须与仓库 `README.md`「规则清单与多厂商实测」章节数字一致。
"""


def _token_total(record: dict) -> float | None:
    tokens = record.get("tokens")
    if not isinstance(tokens, dict) or tokens.get("estimated") is True:
        return None
    value = tokens.get("total")
    if type(value) is int and 0 <= value < 2**63:
        return float(value)
    prompt, completion = tokens.get("prompt"), tokens.get("completion")
    if all(type(n) is int and 0 <= n < 2**63 for n in (prompt, completion)):
        return float(prompt) + float(completion)
    return None


def _retry_reason(record: dict) -> str | None:
    meta = record.get("meta") if isinstance(record.get("meta"), dict) else {}
    value = meta.get("retry_reason") or record.get("retry_reason")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def record_outcome(record: dict) -> str:
    """Classify one run record as PASS, FAIL or NOT_RUN (infrastructure only)."""
    result = str(record.get("result") or "").upper()
    if record.get("overall_pass") is True and result == "PASS" and not record.get("failure_stage"):
        return "PASS"
    if result == "NOT_RUN":
        return "NOT_RUN"
    if record.get("failure_stage") == "provider_error" and not record.get("turns") and _token_total(record) is None:
        return "NOT_RUN"
    return "FAIL"


def load_runs(runs_dir: str | Path) -> list[tuple[str, dict]]:
    """Read every JSON run record in deterministic filename order."""
    directory = Path(runs_dir)
    records: list[tuple[str, dict]] = []
    if not directory.is_dir():
        return records
    for path in sorted(directory.iterdir(), key=lambda item: item.name):
        if not path.is_file():
            continue
        if path.name.lower() == "readme.md" or path.suffix.lower() != ".json":
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"{path.name} 无法解析: {exc}") from exc
        if not isinstance(data, dict) or data.get("schema") != RUN_SCHEMA:
            raise ValueError(f"{path.name} 不是 {RUN_SCHEMA} 记录")
        provider = data.get("provider")
        if not isinstance(provider, str) or provider.strip().casefold() in ("", "local", "fixture", "mock", "unknown"):
            raise ValueError(f"{path.name} 缺少真实厂商名称")
        if (str(data.get("result")).upper() == "PASS") != (data.get("overall_pass") is True):
            raise ValueError(f"{path.name} 两个结果字段不一致")
        records.append((path.name, data))
    return records


def aggregate(runs_dir: str | Path) -> dict:
    """Provider-deduplicated statistics for the records under runs_dir."""
    records = load_runs(runs_dir)
    grouped: dict[str, dict] = {}
    names = {}
    token_values = []
    for _filename, record in records:
        label = record["provider"].strip()
        provider = names.setdefault(label.casefold(), label)
        entry = grouped.setdefault(provider, {
            "attempts": 0,
            "models": set(),
            "tool_surfaces": set(),
            "outcomes": collections.Counter(),
            "failure_stages": collections.Counter(),
            "retry_reasons": set(),
            "token_values": [],
        })
        entry["attempts"] += 1
        if record.get("model"):
            entry["models"].add(str(record["model"]))
        if record.get("tool_surface"):
            entry["tool_surfaces"].add(str(record["tool_surface"]))
        outcome = record_outcome(record)
        entry["outcomes"][outcome] += 1
        stage = record.get("failure_stage")
        if outcome == "FAIL" and stage:
            entry["failure_stages"][str(stage)] += 1
        reason = _retry_reason(record)
        if reason:
            entry["retry_reasons"].add(reason)
        total = _token_total(record)
        if total is not None and outcome != "NOT_RUN":
            entry["token_values"].append(total)
            token_values.append(total)
    providers = []
    for provider in sorted(grouped):
        entry = grouped[provider]
        outcomes = entry["outcomes"]
        if outcomes["PASS"]:
            result = "PASS"
        elif outcomes["FAIL"]:
            result = "FAIL"
        else:
            result = "NOT_RUN"
        values = entry["token_values"]
        providers.append({
            "provider": provider,
            "models": sorted(entry["models"]),
            "tool_surfaces": sorted(entry["tool_surfaces"]),
            "attempts": entry["attempts"],
            "result": result,
            "outcomes": {key: int(outcomes[key]) for key in ("PASS", "FAIL", "NOT_RUN")},
            "failure_stages": dict(sorted(entry["failure_stages"].items())),
            "retry_reasons": sorted(entry["retry_reasons"]),
            "avg_tokens": round(sum(values) / len(values), 1) if values else None,
            "tokens_count": len(values),
        })
    status_counts = collections.Counter(item["result"] for item in providers)
    totals = {
        "providers": len(providers),
        "records": len(records),
        "pass": int(status_counts["PASS"]),
        "fail": int(status_counts["FAIL"]),
        "not_run": int(status_counts["NOT_RUN"]),
        "completed": int(status_counts["PASS"] + status_counts["FAIL"]),
        "retry_records": sum(1 for _n, rec in records if _retry_reason(rec)),
        "avg_tokens": round(sum(token_values) / len(token_values), 1) if token_values else None,
    }
    return {
        "schema": "eprj3-signoff/compat-summary@1",
        "records": len(records),
        "as_of": max([STATUS_DATE] + [str(row.get("created_utc") or "")[:10] for _, row in records]),
        "providers": providers,
        "totals": totals,
    }


def _fmt_tokens(value: float | None) -> str:
    if value is None:
        return "—"
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.1f}"


def _cell(text: object) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def render_table(stats: dict) -> str:
    """Markdown table block including header and provider rows."""
    rows = []
    for item in stats["providers"]:
        result = item["result"]
        if item["failure_stages"]:
            detail = ", ".join(f"{stage}×{count}" for stage, count in item["failure_stages"].items())
            result = f"{result}（失败阶段：{detail}）"
        rows.append("| {} | {} | {} | {} | {} | {} | {} |".format(
            _cell(item["provider"]),
            _cell(", ".join(item["models"]) or "—"),
            _cell(", ".join(item["tool_surfaces"]) or "—"),
            item["attempts"],
            _fmt_tokens(item["avg_tokens"]),
            _cell(result),
            _cell("; ".join(item["retry_reasons"]) or "—"),
        ))
    if not rows:
        rows.append(EMPTY_ROW)
    return TABLE_HEAD + "\n" + "\n".join(rows)


def render_totals(stats: dict) -> str:
    totals = stats["totals"]
    if stats["records"] == 0:
        return "- 已登记真实厂商 0 家（`runs/` 为空）。"
    return (
        f"- 按厂商去重：完成正式 attempt {totals['completed']} 家"
        f"（PASS {totals['pass']} / FAIL {totals['fail']}），"
        f"NOT_RUN {totals['not_run']} 家；共 {totals['records']} 条记录，"
        f"其中带重试原因 {totals['retry_records']} 条，"
        f"平均 tokens（仅统计有 usage 的记录）：{_fmt_tokens(totals['avg_tokens'])}。"
    )


def status_sentence(stats: dict) -> str:
    totals = stats["totals"]
    if stats["records"] == 0:
        return STATUS_EMPTY
    return (
        f"**已登记 {totals['providers']} 家厂商的 {stats['records']} 条正式 attempt 记录："
        f"完成正式 attempt {totals['completed']} 家（PASS {totals['pass']} / FAIL {totals['fail']}），"
        f"NOT_RUN {totals['not_run']} 家**"
    )


def render_summary(stats: dict) -> str:
    """Full deterministic SUMMARY.md text for the given aggregate stats."""
    text = _TEMPLATE
    text = text.replace("@@DATE@@", stats.get("as_of", STATUS_DATE))
    text = text.replace("@@STATUS@@", status_sentence(stats))
    text = text.replace("@@TABLE@@", render_table(stats))
    text = text.replace("@@TOTALS@@", render_totals(stats))
    return text


def _display(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="按 runs/*.json 汇总 compat 实测结果（纯标准库）")
    parser.add_argument("--runs-dir", type=Path, default=DEFAULT_RUNS, help="run 记录目录（默认 evals/compat/runs）")
    parser.add_argument("--summary", type=Path, default=DEFAULT_SUMMARY, help="SUMMARY.md 路径")
    parser.add_argument("--json", action="store_true", help="输出聚合 JSON")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="校验 SUMMARY.md 与 runs/ 一致")
    mode.add_argument("--write", action="store_true", help="确定性重写 SUMMARY.md")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2
    try:
        stats = aggregate(args.runs_dir)
        text = render_summary(stats)
        if args.check:
            if not args.summary.is_file():
                print(f"FAIL 缺少 {_display(args.summary)}", file=sys.stderr)
                return 1
            current = args.summary.read_text(encoding="utf-8-sig")
            if current == text:
                print(f"PASS {_display(args.summary)} 与 runs/ 一致（记录 {stats['records']} 条，"
                      f"厂商 {stats['totals']['providers']} 家）")
                return 0
            cur_lines, new_lines = current.splitlines(), text.splitlines()
            for index, (left, right) in enumerate(zip(cur_lines, new_lines), 1):
                if left != right:
                    print(f"FAIL {_display(args.summary)} 第 {index} 行不一致", file=sys.stderr)
                    print(f"  当前: {left[:160]}", file=sys.stderr)
                    print(f"  期望: {right[:160]}", file=sys.stderr)
                    break
            else:
                print(f"FAIL {_display(args.summary)} 行数不一致（{len(cur_lines)} != {len(new_lines)}）", file=sys.stderr)
            return 1
        if args.write:
            args.summary.parent.mkdir(parents=True, exist_ok=True)
            args.summary.write_text(text, encoding="utf-8", newline="\n")
            print(f"WROTE {_display(args.summary)}（记录 {stats['records']} 条，厂商 {stats['totals']['providers']} 家）")
            return 0
        if args.json:
            print(json.dumps(stats, ensure_ascii=False, indent=2, sort_keys=True))
        else:
            print(render_table(stats))
            print()
            print(render_totals(stats))
        return 0
    except (OSError, ValueError) as exc:
        print(f"summarize error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
