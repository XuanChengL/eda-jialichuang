# 冻结规则权威表（69 条 ERROR/WARN 规则 + 3 条审计 WARN）

本表是 eprj3-signoff 的规则权威清单，与 scripts/check_readme.py 中的
FROZEN_RULE_IDS（69 条）及 AUDIT_WARN_IDS（3 条）严格一致。
若引擎新增或改名规则，必须同步更新本表、scripts/check_readme.py 常量与规格版本号。

- **默认置信度**：CONFIRMED 表示由输入数据直接确认；INFERRED 表示依赖默认值/推断假设。
- **默认级别**：ERROR 使 check/reconcile 退出码为 1；WARN 在 --strict 下同样升为退出码 1。
- reconcile 系列 issue 当前不输出 confidence 字段，表中以“—”标注。
- 本表之外仍有若干非冻结诊断/缺口字符串（如解析错误码、覆盖缺口说明、修复建议映射），
  它们不属于冻结规则集合，不计入本表。

## 1. M1-A 对账规则（reconcile，8 条）

| rule_id | 级别 | 默认置信度 | 简述 | 来源模块 |
|---|---|---|---|---|
| `MULTI_PART_SPLIT` | ERROR（互补子部件拆分场景 WARN；strict 升 ERROR） | — | 原理图位号被拆成多个不完整放置实例 | `src/eprj3_signoff/reconcile.py` |
| `DUPLICATE_PCB_COMPONENT` | ERROR | — | PCB 中同一位号出现多个器件实例 | `src/eprj3_signoff/reconcile.py` |
| `MISSING_CCODE` | WARN（strict 升 ERROR） | — | 器件缺少供应商编号（C 码） | `src/eprj3_signoff/reconcile.py` |
| `SCH_ONLY_COMPONENT` | ERROR | — | 器件只存在于原理图、PCB 中缺失 | `src/eprj3_signoff/reconcile.py` |
| `PCB_ONLY_COMPONENT` | ERROR | — | 器件只存在于 PCB、原理图中缺失 | `src/eprj3_signoff/reconcile.py` |
| `CCODE_MISMATCH` | ERROR | — | 原理图与 PCB 的供应商编号不一致 | `src/eprj3_signoff/reconcile.py` |
| `FOOTPRINT_MISMATCH` | ERROR | — | 原理图与 PCB 的封装不一致 | `src/eprj3_signoff/reconcile.py` |
| `DNP_MISMATCH` | ERROR | — | 原理图与 PCB 的不贴装标志不一致 | `src/eprj3_signoff/reconcile.py` |

## 2. M1-B BOM / CPL 对账规则（19 条）

| rule_id | 级别 | 默认置信度 | 简述 | 来源模块 |
|---|---|---|---|---|
| `BOM_QTY_MISMATCH` | ERROR | CONFIRMED | BOM 数量与工程器件数不一致 | `src/eprj3_signoff/tables/compare.py` |
| `BOM_SIDE_QTY_MISMATCH` | ERROR | CONFIRMED | BOM 顶/底层数量与工程不一致 | `src/eprj3_signoff/tables/compare.py` |
| `BOM_DNP_CONFLICT` | ERROR | CONFIRMED | BOM 不贴装标记与工程冲突 | `src/eprj3_signoff/tables/compare.py` |
| `BOM_CCODE_MISMATCH` | ERROR | CONFIRMED | BOM 供应商编号与工程不一致 | `src/eprj3_signoff/tables/compare.py` |
| `BOM_FOOTPRINT_MISMATCH` | ERROR | CONFIRMED | BOM 封装与工程不一致 | `src/eprj3_signoff/tables/compare.py` |
| `BOM_DUPLICATE_DESIGNATOR` | ERROR | CONFIRMED | BOM 中位号重复 | `src/eprj3_signoff/tables/compare.py` |
| `BOM_EXTRA_COMPONENT` | ERROR | CONFIRMED | BOM 多出工程中不存在的器件 | `src/eprj3_signoff/tables/compare.py` |
| `BOM_DNP_LEAK` | ERROR | CONFIRMED | 不贴装器件出现在应贴装清单中 | `src/eprj3_signoff/tables/compare.py` |
| `BOM_MISSING_COMPONENT` | ERROR | CONFIRMED | BOM 缺少工程中的器件 | `src/eprj3_signoff/tables/compare.py` |
| `CPL_FRAME_UNRESOLVED` | WARN | INFERRED | CPL 坐标参考系无法确定 | `src/eprj3_signoff/tables/compare.py` |
| `CPL_ORIGIN_OFFSET` | WARN | INFERRED | CPL 原点偏移与工程不一致 | `src/eprj3_signoff/tables/compare.py` |
| `CPL_DUPLICATE_DESIGNATOR` | ERROR | CONFIRMED | CPL 中位号重复 | `src/eprj3_signoff/tables/compare.py` |
| `CPL_MISSING_COMPONENT` | ERROR | CONFIRMED | CPL 缺少工程中的器件 | `src/eprj3_signoff/tables/compare.py` |
| `CPL_EXTRA_COMPONENT` | ERROR | CONFIRMED | CPL 多出工程中不存在的器件 | `src/eprj3_signoff/tables/compare.py` |
| `CPL_DNP_LEAK` | ERROR | CONFIRMED | 不贴装器件出现在贴片坐标清单中 | `src/eprj3_signoff/tables/compare.py` |
| `CPL_LAYER_MISMATCH` | ERROR | CONFIRMED | CPL 层面与工程不一致 | `src/eprj3_signoff/tables/compare.py` |
| `CPL_ROTATION_DRIFT` | ERROR | CONFIRMED | CPL 旋转角度与工程不一致 | `src/eprj3_signoff/tables/compare.py` |
| `CPL_POS_DRIFT` | ERROR | CONFIRMED | CPL 元件位置偏移超差 | `src/eprj3_signoff/tables/compare.py` |
| `CPL_PIN1_DRIFT` | ERROR | CONFIRMED | CPL 一脚位置偏移超差 | `src/eprj3_signoff/tables/compare.py` |

## 3. 审计 WARN（3 条，通过 Notice 机制发射）

| rule_id | 级别 | 默认置信度 | 简述 | 来源模块 |
|---|---|---|---|---|
| `BOM_ENCODING_FALLBACK` | WARN | INFERRED | 表格编码非 UTF-8，已回退解码 | `src/eprj3_signoff/tables/delimited.py` |
| `BOM_RANGE_REVERSED` | WARN | INFERRED | 表格范围写法反向，已按规范解读 | `src/eprj3_signoff/tables/common.py` |
| `BOM_DNP_UNKNOWN` | WARN | INFERRED | 表格不贴装标志取值无法识别 | `src/eprj3_signoff/tables/bom.py` |

## 4. M2-A 网表 / 电源 / 连接器 / 电路安全规则（22 条）

| rule_id | 级别 | 默认置信度 | 简述 | 来源模块 |
|---|---|---|---|---|
| `NETLIST_SCH_PCB_MISMATCH` | ERROR | CONFIRMED | 原理图与 PCB 网表不一致 | `src/eprj3_signoff/netlist/compare.py` |
| `POWER_MUTEX_VIOLATION` | ERROR | CONFIRMED | 互斥电源轨同时有效 | `src/eprj3_signoff/rules/power.py` |
| `POWER_SELECTION_MISSING` | WARN | CONFIRMED | 电源选择阶段缺少必要配置/输入 | `src/eprj3_signoff/rules/power.py` |
| `POWER_SOURCE_COLLISION` | ERROR（允许并联但电压不一致或无 sources 推断场景 WARN） | CONFIRMED（推断场景 INFERRED） | 多电源同时向同一网络供电冲突 | `src/eprj3_signoff/rules/power.py` |
| `POWER_RAIL_GND_SHORT` | ERROR | CONFIRMED | 电源轨与地短路 | `src/eprj3_signoff/rules/power.py` |
| `POWER_VREF_VDDA_SHORT` | ERROR | CONFIRMED | 参考电压与模拟电源短路 | `src/eprj3_signoff/rules/power.py` |
| `POWER_BATTERY_BACKFEED` | ERROR | CONFIRMED | 电池路径存在倒灌风险 | `src/eprj3_signoff/rules/power.py` |
| `POWER_DEPENDENCY_CYCLE` | ERROR | CONFIRMED | 供电分级依赖存在环 | `src/eprj3_signoff/rules/power_sequence.py` |
| `POWER_ASSEMBLY_UNKNOWN` | WARN | INFERRED | 器件装配状态未知，无法确认电源路径 | `src/eprj3_signoff/rules/power_sequence.py` |
| `CONNECTOR_POWER_GND_SWAP` | ERROR（显式声明或交叉同封装组） | CONFIRMED（推断场景 INFERRED） | 连接器电源/地脚位交换 | `src/eprj3_signoff/rules/connectors.py` |
| `CONNECTOR_REVERSE_SHORT` | ERROR（声明可反插） | CONFIRMED（自动推断场景 INFERRED） | 连接器反插时电源对地短路 | `src/eprj3_signoff/rules/connectors.py` |
| `CONNECTOR_VOLTAGE_CONFLICT` | ERROR（双方声明电压） | CONFIRMED（推断场景 INFERRED） | 连接器对接电压冲突 | `src/eprj3_signoff/rules/connectors.py` |
| `POLARITY_REVERSED` | ERROR | CONFIRMED | 二极管/极性器件反接 | `src/eprj3_signoff/rules/circuit_safety.py` |
| `LED_OVERCURRENT` | ERROR | CONFIRMED | 发光二极管工作电流超限 | `src/eprj3_signoff/rules/circuit_safety.py` |
| `EN_FLOATING` | ERROR（内部上下拉未知时 WARN） | CONFIRMED（未知场景 INFERRED） | 使能脚无已知驱动或偏置 | `src/eprj3_signoff/rules/circuit_safety.py` |
| `EN_DEFAULT_STATE_UNSAFE` | ERROR | CONFIRMED | 使能脚默认态与安全默认态矛盾 | `src/eprj3_signoff/rules/circuit_safety.py` |
| `AFE_GUARD_RING_WRONG_NET` | ERROR | CONFIRMED | 模拟前端保护环网络错误 | `src/eprj3_signoff/rules/circuit_safety.py` |
| `AFE_CLAMP_MISSING` | ERROR | CONFIRMED | 模拟前端缺少钳位保护 | `src/eprj3_signoff/rules/circuit_safety.py` |
| `AFE_TIA_FEEDBACK_MISSING` | ERROR | CONFIRMED | 跨阻放大器缺少反馈元件 | `src/eprj3_signoff/rules/circuit_safety.py` |
| `AFE_RC_STAGE_COUNT` | ERROR | CONFIRMED | 模拟前端 RC 级数与要求不符 | `src/eprj3_signoff/rules/circuit_safety.py` |
| `INTERLOCK_BYPASSED` | ERROR | CONFIRMED | 安全联锁被旁路 | `src/eprj3_signoff/rules/circuit_safety.py` |
| `INTERLOCK_DYNAMIC_UNVERIFIED` | WARN | INFERRED | 联锁已声明但缺少动态验证证据（恒报审计提醒） | `src/eprj3_signoff/rules/circuit_safety.py` |

## 5. M2-B1 制造 / 光绘 / 钻孔 / 丝印规则（10 条）

| rule_id | 级别 | 默认置信度 | 简述 | 来源模块 |
|---|---|---|---|---|
| `GERBER_LVS_SHORT` | ERROR | CONFIRMED | 光绘铜层出现网表外短路 | `src/eprj3_signoff/manufacturing/lvs.py` |
| `GERBER_LVS_OPEN` | ERROR | CONFIRMED | 光绘铜层出现断路/开路 | `src/eprj3_signoff/manufacturing/lvs.py` |
| `DRILL_VIA_MISMATCH` | ERROR | CONFIRMED | 过孔与金属化钻孔不匹配 | `src/eprj3_signoff/manufacturing/drill.py` |
| `ISO_BAND_INTRUSION` | ERROR | CONFIRMED | 隔离带被铜/槽/孔侵入 | `src/eprj3_signoff/manufacturing/creepage.py` |
| `CLEARANCE_VIOLATION` | ERROR | CONFIRMED | 同层铜间距低于最小间隙 | `src/eprj3_signoff/manufacturing/creepage.py` |
| `CREEPAGE_VIOLATION` | ERROR | CONFIRMED | 跨隔离带爬电距离不足 | `src/eprj3_signoff/manufacturing/creepage.py` |
| `POUR_RESULT_UNVERIFIED` | WARN | INFERRED | 铺铜缺少可核实的实际填充结果 | `src/eprj3_signoff/manufacturing/source.py` |
| `STENCIL_AREA_RATIO_LOW` | WARN | CONFIRMED（未声明钢网厚度时 INFERRED） | 钢网开窗面积比低于阈值 | `src/eprj3_signoff/manufacturing/stencil_silk.py` |
| `SILK_SOURCE_MIRROR_SUSPECT` | WARN | INFERRED | 底层丝印文字混用镜像标志且无底层丝印光绘 | `src/eprj3_signoff/manufacturing/stencil_silk.py` |
| `SILK_EXPORT_ORIENTATION_MISMATCH` | ERROR | CONFIRMED | 底层丝印导出方向与源文件矛盾 | `src/eprj3_signoff/manufacturing/stencil_silk.py` |

## 6. M2-B2 物理 / 压降 / 热 / 回流 / 热回路规则（10 条）

| rule_id | 级别 | 默认置信度 | 简述 | 来源模块 |
|---|---|---|---|---|
| `STACKUP_UNIT_AMBIGUOUS` | WARN | INFERRED | 叠层厚度单位存在歧义 | `src/eprj3_signoff/physics/__init__.py` |
| `VIA_PLATING_UNKNOWN` | WARN | INFERRED | 过孔镀铜厚度未知 | `src/eprj3_signoff/physics/__init__.py` |
| `POWER_PATH_DISCONNECTED` | ERROR | CONFIRMED | 电源路径在物理铜连接上断开 | `src/eprj3_signoff/physics/ir_drop.py` |
| `IPC2221_NECK_BOTTLENECK` | ERROR | CONFIRMED（图含推断边时 INFERRED） | 走线颈缩不满足 IPC-2221 电流能力 | `src/eprj3_signoff/physics/ir_drop.py` |
| `IR_DROP_EXCEEDED` | ERROR | CONFIRMED（图含推断边时 INFERRED） | 直流压降超过预算 | `src/eprj3_signoff/physics/ir_drop.py` |
| `VIA_CURRENT_OVERLOAD` | ERROR | CONFIRMED（未声明孔铜厚度时 INFERRED） | 过孔载流超过能力 | `src/eprj3_signoff/physics/ir_drop.py` |
| `THERMAL_HOTSPOT_EXCEEDED` | ERROR | INFERRED | 热仿真热点温升超过限值 | `src/eprj3_signoff/physics/thermal.py` |
| `RETURN_PATH_SPLIT_CROSSING` | ERROR | CONFIRMED | 回流路径跨越分割/缝隙 | `src/eprj3_signoff/physics/return_path.py` |
| `KELVIN_SENSE_ERROR` | ERROR（求解图含推断边时 WARN） | INFERRED | 开尔文采样点/路径压差误差超限 | `src/eprj3_signoff/physics/si_pi.py` |
| `HOT_LOOP_AREA_LARGE` | WARN | INFERRED | 高频热回路面积偏大 | `src/eprj3_signoff/physics/si_pi.py` |

## 7. 汇总

- 冻结 ERROR/WARN 规则：69 条（M1-A 8 + M1-B 19 + M2-A 22 + M2-B1 10 + M2-B2 10）。
- 审计 WARN：3 条。
- 合计 72 条，与 `scripts/check_readme.py` 的常量集合完全一致。