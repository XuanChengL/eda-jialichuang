"""Opt-in physical analysis. Commit evidence only after checking numeric results."""
import json
from time import perf_counter

from ..manufacturing.common import finding
from ..rules.physics import SECTIONS
from . import ir_drop, mesh, network, return_path, si_pi, stackup, thermal

MODEL = "基于 2D 铜皮节点导纳网与一阶热扩散的板级快速近似物理场求解器（非 3D FEM/CFD）"
NUMERIC = (ArithmeticError, ValueError, TypeError, KeyError, IndexError)


def failed(reason):
    return dict(solve=dict(converged=False, reason=reason, iterations=0, rel_residual=None))


def finite(*values):
    # Includes derived evidence such as utilization, not just the linear system.
    json.dumps(values, allow_nan=False)


def electrical(board, grid, graphs, nets, cfg, rules, issues, gaps, summary, data):
    if not nets:
        gaps.append("SOURCE_PAD_UNRESOLVED")
        return
    if "via_plating_mm" not in cfg:
        issues.append(finding("VIA_PLATING_UNKNOWN", "未声明孔壁镀铜厚度，暂按 0.025 mm 估算",
                              "查阅工艺文件后声明 via_plating_mm", warn=True, inferred=True,
                              assumed_mm=.025, via_count=board.via_count))
    ready = {}
    for net in nets:
        try:
            if net in board.unverified:
                raise ValueError("POUR_RESULT_UNVERIFIED")
            ir_drop.boundaries(graphs[net], rules, issues)
            ready[net] = graphs[net]
        except NUMERIC as exc:
            reason = str(exc) if isinstance(exc, ValueError) else "BOUNDARY_UNRESOLVED"
            gaps.append(f"{reason}:{net}")
            summary["networks"][net] = failed(reason)
    temperature = None
    rounds = rules.get("thermal", {}).get("electro_thermal_iterations", 1)
    for cycle in range(1, rounds+1):
        pending, solved = [], {}
        data["networks"] = {}
        for net, graph in ready.items():
            graph.volts.clear()
            local = []
            try:
                report, cells = ir_drop.solve(graph, cfg, rules.get("stackup"), temperature, local)
                finite(report, cells, local)
            except NUMERIC:
                report = failed("NON_FINITE_MATRIX")
            summary["networks"][net] = report
            if report["solve"]["converged"]:
                solved[net] = graph
                data["networks"][net] = cells
                pending.extend(local)
            else:
                graph.volts.clear()
                reason = report["solve"]["reason"]
                code = reason if reason in ("NON_FINITE_MATRIX", "CURRENT_CONSERVATION_FAILED") else "PCG_NOT_CONVERGED"
                gaps.append(f"{code}:{net}")
        if "thermal" not in rules:
            break
        if len(solved) != len(nets):
            gaps.append("THERMAL_INPUT_INCOMPLETE")
            summary["thermal"] = failed("THERMAL_INPUT_INCOMPLETE")
            data["thermal"] = {}
            break
        try:
            hotspots = []
            heat, fields, updated = thermal.solve(board, grid, solved.values(), rules, hotspots)
            finite(heat, fields, hotspots)
            pending.extend(hotspots)
        except NUMERIC:
            heat, fields, updated = failed("THERMAL_NUMERIC_FAILURE"), {}, {}
        summary["thermal"] = heat
        data["thermal"] = fields
        if not heat["solve"]["converged"]:
            gaps.append("PCG_NOT_CONVERGED:thermal")
            if rounds > 1:
                pending.clear()
            break
        if temperature:
            summary["coupling_delta_c"] = max(abs(updated[k]-v) for k, v in temperature.items())
            if summary["coupling_delta_c"] <= .5:
                break
        temperature = updated
    summary["electro_thermal_iterations"] = cycle
    if summary.get("coupling_delta_c", 0) > .5:
        gaps.append("COUPLING_NOT_CONVERGED")
        pending.clear()
        summary["thermal"]["solve"]["converged"] = False
    issues.extend(pending)


def run(project, pcb, rules, issues, gaps, summary, data):
    doc = next(d for _, d, _ in project.documents if d.kind == "PCB")
    settings = rules.get("stackup", {})
    cfg = dict(rules.get("power_integrity", {}))
    if "via_plating_mm" in settings:
        cfg.setdefault("via_plating_mm", settings["via_plating_mm"])
    stack = stackup.resolve(doc, settings)
    finite(stack)
    summary["stackup"] = data["stackup"] = stack
    need_power = any(k in rules for k in ("power_integrity", "thermal", "kelvin_sense"))
    if not stack["unit_resolved"] and (need_power or "stackup" in rules):
        gaps.append("STACKUP_UNIT_AMBIGUOUS")
        issues.append(finding("STACKUP_UNIT_AMBIGUOUS", "叠层厚度单位无法裁决，暂停载流、电压与温升判定",
                              "核对铜与介质厚度并在 stackup.unit 声明 mil 或 decimm",
                              warn=True, inferred=True, blocks_current_pass=True, **stack))
    if not (need_power or rules.get("hot_loops") or rules.get("return_path")):
        return
    board = mesh.Board(project, pcb, stack)
    gaps.extend(board.gaps)
    data["board"].update(bbox_mm=board.box, thickness_mm=stack.get("thickness_mm"))
    data["layers"] = board.layers
    if "return_path" in rules:
        return_path.check(board, rules["return_path"], issues, gaps)
    nets = sorted({r["net"] for r in rules.get("rails", [])+cfg.get("sources", [])+cfg.get("loads", [])}
                  if need_power else set())
    loops = {r[key] for r in rules.get("hot_loops", []) for key in ("vin_net", "gnd_net")}
    if not stack["unit_resolved"]:
        summary["networks"].update({n: failed("STACKUP_UNIT_AMBIGUOUS") for n in nets})
        need_power = False
        nets = []
    if not nets and not loops and not need_power:
        return
    grid, graphs = network.build(board, sorted(loops.union(nets)), cfg)
    data["grid"] = dict(origin_mm=[grid.x, grid.y], step_mm=grid.h, nx=grid.nx, ny=grid.ny,
                        cell_order="ix + iy*nx", quantization=dict(voltage_mv=.1, delta_t_c=.01, j_a_mm2=.001))
    summary["grid_step_mm"] = grid.h
    if need_power:
        electrical(board, grid, graphs, nets, cfg, rules, issues, gaps, summary, data)
    for kind in ("kelvin_sense", "hot_loops"):
        for row in rules.get(kind, []):
            try:
                if kind == "kelvin_sense":
                    si_pi.kelvin(row, graphs, issues)
                else:
                    si_pi.hot_loop(row, graphs, board, issues)
            except NUMERIC:
                reason = "KELVIN_UNRESOLVED" if kind == "kelvin_sense" else "HOT_LOOP_PATH_UNRESOLVED"
                gaps.append(reason+":"+row["id"])


def analyze(project, pcb, rules, issues, coverage, gaps, path, context=None):
    start = perf_counter()
    summary = dict(description=MODEL, networks={})
    data = dict(schema="eprj3-signoff/physics@1", model="2D-FVM-1st-order", description=MODEL,
                board=dict(name=pcb.board), layers=[], grid={}, networks={}, thermal={})
    local, missing = [], []
    try:
        if SECTIONS.intersection(rules):
            run(project, pcb, rules, local, missing, summary, data)
        finite(data, summary, local)
    except NUMERIC as exc:
        reason = "NODE_BUDGET_EXCEEDED" if isinstance(exc, network.MeshLimit) else "PHYSICS_NUMERIC_FAILURE"
        missing.append(reason)
        local.clear()
        summary = dict(description=MODEL, networks={})
        data.update(board=dict(name=pcb.board), grid={}, networks={}, thermal={}, layers=[])
        data.pop("stackup", None)
    for issue in local:
        issue["evidence"]["description"] = MODEL
    issues.extend(local)
    gaps.extend(missing)
    summary["total_solve_ms"] = (perf_counter()-start)*1000
    blocking = [x for x in missing if not x.startswith(("RETURN_", "NO_VALID_STITCHING_SITE",
                                                       "REFERENCE_", "HOT_LOOP_", "KELVIN_"))]
    summary["solve"] = dict(converged=bool(summary["networks"]) and not blocking)
    if missing:
        summary.update(gaps=sorted(set(missing)), fix_hint="核对边界条件、叠层、网格连通性及迭代上限")
    coverage["power_integrity_checked"] = bool(summary["networks"]) and not blocking
    if path or context is not None:
        data.update(solve=summary["solve"], gaps=sorted(set(missing)))
    if context is not None:
        context["physics"] = data
    if path:
        path.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")),
                        encoding="utf-8")
    return summary
