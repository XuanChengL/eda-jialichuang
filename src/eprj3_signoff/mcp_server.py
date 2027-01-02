"""Sequential stdio JSON-RPC. No subprocesses, network or project edits."""
from contextlib import redirect_stdout
import difflib
import json
import logging
import re
import sys
import time

from . import RequestError, __version__
from .cli import analyze, build_parser
from .deliver import deliver
from .extract import extract_project
from .fix_plan import ACTIONS, RULES, build_fix_plan, blocking, pick, project_issue, action
from .netlist.pcb import build_pcb
from .records import find_project_index

PATH = dict(type="string", minLength=1, maxLength=4096)
BOARD = dict(type="string", maxLength=128)
GERBER = dict(type="string", maxLength=4096)
COMMON = dict(project=PATH, board=BOARD, rules=PATH)


def tool(name, description, required, **properties):
    return dict(name=name, description=description, inputSchema=dict(
        type="object", additionalProperties=False, required=required.split(), properties=properties))


TOOLS = [
    tool("inspect_project", "列出板名、器件和焊盘计数。", "project", project=PATH, board=BOARD),
    tool("check_board", "检查电路、制造与电热风险，返回精简证据。", "project rules", **COMMON,
         gerber=GERBER, max_issues=dict(type="integer", minimum=1, maximum=20, default=5)),
    tool("generate_fix_plan", "按优先级给出修复建议，不改工程。", "project rules", **COMMON,
         max_items=dict(type="integer", minimum=1, maximum=10, default=3)),
    tool("deliver_bundle", "写出六件套；诊断版不能放行。", "project rules out", **COMMON,
         gerber=GERBER, out=PATH, mcu=dict(type="string", maxLength=64)),
    tool("explain_rule", "查询规则、证据和修复方向。", "rule_id",
         rule_id=dict(type="string", pattern="^[A-Z][A-Z0-9_]{2,63}$"),
         lang=dict(type="string", enum=["zh", "en"], default="zh")),
]
SCHEMAS = {t["name"]: t["inputSchema"] for t in TOOLS}


def validate(name, args):
    if not isinstance(name, str) or name not in SCHEMAS:
        raise ValueError("unknown tool")
    schema = SCHEMAS[name]
    fields = schema["properties"]
    if not isinstance(args, dict) or args.keys()-fields.keys() or set(schema["required"])-args.keys():
        raise ValueError("invalid arguments")
    for key, value in args.items():
        field = fields[key]
        if field["type"] == "integer":
            ok = type(value) is int and field["minimum"] <= value <= field["maximum"]
        else:
            ok = (isinstance(value, str) and field.get("minLength", 0) <= len(value) <= field.get("maxLength", 4096)
                  and ("enum" not in field or value in field["enum"])
                  and ("pattern" not in field or re.fullmatch(field["pattern"], value)))
        if not ok:
            raise ValueError("invalid "+key)


def inside(root, value):
    try:
        value.encode("utf-8")
        if "\0" in value or not value:
            raise ValueError
        path = (root/value).resolve()
        if path.is_relative_to(root):
            return path
    except (OSError, ValueError, RuntimeError):
        pass
    raise RequestError(2, "E_USAGE", "invalid path or outside root")


def secure_paths(root, args):
    paths = {k: inside(root, args[k]) for k in ("project", "rules", "gerber", "out") if k in args}
    # An allowed index can still reference sources via links inside its parent.
    project = paths["project"]
    for folder in (project.parent if project.is_file() else project, paths.get("gerber")):
        if folder and folder.is_dir():
            for child in folder.rglob("*"):
                inside(root, str(child))
    return paths


def inspect(paths, board):
    path = paths["project"]
    if path.is_file() and path.suffix.lower() != ".eprj3":
        raise RequestError(2, "E_USAGE", "expected .eprj3")
    folder = path.parent if path.is_file() else path
    try:
        index = find_project_index(folder)
    except (OSError, ValueError) as exc:
        raise RequestError(2, "E_USAGE", str(exc)) from exc
    boards = extract_project(folder).boards
    files = dict(rules=None, gerber=None, bom=None, cpl=None)
    info = dict(ok=True, project=index.stem, boards=boards, files=files, hint="next: check_board")
    if board is None and len(boards) > 1:
        return dict(info, hint="select board")
    if not boards or board is not None and board not in boards:
        raise RequestError(2, "E_USAGE", "unknown board")
    profile = json.loads(index.read_text("utf-8-sig")).get("profile")
    project = extract_project(folder, electrical=True, board=board, profile=profile)
    graph = build_pcb(project)
    info.update(selected_board=graph.board, counts=dict(components=len(project.pcb), nets=len(graph.nets),
                                                       pads=len(graph.physical), schematic=bool(project.pages)))
    return info


WARN = set("""MISSING_CCODE BOM_DNP_UNKNOWN BOM_RANGE_REVERSED BOM_ENCODING_FALLBACK
CPL_FRAME_UNRESOLVED CPL_ORIGIN_OFFSET POWER_SELECTION_MISSING POWER_ASSEMBLY_UNKNOWN
INTERLOCK_DYNAMIC_UNVERIFIED POUR_RESULT_UNVERIFIED STENCIL_AREA_RATIO_LOW SILK_SOURCE_MIRROR_SUSPECT
STACKUP_UNIT_AMBIGUOUS VIA_PLATING_UNKNOWN HOT_LOOP_AREA_LARGE""".split())
VARIABLE = set("""MULTI_PART_SPLIT POWER_SOURCE_COLLISION CONNECTOR_REVERSE_SHORT CONNECTOR_POWER_GND_SWAP
CONNECTOR_VOLTAGE_CONFLICT EN_FLOATING KELVIN_SENSE_ERROR""".split())


def explain(rule_id, lang="zh"):
    if rule_id not in RULES:
        return dict(code="UNKNOWN_RULE_ID", suggestions=difflib.get_close_matches(rule_id, RULES, 3))
    module, summary, english, hint = RULES[rule_id]
    kind, keys = ACTIONS.get(rule_id, ("manual_inspect", "designators nets"))
    severity = "ERROR|WARN" if rule_id in VARIABLE else "WARN" if rule_id in WARN else "ERROR"
    confidence = "CONFIRMED"
    if rule_id in VARIABLE or rule_id in {"STENCIL_AREA_RATIO_LOW", "VIA_CURRENT_OVERLOAD", "IPC2221_NECK_BOTTLENECK", "IR_DROP_EXCEEDED"}:
        confidence = "CONFIRMED|INFERRED"
    if rule_id in {"HOT_LOOP_AREA_LARGE", "KELVIN_SENSE_ERROR", "THERMAL_HOTSPOT_EXCEEDED"} or (
            rule_id in WARN and rule_id not in {"POWER_SELECTION_MISSING", "STENCIL_AREA_RATIO_LOW"}):
        confidence = "INFERRED"
    criteria = {
        "IPC2221_NECK_BOTTLENECK": "I>capacity_a, I>=neck_min_current_a",
        "VIA_CURRENT_OVERLOAD": "current_a > limit_a",
        "IR_DROP_EXCEEDED": "max_drop_mv > limit_mv",
        "HOT_LOOP_AREA_LARGE": "area_mm2 > limit_mm2",
        "THERMAL_HOTSPOT_EXCEEDED": "max_delta_t_c > max_temp_rise_c or max_temp_c > limit",
        "KELVIN_SENSE_ERROR": "error_mv>max_error_mv or error_pct>max_error_pct",
    }
    return dict(rule_id=rule_id, severity=severity, confidence=confidence, summary=english if lang == "en" else summary,
                criteria=criteria.get(rule_id, english if lang == "en" else summary), evidence_keys=keys.split(),
                fix=kind if lang == "en" else kind+" · "+hint,
                caveat="Recheck on board." if lang == "en" else "按本板规则复检，不能替代实测。")


def compact(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def estimate(text):
    return max(len(text), (len(text.encode())+2)//3)


def brief(value, width=64):
    if isinstance(value, float):
        # Round for display only. CLI evidence and calculations keep full precision.
        return float(f"{value:.7g}")
    if isinstance(value, tuple):
        value = list(value)
    if isinstance(value, dict):
        return {k: brief(v, width) for k, v in value.items() if v is not None and v != []}
    if isinstance(value, list):
        return [brief(v, width) for v in value[:4]]
    if isinstance(value, str) and len(value) > width:
        return value[:width-1]+"…"
    return value


def fit(payload):
    """Reduce display only. Keep the verdict, counts and action type even for adversarial names."""
    def fits():
        return estimate(compact(payload)) <= 1100

    if fits():
        return compact(payload)
    # Prefer retaining all distinct faults over repeated follow-up directions.
    if "items" in payload:
        for item in payload["items"]:
            item.pop("verify", None)
            if "connections" in item.get("params", {}):
                item.get("target", {}).pop("component_bbox_mm", None)
        if fits():
            return compact(payload)
    if "issues" in payload:
        payload.pop("hint", None)
        if fits():
            return compact(payload)
    counts = payload.get("counts", payload)
    counts["truncated"] = True
    for key in ("issues", "items", "skipped", "boards"):
        rows = payload.get(key, [])
        while len(rows) > 1 and not fits():
            rows.pop()
            if key == "issues":
                counts["shown"] = len(rows)
    if fits():
        return compact(payload)
    for key in ("issues", "items"):
        for row in payload.get(key, []):
            row.pop("target", None)
            row.pop("params", None)
            row.pop("key", None)
    if "coverage" in payload:
        payload["coverage"]["gaps"] = payload["coverage"].get("gaps", [])[:1]
    if not fits() and "blocking" in payload:
        payload["blocking_total"] = len(payload["blocking"])
        payload["blocking"] = payload["blocking"][:5]
    if fits():
        return compact(payload)
    for size in (120, 48, 24):
        value = compact(brief(payload, size))
        if estimate(value) <= 1100:
            return value
    return compact(dict(pick(payload, "ok code status exit_code delivered"), truncated=True))


def short_row(row):
    loc = (row.get("locations") or [row.get("location", {})])[0]
    item = dict(**pick(row, "id rule_id severity confidence nets"), refs=row["designators"])
    if "x_mm" in loc:
        item["xy"] = [loc["x_mm"], loc["y_mm"]]
    if loc.get("layer_id") is not None:
        item["layer"] = loc["layer_id"]
    return brief(item)


def triage(issues):
    """Blocking issues first, then the rest; stable within each group.

    Returns (report_number, issue) pairs so the I<n> ids still point at the
    issue's position in the full CLI report.
    """
    return sorted(enumerate(issues, 1), key=lambda p: (not blocking(p[1]), p[0]))


def execute(root, name, args):
    if name == "explain_rule":
        return explain(**args)
    paths = secure_paths(root, args)
    if name == "inspect_project":
        return inspect(paths, args.get("board"))
    sub = {"check_board": "check", "generate_fix_plan": "fix-plan", "deliver_bundle": "deliver"}[name]
    # Parse trusted placeholders only; paths and board names cannot inject CLI options.
    opts = build_parser().parse_args([sub, "."] + (["--out", "."] if sub == "deliver" else []))
    vars(opts).update(args, **paths)
    opts.max_issues = None
    start = time.monotonic()
    result, ctx, code = analyze(opts)
    if sub == "deliver":
        d = deliver(result, ctx, opts, code)
        return dict(delivered=True, ok=d["exit_code"] == 0, status=d["status"], exit_code=d["exit_code"],
                    out=d["out_dir"], files=[a["name"] for a in d["artifacts"]], html_bytes=d["html"]["bytes"],
                    blocking=d["blocking_rule_ids"], skipped=[s["reason"] for s in d["skipped"]])
    block = sorted({i["rule_id"] for i in result["issues"] if blocking(i)})
    out = dict(ok=True, status=result["status"], blocking=block)
    if sub == "fix-plan":
        plan = build_fix_plan(result, ctx, args.get("max_items", 3))
        items = []
        for row in plan["plan"]:
            a = row["fix_action"]
            items.append(dict(short_row(row), action=a["kind"], target=brief(a["target"]),
                              params=brief(a["parameters"]), instruction=a["instruction"][:110],
                              verify="check_board(after patch)"))
        return dict(out, items=items, truncated=plan["summary"]["truncated"])
    issues = []
    # Show blocking faults before bulk warnings (e.g. missing C codes) so an
    # agent sees the location of every ERROR in the first call.
    for n, i in triage(result["issues"])[:args.get("max_issues", 5)]:
        row = project_issue(i, n)
        a = action(row, i.get("evidence", {}))
        issues.append(dict(short_row(row), key=brief(row["key_numbers"]),
                           fix=(a["kind"]+" · "+a["instruction"])[:120]))
    stats = result["summary"]
    counts = dict(pick(stats, "errors warnings"), total=len(result["issues"]), shown=len(issues),
                  truncated=len(issues)<len(result["issues"]))
    coverage = pick(result["coverage"], "complete power_integrity_checked gaps")
    coverage["thermal_checked"] = bool(stats.get("power_integrity", {}).get("thermal", {}).get("solve", {}).get("converged"))
    return dict(out, exit_code=code, counts=counts, coverage=coverage, issues=issues,
                timings_ms=dict(total=round((time.monotonic()-start)*1000)), hint="generate_fix_plan or deliver_bundle")


def call(root, name, args):
    try:
        payload = execute(root, name, args)
        text = fit(payload)
    except RequestError as exc:
        payload = dict(code=exc.name, message=str(exc)[:220])
        text = fit(payload)
    except (OSError, ValueError, OverflowError, TypeError, AttributeError) as exc:
        payload = dict(code="E_PARSE", message=str(exc)[:220])
        text = fit(payload)
    except Exception:
        logging.exception("tool failure")
        payload = dict(code="E_INTERNAL")
        text = compact(payload)
    return dict(content=[dict(type="text", text=text)], isError="code" in payload)


def error(code, message, ident=None):
    return dict(jsonrpc="2.0", id=ident, error=dict(code=code, message=message))


class Session:
    def __init__(self, root):
        self.root = root
        self.initialized = False

    def respond(self, request):
        if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or not isinstance(request.get("method"), str):
            return error(-32600, "Invalid Request")
        if "id" not in request:
            return None
        ident, method = request["id"], request["method"]
        if type(ident) not in (type(None), str, int, float):
            return error(-32600, "Invalid Request")
        params = request.get("params", {})
        if not isinstance(params, dict):
            return error(-32602, "Invalid params", ident)
        if method == "initialize":
            v = params.get("protocolVersion")
            self.initialized = True
            result = dict(protocolVersion=v if v in ("2024-11-05", "2025-03-26") else "2025-06-18",
                          capabilities=dict(tools=dict(listChanged=False)),
                          serverInfo=dict(name="eprj3-signoff", version=__version__),
                          instructions="先选板检查，再生成修复建议，人工修改后复检。诊断版不得放行。")
        elif method == "ping":
            result = {}
        elif method.startswith("tools/") and not self.initialized:
            return error(-32002, "Not initialized", ident)
        elif method == "tools/list":
            result = dict(tools=TOOLS)
        elif method == "tools/call":
            name, args = params.get("name"), params.get("arguments", {})
            try:
                validate(name, args)
            except ValueError as exc:
                return error(-32602, str(exc), ident)
            result = call(self.root, name, args)
        else:
            return error(-32601, "Method not found", ident)
        return dict(jsonrpc="2.0", id=ident, result=result)


def frames(stream):
    legacy = None
    while line := stream.readline():
        if not line.strip():
            continue
        header = line.strip().lower().startswith(b"content-length:")
        if legacy is None:
            legacy = header
        if not header:
            yield legacy, b"" if legacy else line
            continue
        while stream.readline() not in (b"", b"\r\n", b"\n"):
            pass
        try:
            size = int(line.split(b":", 1)[1])
            if not 0 < size <= 8_388_608:
                raise ValueError
        except ValueError:
            yield legacy, b""
            continue
        body = stream.read(size)
        yield legacy, body if legacy and len(body) == size else b""


def serve(root, level):
    logging.basicConfig(level=level.upper(), stream=sys.stderr)
    session = Session(root)
    proto_out = sys.stdout.buffer
    with redirect_stdout(sys.stderr):
        for legacy, body in frames(sys.stdin.buffer):
            try:
                request = json.loads(body.decode("utf-8"))
                compact(request).encode("utf-8")
                response = session.respond(request)
            except (ValueError, RecursionError):
                response = error(-32700, "Parse error")
            except Exception:
                logging.exception("request failure")
                response = error(-32603, "Internal error")
            if response is not None:
                data = compact(response).encode("utf-8")
                proto_out.write((f"Content-Length: {len(data)}\r\n\r\n".encode()+data) if legacy else data+b"\n")
                proto_out.flush()
    return 0
