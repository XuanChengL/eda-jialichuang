# Case 4 · `case4_malformed_inputs`

异常与畸形输入夹具集：验证工程索引、受限 YAML、外部 BOM/CPL 表格、Gerber/Drill ZIP 与 CLI 参数错误路径全部以确定性退出码（2/3/4）返回，不出现 Traceback、不出现 exit 5。全部夹具由 `fixtures/` 极简文本 + `manifest.json` 的 `ops` 临时物化，不写回 `cases/`。

## 结构与复跑

```text
cases/case4_malformed_inputs/
├── README.md
├── manifest.json          # 58 条：id / group / ops / argv 或 cmd[] / expect
└── fixtures/
    ├── tiny.eprj3         # 极简单页工程索引（Main 板，2 个器件）
    ├── tiny.esch2         # 原理图
    ├── tiny.epcb2         # PCB（2 层）
    ├── bom.csv / cpl.csv  # 正常 BOM/CPL 基线（各 2 器件）
    └── rules.yaml         # 合法空规则集（schema_version: 1）
```

```bash
# 物化并运行全部 58 条（只读 fixtures，临时目录运行）
python scripts/run_cases.py --case case4

# 查看 Case 4 驱动实现
python scripts/run_cases.py --help
```

实测（2026-12-27）：`run_cases.py --case case4` → **58/58 PASS**，约 2.5–6.4 s；A12 的 `--board Main`、A14 UTF-8 BOM + 中文空格路径、C07 普通/严格模式、D04 三种 GTL、E07 错误 JSON 形态、E08 只读输出目录均按 manifest 断言通过；**0 处 exit 5、0 处 Traceback**。

## 分组统计

| 组 | 条数 | 覆盖内容 |
|---|---:|---|
| A 工程/索引 | 14 | 空目录、双索引、坏/空索引、缺文档、空文件/截断/坏记录/缺 id、坏 DNP、双 PCB 选板、路径错误、中文空格路径与 UTF-8 BOM / UTF-16 编码 |
| B YAML 解析/语义 | 18 | tab、重复键、未知字段、空/缺 schema_version、旧字段写法、不存在位号/网络、枚举越界、量程与阈值缺失、空规则全覆盖 exit 4 |
| C 表脏数据 | 13 | BOM 缺列/坏数量/xlsx 公式/截断 zip/路径穿越/解压超限/GB18030 回退；CPL 缺列/缺单位/单位冲突/坏层面/坏旋转角/重复位号 |
| D Gerber/Drill ZIP | 5 | 非 ZIP、ZIP 路径穿越、声明 200 MB 解压炸弹、空铜层/无图元/缺 M02、Excellon 缺单位 |
| E CLI/输出 | 8 | 未知子命令/参数、`deliver --out` 工程内/普通文件/缺 `--out`、`--max-issues abc`、错误 JSON 统一结构、只读目录 `E_OUTPUT` |

## 条目索引（58 条）

| ID | 构造/场景 | 期望（`exit / error_code / 规则 / E-W`） |
|---|---|---|
| A01 | 空工程目录 | exit 2 / E_USAGE |
| A02 | 两个工程索引 | exit 2 / E_USAGE |
| A03 | 索引根为数组 | exit 3 / E_PARSE |
| A04 | 索引 JSON 截断 | exit 3 / E_PARSE |
| A05 | 只有索引，缺少原理图页和 PCB | exit 3 / E_PARSE |
| A06 | 空 PCB 源文件 | exit 3 / E_PARSE |
| A07 | 第 7 行记录头截断 | exit 3 / E_PARSE |
| A08 | 第 9 行记录体是数组 | exit 3 / E_PARSE |
| A09 | 第 1 行记录先于 DOCHEAD | exit 3 / E_PARSE |
| A10 | 第 7 行 COMPONENT 缺 id | exit 3 / E_PARSE |
| A11 | R1 的 DNP 是 maybe | exit 3 / E_PARSE |
| A12 | 双 PCB 未选板、显式 Main、小写 aux | (1) exit 2 / E_USAGE；(2) exit 0 / E0 W0；(3) exit 2 / E_USAGE |
| A13 | 路径不存在，或指定了非索引文件 | (1) exit 2 / E_USAGE；(2) exit 2 / E_USAGE |
| A14 | 中文空格路径与 UTF-8 BOM、UTF-16 对照 | (1) exit 0 / E0 W0；(2) exit 3 / E_ENCODING；(3) exit 3 / E_PARSE |
| B01 | Tab 缩进 | exit 3 / E_PARSE |
| B02 | 同层两次定义 sources | exit 3 / E_PARSE |
| B03 | 未知顶层字段 severity | exit 3 / E_PARSE |
| B04 | 空 YAML 文件 | exit 3 / E_PARSE |
| B05 | 未声明 schema_version | exit 3 / E_PARSE |
| B06 | links 多出 from_pin | exit 3 / E_PARSE |
| B07 | testpoints 多出 expected_v | exit 3 / E_PARSE |
| B08 | interlocks 多出 clamp_voltage_v | exit 3 / E_PARSE |
| B09 | 测点引用不存在的 U9.1 | exit 3 / E_PARSE |
| B10 | 引用不存在的网络 NOPE | exit 3 / E_PARSE |
| B11 | 互斥组实装下限高于上限 | exit 3 / E_PARSE |
| B12 | 禁通模式为 weird | exit 3 / E_PARSE |
| B13 | 使能有效电平为 middle | exit 3 / E_PARSE |
| B14 | 隔离带两侧都含 VCC | exit 3 / E_PARSE |
| B15 | 求解网格步长 2 mm | exit 3 / E_PARSE |
| B16 | Kelvin 取样缺少误差阈值 | exit 3 / E_PARSE |
| B17 | 热环路缺少 max_area_mm2 | exit 3 / E_PARSE |
| B18 | 合法空规则集要求完整覆盖 | exit 4 / E0 W0 |
| C01 | 采购表缺 Designator | exit 3 / E_PARSE |
| C02 | 采购表第 2 行 Qty 为 abc | exit 3 / E_PARSE |
| C03 | XLSX 采购表 B2 为公式 | exit 3 / E_PARSE |
| C04 | 截断 XLSX 的 ZIP 尾记录 | exit 3 / E_PARSE |
| C05 | XLSX 含越界成员 ../x | exit 3 / E_PARSE |
| C06 | XLSX 声明解压体积超限 | exit 3 / E_PARSE |
| C07 | GB18030 采购表，普通与严格模式 | (1) exit 0 / BOM_ENCODING_FALLBACK:WARN / E0 W1；(2) exit 1 / BOM_ENCODING_FALLBACK:ERROR / E1 W0 |
| C08 | 坐标表缺 Rotation | exit 3 / E_PARSE |
| C09 | 坐标无单位且命令未指定 | exit 3 / E_PARSE |
| C10 | 表头 mm 与声明的 mil 冲突 | exit 3 / E_PARSE |
| C11 | 第 2 行层面为 Bogus | exit 3 / E_PARSE |
| C12 | 第 2 行旋转角为 N/A | exit 3 / E_PARSE |
| C13 | 重复 R1 的贴装行 | exit 1 / CPL_DUPLICATE_DESIGNATOR:ERROR / E1 W0 |
| D01 | 非 ZIP 数据使用 .zip 后缀 | exit 3 / E_PARSE |
| D02 | 生产包含越界成员 ../evil.gbr | exit 3 / E_PARSE |
| D03 | 单层声明解压体积 200 MiB | exit 3 / E_PARSE |
| D04 | 净铜为空、无图元、仅有坐标格式三种 GTL | (1) exit 1 / GERBER_LVS_OPEN:ERROR / E2 W0；(2) exit 3 / E_PARSE；(3) exit 3 / E_PARSE |
| D05 | Excellon 未声明 METRIC 或 INCH | exit 3 / E_PARSE |
| E01 | 未知子命令 | (1) exit 2 / E_USAGE；(2) exit 2 |
| E02 | 未知参数 | exit 2 / E_USAGE |
| E03 | 输出目录在输入工程内 | exit 2 / E_OUTPUT |
| E04 | 输出目标已是普通文件 | exit 2 / E_OUTPUT |
| E05 | deliver 缺少 --out | exit 2 / E_USAGE |
| E06 | --max-issues 不是整数 | exit 2 / E_USAGE |
| E07 | 错误 JSON 形态抽查及全组统一断言 | exit 2 / E_USAGE |
| E08 | 只读目录不允许创建交付子目录 | exit 2 / E_OUTPUT |

> 多命令条目（`cmd[]`）按子断言顺序列出；E07/E08 为统一错误 JSON 与只读目录断言。

## 与规格的差异与说明

- **A14 UTF-16 源**：`inspect` 捕获 `UnicodeDecodeError`，返回 exit 3 / `E_ENCODING`（本单对 `src/eprj3_signoff/cli.py` 的最小健壮性修复：仅捕获非 UTF-8 源文件，不改规则语义）；`check` 在解码阶段返回 exit 3 / `E_PARSE`，无 Traceback。两项均按实测冻结在 manifest。
- **D04 空铜层**：`fat.zip`（GTL 仅含 `%FSLA…` + 焊盘坐标但无图元）走 `GERBER_LVS_OPEN`（exit 1，2 opens、0 anchored pads）；`empty.zip` 与 `header.zip` 因缺有效图元/缺 `M02` 返回 exit 3 / `E_PARSE`（规格允许 D04 族按实现报错，未放宽引擎）。
- **E01 / E07**：CLI 参数错误（含未知子命令 `--json`）与解析错误在 `--json` 下统一输出向后兼容错误包 `{"schema":"eprj3-signoff/error@1","ok":false,"status":"ERROR","code":...,"message":...,"error":{"code":...,"message":...}}`（保留原有顶层字段与退出码，同时满足 `ok:false` 与 `error.code` 嵌套断言，并由 `run_cases.py` 对 A–E 全部 `--json` 错误条目统一校验）；非 `--json` 模式仍输出人类可读 stderr。

## 关键文件

- 夹具物化：`cases/_lib/malformed.py`（`apply` 等 ZIP/XLSX 畸形样本生成，安全地只生成头部与声明体积，不实际解压 200 MB）
- 驱动：`scripts/run_cases.py`（Case 4 分段、`cmd[]`、只读目录 `E_OUTPUT`、退出码与 Traceback 断言）
- 新增单测：`tests/test_case4.py`（manifest 58 条 ID 互不重复且分组数正确 + `inspect` 非 UTF-8 返回 `E_ENCODING`）
- 本次实测同时补齐 `cases/_lib/malformed.py` 与 `scripts/run_cases.py` 的 Case 4 支持；`src/eprj3_signoff/cli.py` 增加 `UnicodeDecodeError → E_ENCODING` 映射以及 `--json` 错误包向后兼容补齐（`ok: false`、`error.code` 与未知子命令 `E_USAGE`）。

