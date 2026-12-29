"""Run public signoff cases. Expected data is input only.

Exit 1 includes missing assets, failed assertions, and MISSING GCC for a
requested delivery. Exit 2 is reserved for usage or runner environment errors.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT), str(ROOT / "src")]
from check_readme import FROZEN_RULE_IDS
from gen_gerber import BOARDS, package_path

_previous = sys.dont_write_bytecode
try:
    sys.dont_write_bytecode = True
    from cases._lib import assertions, casegen, malformed, ziputil
finally:
    sys.dont_write_bytecode = _previous

CASES = {**BOARDS, "compat": "compat_bench", "case4": "case4_malformed_inputs"}
BUDGET_MS = 15_000
ARTIFACTS = ("signoff_report.html", "power_up_sop.md", "board_pins.h",
             "report.json", "physics.json", "manifest.json")
INPUT_ERRORS = (ValueError, OSError, KeyError, IndexError, TypeError, AttributeError,
                ArithmeticError, subprocess.SubprocessError)
PLACEHOLDER = re.compile(r"\$?\{([a-zA-Z_][a-zA-Z_0-9]*)\}")


def parse_cases(items=None):
    if isinstance(items, str):
        items = [items]
    names = [part.strip() for item in items or ["all"] for part in item.split(",")]
    for name in names:
        if name != "all" and name not in CASES:
            raise ValueError(f"未知案例 {name!r}，可选 all, {', '.join(CASES)}")
    return [k for k in CASES if "all" in names or k in names]


def snapshot(repo):
    """A source export without .git still has the content digest."""
    status = None
    if (repo / ".git").exists():
        status = subprocess.run(["git", "status", "--porcelain", "--", "cases/"],
                                cwd=repo, capture_output=True, check=True, timeout=15).stdout
    return ziputil.sha256_tree(repo / "cases"), status


def read_json(path):
    if not path.is_file():
        raise ValueError(f"缺少 {path.parent.name}/{path.name}")
    return json.loads(path.read_text(encoding="utf-8-sig"))


def rows(data, *keys):
    if isinstance(data, dict):
        data = next((data[k] for k in keys if k in data), None)
    if isinstance(data, dict):
        data = [dict({"id": k}, **v) for k, v in data.items()]
    if not isinstance(data, list) or not all(isinstance(v, dict) for v in data):
        raise ValueError("需要对象数组 " + "/".join(keys))
    return data


def commands(row):
    if isinstance(row, list):
        return row
    for key in ("cmd", "commands", "argv"):
        data = row.get(key)
        if isinstance(data, list) and data and isinstance(data[0], dict):
            return data
    return [row]


def rule_ids(expected):
    rules = expected.get("must_rules", [])
    if not isinstance(rules, list):
        rules = [rules]
    return {assertions.parse_rule_token(token)[0] for token in rules}


def elapsed(start):
    return round(1000 * (perf_counter() - start))


def protected(repo, target):
    path = target.resolve()
    if path.is_relative_to((repo / "cases").resolve()):
        raise ValueError("输出路径不能位于 cases/ 内")
    return path


@dataclass(frozen=True)
class Options:
    repo: Path
    out: Path
    keep: bool = False
    selfcheck: bool = False
    timeout: float = 30
    verbose: bool = False
    no_deliver: bool = False


@contextmanager
def scratch(options, key):
    # Match resolved child paths even when Windows TEMP uses an 8.3 alias.
    base = options.out / CASES[key]
    if options.keep:
        base.mkdir(exist_ok=True, parents=True)
        yield Path(tempfile.mkdtemp(dir=base, prefix="work-")).resolve()
    else:
        with tempfile.TemporaryDirectory(prefix=f"signoff-{key}-") as folder:
            yield Path(folder).resolve()


def copy_base(case, dest, source="good"):
    shutil.copytree(case / source, dest / "good")
    if (case / "rules").is_dir():
        shutil.copytree(case / "rules", dest / "rules")
    if not (dest / "good" / "gerber").exists() and (case / "gerber").is_dir():
        shutil.copytree(case / "gerber", dest / "good" / "gerber")


def placeholders(root, key, out):
    good = root / "good"
    rules = root / "rules" / (key + ".yaml")
    if not rules.exists() and (root / "rules").is_dir():
        candidates = sorted((root / "rules").glob("*.*"))
        if len(candidates) == 1:
            rules = candidates[0]
    ext = good / "ext"
    return dict(good=good, proj=good, project=good, faulted=good, fixtures=good, fixture=good,
                case=root, root=root, rules=rules, tmp=root, out=out, deliver=out,
                bom=ext/"bom_good.csv", cpl=ext/"cpl_good.csv", ext=ext, extra=ext,
                bom_xlsx=ext/"bom_good.xlsx", cpl_xlsx=ext/"cpl_good.xlsx",
                gerber=package_path(root, key), physics=root/"physics.json")


def arguments(command, paths):
    args = command.get("argv", command.get("cmd", command.get("command")))
    if isinstance(args, str):
        args = shlex.split(args)
    if not isinstance(args, list) or not args:
        raise ValueError("缺少非空 argv/cmd")
    args = [PLACEHOLDER.sub(lambda m: str(paths[m[1].lower()]), str(arg)) for arg in args]
    if args[0] == "eprj3-signoff":
        args = args[1:]
    if not args:
        raise ValueError("缺少子命令")
    known = ("reconcile", "inspect", "check", "deliver", "fix-plan", "gcc")
    kind = command.get("cmd") if command.get("cmd") in known else command.get("name")
    if kind in known and args[0] not in known:
        args.insert(0, kind)
    # The CLI runs in good/. Relative rule paths and good/... are case-relative.
    for i, arg in enumerate(args):
        if arg in ("good", "fixtures", "faulted"):
            args[i] = str(paths["good"])
        elif arg.startswith(("rules/", "good/", "fixtures/", "faulted/")):
            prefix, tail = arg.split("/", 1)
            args[i] = str((paths["case"]/"rules" if prefix == "rules" else paths["good"]) / tail)
    return args


def check_destinations(args, paths):
    """Do not allow fixture-provided output flags to write into the source checkout."""
    for i, arg in enumerate(args):
        option, sep, value = arg.partition("=")
        if len(option) < 3 or not option.startswith("--"):
            continue
        if not any(flag.startswith(option) for flag in ("--out", "--physics-out")):
            continue
        if not sep:
            if i+1 == len(args) or args[i+1].startswith("--"):
                continue
            value = args[i+1]
        path = (paths["good"] / value).resolve()
        if not (path.is_relative_to(paths["case"]) or path.is_relative_to(paths["out"])):
            raise ValueError("命令输出路径超出临时目录或交付目录")


def run_cli(options, paths, args):
    check_destinations(args, paths)
    src = options.repo / "src"
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(src), str(ROOT / "src")]),
               PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", SOURCE_DATE_EPOCH="0")
    if options.verbose:
        print("CLI", shlex.join(args), file=sys.stderr)
    return subprocess.run([sys.executable, "-m", "eprj3_signoff.cli", *args],
                          cwd=paths["good"], capture_output=True, encoding="utf-8",
                          env=env, timeout=options.timeout, stdin=subprocess.DEVNULL)


def compile_header(folder, timeout):
    compiler = shutil.which(os.environ.get("EPRJ3_GCC") or "gcc")
    if not compiler:
        return "MISSING", ["gcc MISSING，请安装 GCC/MinGW 或使用 --no-deliver"]
    flags = ["-std=c99", "-Wall", "-Wextra", "-pedantic", "-Werror", "-fsyntax-only"]
    env = dict(os.environ, PATH=str(Path(compiler).parent)+os.pathsep+os.environ.get("PATH", ""))
    for argv, unit in [(["board_pins.h"], ""), (["-x", "c", "-"], '#include "board_pins.h"\nint main(void){return 0;}\n')]:
        proc = subprocess.run([compiler, *flags, *argv], cwd=folder, timeout=timeout,
                              input=unit.encode(), capture_output=True, env=env)
        if proc.returncode or proc.stderr:
            return "FAIL", [f"gcc exit {proc.returncode}: "+proc.stderr.decode("utf8", "replace")[:300]]
    return "PASS", []


def audit_bundle(folder, timeout):
    missing = [n for n in ARTIFACTS if not (folder / n).is_file()]
    if missing:
        raise ValueError("缺少交付文件 " + ", ".join(missing))
    manifest = read_json(folder / "manifest.json")
    page = (folder / "signoff_report.html").read_bytes()
    sop = (folder / "power_up_sop.md").read_text("utf8")
    gcc, errors = compile_header(folder, timeout)
    stats = dict(files=len(ARTIFACTS), html_bytes=len(page), gcc=gcc,
                 sop_ok=all(f"S{i}" in sop for i in range(4)),
                 pins_mcu=manifest["mcu_selection"]["ref"])
    if not stats["sop_ok"]:
        errors.append("SOP 缺少 S0–S3")
    if len(page) >= 1_000_000 or re.search(rb"https?://|<script\s+src=|<link\s+href=", page, re.I):
        errors.append("HTML 超出体积预算或含外链")
    for name in ARTIFACTS[:-1]:
        if manifest["artifacts"][name]["sha256"] != ziputil.sha256_file(folder/name):
            errors.append("产物 SHA-256 不符 " + name)
    return stats, errors


_PRESENT = object()


def pointer_check(value, pointer, expected=_PRESENT):
    if isinstance(pointer, bool):
        return isinstance(value, dict) == pointer
    if not isinstance(pointer, str) or not pointer.startswith("/"):
        return False
    try:
        for token in pointer[1:].split("/"):
            key = token.replace("~1", "/").replace("~0", "~")
            value = value[int(key)] if isinstance(value, list) else value[key]
        return expected is _PRESENT or (type(value) is type(expected) and value == expected)
    except (ValueError, IndexError, KeyError, TypeError):
        return False


def evaluate(proc, args, expected, malformed=False):
    errors = []
    expected = dict(expected)
    pointers = expected.pop("stdout_json_pointer_ok", [])
    values = expected.pop("stdout_json_equals", {})
    for fragment in expected.pop("stderr_contains", []):
        if fragment not in proc.stderr:
            errors.append(f"stderr 缺少 {fragment!r}")
    for alias, field in (("error.code", "error_code"), ("file:line", "file_line")):
        if alias in expected:
            expected[field] = expected.pop(alias)
    data = {}
    if "--json" in args or pointers or values or proc.stdout.lstrip().startswith("{"):
        try:
            parsed = json.loads(proc.stdout)
            if not isinstance(parsed, dict):
                raise ValueError
            data = parsed
        except ValueError:
            errors.append("stdout 不是单个 JSON 对象")
    if proc.returncode == 5 or "Traceback" in proc.stderr or "Traceback" in proc.stdout:
        errors.append("exit 5 或输出出现 Traceback")
    for pointer in pointers if isinstance(pointers, list) else [pointers]:
        if not pointer_check(data, pointer):
            errors.append(f"stdout JSON 指针无效 {pointer}")
    for pointer, value in values.items():
        if not pointer_check(data, pointer, value):
            errors.append(f"stdout JSON 值不符 {pointer}")
    if malformed and "--json" in args and proc.returncode in (2, 3):
        nested = data.get("error")
        if not isinstance(nested, dict) or data.get("ok") is not False or not nested.get("code"):
            errors.append("嵌套错误包缺少 ok=false 或 error.code")
        elif "code" in data and data["code"] != nested["code"]:
            errors.append("错误码不一致")
        else:
            data = {**nested, **data}
        if (data.get("schema") != "eprj3-signoff/error@1" or data.get("status", "ERROR") != "ERROR"
                or not isinstance(data.get("code"), str) or not data["code"].strip()
                or not isinstance(data.get("message"), str) or not data["message"].strip()):
            errors.append("缺少 error@1 错误包、错误码或诊断")
    verdict = assertions.evaluate(expected, data, exit_code=proc.returncode,
                                  stdout=proc.stdout, stderr=proc.stderr)
    errors.extend(verdict["failed"])
    return data, errors


def execute(options, paths, cmd, *, malformed=False):
    start = perf_counter()
    args = arguments(cmd, paths)
    kind = args[0]
    expected = cmd.get("expect", {"exit_code": 0})
    if not malformed and options.no_deliver and kind in ("deliver", "gcc"):
        return dict(kind=kind, skipped="--no-deliver", elapsed_ms=0), [], {}
    if kind == "gcc":
        gcc, errors = compile_header(paths["out"], options.timeout)
        code = int(gcc != "PASS")
        errors.extend(assertions.evaluate(expected, {}, exit_code=code)["failed"])
        return dict(kind=kind, exit=code, gcc=gcc, elapsed_ms=elapsed(start)), errors, {}
    # Baseline/variant assertions need structured output even for short command forms.
    if not malformed and kind in ("inspect", "check", "reconcile", "fix-plan", "deliver") and "--json" not in args:
        args.append("--json")
    proc = run_cli(options, paths, args)
    data, errors = evaluate(proc, args, expected, malformed)
    if not malformed and kind == "deliver" and proc.returncode in (0, 1, 4):
        folder = Path(data.get("out_dir", paths["out"])).resolve()
        if not folder.is_relative_to(paths["out"]) and not folder.is_relative_to(paths["case"]):
            raise ValueError("交付目录越界")
        stats, failed = audit_bundle(folder, options.timeout)
        errors.extend(failed)
    else:
        summary = data.get("summary", {})
        stats = dict(errors=summary.get("errors", 0), warns=summary.get("warnings", 0))
        if "coverage" in data:
            stats["coverage_complete"] = data["coverage"].get("complete")
    stats.update(kind=kind, exit=proc.returncode, elapsed_ms=elapsed(start))
    if malformed and proc.returncode in (2, 3) and "--json" in args:
        stats["error_code"] = data.get("code")
    if "Traceback" in proc.stderr or "Traceback" in proc.stdout:
        stats["traceback"] = True
    return stats, errors, data


def baseline(options, key, case):
    start = perf_counter()
    good, errors, covered = {}, [], set()
    spec = read_json(case / "expected/good.json")
    with scratch(options, key) as work:
        copy_base(case, work)
        paths = placeholders(work, key, options.out / case.name / "deliver")
        for cmd in commands(spec):
            try:
                stats, failures, data = execute(options, paths, cmd)
                name = cmd.get("name", stats["kind"])
                good[name] = stats
                good.setdefault(stats["kind"], stats)
                errors.extend(f"{name}: {msg}" for msg in failures)
                if stats["kind"] == "check":
                    for issue in data.get("issues", []):
                        if key == "case3" and issue.get("rule_id") == "INTERLOCK_DYNAMIC_UNVERIFIED":
                            covered.add(issue["rule_id"])
            except INPUT_ERRORS as exc:
                errors.append(str(exc))
    if not good:
        errors.append("good 基线无可执行命令")
    good["elapsed_ms"] = elapsed(start)
    return good, errors, covered


def materialize_bad(case, row, dest):
    """Case 4 has a fixtures/ source and a manifest instead of good/variants."""
    fixtures = case / "fixtures"
    if fixtures.is_dir():
        copy_base(case, dest, "fixtures")
    else:
        (dest/"good").mkdir(parents=True)
    root = dest / "good"

    def local(name):
        target = (root/name).resolve()
        if not target.is_relative_to(root):
            raise ValueError("夹具路径越界")
        return target

    for op in row.get("ops", []):
        verb = op["op"]
        if verb in ("archive", "transcode", "replace_line"):
            malformed.apply(local(op["path"]), op)
        elif verb in ("write", "write_text", "mkdir", "remove", "delete", "copy"):
            path = local(op.get("path") or op.get("file") or op["dst"])
            if verb == "mkdir":
                path.mkdir(parents=True, exist_ok=True)
            elif verb in ("remove", "delete"):
                path.unlink()
            elif verb == "copy":
                path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(local(op["src"]), path)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(op.get("text", op.get("content", "")),
                                encoding=op.get("encoding", "utf8"), newline="\n")
        else:
            casegen.apply_op(dest, op)
    return dest


def variant(options, key, case, row, repeat):
    start = perf_counter()
    ident = str(row["id"])
    result = dict(id=ident, failures=[], steps=[], selfchecked=False)
    bad = key == "case4"

    def make(dest):
        if bad:
            return materialize_bad(case, row, dest)
        return casegen.materialize(case, ident, dest=dest)[0]

    try:
        with scratch(options, key) as work:
            dest = make(work / "project")
            if repeat:
                other = make(work / "repeat")
                if ziputil.sha256_tree(dest) != ziputil.sha256_tree(other):
                    result["failures"].append("两次物化的 SHA-256 不同")
                else:
                    result["selfchecked"] = True
            paths = placeholders(dest, key, work/"deliver")
            readonly = bad and row.get("readonly_out")
            with (malformed.readonly_parent(paths["out"]) if readonly else nullcontext()) as reason:
                if reason:
                    result["steps"].append(dict(kind="deliver", skipped=reason))
                else:
                    for cmd in commands(row):
                        stats, errors, _ = execute(options, paths, cmd, malformed=bad)
                        result["steps"].append(stats)
                        result["failures"].extend(errors)
            if not result["steps"]:
                result["failures"].append("缺少命令")
    except INPUT_ERRORS as exc:
        result["failures"].append(str(exc))
    result["elapsed_ms"] = elapsed(start)
    return result


def run_variants(options, key, case):
    bad = key == "case4"
    data = read_json(case / ("manifest.json" if bad else "expected/variants.json"))
    items = rows(data, "variants", "cases", "fixtures", "items", "tests")
    if bad and not items:
        raise ValueError("Case 4 manifest 没有测试条目")
    if len({str(row["id"]) for row in items}) != len(items):
        raise ValueError("重复的变体 id")
    covered = set()
    for row in items:
        for cmd in commands(row):
            if not bad:
                covered.update(rule_ids(cmd.get("expect", {})))
    # Independent processes share no output paths. Collect in manifest order.
    with ThreadPoolExecutor(max_workers=min(4, os.cpu_count() or 1)) as pool:
        jobs = [pool.submit(variant, options, key, case, row, options.selfcheck and (bad or i < 2))
                for i, row in enumerate(items)]
        results = [job.result() for job in jobs]
    failures = [r for r in results if r["failures"]]
    skipped = [r["id"] for r in results if not r["failures"] and any("skipped" in s for s in r["steps"])]
    stats = dict(total=len(items), passed=len(items)-len(failures)-len(skipped),
                 failed=[r["id"] for r in failures], skipped=skipped,
                 selfchecked=sum(r["selfchecked"] for r in results), items=results)
    if bad:
        steps = [s for r in results for s in r["steps"]]
        stats.update(exit5=sum(s.get("exit") == 5 for s in steps),
                     tracebacks=sum(bool(s.get("traceback")) for s in steps))
    return stats, [r["id"]+": "+msg for r in failures for msg in r["failures"]], covered


def pcb_file(folder):
    boards = list(folder.rglob("*.epcb2"))
    if len(boards) != 1:
        raise ValueError("compat 工程应含一份 .epcb2")
    return boards[0]


def segment(body):
    return [[body[p+"X"]*.0254, body[p+"Y"]*.0254] for p in ("start", "end")]


def same_segment(body, points):
    actual = segment(body)
    return any(all(math.dist(a, b) <= .001 for a, b in zip(actual, pair))
               for pair in (points, points[::-1]))


def diff_compat(good, faulted):
    """Verify source deltas, ignoring generated archives which follow the geometry."""
    from eprj3_signoff.records import iter_records

    def sources(folder):
        return {p.relative_to(folder): ziputil.sha256_file(p) for p in folder.rglob("*")
                if p.is_file() and p.suffix.lower() not in (".zip", ".epcb2")}

    if sources(good) != sources(faulted):
        raise ValueError("compat 非 PCB 源文件存在额外差异")
    left, right = list(iter_records(pcb_file(good))), list(iter_records(pcb_file(faulted)))
    if len(left) != len(right)+1:
        raise ValueError("compat 应只删除一段铜线")
    removed = resized = False
    pos = 0
    for rec in left:
        b = rec.body or {}
        other = right[pos] if pos < len(right) else None
        if other and (rec.header, rec.body) == (other.header, other.body):
            pos += 1
            continue
        if rec.type != "LINE" or b.get("layerId") != 1:
            raise ValueError("compat 非预期记录差异")
        net = b.get("netName", b.get("net"))
        if net == "V5" and not removed and same_segment(b, [[18, 10], [22, 10]]):
            removed = True
            continue
        if (net == "V33" and not resized and other and rec.header == other.header
                and same_segment(b, [[9, 6], [16, 6]])
                and math.isclose(b["width"]*.0254, .30, abs_tol=.001)
                and math.isclose(other.body["width"]*.0254, .16, abs_tol=.001)
                and dict(b, width=other.body["width"]) == other.body):
            resized = True
            pos += 1
            continue
        raise ValueError("compat 非预期 LINE 差异")
    if not (removed and resized):
        raise ValueError("compat 缺少指定的断路或窄颈变体")
    return True


def defect_matches(want, issue):
    if any(want[k] != issue.get(k) for k in ("rule_id", "severity", "confidence") if k in want):
        return False
    for key in ("designators", "nets"):
        if key in want and sorted(want[key]) != sorted(issue.get(key, [])):
            return False
    if "xy_mm" in want:
        xy = want["xy_mm"]
        if not any(math.dist(xy, [loc["x_mm"], loc["y_mm"]]) <= want.get("xy_tol_mm", .5)
                   for loc in issue.get("locations", []) if loc.get("x_mm") is not None):
            return False
    for key, expected in want.get("key", {}).items():
        value = issue.get("evidence", {}).get(key)
        if isinstance(expected, (float, int)):
            tolerance = .2 if key == "min_gap_to_source_mm" else .0001
            if value is None or not math.isclose(value, expected, abs_tol=tolerance):
                return False
        elif value != expected:
            return False
    return True


def canonical_op(root, action):
    """Pin a resize to the exact trace; a net-only predicate would resize the whole rail."""
    from eprj3_signoff.records import iter_records

    op = dict(action, file="pcb", op=action.get("action", action.get("op")))
    if op["op"] not in ("add_trace", "resize_trace", "add_line", "resize_line"):
        raise ValueError("未知 compat 修复动作")
    if "from" in op and "to" in op:
        op.setdefault("points", [op["from"], op["to"]])
    if op["op"].startswith("resize") and "points" in op:
        matches = [rec.body for rec in iter_records(pcb_file(root/"good"))
                   if rec.type == "LINE" and rec.body and rec.body.get("netName") == op["net"]
                   and rec.body.get("layerId") == op["layer"] and same_segment(rec.body, op["points"])]
        if len(matches) != 1:
            raise ValueError("无法明确定位待改宽的 LINE")
        op["pred"] = {k: matches[0][k] for k in ("netName", "layerId", "startX", "startY", "endX", "endY")}
    return op


def compat_check(options, case, good):
    spec = read_json(case / "expected/faulted.json")
    stats = dict(good_exit=good.get("check", {}).get("exit"), faulted_total=2,
                 faulted_detected=0, fix_recheck_exit=None)
    errors = []
    if stats["good_exit"] != 0:
        errors.append("compat good check 未通过")
    diff_compat(case/"good", case/"faulted")
    if len(spec["defects"]) != 2 or len(spec["canonical_fix_actions"]) != 2:
        raise ValueError("compat 应恰有两个缺陷和两个修复动作")
    with scratch(options, "compat") as work:
        copy_base(case, work, "faulted")
        paths = placeholders(work, "compat", work/"deliver")
        argv = spec.get("argv", ["check", "{proj}", "--rules", "{rules}", "--json", "--compact"])
        step, failed, data = execute(options, paths, dict(argv=argv, expect={"exit_code": 1}))
        errors.extend(failed)
        stats["faulted_exit"] = step["exit"]
        issues = list(data.get("issues", []))
        for want in spec["defects"]:
            hit = next((i for i in issues if defect_matches(want, i)), None)
            if hit:
                stats["faulted_detected"] += 1
                issues.remove(hit)
            else:
                errors.append("compat 缺陷证据不符 "+want["rule_id"])
        if issues:
            errors.append("compat 有额外缺陷")
        casegen.apply_ops(work, [canonical_op(work, a) for a in spec["canonical_fix_actions"]])
        step, failed, _ = execute(options, paths, dict(argv=argv, expect={"exit_code": 0, "exact_rules": []}))
        stats["fix_recheck_exit"] = step["exit"]
        errors.extend(failed)
    return stats, errors


def run_case(options, key):
    start = perf_counter()
    case = options.repo / "cases" / CASES[key]
    item = dict(id=case.name, good={}, variants=dict(total=0, passed=0, failed=[]), failures=[])
    covered = set()
    try:
        if not case.is_dir():
            raise ValueError("缺少案例目录 "+case.name)
        if key != "case4":
            item["good"], errors, good_rules = baseline(options, key, case)
            item["failures"].extend(errors)
            covered.update(good_rules)
        if key == "compat":
            item["compat"], errors = compat_check(options, case, item["good"])
        else:
            item["variants"], errors, variant_rules = run_variants(options, key, case)
            covered.update(variant_rules)
        item["failures"].extend(errors)
    except INPUT_ERRORS as exc:
        item["failures"].append(str(exc))
    item["elapsed_ms"] = elapsed(start)
    return item, covered


def run_all(repo_root=ROOT, cases=None, *, out=None, keep=False, selfcheck=False, timeout=30,
            verbose=False, no_deliver=False):
    start = perf_counter()
    repo = Path(repo_root).resolve()
    selected = parse_cases(cases)
    out = protected(repo, Path(out) if out is not None else repo/"out/cases")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("--timeout 需要正数")
    if out.exists() and not out.is_dir():
        raise ValueError("--out 需要目录")
    options = Options(repo, out, keep, selfcheck, timeout, verbose, no_deliver)
    result = dict(schema="eprj3-signoff/cases-summary@1", result="FAIL", budget_ms=BUDGET_MS,
                  cases=[], case4={}, compat={}, failures=[])
    covered = set()
    before = snapshot(repo)
    try:
        for key in selected:
            protected(repo, out/CASES[key]/"deliver")
            item, rules = run_case(options, key)
            covered.update(rules)
            result["failures"].extend(key+": "+msg for msg in item["failures"])
            if key == "case4":
                result["case4"] = dict(item["variants"], elapsed_ms=item["elapsed_ms"])
            else:
                result["cases"].append(item)
                if key == "compat":
                    result["compat"] = item.get("compat", {})
    finally:
        result["readonly_ok"] = before == snapshot(repo)
    if not result["readonly_ok"]:
        result["failures"].append("READONLY_VIOLATION: cases/ 内容或 Git 状态发生变化")
    missing = sorted(FROZEN_RULE_IDS-covered)
    result["coverage"] = dict(covered=len(FROZEN_RULE_IDS)-len(missing),
                              total=len(FROZEN_RULE_IDS), missing=missing)
    if set(BOARDS).issubset(selected) and missing:
        result["failures"].append("覆盖矩阵缺少 "+", ".join(missing))
    result["total_elapsed_ms"] = elapsed(start)
    result["budget_ok"] = result["total_elapsed_ms"] < BUDGET_MS
    if not result["failures"]:
        result["result"] = "PASS"
    return result


def markdown(summary):
    def counts(step):
        return f"{step['errors']}/{step['warns']}" if "errors" in step else "—"

    def ratio(values):
        return f"{values['passed']}/{values['total']}"

    lines = ["| 案例 | good reconcile(E/W) | good check(E/W, exit) | 覆盖率 | 变体 检出/总数 | Case4 通过 | deliver HTML(KB) | gcc | 耗时(ms) |",
             "|---|---|---|---|---|---|---|---|---|"]
    for item in summary["cases"]:
        good = item["good"]
        check, bundle = good.get("check", {}), good.get("deliver", {})
        html = f"{bundle['html_bytes']/1000:.1f}" if "html_bytes" in bundle else "—"
        gcc = bundle.get("gcc", good.get("gcc", {}).get("gcc", "—"))
        coverage = {True: "完整", False: "不足"}.get(check.get("coverage_complete"), "—")
        variants = ratio(item["variants"])
        if "compat" in item:
            variants = f"{item['compat']['faulted_detected']}/2"
        lines.append(f"| {item['id']} | {counts(good.get('reconcile', {}))} | "
                     f"{counts(check)}, {check.get('exit', '—')} | {coverage} | {variants} | — | "
                     f"{html} | {gcc} | {item['elapsed_ms']} |")
    bad = summary["case4"]
    if bad:
        lines.append(f"| {CASES['case4']} | — | — | — | — | {ratio(bad)} | — | — | {bad['elapsed_ms']} |")
    coverage = summary["coverage"]
    lines.extend(["", f"coverage: {coverage['covered']}/{coverage['total']}", ""])
    lines.extend("- FAIL "+msg.replace("\n", " ") for msg in summary["failures"])
    lines.append(f"TOTAL elapsed_ms={summary['total_elapsed_ms']} (budget {BUDGET_MS}) result={summary['result']}")
    return "\n".join(lines)+"\n"


def main(argv=None, *, repo_root=ROOT):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--case", action="append", help="all, case1, case2, case3, case4, compat；可重复")
    parser.add_argument("--json", type=Path)
    parser.add_argument("--md", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--timeout", type=float, default=30, help="每个子进程超时秒数")
    for flag in ("keep", "selfcheck", "verbose", "no-deliver"):
        parser.add_argument("--"+flag, action="store_true")
    args = parser.parse_args(argv)
    try:
        repo = Path(repo_root).resolve()
        targets = [protected(repo, path) for path in (args.json, args.md) if path]
        if len(set(targets)) != len(targets):
            raise ValueError("--json 与 --md 不能写同一路径")
        summary = run_all(repo, args.case, out=args.out, keep=args.keep, selfcheck=args.selfcheck,
                          timeout=args.timeout, verbose=args.verbose, no_deliver=args.no_deliver)
        table = markdown(summary)
        sys.stdout.write(table)
        for path, content in ((args.md, table), (args.json, json.dumps(summary, ensure_ascii=False, indent=2)+"\n")):
            if path:
                protected(repo, path)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf8", newline="\n")
        return int(summary["result"] != "PASS")
    except INPUT_ERRORS as exc:
        print(f"runner error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
