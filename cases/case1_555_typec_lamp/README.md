# Case 1 · `case1_555_typec_lamp`

锂电池供电、Type-C 充电的 555 呼吸灯小板，用于演示 eprj3-signoff 从四表对账、双源网表互校、电源安全、接插件/极性/过流、制造几何到电热回流物理场的完整签核链路。**全部工程文件为赛期内从零构造的极简纯文本 Lceda 记录**，不含任何已有项目或私有板卡数据。

- 板框：50 × 35 mm，2 层（TOP / BOTTOM），板厚 1.6 mm，1 oz 铜
- 规模：19 个位号（18 个实装 + `JP2` DNP），1 页原理图，14 个网络，71 个 `PAD_NET`，5 个探针测试点
- 状态：**good 0 ERROR / 0 WARN / exit 0 / coverage complete**；48 条变体全部通过（47 故障 + 1 good 对照 `H06`）

## 1. 目录与复现

```text
cases/case1_555_typec_lamp/
├── good/
│   ├── case1_555_typec_lamp.eprj3
│   ├── SCH_1.esch2
│   ├── PCB_1.epcb2
│   ├── ext/{bom_good,cpl_good}.{csv,xlsx}
│   └── gerber/case1_gerber.zip
├── rules/case1.yaml
└── expected/{good.json,variants.json}
```

```bash
# 全量断言（good 5 条命令 + 48 条确定性物化变体 + 交付六件套 + gcc C99）
python scripts/run_cases.py --case case1 --selfcheck

# 单跑 good（工程根目录）
eprj3-signoff check cases/case1_555_typec_lamp/good \
  --rules cases/case1_555_typec_lamp/rules/case1.yaml \
  --bom cases/case1_555_typec_lamp/good/ext/bom_good.csv \
  --cpl cases/case1_555_typec_lamp/good/ext/cpl_good.csv \
  --gerber cases/case1_555_typec_lamp/good/gerber/case1_gerber.zip \
  --strict --require-coverage --json --compact

# 校验入库 Gerber ZIP 与 .epcb2 重算结果一致
python scripts/gen_gerber.py case1 --check
```

## 2. 器件表

| 位号 | 型号/值 | 封装 | 说明 |
|---|---|---|---|
| U1 | TP4056 | SOP8-EP | 锂电池线性充电（VCC=4、GND=3、BAT=5、PROG 等 9 焊盘） |
| U2 | TLC555 | SOIC8 | 555 定时器 |
| J1 | USB-C 16P | USB_C_16P | A4=VBUS_5V，A1=GND，A5=CC1，B5=CC2 |
| J2 | PH2.0-2P | PH2_0_2P_BAT | 电池端子，1=VBAT，2=GND |
| J3 | XH2.54-2P | XH2_54_2P | 系统电源输出，1=VSYS，2=GND |
| JP1 | 0R | R0603 | VBUS_5V → VSYS 供电选通（实装） |
| JP2 | 0R | R0603 | VBAT → VSYS 供电选通（**DNP**） |
| R1 / R2 | 5.1k | R0603 | USB-C CC1 / CC2 下拉 |
| R3 | 2k | R0603 | 限流/偏置 |
| R4 | 100k | R0603 | 定时/偏置 |
| R5 | 10k | R0603 | 定时网络 |
| R_LED | 1k | R0603 | D1 限流电阻 |
| C1 | 10uF | C0603 | U1 输入电容（紧邻 U1，VCC–GND 环路面积约 3.20 mm²） |
| C2 | 1uF | C0603 | 退耦 |
| C3 / C4 | 10uF | C0603 | 退耦/输出 |
| C_TIM | 10uF | C0603 | 555 定时电容 |
| D1 | LED | LED0603 | 呼吸灯，1=阳极 LED_A，2=阴极 GND |
| TP1–TP5 | Probe | TP1MM | 探针测试点（`Probe pad only`，不进 BOM，仅 TP1–TP4 入规则） |

## 3. 规则摘要（`rules/case1.yaml`）

- **电源**：`VBUS_5V` 5.0 V ±0.25 V / 0.6 A、`VBAT` 3.7 V ±0.2 V / 0.6 A、`VSYS` 5.0 V ±0.25 V / 0.6 A；`JP1: VBUS_5V→VSYS`、`JP2: VBAT→VSYS` 为 0 Ω 供电链路。
- **安全**：`mutex power_select` 要求 `[JP1, JP2]` 恰装 1 个；`forbidden_paths` 禁止 `VBUS_5V→VBAT` 电池反灌；`J2/J3` 为防呆不可反插端子；`D1` 极性按阳极/阴极脚绑定；`R_LED` 过流阈值 20 mA（`supply 5.0 V, Vf 2.0 V`）。
- **制造**：钢网厚度 0.12 mm、最小面积比 0.66；叠层单位 `mil`、2 层、过孔镀铜 0.025 mm；无底层丝印（0 行）。
- **电热/物理场**：`max_drop_v = 0.05`、`ipc2221_delta_t_c = 10`、`neck_min_current_a = 0.1`、`via_ipc_delta_t_c = 10`、`thermal.delta_t_c = 10`、`copper_oz = 1`、网格步长 0.8 mm；声明源 `J1.A4→VBUS_5V`、`J2.1→VBAT`、`JP1.2→VSYS`，负载 `U1.4(VBUS_5V,0.6A)`、`U1.5(VBAT,0.6A)`、`U2.8(VSYS,0.012A)`；热环路 `hl_u1_c1`（U1 输入电容回路，按线性充电输入环路同法核算）`max_area_mm2 = 4`（由实测 good 面积约 3.20 mm² 按 `ceil(1.25×A_good)` 回填）。
- 所有键均在冻结 YAML 白名单内；`reconcile --bom/--cpl` 与 `check --rules` 实测无 `E_RULES_YAML`。

## 4. good 基线实测

| 项 | 实测结果 |
|---|---|
| `reconcile --bom --cpl --strict`（CSV 与 XLSX 各一次） | exit 0，ERROR 0 / WARN 0，18/18 贴装位号匹配 |
| `check --rules --bom --cpl --gerber --strict --require-coverage` | exit 0，`status=PASS`，ERROR 0 / WARN 0，`coverage.complete=true`，`gaps=[]` |
| 四表/网表 | 原理图 19 / PCB 19 位号（实装 18 + DNP `JP2`）；14 网、71 焊盘、5 探针点；CPL 中心/旋转/一脚 TOP 18/18，一脚最大残差 < 0.000001 mm |
| Gerber/Drill LVS | 16/16 过孔匹配；2 层 20 岛、65/65 焊盘锚定，0 短 0 开；铺铜 2/2 |
| 钢网 | 71 个开窗，最差面积比 1.667（阈值 0.66） |
| 压降（2D-FVM） | `VBAT` 18.18 mV @ 0.6 A；`VBUS_5V` 8.75 mV @ 0.6 A；`VSYS` 0.39 mV @ 0.012 A（限值 50 mV） |
| 热扩散 | 总功耗 16.16 mW；最大温升 0.575 °C（平均 0.455 °C，环境 25 °C） |
| 求解收敛 | 全部网络电流守恒，残差 ≤ 1.7e-13；物理场求解约 401 ms |
| `deliver --json` | exit 0，`status=PASS`，`mcu_selection={"ref":"U1","selection":"auto-max-pins","pin_count":9}`，`skipped=[]`，`skipped_pins=[]` |
| 六件套 | `signoff_report.html` 88,830 B（< 1,000,000 B，0 外链）、`power_up_sop.md` 10,649 B、`board_pins.h` 1,829 B、`report.json` 27,736 B、`physics.json` 36,950 B、`manifest.json` 2,955 B |
| `gcc -std=c99 -Wall -Wextra -pedantic -Werror -fsyntax-only` | 独立头文件与 `#include "board_pins.h"` 最小 `main.c` 均 0 警告通过 |
| 运行耗时 | `run_cases.py --case case1` 约 6.5 s（含 48 变体、deliver、gcc；预算 15 s） |

> 物理场为 2D 铜皮节点导纳网 + 一阶热扩散的板级快速近似（非 3D FEM/CFD），阈值与实测仅用于签核筛查，正式上电前仍须按 SOP 实板分级验证。

## 5. 变体索引（48 条 = 47 故障 + 1 对照）

所有变体由 `cases/_lib/casegen.py` 从 `good/` 确定性物化（两次物化 `sha256_tree` 相同），不改写 `cases/`。每组均断言 `stderr_not_contains=["Traceback (most recent call last)"]`。

| ID | 注入场景 | 期望 `must_rules`（`rule_id:级别:置信度`） | exit |
|---|---|---|---:|
| M01 | U1 原理图分部料号冲突 | `MULTI_PART_SPLIT:ERROR:CONFIRMED` | 1 |
| M02 | U2 在 PCB 重复出现 | `DUPLICATE_PCB_COMPONENT:ERROR:CONFIRMED` | 1 |
| M03 | R_LED 两端缺料号 | `MISSING_CCODE:ERROR:CONFIRMED` | 1 |
| M04 | PCB 缺 C4 | `SCH_ONLY_COMPONENT:ERROR:CONFIRMED` | 1 |
| M05 | 原理图缺 R2 | `PCB_ONLY_COMPONENT:ERROR:CONFIRMED` | 1 |
| M06 | R1 料号不一致 | `CCODE_MISMATCH:ERROR:CONFIRMED` | 1 |
| M07 | R1 封装不一致 | `FOOTPRINT_MISMATCH:ERROR:CONFIRMED` | 1 |
| M08 | JP2 两端装配状态不一致 | `DNP_MISMATCH:ERROR:CONFIRMED` | 1 |
| B01 | BOM 缺 C4 | `BOM_MISSING_COMPONENT:ERROR:CONFIRMED` | 1 |
| B02 | BOM 多出 R99 | `BOM_EXTRA_COMPONENT:ERROR:CONFIRMED` | 1 |
| B03 | BOM 重复 R4 | `BOM_DUPLICATE_DESIGNATOR:ERROR:CONFIRMED` | 1 |
| B04 | BOM 混入不装的 JP2 | `BOM_DNP_LEAK:ERROR:CONFIRMED` | 1 |
| B05 | R4 装配列冲突 | `BOM_DNP_CONFLICT:ERROR:CONFIRMED` | 1 |
| B06 | R4 数量错误 | `BOM_QTY_MISMATCH:ERROR:CONFIRMED` | 1 |
| B07 | R4 正反面数量错误 | `BOM_SIDE_QTY_MISMATCH:ERROR:CONFIRMED` | 1 |
| B08 | R1 采购料号不符 | `BOM_CCODE_MISMATCH:ERROR:CONFIRMED` | 1 |
| B09 | R1 采购封装不符 | `BOM_FOOTPRINT_MISMATCH:ERROR:CONFIRMED` | 1 |
| C01 | CPL 缺 U2 | `CPL_MISSING_COMPONENT:ERROR:CONFIRMED` | 1 |
| C02 | CPL 多出 R99 | `CPL_EXTRA_COMPONENT:ERROR:CONFIRMED` | 1 |
| C03 | CPL 重复 R4 | `CPL_DUPLICATE_DESIGNATOR:ERROR:CONFIRMED` | 1 |
| C04 | CPL 混入不装的 JP2 | `CPL_DNP_LEAK:ERROR:CONFIRMED` | 1 |
| C05 | J2 贴装面翻转 | `CPL_LAYER_MISMATCH:ERROR:CONFIRMED` | 1 |
| C06 | R4 中心偏移 0.5 mm | `CPL_POS_DRIFT:ERROR:CONFIRMED` | 1 |
| C07 | U1 旋转 90° | `CPL_ROTATION_DRIFT:ERROR:CONFIRMED` | 1 |
| C08 | U2 一脚偏移 0.3 mm | `CPL_PIN1_DRIFT:ERROR:CONFIRMED` | 1 |
| C09 | 贴装表原点平移 100 mm 并校正 | `CPL_ORIGIN_OFFSET:WARN:INFERRED` | 0 |
| C10 | U1 缺一脚坐标（strict 升级） | `CPL_FRAME_UNRESOLVED:ERROR:INFERRED` | 1 |
| N01 | R5.1 接错定时网 | `NETLIST_SCH_PCB_MISMATCH:ERROR:CONFIRMED` | 1 |
| P01 | 双跳线同时实装 | `POWER_MUTEX_VIOLATION:ERROR:CONFIRMED`, `POWER_SOURCE_COLLISION:ERROR:CONFIRMED`, `POWER_BATTERY_BACKFEED:ERROR:CONFIRMED` | 1 |
| P02 | 双跳线均不装 | `POWER_SELECTION_MISSING:WARN:CONFIRMED`（非 strict 0 / strict 1） | 0 |
| P03 | R3 零欧短接系统电源 | `POWER_RAIL_GND_SHORT:ERROR:CONFIRMED`, `NETLIST_SCH_PCB_MISMATCH:ERROR:CONFIRMED` | 1 |
| P04 | 添加系统电源反馈依赖 | `POWER_DEPENDENCY_CYCLE:ERROR:CONFIRMED` | 1 |
| P05 | JP2 装配标志未知 | `BOM_DNP_UNKNOWN:WARN:INFERRED`, `POWER_ASSEMBLY_UNKNOWN:WARN:INFERRED` | 4 |
| S01 | J3 与 J2 同组且电源地反接 | `CONNECTOR_POWER_GND_SWAP:ERROR:CONFIRMED` | 1 |
| S02 | J3 可反插 | `CONNECTOR_REVERSE_SHORT:ERROR:CONFIRMED` | 1 |
| S03 | J2 与 J3 同组异压 | `CONNECTOR_VOLTAGE_CONFLICT:ERROR:CONFIRMED` | 1 |
| S04 | D1 极性反接 | `POLARITY_REVERSED:ERROR:CONFIRMED` | 1 |
| S05 | 限流电阻降至 10 Ω | `LED_OVERCURRENT:ERROR:CONFIRMED` | 1 |
| G01 | 光绘铜桥短接 VSYS 与 GND | `GERBER_LVS_SHORT:ERROR:CONFIRMED` | 1 |
| G02 | 删除输出线并重生成光绘 | `GERBER_LVS_OPEN:ERROR:CONFIRMED` | 1 |
| G03 | 移除第 1 个钻孔 | `DRILL_VIA_MISMATCH:ERROR:CONFIRMED` | 1 |
| G04 | 顶层只有铺铜声明 | `POUR_RESULT_UNVERIFIED:WARN:INFERRED`（strict→1） | 0 |
| H01 | C1 移远约 16 mm 并延长输入回路 | `HOT_LOOP_AREA_LARGE:WARN:INFERRED` | 0 |
| H02 | VBUS 主干颈缩至 0.10 mm | `IPC2221_NECK_BOTTLENECK:ERROR:CONFIRMED` | 1 |
| H03 | 叠层厚度单位未知 | `STACKUP_UNIT_AMBIGUOUS:WARN:INFERRED` | 0 |
| H04 | 过孔镀铜厚度缺失 | `VIA_PLATING_UNKNOWN:WARN:INFERRED` | 0 |
| H05 | 切断 VSYS 主干 | `POWER_PATH_DISCONNECTED:ERROR:CONFIRMED` | 1 |
| H06 | 严格全覆盖基线对照（good） | 无（`exact_rules=[]`，0 ERROR / 0 WARN） | 0 |

## 6. 规则覆盖

Case 1 变体 `must_rules` 覆盖 **50 个 rule_id**：其中 **49 条**属于 69 条冻结主规则，另 1 条为审计 WARN `BOM_DNP_UNKNOWN`。覆盖清单：

`MULTI_PART_SPLIT`、`DUPLICATE_PCB_COMPONENT`、`MISSING_CCODE`、`SCH_ONLY_COMPONENT`、`PCB_ONLY_COMPONENT`、`CCODE_MISMATCH`、`FOOTPRINT_MISMATCH`、`DNP_MISMATCH`、`BOM_MISSING_COMPONENT`、`BOM_EXTRA_COMPONENT`、`BOM_DUPLICATE_DESIGNATOR`、`BOM_DNP_LEAK`、`BOM_DNP_CONFLICT`、`BOM_QTY_MISMATCH`、`BOM_SIDE_QTY_MISMATCH`、`BOM_CCODE_MISMATCH`、`BOM_FOOTPRINT_MISMATCH`、`CPL_MISSING_COMPONENT`、`CPL_EXTRA_COMPONENT`、`CPL_DUPLICATE_DESIGNATOR`、`CPL_DNP_LEAK`、`CPL_LAYER_MISMATCH`、`CPL_POS_DRIFT`、`CPL_ROTATION_DRIFT`、`CPL_PIN1_DRIFT`、`CPL_ORIGIN_OFFSET`、`CPL_FRAME_UNRESOLVED`、`NETLIST_SCH_PCB_MISMATCH`、`POWER_MUTEX_VIOLATION`、`POWER_SOURCE_COLLISION`、`POWER_BATTERY_BACKFEED`、`POWER_SELECTION_MISSING`、`POWER_RAIL_GND_SHORT`、`POWER_DEPENDENCY_CYCLE`、`POWER_ASSEMBLY_UNKNOWN`、`CONNECTOR_POWER_GND_SWAP`、`CONNECTOR_REVERSE_SHORT`、`CONNECTOR_VOLTAGE_CONFLICT`、`POLARITY_REVERSED`、`LED_OVERCURRENT`、`GERBER_LVS_SHORT`、`GERBER_LVS_OPEN`、`DRILL_VIA_MISMATCH`、`POUR_RESULT_UNVERIFIED`、`HOT_LOOP_AREA_LARGE`、`IPC2221_NECK_BOTTLENECK`、`STACKUP_UNIT_AMBIGUOUS`、`VIA_PLATING_UNKNOWN`、`POWER_PATH_DISCONNECTED`（另 `BOM_DNP_UNKNOWN` 审计 WARN）。

## 7. 生成与一致性说明

- `.eprj3/.esch2/.epcb2` 为极简纯文本 Lceda 行格式（`{header}||{body}|`），单文件均 ≤ 100 KB（PCB 46.6 KB、SCH 32.3 KB）。
- `good/ext/*.xlsx` 由纯标准库 `zipfile` 生成，与 CSV 同内容（数字 `Qty`），`reconcile_xlsx` 断言与 CSV 结果一致。
- `good/gerber/case1_gerber.zip` 由 `scripts/gen_gerber.py` 从 `.epcb2` 确定性合成（GTL/GBL/GTP/GBP/GTO/GBO/GKO/DRL），`--check` 重算 SHA-256 为 `20961942b5db809e9160e48335221b0e8f130764a294340ec708ec0960ccb71a`，与入库 ZIP 一致。
- 阈值回填记录：热环路 `max_area_mm2=4` 来自 good 实测 A_good≈3.20 mm² 的 `ceil(1.25×)`；其余阈值按冻结规格原值，未放宽。
- 本案例不涉及私有工程或私有库；全部位号、料号（`C9100001`–`C9100019`）与网络均为公开合成数据。