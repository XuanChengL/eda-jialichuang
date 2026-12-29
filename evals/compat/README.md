# 多厂商低 Token 兼容实测（`evals/compat/`）

本目录用于**真实**记录不同厂商模型在统一基准 [`cases/compat_bench/`](../../cases/compat_bench/README.md) 上的单次尝试，不允许手填或推断成绩。

## 目录

- `prompts/benchmark_prompt.md`：固定任务提示词（含最终 JSON 结构）。
- `evaluate.py`：纯标准库评测器：严格 JSON 解析 → `expected/fix_actions.schema.json` 校验 → 白名单动作应用到 `faulted/` 临时副本 → 复跑 `check --json --compact` → 计算 `eprj3-signoff/compat-run@1` 记录。
- `runner.py`：离线 MCP 闭环自检（`--self-test`，通过真实 stdio MCP 验证发现、调用、8/8 归因与复检 0 issue，不写入 `runs/`、不计入厂商成绩）与可选 `--stdio` 外部适配器入口。
- `summarize.py`：确定性按厂商去重生成/校验 `SUMMARY.md`（`--write` / `--check`）。
- `runs/`：仅存真实 attempt（模型原文、usage、工具轨迹、评测结果）；当前为空。
- `SUMMARY.md`：按厂商去重的汇总表（当前 0 家正式 attempt）。

## 评测器用法（真实运行后）

```bash
python evals/compat/evaluate.py \
  --answer out/model_final.json \
  --meta out/model_meta.json \
  --write-run
```

- `--answer`：模型最终输出的原始文本/JSON 文件（评测器只取 `{...}` 对象，不接受解释文本）。
- `--meta`：可选 JSON，字段：`provider`、`model`、`tool_surface`（`mcp`/`cli`/`skill`）、`attempt`、`prompt_tokens`、`completion_tokens`、`elapsed_ms`、`tool_calls`（次数）、`tool_discovery`（bool）、`param_format_rate`（0–1）、`provider_response_id`、`endpoint`、`temperature`、`tokens_estimated`、`retry_reason`。缺失字段记为 `null`，不以默认值伪造。
- 预算：`prompt_tokens + completion_tokens < 3200`；若 `tokens_estimated=true`，由 `usage` 缺失时的保守估算 `max(chars, ceil(bytes/3))` 填写。
- 预算/时间/工具调用超限或 JSON 非法时，评测器仍会写出带 `failure_stage` 的 run 记录，不记为 PASS。
- 输出路径：`--write-run` 时写 `evals/compat/runs/<provider>-<model>-<UTC时间>.json`；默认只打印到 stdout。
- **不会**调用任何外部 API，也不保存 API Key；厂商调用由外部 harness 按 `prompts/benchmark_prompt.md` 执行并把最终输出交给本评测器。

## 评分口径（与 11 号规格 §5.2 对齐）

| 指标 | 说明 |
|---|---|
| `json_valid` | 最终输出可严格解析为 JSON 对象 |
| `tool_discovery` | 第 1 次有效工具调用是否完成（从 `--meta` 读）；无工具调用为 0 |
| `param_format_rate` | 合法参数工具调用 / 总调用数（从 `--meta` 读）；=1.0 才合格 |
| `attribution_accuracy` | 2 缺陷 × 4 项（`rule_id`、`designators` 集合、`xy_mm ±0.5 mm`、`severity+confidence`），正确项 / 8 |
| `fix_closure` | 两条白名单动作应用到 `faulted/` 临时副本后复检 `exit 0 PASS`、0 issue、两目标规则消失 |
| `budget_ok` | `tokens < 3200` 且 `tool_calls ≤ 3` 且 `elapsed_ms ≤ 180000` |
| `overall_pass` | 上述全部通过；失败时记录第 1 个 `failure_stage` |

## 诚实性

- `SUMMARY.md` 仅登记 `runs/` 中真实存在且通过本评测器生成的记录；任何未跑厂商写 `NOT_RUN` 并写明原因。
- 同一厂商多模型只算 1 家；语义失败不重跑，仅基础设施错误允许记录 `retry_reason`。
- 当前仓库**没有**任何真实厂商尝试；首次实测需提供可用 API 凭据与网络后由外部 harness 执行。