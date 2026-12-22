# eprj3-signoff

#嘉立创EDA AI生态热身赛

面向嘉立创EDA专业版 `.eprj3` 文件夹工程的签核工具。它检查原生 DRC 覆盖不到、但打样后会导致返工甚至烧板的问题，并生成手焊和上电调试要用的文件。参赛赛道：**工具生态赛道**。

> 当前已实现工程只读解析和原理图与 PCB 器件对账。外部 BOM、CPL 对账仍待实现。功能按 [目标验收表](docs/目标验收表.md) 逐项推进。

## 要解决的问题

原生 DRC 主要检查间距、连通性等几何规则。下面这些问题它通常不报，却会在打样或上电时暴露：

- 原理图、PCB、BOM、CPL 之间不一致：DNP 混入贴片表、多子部件 IC 被拆成多颗、C 编号或封装错配；
- 电路语义错误：互斥的 0 Ω 跳线同时装上造成双电源并联，同封装接插件电源脚序相反，二极管或光电二极管极性接反，LDO 使能脚悬空；
- 制造细节：电源窄线载流不足、隔离带被铜皮或过孔侵入、背面丝印镜像反读；
- 设计到实板的衔接：缺少手焊定位图、分级上电验收表和 MCU 引脚头文件。

## 计划功能

| 模块 | 内容 |
|---|---|
| 解析 | 只读读取 `.eprj3` 工程的原理图、PCB 和拼板源文件 |
| 对账 | 原理图、PCB、BOM、CPL 四表逐位号对账 |
| 规则 | 用 YAML 声明防烧板规则，输出位号、坐标和修改建议 |
| 几何 | IPC-2221 线宽载流筛查、隔离带侵入、背面丝印方向 |
| 交付 | 离线手焊定位 HTML、分级上电验收表、MCU 引脚 C99 头文件 |
| 接入 | 命令行、MCP 服务和 Agent Skill，供各家 Agent 调用并闭环修复 |

## 安装

需要 Python 3.10 及以上，不依赖第三方包。

```bash
git clone <仓库地址>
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
```

退出码为 `0` 表示无 ERROR，`1` 表示发现 ERROR，`2` 表示路径或索引选择错误，`3` 表示读取或解析失败。`--strict` 将 WARN 升级为 ERROR。未安装命令行入口时可设置 `PYTHONPATH=src`，用 `python -m eprj3_signoff` 调用相同入口。

### 对账口径

- 每个 `DOCHEAD` 开启独立文档。仅统计 `SCH_PAGE` 和 `PCB` 的放置实例。空 body 表示删除。实例 `ATTR` 按 `parentId` 关联，非空值优先于 `COMPONENT.attrs` 和 `DEVICE.META.attributes`。封装按 UUID 和可解析的封装标题核对，不校验焊盘几何。
- 排除库符号类型 17–22（模块、网络标识、端口、图框、非电气符号和短接符），以及缺位号、含 `?` 或以 `#` 开头的标识。无封装且无供应商料号的原理图标注在不进 BOM 或不转 PCB 时排除。JSON 的 `summary.excluded` 按原因统计。两侧都标明 `Assembly=Probe pad only` 且不进 BOM 的位置单列在 `probe_pads`，保留来源，不按 TP 前缀过滤。
- `Add into BOM=no` 或 `DNP=yes` 计为不贴装。仍需转 PCB 的 DNP 器件也核对位号、C 编号和封装。缺省按进 BOM、转 PCB 处理。只对贴装器件缺失有效 C 编号报 WARN。不同的有效 C 编号、封装、BOM 或 DNP 状态报 ERROR。
- 原理图按位号聚合。子部件属性冲突、重复放置同一 PART、同一 Unique ID 拆成多个位号均报 ERROR。同符号同型号同 C 编号的多个位号刚好拼成一套互补 PART 时提示 WARN。多个 PCB 共用同一位号空间，重复位号报错，使用时请按单板工程核对。
- JSON 的 `sch` 和 `pcb` 按位号列出实例，`issues` 包含规则、级别、详情和来源。`nets` 统计有效 NET 配置记录，`pad_nets` 统计有效焊盘网络映射，`standalone_pads` 只统计板图独立 PAD。三项均排除库模板。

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
