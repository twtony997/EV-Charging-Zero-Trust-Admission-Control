"""Statistics and closed-form expressions used by simulation_code.py."""
from __future__ import annotations

import math

import numpy as np


def stats(a) -> dict:
    """Mean, sample SD, linear-interpolation percentiles and maximum."""
    a = np.asarray(a, float)
    return {"mean": float(a.mean()), "sd": float(a.std(ddof=1)) if a.size > 1 else 0.0,
            "p50": float(np.percentile(a, 50)), "p95": float(np.percentile(a, 95)),
            "p99": float(np.percentile(a, 99)), "max": float(a.max())}


def boot_ci(a, nboot=2000, seed=12345):
    """Percentile bootstrap interval of the mean."""
    a = np.asarray(a, float)
    rng = np.random.default_rng(seed)
    m = [rng.choice(a, a.size, replace=True).mean() for _ in range(nboot)]
    return float(np.percentile(m, 2.5)), float(np.percentile(m, 97.5))


def seed_level(values, nboot=2000, seed=12345, prefix="") -> dict:
    """Mean, sample SD, range and bootstrap 95% interval of a per-seed statistic."""
    v = np.asarray([x for x in values if x is not None and not (isinstance(x, float) and math.isnan(x))], float)
    if v.size == 0:
        return {prefix + k: float("nan") for k in ("mean", "sd", "min", "max", "ci_low", "ci_high")}
    lo, hi = boot_ci(v, nboot, seed) if v.size > 1 else (float(v[0]), float(v[0]))
    return {prefix + "mean": float(v.mean()), prefix + "sd": float(v.std(ddof=1)) if v.size > 1 else 0.0,
            prefix + "min": float(v.min()), prefix + "max": float(v.max()),
            prefix + "ci_low": lo, prefix + "ci_high": hi}


def cluster_ci(arrays, q, nboot=2000, seed=12345):
    """Bootstrap interval of a pooled percentile, resampling whole seeds."""
    rng = np.random.default_rng(seed)
    k = len(arrays)
    out = np.empty(nboot)
    for b in range(nboot):
        idx = rng.integers(0, k, k)
        out[b] = np.percentile(np.concatenate([arrays[i] for i in idx]), q)
    return float(np.percentile(out, 2.5)), float(np.percentile(out, 97.5))


def variance_shares(wait, service) -> dict:
    """Split Var(wait + service) into its three terms (population moments)."""
    w, s = np.asarray(wait, float), np.asarray(service, float)
    vw, vs = float(w.var()), float(s.var())
    cov = float(np.mean((w - w.mean()) * (s - s.mean())))
    vt = vw + vs + 2.0 * cov
    if vt <= 0:
        return {"var_total": 0.0, "var_wait_share_pct": float("nan"), "var_service_share_pct": float("nan"),
                "var_cov_share_pct": float("nan")}
    return {"var_total": vt, "var_wait_share_pct": 100.0 * vw / vt, "var_service_share_pct": 100.0 * vs / vt,
            "var_cov_share_pct": 100.0 * 2.0 * cov / vt}


# ------------------------------------------------------------ closed forms
def simultaneous_mean_det(n, c, s):
    """n requests at the same instant, c slots, fixed service time s: batch j finishes at j*s."""
    full, rest = divmod(int(n), int(c))
    total = c * s * full * (full + 1) / 2.0 + rest * s * (full + 1)
    return total / n


def simultaneous_mean_approx(n, c, s):
    """The approximation quoted in the text: s (n/c + 1) / 2."""
    return s * (n / c + 1.0) / 2.0


def simultaneous_mean_exp(n, c, s):
    """Same situation with exponential service times (exact)."""
    n, c = int(n), int(c)
    if n <= c:
        return s
    return s + (s / c) * (n - c) * (n - c + 1) / (2.0 * n)


def simultaneous_quantile(n, c, s, q):
    """Latency of the request at rank q*n when service takes exactly s."""
    return s * math.ceil(max(q * n, 1.0) / c)


def spread_mean_closed(n, c, s, sigma_a):
    """Arrivals spread as a normal with SD sigma_a around a common mean.

    The queue starts to build when the arrival rate first exceeds the service rate c/s,
    z* standard deviations before the mean, so the mean latency is the simultaneous value
    minus sigma_a * z*. Returns None where the peak arrival rate stays below c/s (no sustained queue).
    """
    if sigma_a <= 0:
        return simultaneous_mean_approx(n, c, s)
    x = n * s / (c * sigma_a * math.sqrt(2.0 * math.pi))
    if x <= 1.0:
        return None
    return simultaneous_mean_approx(n, c, s) - sigma_a * math.sqrt(2.0 * math.log(x))


def recursion_latencies(arrivals_sorted, c, s):
    """Exact latencies for sorted arrival times, c slots and fixed service time s
    (first come, first served): D_j = max(A_j, D_{j-c}) + s."""
    a = np.asarray(arrivals_sorted, float)
    d = np.empty_like(a)
    for j in range(a.size):
        start = a[j] if j < c else max(a[j], d[j - c])
        d[j] = start + s
    return d - a
