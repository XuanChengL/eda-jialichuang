"""Dirichlet elimination in voltage-drop coordinates and electrical evidence."""
from collections import defaultdict
from math import dist, isfinite
from time import perf_counter

from ..manufacturing.common import finding
from .mesh import MIL
from .reduce import solve_network
from .stackup import rho


def capacity(area, k=.024, rise=10.):
    return k*rise**.44*(area/MIL**2)**.725


def boundaries(graph, rules, issues):
    net = graph.net
    cfg = rules.get("power_integrity", {})
    rail = next((r for r in rules.get("rails", []) if r["net"] == net), {})
    sources = [r for r in cfg.get("sources", []) if r["net"] == net]
    loads = [r for r in cfg.get("loads", []) if r["net"] == net]
    if not sources:
        refs = {r["ref"] for r in rules.get("converters", []) if r["output"] == net}
        sources = [dict(ref=r, pin=p) for r, p in graph.pads if r in refs]
        graph.inferred = True
    if not sources:
        raise ValueError("SOURCE_PAD_UNRESOLVED")
    volts = [r.get("voltage_v", rail.get("voltage_v")) for r in sources]
    if None in volts or max(volts)-min(volts) > 1e-6:
        raise ValueError("SOURCE_VOLTAGE_UNRESOLVED")
    graph.nominal = volts[0]
    origin = {(r["ref"], str(r["pin"])) for r in sources}
    if origin - graph.pads.keys():
        raise ValueError("SOURCE_PAD_UNRESOLVED")
    graph.sources = {graph.pads[key] for key in origin}
    graph.load_kind = "DECLARED" if loads else "INFERRED"
    if not loads:
        keys = graph.pads.keys()-origin
        if "current_a" not in rail or not keys:
            raise ValueError("LOAD_CURRENT_UNSPECIFIED")
        graph.inferred = True
        loads = [dict(ref=r, pin=p, current_a=rail["current_a"]/len(keys)) for r, p in sorted(keys)]
    graph.load_refs = defaultdict(list)
    graph.pad_currents = defaultdict(float)
    for row in loads:
        key = row["ref"], str(row["pin"])
        if key not in graph.pads:
            raise ValueError("LOAD_PAD_UNRESOLVED")
        u = graph.pads[key]
        graph.loads[u] += row["current_a"]
        graph.pad_currents[key] += row["current_a"]
        graph.load_refs[u].append(key[0])
    roots = {graph.root(u) for u in graph.sources}
    groups = defaultdict(list)
    for u in range(len(graph.nodes)):
        groups[graph.root(u)].append(u)
    graph.active = [u for root in sorted(roots) for u in groups[root]]
    missing = {graph.root(u) for u, current in graph.loads.items() if current} - roots
    for root in sorted(missing):
        nodes = groups[root]
        refs = sorted({r for u in nodes for r in graph.load_refs.get(u, [])})
        x, y = zip(*(graph.xy[u] for u in nodes))
        gap = min(dist(graph.xy[u], graph.xy[v]) for u in nodes for v in graph.active)
        load_coords = [graph.xy[u] for u in nodes if u in graph.loads]
        nearest = [min(graph.active, key=lambda v: dist(p, graph.xy[v])) for p in load_coords]
        endpoints = [graph.xy[v] for v in nearest]
        # Report an existing width only for an unambiguous same-layer LINE end.
        # This is context for the reviewer, not permission to bridge the gap.
        extra = {}
        if len(nearest) == 1 and {graph.nodes[u][0] for u in nodes} == {graph.nodes[nearest[0]][0]}:
            widths = {2*c.shape.r for c, _ in graph.board.traces[net]
                      if c.kind == "LINE" and c.layer == graph.nodes[nearest[0]][0]
                      and min(dist(endpoints[0], p) for p in (c.shape.a, c.shape.b)) < 1e-5}
            if len(widths) == 1:
                extra["source_trace_width_mm"] = next(iter(widths))
        issues.append(finding("POWER_PATH_DISCONNECTED", "含负载的铜连通分量缺少电源",
                              "检查断线、热焊盘辐条与过孔落层，补齐供电铜路径", nets=[net], refs=refs,
                              locations=[dict(x_mm=p[0], y_mm=p[1]) for p in load_coords],
                              net=net, component_nodes=len(nodes), load_refs=refs,
                              load_coords_mm=load_coords, nearest_source_mm=endpoints,
                              component_bbox_mm=[min(x), min(y), max(x), max(y)],
                              min_gap_to_source_mm=gap, layers=sorted({graph.nodes[u][0] for u in nodes}), **extra))
    if missing:
        raise ValueError("POWER_PATH_DISCONNECTED")


def solve(graph, config, stack, temperature, issues):
    start = perf_counter()
    # Collapse unknown-diameter plated pads to ideal equipotential anchors.
    representative = list(range(len(graph.nodes)))

    def root(u):
        while representative[u] != u:
            representative[u] = representative[representative[u]]
            u = representative[u]
        return u

    if graph.ideal:
        for edge in graph.edges:
            if edge.kind == "ideal":
                representative[root(edge.u)] = root(edge.v)
    fixed = {root(u) for u in graph.sources}
    free = {u: i for i, u in enumerate(u for u in graph.active if root(u) == u and u not in fixed)}
    diag = [0.]*len(free)
    rows = [[] for _ in free]
    rhs = [0.]*len(free)
    for u, load in graph.loads.items():
        if root(u) in free:
            rhs[free[root(u)]] += load
    edges = []
    base = rho(config=stack)
    for edge in graph.edges:
        u, v = root(edge.u), root(edge.v)
        if u == v or (u not in free and u not in fixed):
            continue
        resistivity = base
        if temperature:
            t = (temperature[graph.nodes[u][1:]]+temperature[graph.nodes[v][1:]])/2
            resistivity = rho(t, stack)
        g = edge.area/(1000*resistivity*edge.length)
        if not isfinite(g) or g <= 0:
            raise ValueError("NON_FINITE_MATRIX")
        edges.append((edge, g))
        for a, b in ((u, v), (v, u)):
            if a in free:
                i = free[a]
                diag[i] += g
                if b in free:
                    rows[i].append((free[b], -g))
    for i, row in enumerate(rows):
        row.append((i, diag[i]))
    # The source-current budget is tighter than the default PCG tolerance.
    result = solve_network(rows, diag, rhs, min(config.get("pcg_rel_tol", 1e-5), 1e-7),
                           config.get("pcg_max_iter", 500))
    info = dict(result.metrics(), nodes=len(graph.nodes), edges=len(edges), free_nodes=len(free),
                elapsed_ms=(perf_counter()-start)*1000)
    summary = dict(solve=info, voltage_v=graph.nominal, loads_source=graph.load_kind,
                   vias_dangling=graph.dangling, ideal_barrels=graph.ideal)
    if not result.converged:
        return summary, {}
    drop = {u: 0. if root(u) in fixed else result.x[free[root(u)]] for u in graph.active}
    source = sum(load for u, load in graph.loads.items() if root(u) in fixed)
    total = sum(graph.loads.values())
    for e, g in edges:
        e.current = g*(drop[e.v]-drop[e.u])
        source += e.current*((root(e.u) in fixed)-(root(e.v) in fixed))
    if not all(map(isfinite, (total, source))) or abs(source-total) > 1e-6*max(total, 1e-9):
        info.update(converged=False, reason="CURRENT_CONSERVATION_FAILED")
        return summary, {}
    graph.volts = {u: graph.nominal-d for u, d in drop.items()}
    worst = max(drop, key=lambda u: (drop[u], u in graph.load_refs))
    peak = drop[worst]
    summary.update(max_drop_mv=peak*1000, min_voltage_v=graph.volts[worst],
                   total_load_current_a=total, source_current_a=source,
                   current_balance_error_a=abs(source-total), current_conserved=True,
                   worst_cell=graph.nodes[worst])
    graph.power.clear()
    currents = defaultdict(complex)
    vias, necks = defaultdict(list), {}
    for e, g in edges:
        power = e.current**2/g
        if not isfinite(power):
            raise ValueError("NON_FINITE_POWER")
        for u in (e.u, e.v):
            graph.power[graph.nodes[u][1:]] += power/2
        if e.kind == "via":
            vias[e.src].append(e)
            continue
        a, b = graph.xy[e.u], graph.xy[e.v]
        direction = complex(b[0]-a[0], b[1]-a[1])
        if direction:
            j = (e.current/e.area)*(direction/abs(direction))
            currents[e.u] += j/2
            currents[e.v] += j/2
        if abs(e.current) < config.get("neck_min_current_a", .1) or e.kind == "pad":
            continue
        layer = graph.nodes[e.u][0]
        thickness = graph.thickness[layer]
        k = (config.get("ipc2221_k_outer", .048) if layer in (1, 2)
             else config.get("ipc2221_k_inner", .024))
        rise = config.get("ipc2221_delta_t_c", 10.)
        limit = capacity(e.area, k, rise)
        util = abs(e.current)/limit
        if util > 1+1e-9 and util > necks.get(e.src, {}).get("utilization", 0):
            width = e.area/thickness
            necks[e.src] = dict(edge_kind=e.kind, source_object=e.src, coords_mm=[a, b],
                                width_mm=width, required_width_mm=width*util**(1/.725), layer=layer,
                                thickness_mm=thickness, current_a=abs(e.current), capacity_a=limit,
                                utilization=util, length_mm=e.length, ipc_k=k, delta_t_c=rise)
    graph.density = {u: abs(j) for u, j in currents.items()}
    summary.update(total_power_mw=sum(graph.power.values())*1000)
    limit = config.get("max_drop_v")
    if limit is None:
        limit = config.get("max_drop_pct", 5.)*graph.nominal/100
    net = graph.net
    if peak > limit+1e-9:
        x, y = graph.xy[worst]
        k = graph.nodes[worst][0]
        issues.append(finding("IR_DROP_EXCEEDED", "供电网最大压降超限", "加宽高压降段或增加并联供电路径",
                              refs=graph.load_refs.get(worst, []), nets=[net], net=net,
                              inferred=graph.inferred, limit_mv=limit*1000, worst_location_mm=[x, y, k],
                              locations=[dict(x_mm=x, y_mm=y, layer=k)],
                              drop_pct=100*peak/graph.nominal if graph.nominal else None, **summary))
    # coords_mm locates the over-current mesh edge. Edit the original LINE,
    # never a grid-dependent fragment of it. Non-LINE edges keep their evidence.
    if necks:
        for c, src in graph.board.traces[net]:
            if c.kind == "LINE" and src in necks:
                necks[src].update(from_mm=c.shape.a, to_mm=c.shape.b)
    for neck in sorted(necks.values(), key=lambda r: -r["utilization"]):
        (ax, ay), (bx, by) = neck["coords_mm"]
        issues.append(finding("IPC2221_NECK_BOTTLENECK", "局部铜截面载流量不足",
                              f"按目标温升加宽至至少 {neck['required_width_mm']:.3f} mm",
                              inferred=graph.inferred, nets=[net], net=net,
                              locations=[dict(x_mm=(ax+bx)/2, y_mm=(ay+by)/2, layer=neck["layer"])], **neck))
    points = []
    for src, segments in vias.items():
        e = max(segments, key=lambda e: abs(e.current))
        limit = config.get("via_current_limit_a")
        if limit is None:
            limit = capacity(e.area, config.get("via_ipc_k", .024), config.get("via_ipc_delta_t_c", 10))
        xy = graph.via_xy[src]
        points.append(dict(id=src, x_mm=xy[0], y_mm=xy[1], current_a=abs(e.current), limit_a=limit))
        if abs(e.current) > limit+1e-9:
            assumed = "via_plating_mm" not in config
            issues.append(finding("VIA_CURRENT_OVERLOAD", "孔壁最大段电流超限", "增加并联过孔或核实镀铜厚度",
                                  inferred=assumed, nets=[net], net=net, via_coord_mm=xy,
                                  locations=[dict(x_mm=xy[0], y_mm=xy[1])],
                                  hole_mm=e.hole, plating_mm=config.get("via_plating_mm", .025),
                                  plating_source="ASSUMED_0.025" if assumed else "DECLARED",
                                  current_a=abs(e.current), limit_a=limit, utilization=abs(e.current)/limit,
                                  barrel_area_mm2=e.area, segments=[
                                      dict(between_layers=[graph.nodes[m.u][0], graph.nodes[m.v][0]],
                                           current_a=abs(m.current)) for m in segments]))
    voltage = {k: [] for k in graph.stack["layers"]}
    density = {k: [] for k in voltage}
    cells = {}
    for u, value in graph.volts.items():
        key = graph.nodes[u]
        old = cells.get(key, (value, 0))
        cells[key] = min(old[0], value), max(old[1], graph.density.get(u, 0))
    for (k, i, j), (v, density_value) in sorted(cells.items()):
        voltage[k].append([i, j, round(v*10000)])
        if current := round(density_value*1000):
            density[k].append([i, j, current])
    info["elapsed_ms"] = (perf_counter()-start)*1000
    return summary, dict(summary, voltage_cells=voltage, current_density_cells=density,
                         worst_drop_mv=peak*1000, vias=points)
