# eprj3-signoff

#嘉立创EDA AI生态热身赛

面向嘉立创EDA专业版 `.eprj3` 文件夹工程的离线签核工具。打样前可用它检查原理图、PCB、采购表和贴装坐标表之间的差异。参赛赛道为 **工具生态赛道**。

> 已实现 M1-A 工程只读解析与 SCH ↔ PCB 对账、M1-B 外部 BOM/CPL 对账与顶底面一脚核验。M2 的电路和制造规则、M3 的交付与 Agent 接入仍在计划中。详见 [目标验收表](docs/目标验收表.md)。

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
| M2 计划中 | YAML 防烧板规则、隔离带侵入、背面丝印方向、基于 IPC-2221 的一维载流-温升-压降快速筛查（非 FEM/CFD） |
| M3 计划中 | 离线手焊定位 HTML、分级上电验收表、MCU 引脚 C99 头文件、MCP 服务和 Agent Skill |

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

退出码 `0` 表示无 ERROR，`1` 表示发现 ERROR，`2` 表示路径、参数或工程选择错误，`3` 表示解析失败（含缺列、单位错误、损坏文件），`5` 表示内部异常（`E_INTERNAL`）。`--strict` 将 WARN 升级为 ERROR。未安装命令行入口时可设置 `PYTHONPATH=src`，用 `python -m eprj3_signoff` 调用相同入口。

### 对账口径

- 每个 `DOCHEAD` 开启独立文档。仅统计 `SCH_PAGE` 和 `PCB` 的放置实例。空 body 表示删除。实例 `ATTR` 按 `parentId` 关联，非空值优先于 `COMPONENT.attrs` 和 `DEVICE.META.attributes`。SCH 与 PCB 按 UUID 和可解析的封装标题核对。提供 CPL 后另从 PCB 的封装库提取局部焊盘中心。
- 排除库符号类型 17–22（模块、网络标识、端口、图框、非电气符号和短接符），以及缺位号、含 `?` 或以 `#` 开头的标识。无封装且无供应商料号的原理图标注在不进 BOM 或不转 PCB 时排除。JSON 的 `summary.excluded` 按原因统计。两侧都标明 `Assembly=Probe pad only` 且不进 BOM 的位置单列在 `probe_pads`，保留来源，不按 TP 前缀过滤。
- `Add into BOM=no` 或 `DNP=yes` 计为不贴装。仍需转 PCB 的 DNP 器件也核对位号、C 编号和封装。缺省按进 BOM、转 PCB 处理。只对贴装器件缺失有效 C 编号报 WARN。不同的有效 C 编号、封装、BOM 或 DNP 状态报 ERROR。
- 原理图按位号聚合。子部件属性冲突、重复放置同一 PART、同一 Unique ID 拆成多个位号均报 ERROR。同符号同型号同 C 编号的多个位号刚好拼成一套互补 PART 时提示 WARN。多个 PCB 共用同一位号空间，重复位号报错，使用时请按单板工程核对。
- JSON 的 `sch` 和 `pcb` 按位号列出实例，`issues` 包含规则、级别、详情和来源。`nets` 统计有效 NET 配置记录，`pad_nets` 统计有效焊盘网络映射，`standalone_pads` 只统计板图独立 PAD。三项均排除库模板。

### 外部表格与核验边界

外部对账要求工程中只有一张 PCB。工具先做 SCH ↔ PCB 对账，再用 PCB 位号和装配状态核对 BOM、CPL，并检查 BOM 标明的 DNP 是否混入 CPL。省略两份外表时保留 M1-A 输出。提供外表时 JSON 增加 `schema`、`status`、`coverage`，问题附带来源单元格、证据和置信度。

- CSV、TSV 自动识别逗号、制表符或分号。支持 UTF-8、带 BOM 的 UTF-16。自动降级 GB18030 会提示 WARN，可用 `--encoding gb18030` 显式声明。第一条非空、非注释行应为表头。
- XLSX 按名称选择可见主表（如 `BOM`、`PickAndPlace`），无法确定时请指定工作表。只有 `--dnp-sheet` 指定的不装配表会额外读入。工具不合并手焊等辅助表，不执行公式，关键字段含公式或错误值时要求先复核并导出静态值。旧版 `.xls` 请另存为 XLSX。
- BOM 必须有位号列。可写 `R01-R04`、`R1~R4`、`R1–R4`、`R1—R4` 或用逗号、分号分组。单行最多 2000 个，反序区间提示 WARN。实装数量按展开数核对，DNP 数量应为 0。若提供顶底面分列，按 PCB 层面核对。只比较可识别的 C 编号与封装（忽略大小写与前后空白），`Supplier` 表示供应商名称。装配列 `Assembly=no` 和 `DNP=yes` 均表示不装配，未知值提示 WARN。
- CPL 必需列为 `Designator, Mid X, Mid Y, Layer, Rotation` 或对应别名。可另给 `Ref X/Y` 和 `Pad X/Y`。长度单位从表头、值后缀或 `--cpl-unit mm|mil|inch` 读取，缺失或冲突时拒绝签核。默认 `all-fitted` 包括通孔器件。`smd-only` 按 PCB 编号焊盘判断，排除含多层焊盘（层 12）的器件，无法判断时提示 WARN。

### CPL 坐标与一脚

PCB 中心 `C` 和封装局部 1 号焊盘 `(x,y)` 均按 mil 读取，Y 向上。顶面按 `0.0254 × [C + R(θ)(x,y)]` 换为毫米，底面先将局部 y 取反再旋转。旋转角取 PCB 器件角，逆时针为正，按环形角差比较。缺少一脚坐标或无法确定单个 1 号焊盘时报告 `CPL_FRAME_UNRESOLVED`，不猜测 A1 或镜像约定。

`--origin-mm X Y` 表示从 PCB 毫米坐标减去该原点。未指定时，若至少有两个不同位置且严格多数（≥60%，至少 2 颗）匹配中心落在同一非零平移容差内，则汇总为一条 `CPL_ORIGIN_OFFSET` WARN，并在平移后继续检查参考点、一脚及叠加的单颗真漂移。默认中心及参考点容差 `--pos-tol-mm 0.05`、一脚容差 `--pin1-tol-mm 0.05`（均为欧氏距离）、角度容差 `--angle-tol-deg 0.5`。这些是审计阈值，实际工艺公差请向贴片厂确认。使用 `--json` 时，参数或解析错误（退出码 `2`/`3`）和内部异常（退出码 `5`）也会在标准输出返回 `eprj3-signoff/error@1` 结构化 JSON。

在 JSON 的 `summary.cpl.pin1.TOP` 和 `BOTTOM` 中查看两面核验数量、通过数量与最大残差。对缺失的外表或字段，请结合 `coverage` 判断实际核验范围。

## 测试

```bash
python -m unittest discover -s tests -v
```

测试案例的规划见 [cases/README.md](cases/README.md)。

## 目录

```text
src/eprj3_signoff/   源码
tests/               单元测试与最小样例工程
cases/               端到端测试案例（赛期内新建）
docs/                目标验收表与设计文档
```

## 许可

[MIT](LICENSE)
