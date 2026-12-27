"""One board-wide steady-state sheet model, with natural convection."""
from collections import defaultdict
from math import ceil
from time import perf_counter

from ..manufacturing.common import finding
from .mesh import Grid
from .reduce import solve_network

DEFAULT = dict(ambient_c=25., h_conv_w_m2k=10., convection_faces=2, k_copper_w_mk=385.,
               k_fr4_inplane_w_mk=.30, max_temp_rise_c=40., max_temp_c=85.)


def conductance(board, grid, cfg):
    n = ceil(grid.h/.1)
    fine = Grid(board.box, grid.h/n)
    cells = ((i, j) for i in range(grid.nx) for j in range(grid.ny))
    if board.outline:
        inside = fine.raster([board.outline])
        cells = ((i, j) for i, j in cells if any(
            (r >> (i*n)) & ((1 << n)-1) for r in inside[j*n:j*n+n]))
    fr4 = board.stack["dielectric_mm"]*.001*cfg["k_fr4_inplane_w_mk"]
    conduct = dict.fromkeys(cells, fr4)
    mask = (1 << n)-1
    for k, thickness in board.stack["copper_mm"].items():
        shapes = [c.shape for c in board.copper if c.layer in (k, 12)]
        rows = fine.raster(shapes)
        if board.blocked[k]:
            rows = [r & ~b for r, b in zip(rows, fine.raster(board.blocked[k]))]
        rows += [0]*n
        coeff = thickness*.001*cfg["k_copper_w_mk"]/(n*n)
        for i, j in conduct:
            offset = i*n
            count = sum(((r >> offset) & mask).bit_count() for r in rows[j*n:j*n+n])
            conduct[i, j] += coeff*count
    return conduct


def diffuse(conduct, power, convection, tol=1e-5, max_iter=500):
    ids = {cell: i for i, cell in enumerate(conduct)}
    diag = [convection]*len(ids)
    rows = [[] for _ in ids]
    for (i, j), u in ids.items():
        a = conduct[i, j]
        for cell in ((i+1, j), (i, j+1)):
            if cell in ids:
                b = conduct[cell]
                v = ids[cell]
                g = 2*a*b/(a+b)
                diag[u] += g
                diag[v] += g
                rows[u].append((v, -g))
                rows[v].append((u, -g))
    for i, row in enumerate(rows):
        row.append((i, diag[i]))
    result = solve_network(rows, diag, [power.get(c, 0.) for c in ids], tol, max_iter)
    return result, dict(zip(ids, result.x)) if result.converged else {}


def solve(board, grid, graphs, rules, issues):
    start = perf_counter()
    settings = rules["thermal"]
    cfg = {**DEFAULT, **settings}
    power = defaultdict(float)
    for graph in graphs:
        for cell, value in graph.power.items():
            power[cell] += value
    sheet = conductance(board, grid, cfg)
    if not sheet or any(p and cell not in sheet for cell, p in power.items()):
        raise ValueError("THERMAL_DOMAIN_UNRESOLVED")
    h = cfg["h_conv_w_m2k"]*cfg["convection_faces"]*(grid.h*.001)**2
    pi = rules.get("power_integrity", {})
    result, delta = diffuse(sheet, power, h, pi.get("pcg_rel_tol", 1e-5), pi.get("pcg_max_iter", 500))
    info = dict(result.metrics(), nodes=len(sheet), elapsed_ms=1000*(perf_counter()-start))
    summary = dict(solve=info, total_power_w=sum(power.values()), ambient_c=cfg["ambient_c"],
                   assumptions=dict(cfg, declared=sorted(settings), defaulted=sorted(DEFAULT.keys()-settings.keys())),
                   model="2D-FVM-1st-order", domain="outline" if board.outline else "copper_bbox")
    if not result.converged:
        return summary, {}, {}
    worst = max(delta, key=delta.get)
    rise = delta[worst]
    peak = cfg["ambient_c"]+rise
    x, y = grid.xy(*worst)
    summary.update(max_delta_t_c=rise, mean_delta_t_c=sum(delta.values())/len(delta),
                   max_temp_c=peak, worst_cell=worst, worst_xy_mm=[x, y],
                   thresholds={k: cfg[k] for k in ("max_temp_rise_c", "max_temp_c")})
    if rise > cfg["max_temp_rise_c"] or peak > cfg["max_temp_c"]:
        issues.append(finding("THERMAL_HOTSPOT_EXCEEDED", "估算热点温升或温度超限",
                              f"在 ({x:.2f}, {y:.2f}) mm 附近加宽铜皮或增加散热过孔",
                              inferred=True, locations=[dict(x_mm=x, y_mm=y)], **summary))
    data = dict(summary, delta_t_cells=[[i, j, round(v*100)] for (i, j), v in delta.items() if round(v*100)])
    return summary, data, {c: v+cfg["ambient_c"] for c, v in delta.items()}
