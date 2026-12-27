"""Sparse SPD solver. Each row includes the diagonal."""
from dataclasses import dataclass
from math import isfinite, sqrt


@dataclass
class SolveResult:
    x: list
    iterations: int
    rel_residual: float | None
    converged: bool
    reason: str

    def metrics(self):
        return {k: v for k, v in vars(self).items() if k != "x"}


def solve_pcg(rows, diag, b, x0, tol=1e-5, max_iter=500):
    x = list(x0)
    n = len(b)
    indices = range(n)
    iteration = 0
    relative = None

    def finish(reason):
        return SolveResult(x, iteration, relative, reason in ("initial", "residual"), reason)

    def multiply(v, out):
        for i in indices:
            value = 0.
            for j, a in rows[i]:
                value += a*v[j]
            out[i] = value

    try:
        if not (len(x) == len(rows) == len(diag) == n and isfinite(tol) and 0 < tol < 1
                and all(isfinite(d) and d > 0 for d in diag)
                and all(map(isfinite, b)) and all(map(isfinite, x))
                and all(0 <= j < n and isfinite(a) for row in rows for j, a in row)):
            return finish("invalid_matrix")
        norm = sqrt(sum(v*v for v in b))
        if not isfinite(norm):
            return finish("non_finite")
        target = max(tol*norm, 1e-12)**2
        inv = [1./d for d in diag]
        p, ap, r = [0.]*n, [0.]*n, [0.]*n
        rr = rz = 0.
        for iteration in range(max_iter+1):
            restart = rr <= target or iteration == max_iter
            if restart:
                # Recompute b-Ax before accepting a solution, also on exhaustion.
                multiply(x, ap)
                rr = 0.
                for i in indices:
                    v = r[i] = b[i]-ap[i]
                    rr += v*v
                if not isfinite(rr):
                    return finish("non_finite")
                relative = sqrt(rr)/max(norm, 1e-12)
                if rr <= target:
                    return finish("residual" if iteration else "initial")
                if iteration == max_iter:
                    break
                rz = 0.
                for i in indices:
                    p[i] = r[i]*inv[i]
                    rz += p[i]*r[i]
            multiply(p, ap)
            curvature = 0.
            for i in indices:
                curvature += p[i]*ap[i]
            if curvature <= 0 or not isfinite(curvature):
                return finish("non_positive_curvature")
            if not isfinite(rz) or rz <= 0:
                return finish("breakdown")
            alpha = rz/curvature
            rr = new = 0.
            for i in indices:
                x[i] += alpha*p[i]
                v = r[i] = r[i]-alpha*ap[i]
                square = v*v
                rr += square
                new += square*inv[i]
            if not isfinite(rr) or not isfinite(new):
                return finish("non_finite")
            if rr > target:
                beta = new/rz
                if not isfinite(beta):
                    return finish("breakdown")
                for i in indices:
                    p[i] = r[i]*inv[i]+beta*p[i]
                rz = new
        return finish("max_iter")
    except (ArithmeticError, ValueError, IndexError, TypeError):
        return finish("breakdown")
