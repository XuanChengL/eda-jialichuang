# Case 2 · 双层光电跨阻前端

这块 40 × 30 mm 的合成板用于回归检查。它把光电二极管反偏、跨阻反馈、保护环、分压基准、两级 RC、低端采样和底层丝印放在一个案例里。先跑通基线，再看每个变体能否触发预定缺陷。**12/12 表示检测结果符合预期，不代表带故障的板可以上电。**

工程采用 Lceda 行记录，按电气连接和测量路径构造。为让回归结果容易复核，运放和接插件采用展开的端子坐标，封装外形、采购编号和生产包均为合成数据。请勿直接用于采购、投板或接电。这里没有验证动态稳定性、噪声、漏电流、真实器件库适配或整板 DRC。

## 复跑

在仓库根目录使用 Python 3.10 或更新版本，并确保 GCC 在 PATH 中。也可以通过环境变量 `EPRJ3_GCC` 指定编译器。

```sh
python scripts/gen_gerber.py case2 --check
python scripts/run_cases.py --case case2 --selfcheck --json out/cases/case2.json --md out/cases/case2.md
```

要从 PCB 重新生成合成生产包，运行 `python scripts/gen_gerber.py case2`。上面的 `--check` 仅比较重算和现有 ZIP 的 SHA-256。施工所用 [规则](rules/case2.yaml)、[基线断言](expected/good.json) 和 [变体操作](expected/variants.json) 都可直接查看。复跑器在临时副本中注入缺陷，交付六件套默认写入 `out/cases/case2_afe_tia_2layer/deliver/`。

## 器件与信号路径

BOM 共 22 个位号，21 个实装，JP2 不装。另有 6 个纯探针焊盘，不计入采购数量。合成料号为 C9200001 至 C9200022。

| 位号 | 功能与参数 | 封装或连接 |
|---|---|---|
| J1、J2 | USB-C 6P 和外部 5 V 输入 | 只建模供电，J1 的 CC 脚留空。J2 为 2P |
| J3 | 输出、缓冲基准、模拟地 | XH 2.54 mm 3P，按 1、2、3 脚排列 |
| JP1、JP2 | 0 Ω 互斥选通，默认仅装 JP1 | R0805 |
| C_DEC1、C_DEC2 | 1 µF、100 nF 去耦 | C0603 |
| U1、U2、U3 | 跨阻放大、基准跟随、保护环驱动 | 五端运放模型，1 为输出，2 为负电源，3 为同相端，4 为反相端，5 为正电源 |
| PD1 | 光电二极管，阳极接 IN_N，阴极接 VCC_ANA | PD-2 |
| Rf、Cf | 并联反馈，1 MΩ 和 10 pF | R0603、C0603 |
| R1、R2 | 200 kΩ 和 100 kΩ 分压，标称 1.6667 V | R0603 |
| D1、D2 | IN_N 与 VREF_BUF 之间的反并联钳位 | SOD-323 |
| R5、C3 | 第一级 RC，10 kΩ、100 nF | N_RC1 对 AGND 滤波 |
| R4、C4 | 第二级 RC，10 kΩ、100 nF | ADC_OUT 对 AGND 滤波，R4 底装 |
| R_SH | AGND 与 GND 间的单点采样电阻，0.1 Ω | 0805，目标 ±1%、0.5 W、50 ppm/K |
| TP1–TP6 | 依次为 VCC_ANA、VREF_BUF、TIA_OUT、GND、AGND、GUARD | ADC_OUT 取 J3.1 |

R_SH.1 在 (8, 26) mm，R_SH.2 在 (6, 26) mm。TP5 和 TP4 紧邻对应端子，每对中心间距 1.5 mm，焊盘边缘间距 0.5 mm。U1、U3 的地端位于 y = 18 mm。断电复核时按 SOP 的 S0 测点表核对 R_SH 两端与 TP4、TP5 的对应关系，检查有无绕过采样电阻的并联铜路。J1 的 VBUS 和 J3 三个端子也列入测点。

## 基线实测

| 项目 | 结果 |
|---|---|
| 源文件结构 | `lceda-pro format validate --fail-on-problem` 校验 SCH 与 PCB，均为 0 ERROR、0 WARN |
| CSV 和 XLSX | 两次严格对账均返回 0，21 个实装位号的一脚均可定位 |
| 签核 | `check --strict --require-coverage` 返回 0，PASS，0 ERROR、0 WARN，覆盖完整 |
| Gerber 回查 | 62 个有网焊盘全部定位，0 开路、0 短路，4 个钻孔均匹配 |
| 钢网 | 64 个开口，厚 0.12 mm，最小面积比 1.7647，低于 0.66 的开口为 0 |
| 丝印 | 底层 `PCB REV12`、`J3` 均镜像，验证 2 条，方向错误 0 条 |
| 交付 | 6 个文件，离线 HTML 约 72 kB。U1 自动入选，5 个物理脚。头文件及包含它的最小程序均通过严格 C99 编译 |

模型为基于 2D 铜皮节点导纳网与一阶热扩散的板级快速近似物理场求解器（非 3D FEM/CFD）。两面铜厚各 0.035 mm，介质 1.53 mm，求解步长 0.6 mm。以下数据来自本地 CLI，不能替代实板动态复测。

| 网络 | 最大压降 (mV) |
|---|---:|
| VCC_ANA | 0.137797 |
| VREF_1V65 | 0.0000244 |
| VREF_BUF | 0.000488 |
| AGND | 0.039215 |
| GND | 0.099182 |

五网均低于 50 mV 绝对阈值。热模型只反映所设电流产生的铜损，计算的最大温升约 0.00029 °C。Kelvin 计算比较采样电阻端点电位差与两探针电位差。基线从求解函数返回时读取到误差 **0.002365 mV**，低于 0.3 mV。K01 将 TP5 移到 (21.5, 18) mm，移除原回流铺铜，改用宽 0.15 mm、长 25 mm 的共用回流线，误差升至 **0.812550 mV**。

## 变体与规则覆盖

10 条正例规则，对应全库 69 条冻结规则中的 10 条。表中列的是主断言，完整的伴随报错、证据和数量见 [variants.json](expected/variants.json)。

| ID | 操作 | 主断言 | 退出码 |
|---|---|---|---|
| A01 | PD1 反接 | `POLARITY_REVERSED` | 1 |
| A02 | 保护环与驱动脚改接 GND | `AFE_GUARD_RING_WRONG_NET` | 1 |
| A03 | 两端均将 D1 标为 DNP | `AFE_CLAMP_MISSING` | 1 |
| A04 | 不装 Cf | `AFE_TIA_FEEDBACK_MISSING` | 1 |
| A05 | 不装 C4 | `AFE_RC_STAGE_COUNT`，有效级数降为 1 | 1 |
| P01 | R2 改为 0 Ω | `POWER_VREF_VDDA_SHORT`，伴随 `POWER_RAIL_GND_SHORT` | 1 |
| K01 | TP5 远端取样与窄回流 | `KELVIN_SENSE_ERROR` | 1 |
| G01 | R4.1 底面钢网改为 0.20 × 0.20 mm | `STENCIL_AREA_RATIO_LOW`，面积比 0.4167 | 0，严格模式 1 |
| G02 | 反转 GBO 横坐标 | `SILK_EXPORT_ORIENTATION_MISMATCH`，2 条 | 1 |
| G03 | 复制底层文字并取消镜像，不传 Gerber | `SILK_SOURCE_MIRROR_SUSPECT` | 0 |
| G04 | 移除 GBO | 验证数 0，方向未知，无误报 | 0 |
| H01 | 完整输入，严格对照 | 丝印验证 2 条，钢网异常 0，覆盖完整 | 0 |

## 规格适配与边界

- 按 Kelvin 测点表把 TP4 分配给 GND，TP5 分配给 AGND。测试点使用局部脚号。基准分压与缓冲通过 `converters` 声明依赖，并指定 R1.2 为分压测点。`bias_mode` 归入 `afe.photodiode`，极性表显式列出阳极和阴极脚。
- 规格的 RC 表称第二级电阻为 R6，钢网变体却指定底面的 R4。这里统一采用 R4，第二级末端 N_RC2 与 ADC_OUT 合并为同一网。保留 VCC_ANA 和 AGND 的两个过孔，另加两个信号过孔连接底装 R4 的两端，共 4 个 0.30/0.60 mm 过孔。
- 两块地铜均用重叠线填充，源记录包含 POUR、POURED 及对应铜线，光绘采用描线，区域计数为 0。GBO 为合成单线字形，方向判定只比较引擎字库能识别的字符。
- K01 实测置信度为 `INFERRED`，严重度为 `ERROR`。正常 Kelvin 值不会单独进入当前引擎的 HTML，钢网及丝印的完整检查数字见 `report.json` 的 `summary.manufacturing`。SOP 列出 R_SH、J1 和 J3 的测点，单点接地复核说明见上文。案例没有修改签核引擎或放宽判据。
