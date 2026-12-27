# 测试案例

赛事要求至少 3 个可运行测试案例。全部案例工程均在赛期内从零构造（极简纯文本 `.eprj3 / .esch2 / .epcb2` + 规则 + 外部表格 + 确定性合成 Gerber），不使用任何已有项目的原工程，也不含私有板卡信息。

## 案例一览

| 编号 | 目录 | 内容 | 状态（2026-12-27） |
|---|---|---|---|
| 1 | [`case1_555_typec_lamp/`](case1_555_typec_lamp/README.md) | 锂电池供电、Type-C 充电的 555 呼吸灯板（2 层，50×35 mm，19 个位号）。good 0 ERROR / 0 WARN / exit 0；48 条变体覆盖四表对账、网表、电源、接插件、极性与制造物理；覆盖 49/69 冻结规则（+审计 WARN `BOM_DNP_UNKNOWN`） | 完成（`3cf9263`） |
| 2 | [`case2_afe_tia_2layer/`](case2_afe_tia_2layer/README.md) | 2 层光电跨阻前端（40×30 mm，22 个位号）。保护环、钳位、TIA 反馈、两级 RC、Kelvin 取样、丝印与钢网。基线 0 ERROR / 0 WARN，12 个变体覆盖 10/69 条规则 | 本地复跑通过 |
| 3 | [`case3_mcu_iso_4layer/`](case3_mcu_iso_4layer/README.md) | 4 层 MCU 与隔离 RS-485 接口（70×50 mm，42 个实装位号）。隔离带、绕槽爬电、丝印、电源完整性、回流与联锁。基线 0 ERROR / 1 WARN，18 个变体覆盖 15/69 条规则 | 本地复跑通过，联锁动态待实测 |
| 4 | [`case4_malformed_inputs/`](case4_malformed_inputs/README.md) | 异常与畸形输入夹具（58 条）：缺文件、坏 YAML/CSV、损坏记录、参数异常，统一 `exit 2/3/4`，0 处 exit 5 / 0 处 Traceback；`run_cases --case case4` 58/58 PASS | 完成 |
| — | [`compat_bench/`](compat_bench/README.md) | 多厂商兼容基准：30×20 mm 四层、2 电源域，`good/` 与 `faulted/` 恰好差两处缺陷（`POWER_PATH_DISCONNECTED` + `IPC2221_NECK_BOTTLENECK`），canonical `add_trace`/`resize_trace` 后复检 PASS；good 0/0、faulted 2/2、deliver 70.9 KB、gcc PASS | 完成 |

## 目录约定

每个案例遵循统一布局：

```text
cases/<case>/
├── README.md               # 板卡简介、器件表、规则与变体说明、实测记录
├── good/                   # 基线工程（入库）
│   ├── <case>.eprj3
│   ├── SCH_1.esch2
│   ├── PCB_1.epcb2
│   ├── ext/{bom_good,cpl_good}.{csv,xlsx}
│   └── gerber/<case>_gerber.zip
├── rules/<case>.yaml       # 板级规则（受限 YAML）
└── expected/
    ├── good.json           # 基线断言（cmd[]）
    └── variants.json       # 变体声明表：id + ops + argv + expect（唯一真源）
```

- `good/` 为直接入库的基线工程；所有故障变体不囤拷贝，由 `cases/_lib/casegen.py` 的 `materialize(case_dir, variant_id, dest)` 在临时目录确定性物化（两次物化 `sha256_tree` 一致，`cases/` 树只读不变）。
- Gerber/Drill 由 `scripts/gen_gerber.py` 从 good 的 `.epcb2` 确定性合成并入库；CI 用 `--check` 重算比对 sha256，防止手工篡改或生成器漂移。
- `expected/good.json` 与 `expected/variants.json` 由 `scripts/run_cases.py` 驱动 `cases/_lib/assertions.py` 断言；`expected/*` 是唯一真源，不提供 `--update-expected`。

## 一键复跑

```bash
# 全量：只读快照 → good → 变体 → compat_bench → Case 4 → 交付与 gcc 检查
python scripts/run_cases.py --case all

# 单案例 / 确定性自检 / 保留临时物化目录
python scripts/run_cases.py --case case1
python scripts/run_cases.py --selfcheck
python scripts/run_cases.py --case case1 --keep --verbose

# 重新生成并校验入库 Gerber ZIP
python scripts/gen_gerber.py --check

# README 与仓库合规守门
python scripts/check_readme.py --all-md
```

`run_cases.py` 输出一份 `eprj3-signoff/cases-summary@1` 汇总（`--json PATH` 可落盘，不含时间戳/主机名）与 Markdown 汇总表，并自动对账 69 条冻结 `rule_id` 的覆盖矩阵（`INTERLOCK_DYNAMIC_UNVERIFIED` 由 Case 3 good 如实承担）。

## `cases/_lib/` 共享库

| 文件 | 职责 |
|---|---|
| `ziputil.py` | 确定性 ZIP：固定 1980-01-01、`create_system=3`、`0o644<<16`、按名排序、`ZIP_DEFLATED` level 9、拒绝绝对路径与 `..` |
| `casegen.py` | 读取 `variants.json` 的 `ops` 并物化变体（属性/器件/焊盘网络/走线/过孔/CSV/YAML/Gerber 补丁与 `regen_gerber`） |
| `gerber_synth.py` | 从 `.epcb2` 几何生成最小 RS-274X Gerber 与 Excellon 钻孔 ZIP |
| `assertions.py` | 断言子集比对器：`exit_code`、`must_rules`/`forbid_rules`/`exact_rules`、计数与覆盖、`evidence_contains`、`stderr_not_contains` 等 |

## 与规则表的关系

69 条冻结 `rule_id` 的权威表在 [docs/RULES.md](../docs/RULES.md)；每个变体的 `must_rules` 并集应与该表一致，由 `run_cases.py` 在每次全量运行时自动核对。案例规则 YAML 只允许使用白名单字段（见施工规格 §1.3.1）。