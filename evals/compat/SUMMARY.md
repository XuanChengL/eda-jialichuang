# 多厂商 Agent 兼容实测汇总

> 状态（2026-12-27）：模板已入库，**正式实测尚未开始（0 家完成正式 attempt）**。本表只允许登记真实运行记录，失败、重试与 `NOT_RUN` 原因必须原样保留，不得用推断或未跑数据填充。

## 统一协议

- 三个接口面：`CLI`（`eprj3-signoff` 六命令）、`MCP`（`inspect_project → check_board → generate_fix_plan → explain_rule → deliver_bundle`）、`Skill`（`skills/eprj3-signoff/SKILL.md`）。
- 单次任务预算：工具调用 `≤ 3` 次，`prompt + completion < 3200 tokens`，`temperature = 0`。
- 仅基础设施错误（超时、限流、网络）允许重试，语义失败不选择性重跑。
- 同一厂商的多个模型只计为 1 家；`NOT_RUN` 需写明原因。
- 原始 JSON 存档于 `evals/compat/runs/`（按厂商-模型-时间命名）。

## 汇总表

| 厂商 | 模型 | 接口面 | 尝试次数 | tokens | 结果 | 重试原因 |
|---|---|---:|---:|---:|---|---|
| （待实测） | — | — | 0 | — | NOT_RUN | 实测排期未开始 |

## 统计口径

- 基线通过率 = 正式 PASS 的厂商数 / 完成正式 attempt 的厂商数（按厂商去重，不按模型）。
- 平均 tokens 只统计完成正式 attempt 的记录；失败与重试单独列出，不并入成功统计。
- 本表数据回填后须与仓库 `README.md`「规则清单与多厂商实测」章节数字一致。