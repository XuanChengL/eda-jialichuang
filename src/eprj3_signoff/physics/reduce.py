"""Exact low-degree elimination. Only the reduced SPD system needs PCG."""
from math import isfinite, sqrt

from .pcg import solve_pcg


def solve_network(rows, diag, rhs, tol, iterations):
    # Eliminate thin chains, dangling copper and locally sparse grid nodes.
    # Preserve small systems for direct PCG diagnostics and regression tests.
    if len(rows) < 100:
        return solve_pcg(rows, diag, rhs, [0.]*len(rhs), tol, iterations)
    links = []
    for i, row in enumerate(rows):
        adj = {}
        for j, a in row:
            if j != i:
                adj[j] = adj.get(j, 0.)-a
        links.append(adj)
    d, b = diag[:], rhs[:]
    stack = []
    for degree in (2, 4, 6):
        queue = [i for i, adj in enumerate(links) if adj is not None and len(adj) <= degree]
        while queue:
            i = queue.pop()
            adj = links[i]
            if adj is None or len(adj) > degree or not adj or len(d)-len(stack) < 50:
                continue
            if not isfinite(d[i]) or d[i] <= 0:
                raise ValueError("NON_FINITE_MATRIX")
            stack.append((i, adj))
            links[i] = None
            for j, g in adj.items():
                other = links[j]
                del other[i]
                weight = g/d[i]
                d[j] -= g*weight
                b[j] += b[i]*weight
                for k, h in adj.items():
                    if k != j:
                        other[k] = other.get(k, 0.)+h*weight
                if len(other) <= degree:
                    queue.append(j)
    ids = {i: ix for ix, i in enumerate(i for i, adj in enumerate(links) if adj is not None)}
    reduced = [[(ids[i], d[i])]+[(ids[j], -a) for j, a in links[i].items()] for i in ids]
    # Condensation changes the RHS norm, not the allowed absolute residual.
    norm = sqrt(sum(v*v for v in rhs))
    forcing = [b[i] for i in ids]
    reduced_norm = sqrt(sum(v*v for v in forcing))
    target = tol*min(1., norm/reduced_norm) if reduced_norm else tol
    result = solve_pcg(reduced, [d[i] for i in ids], forcing,
                       [0.]*len(ids), target, iterations)
    x = [0.]*len(rows)
    for i, v in zip(ids, result.x):
        x[i] = v
    for i, adj in reversed(stack):
        x[i] = (b[i]+sum(a*x[j] for j, a in adj.items()))/d[i]
    residual = sqrt(sum((rhs[i]-sum(a*x[j] for j, a in row))**2 for i, row in enumerate(rows)))
    if not isfinite(residual) or not isfinite(norm):
        raise ValueError("NON_FINITE_MATRIX")
    result.x, result.rel_residual = x, residual/max(norm, 1e-12)
    if result.converged and residual > max(tol*norm, 1e-12):
        result.converged, result.reason = False, "full_residual"
    return result
