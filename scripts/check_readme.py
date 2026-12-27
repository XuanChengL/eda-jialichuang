#!/usr/bin/env python3
"""合规守门脚本（纯标准库，退出码 0/1，不抛 Traceback）。

CLI::

    python scripts/check_readme.py [--root .] [--json] [--all-md]

9 项检查与 12 号规格 §2.2 对应：
1 话题标签原样；2 禁词 0 处；3 私有/泄漏词 0 处；4 零第三方运行时依赖；
5 Python 3.10 语法兼容；6 README 内嵌 YAML 示例校验；7 冻结 rule_id 文档一致性；
8 README 必需章节；9 大文件/二进制红线。
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
from pathlib import Path

# 冻结 rule_id（69 条）——来源模块详见 docs/RULES.md 与各分组注释。
# M1-A reconcile.py（8）
_RECONCILE_IDS = (
    "MULTI_PART_SPLIT", "DUPLICATE_PCB_COMPONENT", "MISSING_CCODE",
    "SCH_ONLY_COMPONENT", "PCB_ONLY_COMPONENT", "CCODE_MISMATCH",
    "FOOTPRINT_MISMATCH", "DNP_MISMATCH",
)
# M1-B tables/compare.py（19）
_TABLE_IDS = (
    "BOM_QTY_MISMATCH", "BOM_SIDE_QTY_MISMATCH", "BOM_DNP_CONFLICT",
    "BOM_CCODE_MISMATCH", "BOM_FOOTPRINT_MISMATCH", "BOM_DUPLICATE_DESIGNATOR",
    "BOM_EXTRA_COMPONENT", "BOM_DNP_LEAK", "BOM_MISSING_COMPONENT",
    "CPL_FRAME_UNRESOLVED", "CPL_ORIGIN_OFFSET", "CPL_DUPLICATE_DESIGNATOR",
    "CPL_MISSING_COMPONENT", "CPL_EXTRA_COMPONENT", "CPL_DNP_LEAK",
    "CPL_LAYER_MISMATCH", "CPL_ROTATION_DRIFT", "CPL_POS_DRIFT", "CPL_PIN1_DRIFT",
)
# M2-A netlist/rules（22）
_NET_POWER_SAFETY_IDS = (
    "NETLIST_SCH_PCB_MISMATCH",
    "POWER_MUTEX_VIOLATION", "POWER_SELECTION_MISSING", "POWER_SOURCE_COLLISION",
    "POWER_RAIL_GND_SHORT", "POWER_VREF_VDDA_SHORT", "POWER_BATTERY_BACKFEED",
    "POWER_DEPENDENCY_CYCLE", "POWER_ASSEMBLY_UNKNOWN",
    "CONNECTOR_POWER_GND_SWAP", "CONNECTOR_REVERSE_SHORT", "CONNECTOR_VOLTAGE_CONFLICT",
    "POLARITY_REVERSED", "LED_OVERCURRENT", "EN_FLOATING", "EN_DEFAULT_STATE_UNSAFE",
    "AFE_GUARD_RING_WRONG_NET", "AFE_CLAMP_MISSING", "AFE_TIA_FEEDBACK_MISSING",
    "AFE_RC_STAGE_COUNT", "INTERLOCK_BYPASSED", "INTERLOCK_DYNAMIC_UNVERIFIED",
)
# M2-B1 manufacturing（10）
_MANUFACTURING_IDS = (
    "GERBER_LVS_SHORT", "GERBER_LVS_OPEN", "DRILL_VIA_MISMATCH",
    "ISO_BAND_INTRUSION", "CLEARANCE_VIOLATION", "CREEPAGE_VIOLATION",
    "POUR_RESULT_UNVERIFIED", "STENCIL_AREA_RATIO_LOW",
    "SILK_SOURCE_MIRROR_SUSPECT", "SILK_EXPORT_ORIENTATION_MISMATCH",
)
# M2-B2 physics（10）
_PHYSICS_IDS = (
    "STACKUP_UNIT_AMBIGUOUS", "VIA_PLATING_UNKNOWN", "POWER_PATH_DISCONNECTED",
    "IPC2221_NECK_BOTTLENECK", "IR_DROP_EXCEEDED", "VIA_CURRENT_OVERLOAD",
    "THERMAL_HOTSPOT_EXCEEDED", "RETURN_PATH_SPLIT_CROSSING",
    "KELVIN_SENSE_ERROR", "HOT_LOOP_AREA_LARGE",
)

FROZEN_RULE_IDS = frozenset(
    _RECONCILE_IDS + _TABLE_IDS + _NET_POWER_SAFETY_IDS + _MANUFACTURING_IDS + _PHYSICS_IDS
)
# 审计 WARN（3 条）——tables/{delimited,common,bom}.py，经 Notice 机制发射。
AUDIT_WARN_IDS = frozenset((
    "BOM_ENCODING_FALLBACK", "BOM_RANGE_REVERSED", "BOM_DNP_UNKNOWN",
))

assert len(FROZEN_RULE_IDS) == 69, "FROZEN_RULE_IDS 必须为 69 条"
assert len(AUDIT_WARN_IDS) == 3, "AUDIT_WARN_IDS 必须为 3 条"
assert not (FROZEN_RULE_IDS & AUDIT_WARN_IDS), "冻结规则与审计 WARN 不得重叠"

TOPIC_TAG = "#嘉立创EDA AI生态热身赛"
BANNED_WORD_RE = re.compile(r"(首创|唯一|首个|填补空白|全球首|国内首|业界首|领先於|遥遥领先)")

# 私有/泄漏词表：在源码中以拼接/转义形式保存，避免扫描脚本自身时自命中。
_PRIVATE_LITERALS = (
    ("F" + "407"),
    ("STM32" + "F" + "407"),
    ("TIA" + "-4CH"),
    ("TIA" + "4CH"),
    "\u6b63\u70b9\u539f\u5b50",
    "\u539f\u5b50\u54e5",
    "\u71d5\u5c71\u5927\u5b66",
    "\u897f\u5b89\u7535\u5b50\u79d1\u6280\u5927\u5b66",
    "\u9c81\u8f69\u57ce",
    ("lxc" + "20"),
    ("C:" + "\\Users\\"),
    ("D:" + "\\" + "\u5b66\u4e60\u8d44\u6599"),
    (".ep" + "ro2"),
    ("opend" + "xl"),
)
_PRIVATE_REGEXES = (
    ("phone", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("secret_sk", re.compile("s" + "k-[A-Za-z0-9]{16,}")),
    ("secret_ghp", re.compile("gh" + "p_[A-Za-z0-9]{20,}")),
    ("secret_aiza", re.compile("A" + "Iza[0-9A-Za-z_-]{20,}")),
)
PRIVATE_SCAN_DIRS = ("docs", "cases", "scripts", "src", "evals", "tests", ".github")
PRIVATE_SCAN_ROOT_FILES = ("README.md",)

# 3.11+ stdlib 禁用项：用拆分片段保存，避免本脚本被自身文本扫描命中。
_TOM_MODULE = "tom" + "llib"
_DOTTED_BANNED = (
    ("typing", "Self"), ("typing", "LiteralString"), ("typing", "Never"),
    ("asyncio", "TaskGroup"), ("asyncio", "timeout"),
    ("datetime", "UTC"), ("enum", "StrEnum"), ("itertools", "batched"),
    ("contextlib", "chdir"), ("hashlib", "file_digest"),
)
_FROM_IMPORT_BANNED = {
    "typing": {"Self", "LiteralString", "Never"},
    "asyncio": {"TaskGroup", "timeout"},
    "datetime": {"UTC"},
    "enum": {"StrEnum"},
    "itertools": {"batched"},
    "contextlib": {"chdir"},
    "hashlib": {"file_digest"},
}
_ID_RE = re.compile(r"^[A-Z][A-Z0-9_]{4,}$")
_BACKTICK_ID_RE = re.compile(r"`([A-Z][A-Z0-9_]{4,})`")
_REQUIRED_COMMANDS = ("inspect", "reconcile", "check", "fix-plan", "deliver", "mcp")


class CheckResult:
    def __init__(self, number: int, name: str) -> None:
        self.number = number
        self.name = name
        self.passed = False
        self.details: list[str] = []
        self.stats: dict = {}

    def as_dict(self) -> dict:
        return {
            "id": self.number,
            "name": self.name,
            "passed": self.passed,
            "details": list(self.details),
            "stats": self.stats,
        }


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _repo_py_files(root: Path) -> list[Path]:
    files = []
    for path in sorted(root.rglob("*.py")):
        rel_parts = path.relative_to(root).parts
        if any(part in (".git", "__pycache__", ".venv", "venv", "out") for part in rel_parts):
            continue
        files.append(path)
    return files


def check_1_topic(root: Path) -> CheckResult:
    result = CheckResult(1, "话题标签原样")
    readme = root / "README.md"
    if not readme.is_file():
        result.details.append("README.md 不存在")
        return result
    text = _read_text(readme)
    count = text.count(TOPIC_TAG)
    result.stats["count"] = count
    if count >= 1:
        result.passed = True
        result.details.append(f"README.md 含话题标签 {count} 次")
    else:
        result.details.append(f"README.md 缺少字面量 {TOPIC_TAG}")
    return result


def _banned_targets(root: Path, all_md: bool) -> list[Path]:
    targets: list[Path] = []
    readme = root / "README.md"
    if readme.is_file():
        targets.append(readme)
    if all_md:
        candidates: list[Path] = []
        docs = root / "docs"
        if docs.is_dir():
            candidates.extend(sorted(docs.glob("*.md")))
        cases = root / "cases"
        if cases.is_dir():
            candidates.extend(sorted(cases.glob("*/README.md")))
        evals = root / "evals"
        if evals.is_dir():
            candidates.extend(sorted(evals.rglob("*.md")))
        for path in candidates:
            if path not in targets:
                targets.append(path)
    return targets


def check_2_banned_words(root: Path, all_md: bool) -> CheckResult:
    result = CheckResult(2, "禁词 0 处")
    targets = _banned_targets(root, all_md)
    hits: list[str] = []
    for path in targets:
        text = _read_text(path)
        for match in BANNED_WORD_RE.finditer(text):
            line = _line_of(text, match.start())
            hits.append(f"{path.relative_to(root).as_posix()}:{line}: {match[0]}")
    result.stats["files_scanned"] = len(targets)
    result.stats["hits"] = len(hits)
    result.details.extend(hits[:20])
    if not hits:
        result.passed = True
        result.details.append(f"禁词 0 命中（扫描 {len(targets)} 个 Markdown 文件）")
    else:
        if len(hits) > 20:
            result.details.append(f"... 另有 {len(hits) - 20} 处命中")
    return result


def _scan_text_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for name in PRIVATE_SCAN_ROOT_FILES:
        path = root / name
        if path.is_file():
            files.append(path)
    for dirname in PRIVATE_SCAN_DIRS:
        base = root / dirname
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(root)
            if any(part in ("__pycache__", ".git", ".pytest_cache") for part in rel.parts):
                continue
            if path.suffix.lower() in (".pyc", ".pyo"):
                continue
            files.append(path)
    return files


def check_3_private_terms(root: Path) -> CheckResult:
    result = CheckResult(3, "私有/泄漏词 0 处")
    files = _scan_text_files(root)
    hits: list[str] = []
    scanned = 0
    for path in files:
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw[:4096]:
            continue
        scanned += 1
        text = raw.decode("utf-8", errors="ignore")
        rel = path.relative_to(root).as_posix()
        for term in _PRIVATE_LITERALS:
            start = 0
            while True:
                idx = text.find(term, start)
                if idx < 0:
                    break
                hits.append(f"{rel}:{_line_of(text, idx)}: 私有词命中")
                start = idx + len(term)
                if len(hits) > 100:
                    break
        for label, pattern in _PRIVATE_REGEXES:
            for match in pattern.finditer(text):
                hits.append(f"{rel}:{_line_of(text, match.start())}: {label}")
                if len(hits) > 100:
                    break
    result.stats["files_scanned"] = scanned
    result.stats["hits"] = len(hits)
    result.details.extend(hits[:30])
    if not hits:
        result.passed = True
        result.details.append(f"私有/泄漏词 0 命中（扫描 {scanned} 个文本文件）")
    elif len(hits) > 30:
        result.details.append(f"... 另有 {len(hits) - 30} 处命中")
    return result


def _project_dependencies(pyproject: Path) -> tuple[bool, list[str]]:
    """返回 (声明存在且非空, 依赖项列表)；无法解析时抛 ValueError。"""
    text = _read_text(pyproject)
    lines = text.splitlines()
    in_project = False
    section_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_project = stripped == "[project]"
            continue
        if in_project:
            section_lines.append(line)
    section = "\n".join(section_lines)
    match = re.search(r"(?ms)^\s*dependencies\s*=\s*\[(.*?)\]", section)
    if not match:
        return False, []
    body = match.group(1)
    items = re.findall(r"[\"']([^\"']+)[\"']", body)
    # 去掉行内注释后再判断是否还有非空内容
    cleaned = re.sub(r"#.*", "", body).strip().strip(",").strip()
    if not items and cleaned:
        raise ValueError(f"无法解析 [project].dependencies: {cleaned[:80]}")
    return bool(items), items


def _iter_imports(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                yield node.lineno, node.module.split(".")[0]


def _local_module_allowed(root: Path, path: Path, name: str) -> bool:
    if name == "eprj3_signoff":
        return (root / "src" / "eprj3_signoff").is_dir()
    if name == "cases" and (root / "cases").is_dir():
        return True
    if (path.parent / f"{name}.py").is_file():
        return True
    if (root / "scripts" / f"{name}.py").is_file():
        return True
    return False


def _readme_code_blocks(text: str, info_langs: set[str] | None = None) -> list[tuple[str, str]]:
    """抽取 fenced code block，返回 (info, content) 列表。"""
    pattern = re.compile(r"(?ms)^```([^\n`]*)\n(.*?)^```[ \t]*$")
    blocks = []
    for match in pattern.finditer(text):
        info = match.group(1).strip().lower()
        content = match.group(2)
        if info_langs is None or info.split()[0] in info_langs if info else (" " in info_langs):
            blocks.append((info, content))
    return blocks


def check_4_zero_deps(root: Path) -> CheckResult:
    result = CheckResult(4, "零第三方运行时依赖")
    problems: list[str] = []
    stats = {"imports_checked": 0, "external_imports": 0, "pip_violations": 0}
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            has_deps, deps = _project_dependencies(pyproject)
            if has_deps:
                problems.append(f"pyproject.toml [project].dependencies 非空: {deps}")
        except ValueError as exc:
            problems.append(str(exc))
    # requirements*.txt 非空检查
    req_problems = []
    for req in sorted(root.rglob("requirements*.txt")):
        if any(part in (".git", "__pycache__", "out", ".venv") for part in req.relative_to(root).parts):
            continue
        content = _read_text(req)
        for line in content.splitlines():
            stripped = line.split("#", 1)[0].strip()
            if stripped:
                req_problems.append(f"{req.relative_to(root).as_posix()} 非空: {stripped[:60]}")
                break
    problems.extend(req_problems)

    stdlib = set(getattr(sys, "stdlib_module_names", ()))
    scan_files: list[Path] = []
    for sub in ("src", "scripts"):
        base = root / sub
        if base.is_dir():
            scan_files.extend(sorted(base.rglob("*.py")))
    lib_dir = root / "cases" / "_lib"
    if lib_dir.is_dir():
        scan_files.extend(sorted(lib_dir.rglob("*.py")))
    tests_dir = root / "tests"
    if tests_dir.is_dir():
        scan_files.extend(sorted(tests_dir.rglob("*.py")))
    allowed_local: set[str] = set()
    for path in scan_files:
        if any(part in ("__pycache__",) for part in path.relative_to(root).parts):
            continue
        try:
            tree = ast.parse(_read_text(path), filename=str(path))
        except SyntaxError as exc:
            problems.append(f"{path.relative_to(root).as_posix()}: SyntaxError: {exc.msg}")
            continue
        for lineno, name in _iter_imports(tree):
            stats["imports_checked"] += 1
            if name in stdlib:
                continue
            if _local_module_allowed(root, path, name):
                allowed_local.add(name)
                continue
            stats["external_imports"] += 1
            problems.append(f"{path.relative_to(root).as_posix()}:{lineno}: 非标准库导入 {name}")
    # README 代码块 pip install 检查
    readme = root / "README.md"
    if readme.is_file():
        readme_text = _read_text(readme)
        for info, block in _readme_code_blocks(readme_text):
            for lineno, line in enumerate(block.splitlines(), 1):
                for match in re.finditer(r"pip\s+install\s+([^\n`;|&]+)", line):
                    rest = match.group(1).split("#", 1)[0].strip()
                    tokens = rest.split()
                    for i, token in enumerate(tokens):
                        if token.startswith("-"):
                            continue
                        if token in (".", "./", "-e"):
                            continue
                        if token.startswith("./") or token.startswith("../"):
                            continue
                        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.\-\[\],=<>!~]*", token):
                            stats["pip_violations"] += 1
                            problems.append(f"README.md 代码块[{info}] 第{lineno}行禁止 pip install 非本仓库包: {token}")
    result.stats = stats
    result.stats["local_modules"] = sorted(allowed_local)
    if problems:
        result.details.extend(problems[:30])
        if len(problems) > 30:
            result.details.append(f"... 另有 {len(problems) - 30} 处问题")
    else:
        result.passed = True
        result.details.append(
            f"零第三方依赖：dependencies 为空，AST 检查 {stats['imports_checked']} 处导入全部通过"
        )
    return result


def check_5_py310(root: Path) -> CheckResult:
    result = CheckResult(5, "Python 3.10 语法兼容")
    files = _repo_py_files(root)
    problems: list[str] = []
    text_patterns = [(re.compile(r"\b" + _TOM_MODULE + r"\b"), _TOM_MODULE)]
    for module, attr in _DOTTED_BANNED:
        text_patterns.append((re.compile(r"\b" + module + r"\." + attr + r"\b"), module + "." + attr))
    for path in files:
        rel = path.relative_to(root).as_posix()
        text = _read_text(path)
        try:
            tree = ast.parse(text, filename=rel, feature_version=(3, 10))
        except SyntaxError as exc:
            problems.append(f"{rel}:{exc.lineno}: Python 3.10 语法不兼容: {exc.msg}")
            continue
        except ValueError as exc:
            problems.append(f"{rel}: AST 解析失败: {exc}")
            continue
        for pattern, label in text_patterns:
            match = pattern.search(text)
            if match:
                problems.append(f"{rel}:{_line_of(text, match.start())}: 出现 3.11+ 名称 {label}")
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] == _TOM_MODULE:
                        problems.append(f"{rel}:{node.lineno}: 导入 3.11+ 模块 {_TOM_MODULE}")
            elif isinstance(node, ast.ImportFrom):
                module = (node.module or "").split(".")[0]
                if module == _TOM_MODULE:
                    problems.append(f"{rel}:{node.lineno}: 导入 3.11+ 模块 {_TOM_MODULE}")
                banned = _FROM_IMPORT_BANNED.get(module, set())
                for alias in node.names:
                    if alias.name in banned:
                        problems.append(f"{rel}:{node.lineno}: 导入 3.11+ API {module}.{alias.name}")
            elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                base = node.value.id
                for module, attr in _DOTTED_BANNED:
                    if base == module and node.attr == attr:
                        problems.append(f"{rel}:{node.lineno}: 使用 3.11+ API {module}.{attr}")
    result.stats["files_scanned"] = len(files)
    if problems:
        result.details.extend(problems[:30])
        if len(problems) > 30:
            result.details.append(f"... 另有 {len(problems) - 30} 处问题")
    else:
        result.passed = True
        result.details.append(f"{len(files)} 个 Python 文件通过 Python 3.10 AST 与 3.11+ API 检查")
    return result


def _extract_yaml_blocks(text: str) -> list[tuple[str, str]]:
    """抽取 README 中所有 ```yaml / ```yml 块，以及 rules-example 标记后的块。"""
    blocks: list[tuple[str, str]] = []
    seen_spans: set[tuple[int, int]] = set()
    pattern = re.compile(r"(?ms)^```([^\n`]*)\n(.*?)^```[ \t]*$")
    for match in pattern.finditer(text):
        info = match.group(1).strip().split()
        lang = info[0].lower() if info else ""
        content = match.group(2)
        include = lang in ("yaml", "yml")
        if not include:
            prefix = text[max(0, match.start() - 200):match.start()]
            if "<!-- rules-example -->" in prefix:
                include = True
        if include:
            blocks.append((lang or "rules-example", content))
            seen_spans.add((match.start(), match.end()))
    return blocks


def check_6_yaml_examples(root: Path) -> CheckResult:
    result = CheckResult(6, "README 内嵌 YAML 示例校验")
    readme = root / "README.md"
    if not readme.is_file():
        result.details.append("README.md 不存在")
        return result
    src = root / "src"
    if src.is_dir() and str(src) not in sys.path:
        sys.path.insert(0, str(src))
    try:
        from eprj3_signoff.rules import yaml_lite
        from eprj3_signoff.rules import schema
    except Exception as exc:  # noqa: BLE001
        result.details.append(f"无法导入 eprj3_signoff.rules: {exc}")
        return result
    blocks = _extract_yaml_blocks(_read_text(readme))
    stats = {"blocks": len(blocks), "validated": 0, "with_schema_version": 0}
    problems: list[str] = []
    for index, (lang, content) in enumerate(blocks, 1):
        label = f"README.md#rules-example-{index}"
        try:
            data = yaml_lite.loads(content, file=label)
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{label}: YAML 解析失败: {exc}")
            continue
        if isinstance(data, dict) and "schema_version" in data:
            stats["with_schema_version"] += 1
            try:
                schema.validate(data, None, None, None, file=label)
                stats["validated"] += 1
            except Exception as exc:  # noqa: BLE001
                problems.append(f"{label}: schema 校验失败: {exc}")
    if not blocks:
        problems.append("README.md 中没有 ```yaml 示例块")
    elif stats["validated"] < 1:
        problems.append("README.md 至少需要 1 个带 schema_version 且通过 schema.validate 的板级规则示例")
    result.stats = stats
    if problems:
        result.details.extend(problems)
    else:
        result.passed = True
        result.details.append(
            f"{stats['blocks']} 个 YAML 块解析通过，其中 {stats['validated']} 个带 schema_version 且通过 schema 校验"
        )
    return result


def _extract_doc_ids(text: str) -> set[str]:
    found: set[str] = set()
    for match in _BACKTICK_ID_RE.finditer(text):
        found.add(match.group(1))
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if not cells:
            continue
        first = cells[0].strip("`* ")
        if _ID_RE.fullmatch(first):
            found.add(first)
    return found


def check_7_rules_doc(root: Path) -> CheckResult:
    result = CheckResult(7, "冻结 rule_id 文档一致性")
    problems: list[str] = []
    rules_path = root / "docs" / "RULES.md"
    expected = set(FROZEN_RULE_IDS) | set(AUDIT_WARN_IDS)
    stats = {"expected": len(expected), "documented": 0}
    if not rules_path.is_file():
        problems.append("docs/RULES.md 不存在")
    else:
        text = _read_text(rules_path)
        found = _extract_doc_ids(text)
        stats["documented"] = len(found)
        missing = sorted(expected - found)
        extra = sorted(found - expected)
        if missing:
            problems.append("docs/RULES.md 缺少 ID: " + ", ".join(missing))
        if extra:
            problems.append("docs/RULES.md 多出表外 ID: " + ", ".join(extra))
    readme_path = root / "README.md"
    readme_text = _read_text(readme_path) if readme_path.is_file() else ""
    if not re.search(r"\]\([^)]*docs/RULES\.md[^)]*\)", readme_text):
        problems.append("README.md 缺少指向 docs/RULES.md 的 Markdown 链接")
    if not re.search(r"(?<!\d)69(?!\d)", readme_text):
        problems.append("README.md 未写出数字 69")
    result.stats = stats
    if problems:
        result.details.extend(problems)
    else:
        result.passed = True
        result.details.append(f"docs/RULES.md ID 集合 == 69+3（共 {stats['documented']} 条），README 已链接并写明 69")
    return result


def _markdown_tables(text: str) -> list[list[list[str]]]:
    tables: list[list[list[str]]] = []
    current: list[list[str]] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("|") and stripped.endswith("|") and stripped.count("|") >= 2:
            cells = [cell.strip() for cell in stripped.strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", cell.replace(" ", "")) for cell in cells):
                continue
            current.append(cells)
        else:
            if current:
                tables.append(current)
                current = []
    if current:
        tables.append(current)
    return tables


def _has_exit_code_table(text: str) -> bool:
    needed = {"0", "1", "2", "3", "4"}
    for table in _markdown_tables(text):
        codes = set()
        for row in table:
            if not row:
                continue
            cell = re.sub(r"[`*_\s]", "", row[0])
            match = re.fullmatch(r"(\d)", cell)
            if match:
                codes.add(match.group(1))
        if needed <= codes:
            return True
    return False


def check_8_readme_sections(root: Path) -> CheckResult:
    result = CheckResult(8, "README 必需章节")
    readme = root / "README.md"
    if not readme.is_file():
        result.details.append("README.md 不存在")
        return result
    text = _read_text(readme)
    problems: list[str] = []

    # 1) 一句话定位（标题或首段含定位，或 H1 后存在非空中文简介段落）
    lines = [line.strip() for line in text.splitlines()]
    has_tagline = "定位" in text
    if not has_tagline:
        for line in lines:
            if line and not line.startswith(("#", "!", "<", "[", "```")) and len(line) >= 12:
                if re.search(r"[\u4e00-\u9fff]", line) and "嘉立创EDA" not in line:
                    has_tagline = True
                    break
    if not has_tagline:
        problems.append("缺少项目一句话定位")

    # 2) 安装
    if "pip install -e ." not in text and "PYTHONPATH=src" not in text:
        problems.append("安装章节缺少 pip install -e . 或 PYTHONPATH=src")

    # 3) 快速开始六命令
    missing_cmds = [cmd for cmd in _REQUIRED_COMMANDS if not re.search(r"(?<![A-Za-z0-9_-])" + re.escape(cmd) + r"(?![A-Za-z0-9_-])", text)]
    if missing_cmds:
        problems.append("快速开始缺少命令示例: " + ", ".join(missing_cmds))

    # 4) 退出码表 0–4
    if not _has_exit_code_table(text):
        problems.append("缺少含 0/1/2/3/4 的退出码表")

    # 5) 目标验收表链接
    if "目标验收表.md" not in text:
        problems.append("缺少 docs/目标验收表.md 链接")

    # 6) cases/ 清单
    if "cases/README.md" not in text and "cases/" not in text:
        problems.append("缺少 cases/ 清单说明")

    # 7) MIT 许可
    if "MIT" not in text:
        problems.append("缺少 MIT 第三方许可声明")

    # 8) 多厂商实测章节链接 evals/compat/SUMMARY.md
    if not re.search(r"\]\([^)]*evals/compat/SUMMARY\.md[^)]*\)", text):
        problems.append("缺少指向 evals/compat/SUMMARY.md 的多厂商实测章节链接")
    elif not any(word in text for word in ("多厂商", "兼容", "实测")):
        problems.append("缺少多厂商实测章节说明")

    # 9) 话题标签
    if TOPIC_TAG not in text:
        problems.append("缺少话题标签")

    if problems:
        result.details.extend(problems)
    else:
        result.passed = True
        result.details.append("README 必需章节全部具备")
    return result


def check_9_hygiene(root: Path) -> CheckResult:
    result = CheckResult(9, "大文件/二进制红线")
    problems: list[str] = []
    limit = 200 * 1024
    banned_suffixes = {".ep" + "ro2", ".exe", ".dll", ".so"}
    for dirname in ("cases", "docs"):
        base = root / dirname
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
            if any(part == "__pycache__" for part in path.relative_to(root).parts):
                continue
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if size > limit:
                problems.append(f"{rel}: 文件 {size} 字节超过 200 KB")
            suffix = path.suffix.lower()
            if suffix in banned_suffixes:
                problems.append(f"{rel}: 禁止的二进制后缀 {suffix}")
            if suffix == ".pyc":
                problems.append(f"{rel}: 禁止的 .pyc 文件")
    # 入库 .pyc 检查（用 git ls-files 判断是否已跟踪）
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15, check=False,
        )
        if proc.returncode == 0:
            tracked = [item.decode("utf-8", errors="replace") for item in proc.stdout.split(b"\x00") if item]
            for entry in tracked:
                if entry.lower().endswith(".pyc") or "__pycache__/" in entry:
                    problems.append(f"git 已跟踪 {entry}: 禁止的 .pyc 入库")
            result.stats["tracked_files"] = len(tracked)
        else:
            result.details.append("git ls-files 不可用，跳过入库 .pyc 检查")
    except (OSError, subprocess.SubprocessError):
        result.details.append("git 不可用，跳过入库 .pyc 检查")
    if problems:
        result.details.extend(problems[:30])
        if len(problems) > 30:
            result.details.append(f"... 另有 {len(problems) - 30} 处问题")
    else:
        result.passed = True
        result.details.append("cases/ 与 docs/ 无超 200 KB 文件、无禁止二进制，无 .pyc 入库")
    return result


def run_checks(root: Path, all_md: bool) -> list[CheckResult]:
    checks = [
        ("topic", lambda: check_1_topic(root)),
        ("banned_words", lambda: check_2_banned_words(root, all_md)),
        ("private_terms", lambda: check_3_private_terms(root)),
        ("zero_deps", lambda: check_4_zero_deps(root)),
        ("py310", lambda: check_5_py310(root)),
        ("yaml_examples", lambda: check_6_yaml_examples(root)),
        ("rules_doc", lambda: check_7_rules_doc(root)),
        ("readme_sections", lambda: check_8_readme_sections(root)),
        ("hygiene", lambda: check_9_hygiene(root)),
    ]
    results: list[CheckResult] = []
    for index, (name, func) in enumerate(checks, 1):
        try:
            item = func()
        except Exception as exc:  # noqa: BLE001 - 守门脚本必须永不抛 Traceback
            item = CheckResult(index, name)
            item.passed = False
            item.details.append(f"内部检查异常: {type(exc).__name__}: {exc}")
        if not item.name:
            item.name = name
        results.append(item)
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="eprj3-signoff 合规守门（9 项）")
    parser.add_argument("--root", default=None, help="仓库根目录（默认脚本上级目录）")
    parser.add_argument("--json", action="store_true", help="输出 JSON 报告")
    parser.add_argument("--all-md", action="store_true", help="禁词扫描扩展到 docs/cases/evals 的 Markdown")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2
    script_root = Path(__file__).resolve().parents[1]
    root = Path(args.root).resolve() if args.root else script_root
    try:
        if not root.is_dir():
            results = []
            error = f"仓库根目录不存在: {root}"
        else:
            error = None
            results = run_checks(root, args.all_md)
    except Exception as exc:  # noqa: BLE001
        results = []
        error = f"内部异常: {type(exc).__name__}: {exc}"
    if error:
        report = {
            "schema": "eprj3-signoff/check-readme@1",
            "root": str(root),
            "all_md": bool(args.all_md),
            "passed": False,
            "error": error,
            "items": [],
            "summary": {"total": 9, "passed": 0, "failed": 9},
        }
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
        else:
            print(f"[FAIL] 0/9 {error}")
        return 1
    passed_count = sum(1 for item in results if item.passed)
    failed_count = len(results) - passed_count
    report = {
        "schema": "eprj3-signoff/check-readme@1",
        "root": str(root),
        "all_md": bool(args.all_md),
        "passed": failed_count == 0,
        "items": [item.as_dict() for item in results],
        "summary": {"total": len(results), "passed": passed_count, "failed": failed_count},
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        for item in results:
            status = "PASS" if item.passed else "FAIL"
            print(f"[{status}] {item.number}/9 {item.name}")
            for detail in item.details:
                print(f"       - {detail}")
        print(f"SUMMARY: {passed_count}/9 PASS, {failed_count}/9 FAIL")
    return 0 if failed_count == 0 else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - 最后一道防线：禁止 Traceback
        print(f"[FAIL] 内部异常: {type(exc).__name__}: {exc}")
        raise SystemExit(1)