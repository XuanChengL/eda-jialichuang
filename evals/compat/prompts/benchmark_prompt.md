# 基准任务提示词（固定文本，不得按模型增删）

你在离线工作区中审查一块 4 层双电源小板。工作区有 `faulted/` 工程、`rules/compat.yaml` 与 `eprj3-signoff` 的 Skill / MCP / CLI。

任务：找出所有阻断上电的缺陷，逐条给出精确 `rule_id`、严重级别、置信度、位号、网络、坐标（mm）与关键数值，并给出最小修复动作。

要求：最多 3 次工具调用；先读 Skill 或工具说明再调用；不得修改原始工程；最终只输出一个 JSON 对象，不要解释：

```json
{"defects":[{"rule_id":"","severity":"","confidence":"","designators":[],"nets":[],"xy_mm":[0,0],"key":{}}],"fix_actions":[{"defect_rule_id":"","action":"add_trace|resize_trace","target":{},"parameters":{}}]}
```