---
name: eprj3-signoff
description: 嘉立创EDA 签核、PCB 签核、防烧板、上电顺序、上电 SOP、power_up_sop.md、board_pins.h、hand_solder_map、手焊定位图、IR Drop、压降、通流瓶颈、热焊盘、拼接过孔/回流路径、Kelvin 采样、热环路、fix-plan、deliver_bundle、MCP signoff、LVS Gerber、signoff_report.html 和 eprj3-signoff。普通 EDA 绘图不触发。
---

# 嘉立创EDA 签核与交付

#嘉立创EDA AI生态热身赛

## 六步工作流

1. **发现能力**。MCP 优先，确认已连接的 `inspect_project`、`check_board`、`generate_fix_plan`、`explain_rule`、`deliver_bundle`。MCP 不可用时回退到已安装的 CLI。先核实工程、规则与输出路径均在服务根目录内。
2. **检错**。用 `inspect_project` 选板，再用 `check_board(project, rules)`。CLI 用 `inspect <project> --json` 和 `check <project> --rules rules.json --json --compact --max-issues 5`。读取 status、exit_code、coverage.gaps、issues 的 rule_id、severity、confidence、refs 或 designators、nets、xy 和 key。必要时从 locations 获取毫米坐标。
3. **修复建议**。遇到 ERROR/WARN 时用 `generate_fix_plan` 或 `fix-plan --json`，按 blocking 或 blocking_rule_ids 优先处理。用 `explain_rule(rule_id)` 核对语义，引用位号、层、坐标、required_width_mm 或 gap_mm，不推测阈值。单次工具文本估算不超过 1100，低于 1200 tokens。max_issues 增大显示上限，truncated 时用完整 report.json 查余项，不遗漏阻断问题。
4. **改文件边界**。MCP 不改工程。默认不写 .eprj3、.esch2、.epcb2。由用户在嘉立创EDA 按建议修改并保存。自动覆盖须明确授权并先备份。禁止编造未验证的 lceda-pro 修改子命令。仅使用已证实的 `lceda-pro format validate --file <file> --fail-on-problem` 校验格式。
5. **复检闭环**。对相同工程、选板、规则、表格及生产包重新执行 check_board 或 check。未复检不得报 PASS。仅在 exit_code==0、目标规则消失、覆盖完整且状态为 PASS 时报告通过。WARN 单列风险，--strict 时返回 1。gap 标明覆盖不足、待人工确认。
6. **交付**。复检后调用 `deliver_bundle(project, rules, out)` 或 CLI deliver。报告绝对路径、manifest.json 中的 status、exit_code、文件清单和 html.bytes。非零退出的成包结果为诊断版，禁止放行。可用 `gcc -std=c99 -Wall -Wextra -pedantic -Werror -fsyntax-only board_pins.h` 验证头文件。

## 最简调用示例

```json
{"name":"check_board","arguments":{"project":"board","rules":"rules.json","max_issues":5}}
```

```sh
eprj3-signoff fix-plan board --rules rules.json --json
eprj3-signoff deliver board --rules rules.json --out bundle --json
```

## 证据和模型边界

回复只列 status、exit_code、issues、gaps、next_step。1 为检查失败，2/3 展示 error@1 的 message 并核对路径、规则或输入，4 说明覆盖缺口，5 保留诊断并人工排查。禁止把生成成功当作板子通过。缺失限流、电压和容差写待人工确认。

基于 2D 铜皮节点导纳网与一阶热扩散的板级快速近似物理场求解器（非 3D FEM/CFD）。必须实板动态复测。用 explain_rule 查询 STACKUP_UNIT_AMBIGUOUS、VIA_PLATING_UNKNOWN、POWER_PATH_DISCONNECTED、IPC2221_NECK_BOTTLENECK、IR_DROP_EXCEEDED、VIA_CURRENT_OVERLOAD、THERMAL_HOTSPOT_EXCEEDED、RETURN_PATH_SPLIT_CROSSING、KELVIN_SENSE_ERROR、HOT_LOOP_AREA_LARGE 及其他已实现规则。
