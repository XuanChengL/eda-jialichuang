# compat_bench · 多厂商低 Token 兼容基准

30 × 20 mm 四层极简双电源域基准板，用于 `evals/compat/` 比较不同厂商模型在固定预算（≤ 3 次工具调用、总 tokens < 3,200、`temperature=0`）下发现、归因并修复电源缺陷的能力。全部文件为赛期内纯文本合成，不含任何私有板卡或第三方工程。

- 板框 / 叠层：30 × 20 mm，4 层 1.6 mm 标准叠层（外 1 oz / 内 0.5 oz，mil 单位；`via_plating_mm: 0.025`）
- 器件（4 个）：`J1`（5V 输入 2P 端子，pin1=V5，pin2=GND）、`J3`（3V3 输入 2P 端子，pin1=V33，pin2=GND）、`U2`（3V3 负载 2P，pin1=V33 0.8 A，pin2=GND）、`U3`（5V 负载 2P，pin1=V5 0.5 A，pin2=GND）
- 网络（3 个）：`V5`、`V33`、`GND`；`V5`/`V33` 只在 TOP 布线，`GND` 绕行板边不跨电源线
- 实测 good：`check --strict --require-coverage` exit 0，ERROR 0 / WARN 0，`coverage.complete=true`；`deliver` 生成 6 件套，`signoff_report.html` 70.9 KB，`board_pins.h` 通过 gcc C99；总耗时约 1.3 s

## 目录

```text
cases/compat_bench/
├── good/       # 完整基准（2 条电源路径 + GND 回流 → check PASS）
├── faulted/    # 注入 F1/F2 两缺陷（与 good 仅差 PCB 两处 LINE）
├── rules/compat.yaml
└── expected/
    ├── good.json              # good 的 check / deliver / gcc 断言
    ├── faulted.json           # 2 条缺陷真值 + 2 条 canonical 修复动作
    └── fix_actions.schema.json  # 模型最终 JSON 输出的结构约束
```

## 两个注入缺陷

| 编号 | 规则 | 注入方式（`.epcb2` TOP LINE） | faulted 实测证据 |
|---|---|---|---|
| F1 | `POWER_PATH_DISCONNECTED` (ERROR/CONFIRMED) | 删除 `V5` 的 `(18,10)→(22,10)`、宽 0.30 mm 桥接线；源侧主干 `(2,10)→(18,10)` 宽 0.50 mm 保留 | `designators=["U3"]`、`nets=["V5"]`、位置主坐标 `[22.0,10.0]`、`min_gap_to_source_mm=4.00`、`load_refs=["U3"]` |
| F2 | `IPC2221_NECK_BOTTLENECK` (ERROR/CONFIRMED) | `V33` 的 `(9,6)→(16,6)` 中间线宽由 0.30 mm 改为 0.16 mm（两侧 `(2,6)→(9,6)`、`(16,6)→(17,6)` 保持 0.30 mm） | `nets=["V33"]`、最窄电流密度单元坐标 `[15.25,6]→[15.75,6]`（主坐标 `[15.5,6]`）、`width_mm=0.160`、`current_a=0.800`、`capacity_a=0.6334`、`required_width_mm=0.2208`、`thickness_mm=0.0350` |

> `good/` 与 `faulted/` 的目录差异由 `scripts/run_cases.py::diff_compat()` 校验：非 PCB/非 ZIP 源文件字节一致，PCB 记录仅少 1 条 `V5` LINE、且 `V33` 中间 LINE 仅 `width` 不同。Gerber ZIP 由 `gerber_synth` 从各自 `.epcb2` 重新合成。

## 修复动作（评测器侧白名单）

1. `add_trace`：`net=V5, layer=1, points=[[18,10],[22,10]], width_mm>=0.30`（接回 `U3.1`）
2. `resize_trace`：`net=V33, layer=1, from=[9,6], to=[16,6], width_mm>=0.2208`（建议 0.25/0.30）

施加两条 canonical 动作后复检：exit 0、`PASS`、0 ERROR / 0 WARN、两目标规则均消失。

## 复跑

```bash
# good→PASS；faulted→恰检出 2 条；应用 canonical 修复后复检 exit 0
python scripts/run_cases.py --case compat

# 单跑 faulted
eprj3-signoff check cases/compat_bench/faulted --rules cases/compat_bench/rules/compat.yaml --json --compact
```

## 说明

- `expected/faulted.json` 中的位置与 `designators` 按当前引擎实际输出冻结：`IPC2221_NECK_BOTTLENECK` 位置取最窄网格边中点 `[15.5,6]`（±0.5 mm 容差），该规则当前不带 `designators`；与早期纸面估算的 `[12.5,6]`/`U2` 不同，以实测为准。
- `expected/` 仅评测器读取，不放进模型可读工作区；模型只读 `faulted/`、`rules/compat.yaml` 与 Skill 文件。
- 多厂商实测尚未执行（`evals/compat/SUMMARY.md` 如实记录 0 家正式 attempt）。