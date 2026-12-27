# 多厂商 Agent 兼容实测汇总

> 状态（2026-12-27）：基准 [`cases/compat_bench/`](../../cases/compat_bench/README.md)、固定提示词、离线评测器 [`evaluate.py`](evaluate.py) 与 run 记录格式已就绪；**正式厂商实测尚未开始（0 家完成正式 attempt，`runs/` 为空）**。本表只允许登记真实运行记录，失败、重试与 `NOT_RUN` 原因必须原样保留，不得用推断、本地夹具或未跑数据填充。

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

| 厂商 | 模型 | 接口面 | 尝试次数 | tokens | 结果 | 重试原因 |
|---|---|---:|---:|---:|---|---|
| （待实测） | — | — | 0 | — | NOT_RUN | 尚无可用厂商 API 凭据/配额，正式实测未排期 |

## 评测器自检（非厂商记录）

- 用临时夹具答案（`provider=selfcheck`，仅在临时目录、不写入 `runs/`）验证：`attribution=8/8`、`fix_closure=True`、`recheck exit=0 PASS 0 issue`、`budget_ok=True`、`overall_pass=True`。
- 失败路径由同一脚本保证：JSON/schema 非法、缺动作、宽度不足或端点不符均判 `FAIL` 并给出阶段。

## 统计口径

- 基线通过率 = 正式 PASS 的厂商数 / 完成正式 attempt 的厂商数（按厂商去重，不按模型）。
- 平均 tokens 只统计完成正式 attempt 的记录；失败与重试单独列出，不并入成功统计。
- 本表数据回填后须与仓库 `README.md`「规则清单与多厂商实测」章节数字一致。