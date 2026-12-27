# Case 3 · 四层 MCU 与隔离 RS-485 接口

这块 70 × 50 mm 的合成板用于检查三个问题。禁铜带和物理铣槽各自改变什么？同样承载 3 A 的主干和过孔会在哪里超限？静态联锁检查通过后还有什么需要实测？

**基线保留 1 条 `INTERLOCK_DYNAMIC_UNVERIFIED` 告警。** 普通检查退出 0，严格检查退出 1。18 个变体通过表示检测结果符合预期，故障板仍须修复。工程按电气连接展开焊盘，物料编号、封装几何和生产包均为合成数据。请勿据此采购、投板或接电。

## 复跑

在仓库根目录使用 Python 3.10 或更新版本。将 GCC 放到 PATH 中，或通过 `EPRJ3_GCC` 指定编译器。

```sh
python scripts/gen_gerber.py case3 --check
python scripts/run_cases.py --case case3 --selfcheck --json out/cases/case3.json --md out/cases/case3.md
```

第一条命令从 [PCB](good/PCB_1.epcb2) 重算制造包并比对 SHA-256。第二条命令按 [基线断言](expected/good.json) 分别对账 CSV 和 XLSX，在临时副本执行 [18 个变体](expected/variants.json)，并检查交付目录中的六个文件。默认交付目录为 `out/cases/case3_mcu_iso_4layer/deliver/`。如需核对普通与严格模式的差别，直接看 F3-18 的两步结果。

## 器件与测点

[原理图](good/SCH_1.esch2) 与 [装配表](good/ext/bom_good.csv) 对应 42 个实装位号，另有 8 个单焊盘测点不进 BOM 和 CPL。U6 在底面，其余实装件在顶面。合成采购编号为 C9300001 至 C9300042。

| 位号 | 器件、参数或用途 |
|---|---|
| J1、J3、J2、J4、J6 | 24 V 输入、24 V 输出、RS-485 现场端、带防反键的 SWD 排针、联锁干接点 |
| F1、Q1、R_G1、D_Z1 | 2 A / 63 V 保险丝、P 沟道防反接 MOSFET、100 kΩ 栅极下拉、12 V 钳位 |
| U4、R_PU、D_Z2、R_OUT | 低有效高边开关、100 kΩ 上拉、3.3 V / 500 mW SOD-123 钳位、0 Ω 输出支路 |
| U5、D_BUCK、L1 | LM2596S-5.0、SS54、47 µH |
| C_BIN、C_BHF、C_BOUT、C_OUT_HF | Buck 输入 470 µF 和 100 nF，输出 220 µF 和 100 nF |
| U6、C_LDO_OUT | AMS1117-3.3 和 10 µF 输出电容 |
| PS1、C_PS_IN、C_PS_OUT | B0505S-1WR3 隔离电源和 4.7 µF、10 µF 电容 |
| U2、C_U2A、C_U2B | ADM2483BRWZ，两侧各 100 nF |
| R_TERM、R_FAILUP、R_FAILDOWN | 120 Ω 终端，A 上拉和 B 下拉各 680 Ω |
| U1、C_DEC1 至 C_DEC4 | STM32G431CBT6，48 脚，四颗 100 nF 去耦 |
| Y1、C_X1、C_X2 | 8 MHz 晶振，两颗 15 pF 负载电容 |
| R_LED、D1、SW1 | 1 kΩ 限流、状态灯、低有效按键 |

| 测点 | 网络 | 测点 | 网络 |
|---|---|---|---|
| TP1 | 24V_IN | TP5 | 5V_ISO |
| TP2 | 24V_BUS | TP6 | ISO_GND |
| TP3 | 5V_SYS | TP7 | PWR_EN |
| TP4 | 3V3 | TP8 | GND |

U1 的每个备用脚使用独立单端网络 `NC_U1_<脚号>`，无对端、无走线，便于核对头文件中的 48 个物理脚号。U2 的 10、11、14 脚留空。发送线按器件表连接 U1.31 → U2.6（TxD），接收线连接 U2.3（RxD）→ U1.32。底层字符串 `U3` 用于字形检验，装配表中没有 U3。

## 联锁与上电顺序

[板级规则](rules/case3.yaml) 采用方案 A。R_PU 从上游 24V_BUS 拉高 PWR_EN，D_Z2 的 1 脚接 PWR_EN、2 脚接 GND。偏置不依赖下游 3V3。U4 的 1、2、3、4 脚分别对应 IN、OUT、EN、GND。J6 闭合时把 EN 拉低，U1.17 按输入脚读回。

| J6 状态 | PWR_EN 预期 | U4 预期 | 验证状态 |
|---|---|---|---|
| 闭合 | 低 | 开 | 静态预期，待实测 |
| 断开 | 高 | 关 | 静态预期，待实测 |
| 未知 | 高 | 关 | 失效安全目标，待实测 |

`dynamic_verified: false` 保留动态验证缺口。上表是规则中的目标真值表，实际钳位电压、启动瞬态、触点抖动和关断延迟都需要实板动态复测。自动生成的 SOP 列出 PWR_EN、告警、示波器复测项和 TP1–TP8，当前模板未展开方案 A 说明和真值表，请结合本节核对。

分级标识使用 S0、S1、S2、S3，使 SOP 和工作台各阶段分别对应断电测阻、限流上电、逐级装配与使能、全载复测。测点配置按位号与物理脚号分别填写，补充了 F1.2、U4.2、J3.1 和 J2.1/2。5V_SYS 的 3 A 是合成铜路的求解负载，不代表 LDO 的额定电流或电源限流值。

## 基线检查结果

- 四层叠层按 mil 记录，依次为 1.378 / 3.937 / 0.689 / 51.18 / 0.689 / 3.937 / 1.378，合计约 1.605 mm。L2 为 GND 参考铜，L3 为局部 5V_SYS 铜区。两片实心填充对应两个 Gerber 区域，逻辑槽与 3V3 过孔的避空保留在 L2。
- `ISO_BAND_MAIN` 覆盖 x = 34–39 mm、y = 0–50 mm，四层禁铜。U2、PS1 允许本体跨带，其他网络的过孔仍受检查。GKO 有外框、2.5 × 24 mm 隔离槽和 0.8 × 8 mm 逻辑槽，四个直径 3.2 mm 的安装孔单独写入 NPTH 钻孔文件。
- GND 与 ISO_GND 的同层净距为 7.00 mm，下限 4 mm。绕隔离槽的最短路径含 4 个坐标点，长度 26.034 mm，下限 12 mm。按焊盘实际边缘起算，比中心线估值 26.9 mm 短。F3-03 只删隔离槽，爬电降至 7.00 mm，净距不变。
- CSV 和 XLSX 严格对账均为 0 ERROR、0 WARN，核对 42 个 1 脚位置。反向 LVS 锚定 163 个有网焊盘，0 开路、0 短路，6 个过孔与钻孔记录相符，20 条底层镜像文字全部通过。
- 非严格检查覆盖完整，0 ERROR、1 WARN、退出 0。严格模式仍为 0 ERROR、1 WARN、退出 1。交付状态为 WARN，单文件 HTML 约 118.4 KB，自动选择 U1，头文件和引用它的最小 C 程序均通过严格 C99 编译。固定 `SOURCE_DATE_EPOCH=0` 后，连续两次交付的 6 个 SHA-256 均相同。

| 电源网 | 源 → 负载 | 电流 | 主干线宽 | 最大压降 | 5% 限值 |
|---|---|---:|---:|---:|---:|
| 24V_BUS | TP2.1 → U4.1 | 1.5 A | 1.20 mm | 12.31 mV | 1200 mV |
| 5V_SYS | U5.4 → U6.3 | 3.0 A | 1.80 mm | 34.30 mV | 250 mV |
| 3V3 | U6.2 → U1.24 | 0.25 A | 0.40 mm | 7.24 mV | 165 mV |

三条电源轨均收敛。1 mm 网格下，基线峰值温升约 9.62 °C。5V_SYS 从顶面经四个 0.30/0.60 mm 过孔接到底面 U6，孔间由内层铜区连接，各孔最大段电流约 0.75 A。当前模型的单孔上限约 0.843 A，24V_BUS 在 1.5 A 下所需宽度约 0.525 mm，5V_SYS 在 3 A 下所需宽度约 1.367 mm。判据采用引擎计算值，未用预估值覆盖。

物理模型为基于 2D 铜皮节点导纳网与一阶热扩散的板级快速近似物理场求解器（非 3D FEM/CFD）。求解结果用于回归比较，尚未用实物标定。热图数据在 `physics.json`，绕槽折线在 `report.json` 的制造摘要和 HTML 的 `manufacturing.creepage_paths` 中。回流缝合候选来自问题的 `evidence.stitching_candidates`，不在 `physics.json` 中。

## 变体索引与规则覆盖

按复跑器的必检规则口径，本例覆盖 15/69 条冻结规则。所有变体都保留同一个联锁动态告警。检查时带上制造包，让爬电检查能读取实际槽孔，避免无关的缺槽错误掩盖联锁覆盖缺口。表中列出主要断言，伴随缺陷与数值见 [变体清单](expected/variants.json)。

| ID | 变化与预期证据 | 必检规则或结果 | 退出码 |
|---|---|---|---:|
| F3-01 | (36.5, 42) mm 增加 3V3 过孔并重算钻孔 | `ISO_BAND_INTRUSION`，无缺孔 | 1 |
| F3-02 | U2 本体下 (36.5, 26) mm 增加 3V3 过孔 | `ISO_BAND_INTRUSION` | 1 |
| F3-03 | 只删 SLOT_ISO | `CREEPAGE_VIOLATION`，净距仍合格 | 1 |
| F3-04 | 净距要求收紧至 8 mm | `CLEARANCE_VIOLATION` | 1 |
| F3-05 | 24V_BUS 的 20 mm 段缩至 0.45 mm | `IPC2221_NECK_BOTTLENECK`，无压降或热点告警 | 1 |
| F3-06 | 5V_SYS 的 40 mm 折线缩至 0.20 mm，压降 294.07 mV，温升 94.24 °C | `IR_DROP_EXCEEDED`、`IPC2221_NECK_BOTTLENECK`、`THERMAL_HOTSPOT_EXCEEDED` | 1 |
| F3-07 | 允许温升收紧到 0.5 °C | `THERMAL_HOTSPOT_EXCEEDED` | 1 |
| F3-08 | 四个并联孔只留一个，单孔 3 A | `VIA_CURRENT_OVERLOAD` | 1 |
| F3-09 | USART1_TX 在 y = 26 mm 横跨逻辑槽，绕行比约 8.96，返回两对缝合候选 | `RETURN_PATH_SPLIT_CROSSING` | 1 |
| F3-10 | 只删 SLOT_LOGIC，信号仍绕行 | 无跨缝误报，隔离槽仍在 | 0 |
| F3-11 | R_PU 改为 0 Ω，EN 直通 24V_BUS | `INTERLOCK_BYPASSED` | 1 |
| F3-12 | D_Z2 不装并要求覆盖完整 | 0 ERROR，覆盖缺口含“D_Z2 联锁钳位未核实” | 4 |
| F3-13 | R_PU 不装 | `EN_FLOATING`，伴随联锁旁路 | 1 |
| F3-14 | PCB 的 R_PU.1 误接 GND | `EN_DEFAULT_STATE_UNSAFE`，伴随图板、光绘与联锁错误 | 1 |
| F3-15 | GBO 取消镜像，包含 RS485-ISO REV1.0 | `SILK_EXPORT_ORIENTATION_MISMATCH` | 1 |
| F3-16 | U1 贴装角度增加 90° | `CPL_ROTATION_DRIFT` | 1 |
| F3-17 | 删除一枚 5V_SYS 钻孔，保留 PCB 过孔 | `DRILL_VIA_MISMATCH` | 1 |
| F3-18 | 基线普通与严格两次检查 | 均只有 `INTERLOCK_DYNAMIC_UNVERIFIED` | 0 / 1 |

本例按 F3-01 至 F3-18 编号。热环路与 H06 对照见 [Case 1](../case1_555_typec_lamp/README.md)，Kelvin 取样见 [Case 2](../case2_afe_tia_2layer/README.md)。
