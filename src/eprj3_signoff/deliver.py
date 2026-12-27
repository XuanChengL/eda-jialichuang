"""Build all artifacts before publishing. Only fixed output files may be replaced."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shlex
import tempfile

from . import RequestError, __version__, pins, sop, workbench
from .cli import full_report
from .fix_plan import blocking, pick, project_issue
from .physics import MODEL
from .records import list_source_files

FILES = {"signoff_report.html": "html", "power_up_sop.md": "sop", "board_pins.h": "header",
         "report.json": "report", "physics.json": "physics", "manifest.json": "manifest"}
BUDGET = 1_000_000


def destinations(args, index):
    try:
        out = args.out.resolve()
        paths = {name: out/name for name in FILES}
        if out.is_relative_to(index.parent) or out.exists() and not out.is_dir():
            raise ValueError("输出目录必须在工程外且不能是普通文件")
        if args.physics_out:
            extra = args.physics_out
            if extra.is_symlink() or extra.resolve() in paths.values() or extra.resolve() == out:
                raise ValueError("额外物理场路径与交付文件冲突")
            if not extra.parent.is_dir() and extra.parent.resolve() != out:
                raise ValueError("额外物理场输出父目录不存在")
            paths["extra"] = extra.resolve()
        for path in paths.values():
            if (path.is_symlink() or path.exists() and not path.is_file()
                    or path.is_relative_to(index.parent)
                    or path.suffix.lower() in (".eprj3", ".epcb2", ".esch2", ".epan2")):
                raise ValueError("无效输出路径或试图覆盖工程")
            for f in (args.rules, args.bom, args.cpl, args.gerber):
                if f and (path.is_relative_to(f.resolve()) or path.exists() and path.samefile(f)):
                    raise ValueError("交付文件不能覆盖检查输入")
        return paths
    except (OSError, ValueError, RuntimeError) as exc:
        raise RequestError(2, "E_OUTPUT", str(exc)) from exc


def publish(paths, payloads):
    staged, saved, installed = {}, {}, []
    try:
        for name, path in paths.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
                staged[path] = Path(f.name)
                f.write(payloads["physics.json" if name == "extra" else name])
        for path, temp in staged.items():
            if path.exists():
                # Preserve a rollback copy without a gap in readers' view of the old file.
                with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
                    saved[path] = Path(f.name)
                    f.write(path.read_bytes())
            os.replace(temp, path)
            installed.append(path)
    except BaseException:
        for path in reversed(installed):
            if path in saved:
                os.replace(saved[path], path)
            else:
                path.unlink(missing_ok=True)
        raise
    finally:
        for temp in (*staged.values(), *saved.values()):
            temp.unlink(missing_ok=True)


def encode(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def input_files(ctx, args):
    index = ctx["index"]
    files = {f.relative_to(index.parent).as_posix(): f for f in [index, *list_source_files(index.parent)]}
    inputs = {"project": index.name}
    for key in ("rules", "gerber", "bom", "cpl"):
        path = getattr(args, key)
        inputs[key] = str(path) if path else None
        if path:
            if path.is_dir():
                for f in sorted(path.rglob("*")):
                    if f.is_file():
                        files[key+"/"+f.relative_to(path).as_posix()] = f
            else:
                files[key+"/"+path.name] = path
    inputs["sha256"] = {key: digest(f.read_bytes()) for key, f in files.items()}
    inputs["rules_sha256"] = inputs["sha256"]["rules/"+args.rules.name] if args.rules else None
    return inputs


def invocation(args):
    tokens = ["eprj3-signoff", "deliver", shlex.quote(str(args.project))]
    for key, value in vars(args).items():
        if key in {"func", "command", "project", "json", "compact", "physics_out"} or value is None or value is False:
            continue
        tokens.append("--"+key.replace("_", "-"))
        if key == "out":
            tokens.append("<OUT_DIR>")
        elif value is not True:
            values = value if isinstance(value, list) else [value]
            tokens.extend(shlex.quote(str(v)) for v in values)
    return " ".join(tokens)


def normalize_times(value):
    if isinstance(value, dict):
        for k, v in value.items():
            if k in ("elapsed_ms", "total_solve_ms") and isinstance(v, float):
                value[k] = None
            else:
                normalize_times(v)
    elif isinstance(value, list):
        for v in value:
            if isinstance(v, dict):
                normalize_times(v)


def deliver(result, ctx, args, code):
    header, mcu, skipped, skipped_pins = pins.generate(
        ctx["project"], ctx["board"], result["project"], args.mcu)
    paths = ctx["paths"]
    coverage = result["coverage"]
    if any(item["reason"] == "MCU_PIN_NET_CONFLICT" for item in skipped):
        coverage["gaps"].append("MCU_PIN_NET_CONFLICT")
        coverage["complete"] = False
        code = code or (1 if args.strict else 4 if args.require_coverage else 0)
        result["status"] = "FAIL" if code else "WARN"
    inputs = input_files(ctx, args)
    epoch = os.environ.get("SOURCE_DATE_EPOCH")
    if epoch is not None:
        normalize_times(result)
        normalize_times(ctx["physics"])
    timestamp = datetime.fromtimestamp(int(epoch), timezone.utc) if epoch else datetime.now(timezone.utc)
    meta = dict(**pick(result, "project board status"), tool_version=__version__,
                generated_at=timestamp.isoformat(timespec="seconds"),
                disclaimer=MODEL+"。静态产物不替代实板动态验证。")
    bundle_id = digest(encode([inputs["sha256"], result["board"]]))[:16]
    issues = [project_issue(i, n) for n, i in enumerate(result["issues"], 1)]
    power = sop.stages(result, ctx)
    blocked = sorted({i["rule_id"] for i in result["issues"] if blocking(i)})
    page = workbench.render(dict(meta, bundle_id=bundle_id, title=args.title or
                                 f"{result['project']} / {result['board']}"), result, ctx,
                            issues, power, bool(args.gerber))
    html = dict(bytes=len(page), budget_bytes=BUDGET, within_budget=len(page) < BUDGET,
                embedded_physics=True, views=5)
    if len(page) >= BUDGET:
        html["warning"] = "HTML_SIZE_TARGET_EXCEEDED"
        skipped.append(dict(artifact="signoff_report.html", reason=html["warning"]))
    payloads, artifacts = {}, {}

    def add(key, data):
        payloads[key] = data
        artifacts[key] = dict(bytes=len(data), sha256=digest(data))

    add("signoff_report.html", page)
    add("board_pins.h", header.encode())
    add("report.json", encode(full_report(result, ctx["project"])))
    add("physics.json", encode(ctx["physics"]))
    add("power_up_sop.md", sop.render(meta, power, issues, inputs["sha256"], artifacts,
                                    coverage, invocation(args)).encode())
    summary = dict(**pick(result["summary"], "errors warnings total_issues"), coverage=coverage)
    common = dict(meta, schema="eprj3-signoff/deliver@1", command="deliver", exit_code=code,
                  html=html, skipped=skipped, skipped_pins=skipped_pins, mcu_selection=mcu,
                  blocking_rule_ids=blocked, summary=summary)
    manifest = dict(common, inputs=inputs, artifacts=artifacts, strict=args.strict,
                    require_coverage=args.require_coverage, coverage=coverage, physical_model="2D-FVM-1st-order")
    # Self-hash belongs in the response only, avoiding a recursive manifest digest.
    add("manifest.json", encode(manifest))
    try:
        publish(paths, payloads)
    except OSError as exc:
        raise RequestError(2, "E_OUTPUT", str(exc)) from exc
    return dict(common, out_dir=str(paths["manifest.json"].parent),
                artifacts=[dict(name=k, path=str(paths[k]), kind=kind, **artifacts[k])
                           for k, kind in FILES.items()])
