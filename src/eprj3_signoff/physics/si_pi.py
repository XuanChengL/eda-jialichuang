"""Path witnesses for Kelvin probes and switching loops."""
from collections import defaultdict
from heapq import heappop, heappush
from math import dist, inf

from ..manufacturing.common import finding


def area(points):
    return abs(sum(x*v-y*u for (x, y), (u, v) in zip(points, points[1:]+points[:1])))/2


def shortest(start, goals, neighbors):
    queue = [(0., start)]
    best, prev = {start: 0.}, {}
    while queue:
        length, u = heappop(queue)
        if length != best[u]:
            continue
        if u in goals:
            path, edges = [u], []
            while u != start:
                u, edge = prev[u]
                path.append(u)
                edges.append(edge)
            return length, path[::-1], edges[::-1]
        for v, cost, edge in neighbors(u):
            value = length+cost
            if value < best.get(v, inf):
                best[v], prev[v] = value, (u, edge)
                heappush(queue, (value, v))
    raise ValueError("unreachable")


def copper(graph, start, goals):
    adj = defaultdict(list)
    for i, e in enumerate(graph.edges):
        adj[e.u].append((e.v, e.length, i))
        adj[e.v].append((e.u, e.length, i))
    return shortest(start, goals, adj.__getitem__)


def kelvin(row, graphs, issues):
    ref = row["resistor"]
    pads, senses, refs = {}, {}, [ref]
    shared, maximum, current = 0., 0., None
    inferred = False
    offsets = []
    for high in (True, False):
        side, suffix = ("high", "h") if high else ("low", "l")
        g = graphs[row[side+"_net"]]
        sense = row["sense_"+side]
        refs.append(sense["ref"])
        (key,) = [key for key in g.pads if key[0] == ref]
        p, s = g.pads[key], g.pads[sense["ref"], str(sense["pin"])]
        pads["P_"+suffix], senses["S_"+suffix] = g.contacts[p], g.contacts[s]
        offsets.append((g.volts[p], g.volts[s]))
        inferred |= g.inferred
        load = g.pad_currents.get(key)
        if load:
            current = load
        main = g.sources if high else {u for u in g.loads if u != p} or g.sources
        common = set(copper(g, p, {s})[2]) & set(copper(g, p, main)[2])
        for i in sorted(common):
            shared += g.edges[i].length
            maximum = max(maximum, abs(g.edges[i].current))
    ideal, sensed = [(a-b)*1000 for a, b in zip(*offsets)]
    error = abs(ideal-sensed)
    pct = 100*error/abs(ideal) if abs(ideal) >= 1 else None
    if error > row.get("max_error_mv", inf) or (pct is not None and pct > row.get("max_error_pct", inf)):
        issues.append(finding("KELVIN_SENSE_ERROR", "开尔文采样偏差超限",
                              f"从 {ref} 两端焊盘中心独立引出采样线，避开共用的大电流铜路径",
                              refs=refs, nets=[row["high_net"], row["low_net"]], inferred=True,
                              locations=[dict(x_mm=senses["S_l"][0], y_mm=senses["S_l"][1])],
                              warn=inferred, resistor=ref, ideal_mv=ideal, sensed_mv=sensed,
                              error_mv=error, error_pct=pct, error_ohm=error/1000/current if current else None,
                              limit_mv=row.get("max_error_mv"), limit_pct=row.get("max_error_pct"),
                              shared_path_mm=shared, shared_edge_max_current_a=maximum,
                              pad_coords_mm=pads, sense_coords_mm=senses))


def hot_loop(row, graphs, board, issues):
    cap, ic = row["input_cap"], row["converter"]
    polygon, lengths, layers = [], [], set()
    for n, first, last in (("vin_net", (cap, "cap_pos_pin"), (ic, "vin_pin")),
                           ("gnd_net", (ic, "gnd_pin"), (cap, "cap_neg_pin"))):
        g = graphs[row[n]]
        a, b = [g.pads[r, str(row[key])] for r, key in (first, last)]
        length, nodes, _ = copper(g, a, {b})
        points = [g.contacts[a]]+[g.xy[u] for u in nodes[1:-1]]+[g.contacts[b]]
        polygon.extend(points)
        lengths.append(length)
        layers.update(g.nodes[u][0] for u in nodes)
        if n == "vin_net" and "switch_pin" in row:
            (p,) = board.board.pins[f"{ic}.{row['switch_pin']}"]
            polygon.append((p["x_mm"], p["y_mm"]))
    polygon.append(polygon[0])
    result = []
    for p in polygon:
        if result and p == result[-1]:
            continue
        if len(result) >= 2 and abs(dist(result[-2], p)-dist(result[-1], p)-dist(*result[-2:])) < 1e-9:
            result.pop()
        result.append(p)
    size = area(result)
    limit = row["max_area_mm2"]
    if size > limit:
        issues.append(finding("HOT_LOOP_AREA_LARGE", "开关电源输入环路投影面积超限",
                              f"将 {cap} 移近 {ic} 输入及接地脚，缩短回流，面积需减少 {size-limit:.2f} mm²",
                              inferred=True, warn=True, refs=[ic, cap], nets=[row["vin_net"], row["gnd_net"]],
                              locations=[dict(x_mm=result[0][0], y_mm=result[0][1])],
                              loop_id=row["id"], converter=ic, input_cap=cap, area_mm2=size,
                              limit_mm2=limit, polygon_mm=result, vin_path_length_mm=lengths[0],
                              gnd_path_length_mm=lengths[1], layer_set=sorted(layers),
                              path_source="shortest_copper"))
