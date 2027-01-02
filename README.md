# 安板签核（eprj3-signoff）

#嘉立创EDA AI生态热身赛

**安板签核**：面向嘉立创EDA专业版 `.eprj3` 文件夹工程的离线防烧板签核与交付工作台（命令行工具 `eprj3-signoff`）。打样前可用它核对原理图、PCB、采购表和贴装坐标表，检查引脚网络与供电选通冲突。参赛赛道为 **工具生态赛道**。

> 已实现 M1–M4 全链路：只读工程解析与四表对账、双源网表互校、防烧板电路规则与三值安全联锁、Gerber/Excellon 实铜反向 LVS 与绕槽爬电、板级 2D 近似电热与回流求解、`fix-plan` 与六件套交付（离线 HTML/SOP/C99 引脚头）、纯标准库 stdio MCP/Skill 接入、四个公开案例 + 兼容基准一键复跑（覆盖 69/69 冻结规则）与 GitHub Actions 四矩阵 CI。详见 [目标验收表](docs/目标验收表.md)。

## 要解决的问题

原生 DRC 主要检查间距、连通性等几何规则。下面这些问题它通常不报，却会在打样或上电时暴露：

- 原理图、PCB、BOM、CPL 之间不一致：DNP 混入贴片表、多子部件 IC 被拆成多颗、C 编号或封装错配；
- 电路语义错误：互斥的 0 Ω 跳线同时装上造成双电源并联，同封装接插件电源脚序相反，二极管或光电二极管极性接反，LDO 使能脚悬空；
- 制造细节：电源窄线载流不足、隔离带被铜皮或过孔侵入、背面丝印镜像反读；
- 设计到实板的衔接：缺少手焊定位图、分级上电验收表和 MCU 引脚头文件。

## 功能进度

| 模块 | 内容 |
|---|---|
| M1-A 已实现 | 只读统计原理图、PCB 和拼板源文件，核对原理图和 PCB 的放置实例 |
| M1-B 已实现 | 四表逐位号对账，核对采购数量、坐标、层面、角度和一脚 |
| M2-A1 已实现 | 从原理图几何关系独立恢复引脚网络，与 PCB 焊盘逐脚互校 |
| M2-A2 已实现 | 受限 YAML / JSON、零欧识别、互斥和禁通检查、分级依赖与测点映射 |
| M2-A3 已实现 | 全板同封装接插件脚序与 180° 反插扫描、极性/光电偏置、LED 过流、EN 悬空/默认态、AFE 保护环/钳位/TIA/RC 与 Kleene 三值安全联锁 |
| M2-B1 已实现 | Gerber 与 Excellon 实铜反向 LVS、过孔互校、隔离带、绕槽爬电、钢网与底层丝印检查 |
| M2-B2 已实现 | 2D 有限体积 IR-Drop/热点温升与跨分割回流（非 3D FEM/CFD） |
| M3 已实现 | `fix-plan`、离线手焊定位 HTML、分级上电 SOP、MCU 引脚 C99 头文件、六件套交付、纯标准库 MCP 服务和 Agent Skill |
| M4 已完成 | 四个公开案例（48+12+18 变体 + 58 条畸形输入夹具）与 compat 兼容基准、10/10 源工程通过 `lceda-pro 4.1.128 format validate` 零错误零警告、`scripts/run_cases.py --case all` 覆盖 69/69 规则 PASS、GitHub Actions 四矩阵全绿；正式多厂商实测 0 家（待接通外部模型接口） |

## 安装

需要 Python 3.10 及以上，不依赖第三方包。

```bash
git clone https://github.com/XuanChengL/eda-jialichuang.git eprj3-signoff
cd eprj3-signoff
python -m pip install -e .
```

## 使用

```bash
# 统计工程里各源文件的记录类型（只读，不修改工程）
eprj3-signoff inspect <工程目录或 .eprj3 文件>
eprj3-signoff inspect <工程目录> --json

# 按位号核对原理图与 PCB，保留每个子部件的页名和原始坐标
eprj3-signoff reconcile <工程目录或 .eprj3 文件>
eprj3-signoff reconcile tests/fixtures/demo --json --strict

# 按实际文件路径和工作表名替换示例参数。也可仅提供 --bom 或 --cpl
eprj3-signoff reconcile ./board --bom parts.xlsx --bom-sheet BOM --dnp-sheet DNP --cpl picks.xlsx --cpl-sheet PickAndPlace --strict --json

# 已知坐标表使用毫米、原点为 PCB 的 (10, 5) mm，且只需检查贴片器件
eprj3-signoff reconcile ./board --bom parts.csv --cpl picks.tsv --cpl-unit mm --origin-mm 10 5 --cpl-scope smd-only
```

| 退出码 | 含义 |
|---|---|
| 0 | 检查通过（无 ERROR，且未触发严格/覆盖门禁） |
| 1 | 发现 ERROR；`--strict` 下遇到 WARN 也返回 1 |
| 2 | 路径、参数或工程选择错误 |
| 3 | 解析失败（含缺列、单位错误、损坏文件） |
| 4 | `check --require-coverage` 覆盖不足 |
| 5 | 内部异常（`E_INTERNAL`） |

`reconcile` 会升级问题级别，`check` 保留原级别和计数。未安装命令行入口时可设置 `PYTHONPATH=src`，用 `python -m eprj3_signoff` 调用相同入口。

### 网表与供电检查

```bash
eprj3-signoff check ./board --compact --json
eprj3-signoff check ./board --board Main --rules board.yaml --bom parts.csv --cpl picks.csv --cpl-unit mm --max-issues 20 --strict --require-coverage --json
```

`check` 接受 `reconcile` 的全部表格选项。多张 PCB 按文档标题选板，漏选时返回 2 并列出板名。若索引提供原理图所属板，工具只比较所选板的原理图。规则中的 `board` 和 `variant` 是配置标识，选板使用 `--board`。

- PCB 从 `PAD_NET` 外壳 ID 解析器件、脚号与焊盘 ID，核对封装库后计算毫米坐标。空网焊盘彼此独立。原理图按页变换引脚触点，连接端点、T 形接点、明确节点和引脚，普通十字交叉保持分离。同名网络按名称跨页汇总。明确冲突报 `NETLIST_SCH_PCB_MISMATCH`。总线、复用模块、匿名或冲突网络进入 `coverage.gaps`。
- 未给规则时，工具仍检查网表和零欧候选风险。多个实装零欧将不同电压标签汇入同一网络时只报推断告警。此时 `coverage.power_rules=false`，要求完整覆盖会返回 4。未提供的可选 BOM/CPL 单独标为 `false`。
- `--json` 返回 `eprj3-signoff/report@1`。查看 `summary.netlist.matched/connected`、`summary.power.zero_ohm_count`、`coverage.gaps` 和 `coverage.unresolved`。`--compact` 省略三张实体表，`--max-issues N` 只截断问题列表，真实总数和截断标志见 `summary.total_issues`、`summary.truncated`。即使 N 为 0，退出码仍按全部结果计算。
- 返回 1 优先于覆盖不足的 4。参数、解析和内部错误在 `--json` 下分别返回 2、3、5，并在标准输出提供 `eprj3-signoff/error@1`。

#### 板级规则示例

以下为合成示例。请按目标板实际网络、位号和引脚调整，保存为 UTF-8 的 `board.yaml`。也可使用同结构的 JSON。

```yaml
schema_version: 1
board: demo
variant: default
sources:
  - {id: in_a, net: INPUT_A, parallel_allowed: false}
  - {id: in_b, net: INPUT_B, parallel_allowed: false}
links:
  - {ref: R1, from: INPUT_A, to: SYS, role: power_select}
  - {ref: R2, from: INPUT_B, to: SYS, role: power_select}
mutex:
  - {id: select, refs: [R1, R2], min_fitted: 1, max_fitted: 1}
testpoints:
  - {net: SYS, ref: TP1, pin: "1"}
sequence:
  - {id: input, require: [INPUT_A], verify: [INPUT_A]}
  - {id: output, after: [input], fit: [R1], verify: [SYS]}
```

规则要求整数 `schema_version: 1`。YAML 支持两空格缩进、映射和列表、行内集合、单双引号、简单标量、有限数字、布尔值、null 和注释。拒绝 Tab 缩进、多文档、标签、锚点、别名、合并键、重复键和未知顶层字段。引用缺失的位号、网络、引脚、前置阶段或互斥组计数不合法均返回 3。

| 字段 | 判据 |
|---|---|
| `sources`、`rails` | 按 `net` 声明源和电源轨。源需要 `id`，双方均明确允许并联才放行。检查声明电源与常用地网或 `grounding.net/reference_net` 的低阻连通 |
| `converters`、`links` | 转换器用 `ref/input/output` 表示有向依赖。显式低阻链接用 `ref/from/to`，方向用于分级，导通检查按双向处理。未声明的双端电阻要求有效零值，排除磁珠、电感、采样电阻和保险丝 |
| `mutex`、`forbidden_paths` | 校验实装上下限。禁通项填写 `from/to/mode`，支持 `dc_short`、`vref_vdda`、`reverse_feed`、`battery_backfeed`。可达冲突在 `evidence.witness_path` 交替列出网络和位号 |
| `sequence`、`testpoints` | 按 `after` 排序，增量模拟 `fit`，核对 `require`，列出 `verify` 和新可达网络。缺少阶段时按声明的依赖推导。测点优先采用显式指定、双源一致的 TP、纯探针焊盘、接插件，普通焊盘需人工确认 |
| `connectors` | 零配置自动按 `(封装, 电气脚数)` 分组比对同封装电源/地脚序与电压冲突（`CONNECTOR_POWER_GND_SWAP`、`CONNECTOR_VOLTAGE_CONFLICT`），对无防呆排针或声明 `reversible: true` 的接插件按封装局部坐标质心 180° 旋转核验反插短路（`CONNECTOR_REVERSE_SHORT`，兼容单排与双排奇偶/U 形编号）；屏蔽/固定脚不干扰分组，`GND_SENSE`/`VIN_MON`/`3V3_EN` 等受控归类为信号 |
| `polarity`、`led_overcurrent`、`enable_pins` | 按符号 `A/K` 引脚名或显式声明核验二极管/光电二极管反偏极性（`POLARITY_REVERSED`，不猜 1 脚为阴极）；按阻值解析（支持 `1k`/`100R`/`2k2`/`4R7`/`100mR`/`10kΩ`）核验 LED 正向电流并给最小阻值建议（`LED_OVERCURRENT`）；核验使能脚悬空（`EN_FLOATING`）与上电默认态冲突（`EN_DEFAULT_STATE_UNSAFE`） |
| `afe`、`interlocks` | 核验驱动保护环（支持非 GND 驱动电位与实际铜层闭环，`AFE_GUARD_RING_WRONG_NET`）、钳位（`AFE_CLAMP_MISSING`）、TIA 反馈阻容（`AFE_TIA_FEEDBACK_MISSING`）与级联有效 RC 阶数（排除 0 Ω 旁路与 DNP，`AFE_RC_STAGE_COUNT`）；通过无 `eval` 递归下降强 Kleene 三值逻辑与静态拓扑路径核验安全联锁旁路并输出反例（`INTERLOCK_BYPASSED`），并强制提示实板动态示波器复测（`INTERLOCK_DYNAMIC_UNVERIFIED`，不计入静态覆盖缺口） |

`power_sequence` 是供复核的分级计划。依赖环、已确认的供电冲突或关键装配状态不明会阻断推导。电压、容差、限流分别来自 `voltage_v`、`tolerance_v`、`current_limit_a`，缺失时标为“待人工确认”。负载电流 `current_a` 不作为限流值使用。网络分配与静态低阻路径无法证明铜箔导通、实际反向电流和动态时序。请在实板上电前独立核实。

#### 板级电热与回流检查

M2-B2 是基于 2D 铜皮节点导纳网与一阶热扩散的板级快速近似物理场求解器（非 3D FEM/CFD）。用于筛查压降、载流瓶颈、热点和回流风险。负载、镀铜和散热条件需要对照实物核实。

```bash
eprj3-signoff check ./board --rules physics.yaml --physics-out fields.json --compact --json
```

以下为合成配置。按选板实际网络、位号与脚号替换。只需直流检查时可省略 `thermal` 和 `return_path`。

```yaml
schema_version: 1
stackup: {unit: auto}
rails:
  - {net: SYS, voltage_v: 5.0, current_a: 0.4}
power_integrity:
  grid_step_mm: 0.5
  max_nodes_per_net: 6000
  via_plating_mm: 0.025
  max_drop_pct: 5
  sources:
    - {net: SYS, ref: X1, pin: "1"}
  loads:
    - {net: SYS, ref: X2, pin: "1", current_a: 0.4}
thermal: {ambient_c: 25, max_temp_rise_c: 40, max_temp_c: 85, electro_thermal_iterations: 1}
return_path:
  reference_net: REF
  critical_nets: [CLK]
  min_gap_mm: 0.5
  stitching: {enabled: true, via_hole_mm: 0.30, via_diameter_mm: 0.60, clearance_mm: 0.25}
```

- 仅有 `rails` 时沿用供电拓扑检查，`coverage.power_integrity_checked=false`。可单列 `stackup` 检查层厚。按 `zIndex` 排序，排除阻焊膜，核对物理范围、标准板厚和铜厚。单位支持 `mil`、`decimm`（0.1 mm）、`auto` 和 `unknown`。无法裁决时阻断电热求解。未声明镀铜时按 0.025 mm 推断并提示。
- `power_integrity.sources` 的 `voltage_v` 优先于电源轨电压。缺少明确源时尝试使用 `converters` 输出焊盘。缺负载时按该轨 `current_a` 均分到非源焊盘，标为推断。引脚不存在或网络不符返回 3。缺边界条件、超出节点预算、残差或电流守恒不合格时查看 `coverage.gaps`，不能将未求解的网当作通过。
- 取实际 `POURED` 填充，扣除孔和禁布多边形，沿中心线步进保留细线与热焊盘辐条。各网和热场共用网格，按节点上限逐级粗化至 1.25 mm。格内接点、窄颈与铜边界有离散误差。以 20 °C 铜电阻率 1.724×10⁻⁸ Ω·m 为基准，Jacobi-PCG 默认相对容差 1e-5、最多 500 次。压降优先用 `max_drop_v`，否则默认额定电压的 5%。IPC-2221 默认温升 10 K，内外层系数 0.024/0.048，窄颈电流下限 0.1 A。可用 `via_current_limit_a` 设置单孔限值。
- 热场仅叠加供电铜的焦耳热。默认环境 25 °C、双面对流 10 W/(m²·K)、铜和 FR4 面内热导率 385 和 0.30 W/(m·K)。默认单次，可用 2–3 次电热迭代。热点恒为 `INFERRED`，未计器件自发热、外壳和气流分布。缺板框时使用铜几何包围框并标记范围。
- `return_path` 采样参考层实铜，可用 `critical_nets: [{net: CLK, reference_layer: 2, layers: [1]}]` 指定层。输出绕行、面积增量和最多两对候选孔位。无合法位置记 `NO_VALID_STITCHING_SITE`。落孔前复核另一侧参考铜连通性和制造规则。
- 可按需追加以下独立规则。采样检查要求高、低两网均已求解。输入环路按两网最短铜路径和器件内直线闭合，取 XY 投影面积。

```yaml
kelvin_sense:
  - id: monitor
    resistor: R7
    high_net: HI
    low_net: LO
    sense_high: {ref: X3, pin: "1"}
    sense_low: {ref: X3, pin: "2"}
    max_error_mv: 5
    max_error_pct: 2
hot_loops:
  - {id: input, converter: X4, input_cap: C1, vin_net: SYS, gnd_net: REF, vin_pin: "1", switch_pin: "2", gnd_pin: "3", cap_pos_pin: "1", cap_neg_pin: "2", max_area_mm2: 50}
```

常规报告的 `summary.power_integrity` 含叠层、各网、热场与耗时。`--physics-out` 单独写出 `eprj3-signoff/physics@1`。按 `grid.origin_mm + ([ix, iy] + 0.5) × grid.step_mm` 定位格心。`voltage_cells`、`current_density_cells` 按层存储，`delta_t_cells` 为全板数组。每条 `[ix, iy, q]` 的整数 q 分别乘以 0.1 mV、0.001 A/mm² 或 0.01 °C。空层保留空数组。先检查 `solve.converged` 和覆盖缺口，再解读稀疏数据。

#### 接插件与电路安全

不传规则也会扫描实装接插件。`summary.connectors` 列出候选数、可比较的分组、混插配对数和反插检查数。声明 `footprint_group` 可将不同库封装归到同一机械组，`compatible: [J2]` 仅豁免与 J2 的电压冲突。旋转后每个电气脚须在 1 mil 内恰好匹配一个对偶脚。仅凭名称推断的电压冲突或反插风险报 WARN。

以下片段可并入已有的 `schema_version: 1` 规则文件。位号、引脚和网络都需在选中板上存在。

```yaml
connectors:
  - ref: J1
    reversible: true
    pins:
      - {pin: J1.1, net: VIN, role: power, voltage_v: 5}
      - {pin: J1.2, net: GND, role: ground}
enable_pins:
  - {ref: U1, pin: "3", active: high, safe_default: off, internal_pull: none}
interlocks:
  - id: output
    controlled_ref: U1
    enable_pin: "3"
    enable_net: EN
    enable_active: high
    forbid_enable_tie: [VIN]
    required_inputs:
      - {id: door_ok, ref: J2, pins: [1, 2], safe_state: true, fault_state: false}
      - {id: armed, ref: U2, pin: 4, safe_state: high, fault_state: low}
    boolean_expr: "door_ok AND armed"
```

- `summary.circuit_safety` 汇总声明和发现数。LED 串联电阻取自实装器件，电流按声明供电上限和正向压降估算。驱动器件的输入脚不作输出。EN 默认态可取符号或实例引脚的 `Default State`（`high` / `low`）。无法判断的阻值、极性脚和驱动默认态列入 `coverage.gaps`。
- 保护环检查驱动脚、指定层的铜对象和焊盘附近可解析的直线闭环。报告保留铜对象行号、轮廓坐标和受保护焊盘。弧线、复杂覆铜的实际填充连通性及围合率仍需复核。
- 联锁表达式支持括号、`NOT`、`AND`、`OR` 和三值常量，最多 10 个输入、128 个词元。表达式的 TRUE 表示允许开启。可用 `truth_table` 逐行给出所有输入及布尔值 `allow`。工具检查静态路径和所声明的逻辑，不能从 IC 外部接线还原内部逻辑。
- 同板多条联锁合并提示一次实测，测点记录在 `coverage.bench_tests`。仅有动态 WARN 且静态覆盖完整时，默认和 `--require-coverage` 均返回 0，`--strict` 返回 1。

### 对账口径

- 每个 `DOCHEAD` 开启独立文档。仅统计 `SCH_PAGE` 和 `PCB` 的放置实例。空 body 表示删除。实例 `ATTR` 按 `parentId` 关联，非空值优先于 `COMPONENT.attrs` 和 `DEVICE.META.attributes`。SCH 与 PCB 按 UUID 和可解析的封装标题核对。提供 CPL 后另从 PCB 的封装库提取局部焊盘中心。
- 排除库符号类型 17–22（模块、网络标识、端口、图框、非电气符号和短接符），以及缺位号、含 `?` 或以 `#` 开头的标识。无封装且无供应商料号的原理图标注在不进 BOM 或不转 PCB 时排除。JSON 的 `summary.excluded` 按原因统计。两侧都标明 `Assembly=Probe pad only` 且不进 BOM 的位置单列在 `probe_pads`，保留来源，不按 TP 前缀过滤。
- `Add into BOM=no` 或 `DNP=yes` 计为不贴装。仍需转 PCB 的 DNP 器件也核对位号、C 编号和封装。缺省按进 BOM、转 PCB 处理。只对贴装器件缺失有效 C 编号报 WARN。不同的有效 C 编号、封装、BOM 或 DNP 状态报 ERROR。
- 原理图按位号聚合。子部件属性冲突、重复放置同一 PART、同一 Unique ID 拆成多个位号均报 ERROR。同符号同型号同 C 编号的多个位号刚好拼成一套互补 PART 时提示 WARN。`reconcile` 中多个 PCB 共用同一位号空间，重复位号报错，使用时请按单板工程核对。
- JSON 的 `sch` 和 `pcb` 按位号列出实例，`issues` 包含规则、级别、详情和来源。`nets` 统计有效 NET 配置记录，`pad_nets` 统计有效焊盘网络映射，`standalone_pads` 只统计板图独立 PAD。三项均排除库模板。

### 生产包与隔离带检查

```bash
eprj3-signoff check ./board --gerber ./fab.zip --strict --compact --json
eprj3-signoff check ./board --gerber ./fab --rules board.yaml --compact --json
```

`--gerber` 接受生产目录或 ZIP。请使用与 PCB 同一原点、方向和版本的完整单板导出。ZIP 只在内存中读取，限制为 2048 个成员，单项 24 MiB，合计 64 MiB。缺路径返回 2，损坏包、无效绘图指令或钻孔记录返回 3。文档层、钻孔图、文本与 JSON 均不参与实铜重建。

以下为合成规则，可合并进已有的版本 1 配置。距离、厚度和坐标均用 mm。示例阈值仅用于演示，实际限值由设计者按产品要求声明。

```yaml
schema_version: 1
manufacturing:
  stencil_thickness_mm: 0.12
  stencil_min_area_ratio: 0.66
isolation_bands:
  - id: barrier
    polygon: [[8, 0], [12, 0], [12, 20], [8, 20]]
    layers: [TOP, BOTTOM]
    exempt_refs: []
    domain_a_nets: [LOGIC_GND]
    domain_b_nets: [FIELD_GND]
    min_clearance_mm: 3
    min_creepage_mm: 5
    slots:
      - polygon: [[9, 6], [10, 6], [10, 14], [9, 14]]
```

- 矩形可用 `x_min/x_max/y_min/y_max` 或对应的 `_mm` 字段代替 `polygon`。层可写数字 ID、PCB 层名或 `L1_TOP` 等叠层标签。也支持 `domain_a/domain_b` 中的 `anchor_net`。仅声明隔离带时检查侵入，成对指定域网络后计算同层铜边界距离。器件本体跨带声明不豁免下方铜，`exempt_refs` 仅豁免指定位号的焊盘侵入。
- `summary.manufacturing` 包含 `drill`、`lvs`、`pours`、`isolation_bands`、`stencil` 和 `silkscreen`。查看 `clearance_segment_mm` 和 `creepage_path_mm` 可复核最近点及绕槽折线。覆盖项 `gerber_lvs` 表示是否核对有网焊盘，`creepage_checked`、`stencil_checked`、`silkscreen_checked` 分别统计可测隔离带、开窗和方向判定数。
- 实铜连通采用候选空间索引、轮廓奇偶填充、胶囊与多边形接触测试、金属化孔跨层合并。按 PCB 有网焊盘中心定位，再结合原理图逐脚对账。重复钻孔按毫米坐标和孔径保留三位小数去重，过孔匹配容差 0.05 mm。缺少铜层可能导致开路，只有部分辅助层的输入不能证明整板通过。
- 光绘支持常用 RS-274X 导出、圆光圈绘线、区域、暗清极性和宏图元 1/4/5/20/21。圆弧按弦离散，清铜对圆边采用多边形近似。未建模盲埋孔层跨、钻偏和电镀公差。铺铜按实际填充与辐条检查，填充项数与光绘区域数一致仅说明数量吻合。
- 沿面距离采用二维槽边可见性图，考虑板框内轮廓、机械槽线、非金属化开孔及声明槽。禁布区不改变板面。结果用于同层筛查，复杂板边、跨面通路及认证要求仍需工程复核。
- 钢网检查独立闪孔和区域开窗，面积比为面积除以周长与厚度的乘积。默认厚度 0.12 mm 时告警标为推断。无底层光绘时仅提示混合镜像标志。有光绘时对局部笔画和非对称字模做双向 Chamfer 比较，对称、聚类失败或分数接近的文字计入 `unknown`，需从底视图人工确认。

### 外部表格与核验边界

`reconcile` 外部对账要求工程中只有一张 PCB。工具先做 SCH ↔ PCB 对账，再用 PCB 位号和装配状态核对 BOM、CPL，并检查 BOM 标明的 DNP 是否混入 CPL。省略两份外表时保留 M1-A 输出。提供外表时 JSON 增加 `schema`、`status`、`coverage`，问题附带来源单元格、证据和置信度。

- CSV、TSV 自动识别逗号、制表符或分号。支持 UTF-8、带 BOM 的 UTF-16。自动降级 GB18030 会提示 WARN，可用 `--encoding gb18030` 显式声明。第一条非空、非注释行应为表头。
- XLSX 按名称选择可见主表（如 `BOM`、`PickAndPlace`），无法确定时请指定工作表。只有 `--dnp-sheet` 指定的不装配表会额外读入。工具不合并手焊等辅助表，不执行公式，关键字段含公式或错误值时要求先复核并导出静态值。旧版 `.xls` 请另存为 XLSX。
- BOM 必须有位号列。可写 `R01-R04`、`R1~R4`、`R1–R4`、`R1—R4` 或用逗号、分号分组。单行最多 2000 个，反序区间提示 WARN。实装数量按展开数核对，DNP 数量应为 0。若提供顶底面分列，按 PCB 层面核对。只比较可识别的 C 编号与封装（忽略大小写与前后空白），`Supplier` 表示供应商名称。装配列 `Assembly=no` 和 `DNP=yes` 均表示不装配，未知值提示 WARN。
- CPL 必需列为 `Designator, Mid X, Mid Y, Layer, Rotation` 或对应别名。可另给 `Ref X/Y` 和 `Pad X/Y`。长度单位从表头、值后缀或 `--cpl-unit mm|mil|inch` 读取，缺失或冲突时拒绝签核。默认 `all-fitted` 包括通孔器件。`smd-only` 按 PCB 编号焊盘判断，排除含多层焊盘（层 12）的器件，无法判断时提示 WARN。

### CPL 坐标与一脚

PCB 中心 `C` 和封装局部 1 号焊盘 `(x,y)` 均按 mil 读取，Y 向上。顶面按 `0.0254 × [C + R(θ)(x,y)]` 换为毫米，底面先将局部 y 取反再旋转。旋转角取 PCB 器件角，逆时针为正，按环形角差比较。缺少一脚坐标或无法确定单个 1 号焊盘时报告 `CPL_FRAME_UNRESOLVED`，不猜测 A1 或镜像约定。

`--origin-mm X Y` 表示从 PCB 毫米坐标减去该原点。未指定时，若至少有两个不同位置且严格多数（≥60%，至少 2 颗）匹配中心落在同一非零平移容差内，则汇总为一条 `CPL_ORIGIN_OFFSET` WARN，并在平移后继续检查参考点、一脚及叠加的单颗真漂移。默认中心及参考点容差 `--pos-tol-mm 0.05`、一脚容差 `--pin1-tol-mm 0.05`（均为欧氏距离）、角度容差 `--angle-tol-deg 0.5`。这些是审计阈值，实际工艺公差请向贴片厂确认。使用 `--json` 时，参数或解析错误（退出码 `2`/`3`）和内部异常（退出码 `5`）也会在标准输出返回 `eprj3-signoff/error@1` 结构化 JSON。

在 JSON 的 `summary.cpl.pin1.TOP` 和 `BOTTOM` 中查看两面核验数量、通过数量与最大残差。对缺失的外表或字段，请结合 `coverage` 判断实际核验范围。

## M3 交付与 Agent 接入

在仓库根目录可用合成工程试跑。工程外的输出目录可复用，已有同名交付文件会被替换，其他文件保留。

```bash
eprj3-signoff fix-plan tests/fixtures/demo --json --max-items 10
eprj3-signoff deliver tests/fixtures/demo --out bundle --json --compact
gcc -std=c99 -Wall -Wextra -pedantic -Werror -fsyntax-only bundle/board_pins.h
eprj3-signoff mcp --root .
```

- `fix-plan` 沿用 check 的选板、规则、表格和生产包选项。只读输出修复建议，默认即使有 ERROR 也返回 0。加 `--fail-on-issues` 后 ERROR 返回 1，配合 `--strict` 时非 PASS 也返回 1。建议须修改后复检。
- `deliver` 可加 `--rules rules.json --gerber production.zip --title "签核复核" --mcu U1`。自动选择非 DNP 的多引脚 IC，也可显式指定位号。头文件只表示封装物理引脚，未推断 GPIO 功能。无候选时生成空壳并记 NO_MCU。引脚网络冲突时跳过该脚并标记覆盖缺口。
- 双击 `signoff_report.html` 查看总览、压降/电位/电流密度/温升、制造叠图、双面手焊定位和上电阶段。大板铜轮廓使用浏览器内置 DecompressionStream 解压，不支持时显示包围框并提示。焊接进度保存在本机浏览器，存储不可用时只保留本次进度。另有 `power_up_sop.md`、`board_pins.h`、`report.json`、`physics.json` 和 `manifest.json`。完整报告保留全部问题，清单记录其余五件的 SHA-256，命令 JSON 包含六件哈希。需要复现哈希时设置相同的 SOURCE_DATE_EPOCH 秒数以固定时间并省去运行耗时值。
- 退出 1 或要求覆盖时退出 4 仍生成诊断包，禁止据此放行。退出 2/3 时没有新交付。先核实 S0，缺失规格须人工确认，动态项须实板复测。
- 在 MCP 客户端选择 stdio，命令填 `eprj3-signoff`，参数为 `["mcp","--root","<工程和输出的共同父目录>"]`。默认换行 JSON，兼容 Content-Length。所有路径限制在根目录内。按 [Agent Skill](skills/eprj3-signoff/SKILL.md) 依次使用 inspect_project、check_board、generate_fix_plan、explain_rule，人工修改并复检后用 deliver_bundle 生成交付。除 inspect_project 和 explain_rule 外需提供规则文件。工具文本的保守估算上限为 1100，`check_board` 明细按阻断项优先排列，遇到 truncated 请查完整报告。可通过 `python evals/compat/runner.py --self-test` 做离线 MCP 闭环自检（不计入厂商成绩）；正式多厂商实测仍待接通外部模型接口。

## 规则清单与多厂商实测

- 全部 **69 条**冻结 `rule_id`（另有 3 条审计 WARN）的级别、默认置信度、简述与来源模块见 [docs/RULES.md](docs/RULES.md)；`scripts/check_readme.py` 会核对文档、源码与守门常量三者一致。
- 多厂商 Agent 兼容实测（统一协议：最多 3 次工具调用、`< 3200` tokens、`temperature=0`）的原始记录、失败与 `NOT_RUN` 原因见 [多厂商实测汇总](evals/compat/SUMMARY.md)。当前基准（`cases/compat_bench/`）、固定提示词、离线评测器 [`evals/compat/evaluate.py`](evals/compat/evaluate.py) 与离线 MCP 自检运行器 [`evals/compat/runner.py`](evals/compat/runner.py) 均已入库，**正式厂商实测 0 家（待接通外部模型接口）**，不会用未跑数据或本地自检冒充真实厂商记录。

## 测试

```bash
python -m unittest discover -s tests -v
```

测试案例见 [cases/README.md](cases/README.md)：`case1_555_typec_lamp`、`case2_afe_tia_2layer`、`case3_mcu_iso_4layer`、`case4_malformed_inputs` 与 `compat_bench`，均可用 `python scripts/run_cases.py --case all` 只读复跑。

## 目录

```text
src/eprj3_signoff/   源码（含 MCP Server 与离线工作台模板）
skills/              Agent Skill：eprj3-signoff
scripts/             run_cases.py 一键复跑、gen_gerber.py 生成校验、check_readme.py 合规守门
cases/               端到端公开案例与 _lib 变体物化/断言库
evals/compat/        多厂商兼容实测协议与汇总
docs/                目标验收表、规则权威表与设计文档
```

## 许可

[MIT](LICENSE)
