# 变更日志（CHANGELOG）

记录 **安板签核**（`eprj3-signoff`，嘉立创 EDA 专业版离线防烧板签核与交付工作台）自赛期立项以来的主要里程碑与可复现验证状态。全部核心功能基于 Python ≥3.10 纯标准库实现，不依赖第三方运行时包。

## v1.0.1（2027-01-02）

- MCP `check_board` 明细改为阻断项（ERROR 或 `blocks_current_pass`）优先，组内保持报告原序，`I<n>` 编号仍对应完整报告中的位置。外部四层板实测中，首屏 4 条明细曾全部是缺 C 编号的 WARN，真正的窄线 ERROR 只出现在 `blocking` 摘要里；修复后 Agent 一次调用即可拿到每个阻断项的坐标与修复方向。CLI `check` 报告顺序不变。
- 新增 `triage` 排序单测，全量单测 308 项。

## v1.0.0（2027-01-02）

首个正式参赛版本：公开仓库中文展示名统一为「安板签核」，`--version` 与包元数据同步为 `1.0.0`；对应 1080p 中文配音演示视频（03:33）与发布帖定稿，四矩阵 CI 全绿。

### M5 前期打磨：10/10 原生格式严格校验、本地 MCP 闭环自检与 CI 全绿
- **10/10 公开源工程严格格式兼容**：补全 `cases/case1_555_typec_lamp` 与 `cases/compat_bench` 6 个 `.esch2`/`.epcb2` 源文件的编辑器必填字段，并将圆焊盘统一为等宽高 `ELLIPSE`，使全部 10/10 公开源工程通过 `lceda-pro 4.1.128 format validate` 与独立格式脚本双重校验（0 ERROR / 0 WARN），80 项故障变体检出率保持 100%。
- **可编辑几何证据与离线 MCP 自检**：增强 `physics/ir_drop.py`、`fix_plan.py` 与 `mcp_server.py`，在保留热点坐标的同时输出整条受限走线原始端点与源侧铜宽/层号，保证单次 MCP 证据严格位于 1,100 估算 token 上限内；新增 `evals/compat/runner.py`（真实 stdio MCP 本地闭环自检 `--self-test` 及可选 `--stdio` 外部适配器，禁止写入 `runs/`）与严格评测回归测试（全量单测增至 307 项）。
- **GitHub Actions 四矩阵 CI 与 Windows 路径兼容**（`cc6e113`、`67c5614`）：部署 Ubuntu / Windows × Python 3.10 / 3.12 自动化测试、全案例复跑与文档合规工作流；修复 Windows 8.3 短路径临时目录别名被误判越界的问题，CI 四矩阵全绿。
- 更新 `docs/盲跑复现记录.md` 与 `docs/目标验收表.md`（v0.8）。

### M4 公开测试案例、兼容基准与合规守门（`a5450bd`、`5053d87`）
- 新增 4 个赛期新建公开测试案例与 1 个多厂商兼容基准（共覆盖全部 69 条冻结 `rule_id` + 3 条审计 WARN）：
  - `cases/case1_555_typec_lamp`：50×35 mm 2 层板，good 对账/检查 0 ERROR / 0 WARN，48/48 故障注入变体通过，离线 HTML 88.8 KB，`gcc -std=c99` 零警告。
  - `cases/case2_afe_tia_2layer`：40×30 mm 2 层高阻前端板，good 0 ERROR / 0 WARN，12/12 变体通过，离线 HTML 72.0 KB，`gcc -std=c99` 零警告。
  - `cases/case3_mcu_iso_4layer`：70×50 mm 4 层工业隔离板，good 0 ERROR / 1 WARN（如实保留 `INTERLOCK_DYNAMIC_UNVERIFIED`），18/18 变体通过，离线 HTML 118.4 KB，`gcc -std=c99` 零警告。
  - `cases/case4_malformed_inputs`：58 条畸形/异常输入回归夹具（A14 / B18 / C13 / D5 / E8），0 处 `exit 5`、0 处 `Traceback`。
  - `cases/compat_bench`：30×20 mm 4 层双电源域兼容基准（`good/` 0 缺陷，`faulted/` 恰含 `POWER_PATH_DISCONNECTED` 与 `IPC2221_NECK_BOTTLENECK` 两处缺陷，修复后复检 PASS）。
- 新增纯标准库自动化工具链：`cases/_lib/` 确定性物化与 Gerber 合成库、`scripts/run_cases.py` 一键复跑器、`scripts/gen_gerber.py` 确定性 SHA-256 校验、`scripts/check_readme.py` 9 项合规守门。
- 新增多厂商兼容离线评测与汇总工具：`evals/compat/evaluate.py`、`evals/compat/summarize.py` 与 `tests/test_compat_eval.py`；当前正式厂商实测仍为 0 家，`evals/compat/SUMMARY.md` 如实标记 `NOT_RUN`。
- 完善 `cli.py`：`inspect` 遇到非 UTF-8 源文件返回 `exit 3 / E_ENCODING`；`--json` 错误包兼容输出 `ok: false` 与嵌套 `error` 对象，并对未知子命令输出 `E_USAGE`。
- 新增 `docs/RULES.md`、`docs/盲跑复现记录.md`，更新 `docs/目标验收表.md` 至 v0.7（全量单测 293 项通过）。

### M3 交付生成与 Agent 接入（`10fb6f8`）
- 新增 `fix-plan` 子命令（`eprj3-signoff/fix-plan@1` 确定性修复计划）。
- 新增 `deliver` 子命令（固定产出 6 文件：`signoff_report.html`、`power_up_sop.md`、`board_pins.h`、`report.json`、`physics.json`、`manifest.json`）：
  - 单文件离线五视图 HTML 工作台（`< 1 MB`、严格 CSP、零外部链接、零危险 DOM API、Canvas 2D 物理场热图/制造叠加/双面手焊镜像勾选/分级上电测点联动）。
  - 分级上电 SOP（S0–S3 阶段表、缺失参数统一标注 `待人工确认`、动态示波器复测表、存在 ERROR 时展示防烧板阻断横幅）。
  - 严格 C99 引脚头文件 `board_pins.h`（通过 `gcc -std=c99 -Wall -Wextra -pedantic -Werror -fsyntax-only`）。
- 新增纯标准库 stdio JSON-RPC 2.0 MCP Server（`eprj3-signoff mcp`，自动兼容换行 JSON 与 `Content-Length` 双帧，5 个低 Token 工具）及 `skills/eprj3-signoff/SKILL.md`。

### M2-B2 板级 2D 电—热—回流近似物理场求解器（`78dae05`）
- 新增 `physics/` 9 模块与 `rules/physics.py`：实现 `LAYER_PHYS` 厚度单位裁决、纯标准库低度消元 + Jacobi-PCG（含原矩阵残差复核）、混合导纳网 IR-Drop / IPC-2221 瓶颈 / 过孔柱电流、2D 稳态热扩散、跨分割回流与 PCA 缝合过孔候选坐标、Kelvin 采样误差、开关热环路面积，以及 `--physics-out` 稀疏量化 `eprj3-signoff/physics@1` 导出。
- 明确模型边界：基于 2D 铜皮节点导纳网与一阶热扩散的板级快速近似物理场求解器（非 3D FEM/CFD），热点温升恒标为 `INFERRED`。

### M2-B1 制造几何反向提取与生产包核验（`48b65b5`）
- 新增 `manufacturing/` 10 模块：纯标准库 RS-274X Gerber 解析（含暗/清极性、圆弧、宏图元 1/4/5/20/21、键孔多边形与 ZIP 流式炸弹防护）、Excellon 钻孔去重与 `G85` 槽孔、2D 空间索引实铜反向 LVS、绕铣槽 2D 可见性图爬电/电气间隙、钢网开窗面积比与 `.GBO` 底层丝印对称 Chamfer 镜像检测。

### M2-A1 / A2 / A3 双源网表与防烧板规则引擎（`97f1449`、`3357e4e`、`479138c`）
- 新增原理图几何重建与 PCB 逐脚网表互校（`netlist/`）。
- 新增受限 YAML/JSON 解析与引用存在性校验、0 Ω 跳线自动识别、8 条供电拓扑规则、BFS 证据路径、Tarjan 环检测与分级上电推导。
- 新增全板同封装接插件脚序与 180° 反插扫描、极性/光电偏置、LED 过流、EN 悬空/默认态、AFE 保护环/钳位/TIA/级联 RC 与 Kleene 三值安全联锁。

### M1-A / M1-B 工程解析与四表对账（`4e0fbe1`、`77001a4`、`e70287a`）
- 实现 `.eprj3` 文件夹工程只读解析（`inspect`）、多子部件聚合与 SCH↔PCB 对账（`reconcile`）。
- 实现纯标准库 CSV/TSV/XLSX 读取、BOM/DNP/CPL 四表逐位号对账与顶底面 1 脚旋转几何验证。

## 当前已知限制
- `evals/compat/runs/` 尚无正式外部厂商实测记录，A6（多厂商平台实测）维持进行中；`evals/compat/runner.py --self-test` 仅作离线接口自检，不计入厂商成绩。
- Case 3 因包含硬件联锁且未做实板示波器动态验证，good 基线如实保留 1 条 `INTERLOCK_DYNAMIC_UNVERIFIED` WARN。
