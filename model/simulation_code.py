"""Fleet-scale latency model: entry point.

    python model/simulation_code.py                 # every block, 100 seeds
    python model/simulation_code.py --only legacy   # one or more blocks, comma separated
    python model/simulation_code.py --list

All inputs come from model/model_inputs.json (or the file named by ZTA_INPUTS).
Environment variables: ZTA_RESULTS_DIR (output directory, default model/results),
ZTA_QUICK=1 (3 seeds, small fleets).

Blocks
  legacy      assumed processing times: session delay, wait/service timestamps,
              seed-level percentiles, closed-form check, convergence and burst-workload sweeps
  s1          calibrated session delay by fleet size and by component
  network     sensitivity to network round-trip time and to compute-time multipliers
  burst       calibrated synchronized burst by fleet size and responder capacity
  workload    burst fraction, start spread and round-trip-time heterogeneity
  pe          session delay with and without the PE decision; finite PE capacity
  status      online lookup, validity-bounded cache and stapling
  outage      responder outage with timeout and retry
  timeout     client timeout shorter or longer than the queueing delay of a burst
  command     per-command authorization after fan-out
  emergency   emergency instruction behind a routine fan-out: FIFO and priority
  failure     failure policies F1, F2b, F3 for load-reducing commands while the PE is down
  contention  responder latency of a burst against OCSP service time and round-trip-time spread
  threshold   service time and round-trip spread at which the burst p95 crosses the limits (needs contention)
  samples     latency samples in one file for the feeder study
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import multiprocessing as mp
import os
import platform
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import zta_assumed as L  # noqa: E402
import zta_model as M  # noqa: E402
import zta_stats as S  # noqa: E402

_G = {}
C = M.C


# =============================================================== workers
def _init(cfg, quick):
    _G["cfg"] = cfg
    _G["quick"] = quick
    _G["leg"] = L.AssumedInputs(cfg, quick)


def w_leg_over(n, seed, kw=None, record=False):
    kw = kw or {}
    if record:
        over, parts = L.run_overhead(_G["leg"], n, seed, record=True, **kw)
        return np.asarray(over, float) * 1000.0, parts * 1000.0
    return np.asarray(L.run_overhead(_G["leg"], n, seed, **kw), float) * 1000.0


def w_leg_burst(n, seed, frac=0.5, cap=None, spread=0.0, simultaneous=False):
    return L.run_burst(_G["leg"], n, seed, frac, cap, spread, simultaneous)   # seconds


def _ms(x):
    return np.asarray(x, float) * 1000.0


def w_cal_fleet(n, seed, ov, until, burst=None, retry=False, keep=(), window=None):
    cfg = _G["cfg"]
    slots = int(until / cfg["workload"]["reconnect_interval_s"]["minimum"]) + 8
    sim = M.FleetSim(cfg, seed, n, slots, root=HERE, **ov)
    if retry:
        sim.p.use_retry(cfg)
    rec = sim.run_fleet(until, burst)
    out = {}
    reg = rec[rec[:, C["burst"]] == 0]
    r = reg[reg[:, C["ok"]] == 1]
    out["n"] = len(reg)
    out["n_ok"] = len(r)
    for name in ("total", "mtls", "net_mtls", "pe_svc", "pe_wait", "status"):
        out["mean_" + name] = float(r[:, C[name]].mean() * 1000.0) if len(r) else float("nan")
    src = reg[:, C["src"]]
    out["n_online"] = int(np.sum(src == M.SRC_ONLINE))
    out["n_cache"] = int(np.sum(src == M.SRC_CACHE))
    out["n_staple"] = int(np.sum(src == M.SRC_STAPLE))
    on = r[r[:, C["src"]] == M.SRC_ONLINE]
    out["o_wait_mean"] = float(on[:, C["o_wait"]].mean() * 1000.0) if len(on) else float("nan")
    out["o_svc_sum_s"] = float(on[:, C["o_svc"]].sum())
    hit = r[r[:, C["src"]] != M.SRC_ONLINE]
    out["age_mean_s"] = float(hit[:, C["age"]].mean()) if len(hit) else float("nan")
    out["age_max_s"] = float(hit[:, C["age"]].max()) if len(hit) else float("nan")
    out["n_refresh"] = sim.n_refresh
    out["n_refresh_fail"] = sim.n_refresh_fail
    if "totals" in keep:
        out["totals"] = _ms(r[:, C["total"]])
    if "comps" in keep:
        out["comps"] = _ms(r[:, [C["mtls"], C["net_mtls"], C["pe_svc"], C["o_wait"], C["o_svc"], C["status"], C["total"]]])
    b = rec[rec[:, C["burst"]] == 1]
    if len(b):
        out.update(_burst_arrays(b))
    if window is not None:
        t_out, t_back = window
        ts = reg[:, C["t0"]] + reg[:, C["mtls"]] + reg[:, C["net_mtls"]] + reg[:, C["pe_wait"]] + reg[:, C["pe_svc"]]
        w = reg[(ts >= t_out) & (ts < t_back)]
        tsw = ts[(ts >= t_out) & (ts < t_back)]
        okw = w[:, C["ok"]] == 1
        att = w[:, C["attempts"]]
        delayed = okw & (att > 1)
        out["w_n"] = len(w)
        out["w_unaffected"] = int(np.sum(okw & (att <= 1)))
        out["w_local"] = int(np.sum(okw & (w[:, C["src"]] != M.SRC_ONLINE)))
        out["w_delayed"] = int(np.sum(delayed))
        out["w_denied"] = int(np.sum(~okw))
        out["w_delay_ms"] = _ms(w[delayed, C["status"]])
        end = tsw[delayed] + w[delayed, C["status"]]
        out["w_recovery_s"] = float(max(0.0, end.max() - t_back)) if delayed.any() else 0.0
    return out


def _burst_arrays(b):
    ok = b[:, C["ok"]] == 1
    g = b[ok]
    on = g[g[:, C["src"]] == M.SRC_ONLINE]
    return {
        "b_n": len(b), "b_ok": int(ok.sum()), "b_online": len(on),
        "b_attempts": float(b[:, C["attempts"]].sum()),
        "b_retried": int(np.sum(b[:, C["attempts"]] > 1)),
        "b_status": _ms(g[:, C["status"]]),
        "b_total": _ms(g[:, C["total"]]),
        "b_wait": _ms(on[:, C["o_wait"]]),
        "b_svc": _ms(on[:, C["o_svc"]]),
        "b_pe_wait_mean": float(g[:, C["pe_wait"]].mean() * 1000.0) if len(g) else float("nan"),
        "b_complete_ms": float((g[:, C["t0"]] + g[:, C["total"]]).max() * 1000.0 - b[:, C["t0"]].min() * 1000.0) if len(g) else float("nan"),
    }


def w_cal_burst(n, seed, ov, fraction, spread=0.0):
    sim = M.FleetSim(_G["cfg"], seed, n, 8, root=HERE, **ov)
    return _burst_arrays(sim.run_burst(fraction, spread))


def w_cmd(seed, design, pe_cap, k, discipline="fifo", period=None, horizon=None, emergency_frac=None):
    cfg = _G["cfg"]
    sim = M.CommandSim(cfg, seed, design, pe_cap, discipline, root=HERE)
    if period is None:
        sim.add(0.0, k)
    else:
        t = 0.0
        while t < horizon:
            sim.add(t, k)
            t += period
    if emergency_frac is not None:
        sim.add(cfg["scenarios"]["emergency"]["arrival_offset_s"], max(1, int(round(k * emergency_frac))), emergency=True)
    rec = sim.run()
    out = {}
    if period is None:
        out["routine"] = _ms(rec[rec[:, 1] == 0, 2])
        out["emergency"] = _ms(rec[rec[:, 1] == 1, 2])
    else:
        lat = _ms(rec[:, 2])
        inst = rec[:, 0]
        first = lat[inst == 0]
        last = lat[inst == inst.max()]
        out.update(mean=float(lat.mean()), p95=float(np.percentile(lat, 95)), max=float(lat.max()),
                   first_complete=float(first.max()), last_complete=float(last.max()), n=int(lat.size))
    return out


def w_fp(seed, policy, outage_s, f2, limit_frac, duration_s):
    return M.failure_policy_run(_G["cfg"], seed, policy, outage_s, f2, limit_frac, duration_s, root=HERE)


_KINDS = {"leg_over": w_leg_over, "leg_burst": w_leg_burst, "cal_fleet": w_cal_fleet, "cal_burst": w_cal_burst,
          "cmd": w_cmd, "fp": w_fp}


def _task(t):
    return _KINDS[t[0]](**t[1])


# =============================================================== helpers
class Ctx:
    def __init__(self, cfg, quick, res, workers):
        self.cfg, self.quick, self.res = cfg, quick, res
        run = cfg["run"]
        q = run["quick"]
        self.n_seeds = q["seeds"] if quick else run["seeds"]
        self.seeds = list(range(run["first_seed"], run["first_seed"] + self.n_seeds))
        self.fleets = list(q["fleet_sizes"] if quick else run["fleet_sizes"])
        self.scale_fleets = list(q["scaleup_fleet_sizes"] if quick else run["scaleup_fleet_sizes"])
        n_sc = q["scaleup_seeds"] if quick else run["scaleup_seeds"]
        self.scale_seeds = self.seeds[:n_sc]
        self.horizon = q["simulation_duration_s"] if quick else run["simulation_duration_s"]
        self.t_event = q["event_time_s"] if quick else cfg["scenarios"]["event_time_s"]
        self.n_def = run["default_evse_count"]
        self.frac = run["burst_fraction"]
        self.nboot = run["bootstrap"]["resamples"]
        self.bseed = run["bootstrap"]["rng_seed"]
        self.workers = workers
        self.pool = None
        self.summary = {}
        self.timing = {}

    def seeds_for(self, n):
        return self.scale_seeds if n in self.scale_fleets else self.seeds

    def run(self, tasks):
        if not tasks:
            return []
        if self.workers <= 1:
            return [_task(t) for t in tasks]
        if self.pool is None:
            self.pool = mp.Pool(self.workers, initializer=_init, initargs=(self.cfg, self.quick))
        heavy = any(t[1].get("n", 0) >= 10000 for t in tasks)      # large fleets: balance task by task
        chunk = 1 if heavy else max(1, min(16, len(tasks) // (self.workers * 8)))
        return list(self.pool.imap(_task, tasks, chunksize=chunk))

    def sl(self, values, prefix=""):
        return S.seed_level(values, self.nboot, self.bseed, prefix)

    def path(self, name):
        return os.path.join(self.res, name)


def _fmt(v):
    if isinstance(v, (float, np.floating)):
        if math.isnan(v):
            return ""
        return repr(round(float(v), 6))
    if isinstance(v, (np.integer,)):
        return int(v)
    if v is None:
        return ""
    return v


def write_csv(path, rows):
    fields = []
    for r in rows:
        for k in r:
            if k not in fields:
                fields.append(k)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({k: _fmt(v) for k, v in r.items()})
    print("  wrote", os.path.relpath(path, os.path.dirname(HERE)), f"({len(rows)} rows)", flush=True)


def pcts(a, prefix, qs=(50, 95, 99)):
    a = np.asarray(a, float)
    if a.size == 0:
        d = {prefix + "mean": float("nan")}
        d.update({f"{prefix}p{q}": float("nan") for q in qs})
        return d
    d = {prefix + "mean": float(a.mean())}
    d.update({f"{prefix}p{q}": float(np.percentile(a, q)) for q in qs})
    return d


def cat(results, key):
    arrs = [r[key] for r in results if key in r and len(r[key])]
    return np.concatenate(arrs) if arrs else np.empty(0)


def p95_or_nan(a):
    return float(np.percentile(a, 95)) if len(a) else float("nan")


def burst_row(ctx, results, cluster=False):
    """Pooled and seed-level summary of a burst variant (list of per-seed dicts)."""
    lat_seed = [r["b_wait"] + r["b_svc"] for r in results]
    lat, wait, svc = (np.concatenate(lat_seed) if lat_seed else np.empty(0)), cat(results, "b_wait"), cat(results, "b_svc")
    status, total = cat(results, "b_status"), cat(results, "b_total")
    n = sum(r["b_n"] for r in results)
    row = {"sessions": n, "admitted_pct": 100.0 * sum(r["b_ok"] for r in results) / n if n else float("nan"),
           "online_lookup_pct": 100.0 * sum(r["b_online"] for r in results) / n if n else float("nan"),
           "retried_pct": 100.0 * sum(r["b_retried"] for r in results) / n if n else float("nan"),
           "attempts_per_session": sum(r["b_attempts"] for r in results) / n if n else float("nan")}
    row.update(pcts(lat, "responder_latency_"))
    row["responder_latency_max"] = float(lat.max()) if lat.size else float("nan")
    row.update(pcts(wait, "wait_"))
    row["service_mean"] = float(svc.mean()) if svc.size else float("nan")
    row["queue_share_pct"] = 100.0 * float(wait.mean()) / float(lat.mean()) if lat.size and lat.mean() > 0 else float("nan")
    row.update(ctx.sl([p95_or_nan(x) for x in lat_seed], "seed_p95_"))
    row.update({k: v for k, v in ctx.sl([float(x.mean()) if len(x) else float("nan") for x in lat_seed], "seed_mean_").items()
                if k in ("seed_mean_sd", "seed_mean_ci_low", "seed_mean_ci_high")})
    if cluster and lat.size:
        lo, hi = S.cluster_ci([x for x in lat_seed if len(x)], 95, ctx.nboot, ctx.bseed)
        row["pooled_p95_ci_low"], row["pooled_p95_ci_high"] = lo, hi
    row.update(pcts(status, "status_stage_"))
    row.update(pcts(total, "session_total_"))
    row["pe_wait_mean"] = float(np.nanmean([r["b_pe_wait_mean"] for r in results]))
    row["completion_mean"] = float(np.nanmean([r["b_complete_ms"] for r in results]))
    return row


# =============================================================== legacy
def block_legacy(ctx):
    cfg, P = ctx.cfg, L.AssumedInputs(ctx.cfg, ctx.quick)
    seeds, counts, n_def = ctx.seeds, ctx.fleets, ctx.n_def
    caps = sorted(set(P.cap_grid) | {P.ocsp_capacity})
    tasks, keys = [], []
    for s in seeds:
        tasks.append(("leg_over", dict(n=n_def, seed=s, record=True))); keys.append(("s1", s))
    for cap in caps:
        for n in counts:
            for s in seeds:
                tasks.append(("leg_burst", dict(n=n, seed=s, frac=0.5, cap=cap))); keys.append(("burst", n, cap, s))
    R = dict(zip(keys, ctx.run(tasks)))

    # ---- session delay with distributed starts
    over_by_seed = {s: R[("s1", s)][0] for s in seeds}
    over_all = np.concatenate([over_by_seed[s] for s in seeds])
    o = S.stats(over_all)
    over_seed_means = np.asarray([over_by_seed[s].mean() for s in seeds], float)
    o_ci = S.boot_ci(over_seed_means)
    lat = {}                                             # (n, cap, seed) -> latency, wait, service in ms
    for (kind, *rest), rows in R.items():
        if kind == "burst":
            n, cap, s = rest
            lat[(n, cap, s)] = ((rows[:, 2] - rows[:, 0]) * 1000.0, (rows[:, 1] - rows[:, 0]) * 1000.0,
                                (rows[:, 2] - rows[:, 1]) * 1000.0)
    print(f"  [S1] mean={o['mean']:.2f} ms p95={o['p95']:.2f} p99={o['p99']:.2f} CI {o_ci[0]:.2f}-{o_ci[1]:.2f}")
    for n in counts:
        w = np.concatenate([lat[(n, P.ocsp_capacity, s)][0] for s in seeds])
        print(f"  [burst] EVSE={n}: mean={w.mean():.2f} p95={np.percentile(w, 95):.2f}")

    # ---- waiting and service measured from timestamps
    s_nom = P.ocsp_mean * 1000.0
    ws_rows = []
    for cap in caps:
        for n in counts:
            la = np.concatenate([lat[(n, cap, s)][0] for s in seeds])
            wa = np.concatenate([lat[(n, cap, s)][1] for s in seeds])
            sv = np.concatenate([lat[(n, cap, s)][2] for s in seeds])
            row = {"n_evse": n, "ocsp_capacity": cap, "requests": int(la.size), "latency_mean": float(la.mean()),
                   "wait_mean": float(wa.mean()), "service_mean": float(sv.mean()),
                   "queue_share_direct_pct": 100.0 * float(wa.mean()) / float(la.mean()),
                   "queue_share_nominal_subtraction_pct": 100.0 * (float(la.mean()) - s_nom) / float(la.mean()),
                   "wait_p50": float(np.percentile(wa, 50)), "wait_p95": float(np.percentile(wa, 95)),
                   "wait_p99": float(np.percentile(wa, 99)), "wait_max": float(wa.max()),
                   "wait_sd": float(wa.std(ddof=1)), "service_sd": float(sv.std(ddof=1)),
                   "zero_wait_pct": 100.0 * float(np.mean(wa <= 1e-9))}
            row.update(S.variance_shares(wa, sv))
            ws_rows.append(row)
    write_csv(ctx.path("L_burst_wait_service.csv"), ws_rows)

    # ---- seed-level percentiles
    cap0 = P.ocsp_capacity
    ps_rows, sum_rows = [], []
    for n in counts:
        per = {k: [] for k in ("mean", "p95", "p99", "wait_mean", "wait_p95", "wait_p99")}
        for s in seeds:
            la, wa, sv = lat[(n, cap0, s)]
            v = {"mean": la.mean(), "p95": np.percentile(la, 95), "p99": np.percentile(la, 99),
                 "wait_mean": wa.mean(), "wait_p95": np.percentile(wa, 95), "wait_p99": np.percentile(wa, 99)}
            for k in per:
                per[k].append(float(v[k]))
            ps_rows.append({"seed": s, "n_evse": n, "requests": int(la.size), **{k: float(x) for k, x in v.items()},
                            "service_mean": float(sv.mean())})
        la_all = np.concatenate([lat[(n, cap0, s)][0] for s in seeds])
        wa_all = np.concatenate([lat[(n, cap0, s)][1] for s in seeds])
        row = {"n_evse": n, "requests_per_seed": int(n * 0.5), "pooled_mean": float(la_all.mean()),
               "pooled_p95": float(np.percentile(la_all, 95)), "pooled_p99": float(np.percentile(la_all, 99)),
               "pooled_wait_p95": float(np.percentile(wa_all, 95)), "pooled_wait_p99": float(np.percentile(wa_all, 99))}
        for k in per:
            row.update(ctx.sl(per[k], f"seed_{k}_"))
        lo, hi = S.cluster_ci([lat[(n, cap0, s)][0] for s in seeds], 95, ctx.nboot, ctx.bseed)
        row["pooled_p95_ci_low"], row["pooled_p95_ci_high"] = lo, hi
        sum_rows.append(row)
    write_csv(ctx.path("L_burst_seed_percentiles.csv"), ps_rows)
    write_csv(ctx.path("L_burst_seed_summary.csv"), sum_rows)
    with gzip.open(ctx.path("L_burst_request_log.csv.gz"), "wt", encoding="utf-8", newline="") as f:
        f.write("seed,n_evse,arrival_ms,service_start_ms,completion_ms\n")
        for n in counts:
            for s in seeds:
                for a, b, c in R[("burst", n, cap0, s)] * 1000.0:
                    f.write(f"{s},{n},{a:.6f},{b:.6f},{c:.6f}\n")
    print("  wrote L_burst_request_log.csv.gz")

    # ---- variability by component of the distributed-start session delay
    parts = np.concatenate([R[("s1", s)][1] for s in seeds])
    tot = parts.sum(axis=1)
    comp_rows = []
    for j, name in enumerate(("mTLS", "PE", "OCSP wait", "OCSP service")):
        comp_rows.append({"component": name, "mean": float(parts[:, j].mean()), "sd": float(parts[:, j].std(ddof=1)),
                          "variance": float(parts[:, j].var()), "share_of_mean_pct": 100.0 * float(parts[:, j].mean()) / float(tot.mean()),
                          "share_of_variance_pct": 100.0 * float(parts[:, j].var()) / float(tot.var())})
    comp_rows.append({"component": "total", "mean": float(tot.mean()), "sd": float(tot.std(ddof=1)), "variance": float(tot.var()),
                      "share_of_mean_pct": 100.0, "share_of_variance_pct": 100.0})
    write_csv(ctx.path("L_s1_components.csv"), comp_rows)

    # ---- closed-form check
    rng = np.random.default_rng(ctx.bseed)
    arr = np.maximum(P.mtls_floor, rng.normal(P.mtls_mean, P.mtls_std, 400_000)) + rng.exponential(P.pe_mean, 400_000)
    sigma_a = float(arr.std()) * 1000.0
    stasks, skeys = [], []
    for cap in caps:
        for n in counts:
            for s in seeds:
                stasks.append(("leg_burst", dict(n=n, seed=s, frac=0.5, cap=cap, simultaneous=True))); skeys.append((n, cap))
    acc = {}
    for k, rows in zip(skeys, ctx.run(stasks)):
        acc.setdefault(k, []).append((rows[:, 2] - rows[:, 0]) * 1000.0)
    an_rows = []
    for cap in caps:
        for n in counts:
            nb = int(n * 0.5)
            la = np.concatenate([lat[(n, cap, s)][0] for s in seeds])
            sim0 = np.concatenate(acc[(n, cap)])
            q = (np.arange(nb) + 0.5) / nb
            rec_lat = S.recursion_latencies(np.quantile(arr, q) * 1000.0, cap, s_nom)
            closed = S.spread_mean_closed(nb, cap, s_nom, sigma_a)
            row = {"n_evse": n, "requests": nb, "ocsp_capacity": cap, "requests_per_slot": nb / cap,
                   "sim_simultaneous_mean": float(sim0.mean()),
                   "formula_s(n/c+1)/2": S.simultaneous_mean_approx(nb, cap, s_nom),
                   "formula_exact_fixed_service": S.simultaneous_mean_det(nb, cap, s_nom),
                   "sim_simultaneous_p95": float(np.percentile(sim0, 95)),
                   "formula_simultaneous_p95": S.simultaneous_quantile(nb, cap, s_nom, 0.95),
                   "sim_burst_mean": float(la.mean()), "sim_burst_p95": float(np.percentile(la, 95)),
                   "closed_form_with_spread_mean": closed if closed is not None else float("nan"),
                   "recursion_mean": float(rec_lat.mean()), "recursion_p95": float(np.percentile(rec_lat, 95))}
            row["err_simultaneous_pct"] = 100.0 * (row["formula_s(n/c+1)/2"] - row["sim_simultaneous_mean"]) / row["sim_simultaneous_mean"]
            row["err_closed_form_pct"] = 100.0 * (closed - row["sim_burst_mean"]) / row["sim_burst_mean"] if closed is not None else float("nan")
            row["err_recursion_mean_pct"] = 100.0 * (row["recursion_mean"] - row["sim_burst_mean"]) / row["sim_burst_mean"]
            row["err_recursion_p95_pct"] = 100.0 * (row["recursion_p95"] - row["sim_burst_p95"]) / row["sim_burst_p95"]
            an_rows.append(row)
    write_csv(ctx.path("L_analytic_check.csv"), an_rows)

    # ---- convergence over seeds
    n_max = counts[-1]
    series = {"s1_mean_delay": over_seed_means,
              f"burst_mean_latency_evse{n_max}": np.asarray([lat[(n_max, cap0, s)][0].mean() for s in seeds]),
              f"burst_p95_latency_evse{n_max}": np.asarray([np.percentile(lat[(n_max, cap0, s)][0], 95) for s in seeds])}
    conv_rows = []
    for name, v in series.items():
        for k in range(2, len(v) + 1):
            m, sd = float(v[:k].mean()), float(v[:k].std(ddof=1))
            half = 1.959963984540054 * sd / math.sqrt(k)
            conv_rows.append({"metric": name, "seeds": k, "cumulative_mean": m, "sd": sd, "ci95_half_width": half,
                              "ci95_half_width_pct_of_mean": 100.0 * half / m})
    write_csv(ctx.path("L_convergence.csv"), conv_rows)

    # ---- burst workload (fraction, start spread) with the assumed processing times
    bw = cfg["scenarios"]["burst_workload"]
    wtasks, wkeys = [], []
    for f in bw["fraction_grid"]:
        for s in seeds:
            wtasks.append(("leg_burst", dict(n=n_max, seed=s, frac=f))); wkeys.append(("fraction", f))
    for sp in bw["start_spread_s_grid"]:
        for s in seeds:
            wtasks.append(("leg_burst", dict(n=n_max, seed=s, frac=0.5, spread=float(sp)))); wkeys.append(("start_spread_s", sp))
    acc = {}
    for k, rows in zip(wkeys, ctx.run(wtasks)):
        acc.setdefault(k, []).append((rows[:, 2] - rows[:, 0]) * 1000.0)
    wl_rows = []
    for (param, val), arrs in acc.items():
        la = np.concatenate(arrs)
        row = {"inputs": "legacy", "n_evse": n_max, "parameter": param, "value": val, "requests_per_seed": int(arrs[0].size),
               "pooled_mean": float(la.mean()), "pooled_p95": float(np.percentile(la, 95))}
        row.update(ctx.sl([float(np.percentile(a, 95)) for a in arrs], "seed_p95_"))
        wl_rows.append(row)
    write_csv(ctx.path("L_burst_workload.csv"), wl_rows)

    r1000 = next(r for r in ws_rows if r["n_evse"] == n_max and r["ocsp_capacity"] == cap0)
    s1000 = sum_rows[-1]
    ctx.summary["legacy"] = {
        "s1_mean_ms": o["mean"], "s1_p95_ms": o["p95"], "s1_p99_ms": o["p99"], "s1_seed_mean_ci": o_ci,
        "burst_largest_fleet": {"n_evse": n_max, "wait_mean_ms": r1000["wait_mean"], "service_mean_ms": r1000["service_mean"],
                                "queue_share_direct_pct": r1000["queue_share_direct_pct"],
                                "queue_share_nominal_subtraction_pct": r1000["queue_share_nominal_subtraction_pct"],
                                "wait_p95_ms": r1000["wait_p95"], "wait_p99_ms": r1000["wait_p99"],
                                "var_wait_share_pct": r1000["var_wait_share_pct"],
                                "pooled_p95_ms": s1000["pooled_p95"], "seed_p95_mean_ms": s1000["seed_p95_mean"],
                                "seed_p95_sd_ms": s1000["seed_p95_sd"],
                                "seed_p95_ci": [s1000["seed_p95_ci_low"], s1000["seed_p95_ci_high"]]}}


# =============================================================== calibrated
def fit_rows(cfg):
    rows = []
    for key in ("mtls_compute_ms", "pe_decision_ms", "ocsp_service_ms", "ocsp_verify_online_ms", "ocsp_verify_staple_ms"):
        spec = cfg["calibrated"][key]
        d = M.Dist(spec, HERE).describe()
        meas = spec.get("measured", {})
        rows.append({"input": key, "basis": spec.get("basis", ""), "measured_n": meas.get("n"),
                     "measured_mean": spec["mean"], "measured_median": meas.get("median"), "measured_p95": spec["p95"],
                     "measured_p99": meas.get("p99"), "fit_mu": d["mu"], "fit_sigma": d["sigma"], "fit_median": d["median_ms"],
                     "fit_p95": d["p95_ms"], "fit_p99": d["p99_ms"], "fit_sd": d["sd_ms"]})
    return rows


def block_s1(ctx):
    cfg = ctx.cfg
    write_csv(ctx.path("C_inputs_fit.csv"), fit_rows(cfg))
    tasks, keys = [], []
    for n in ctx.fleets:
        for s in ctx.seeds:
            keep = ("totals", "comps") if n == ctx.fleets[0] or n == ctx.n_def else ()
            tasks.append(("cal_fleet", dict(n=n, seed=s, ov={}, until=ctx.horizon, keep=keep))); keys.append(n)
    if ctx.n_def not in ctx.fleets:
        for s in ctx.seeds:
            tasks.append(("cal_fleet", dict(n=ctx.n_def, seed=s, ov={}, until=ctx.horizon, keep=("totals", "comps")))); keys.append(ctx.n_def)
    acc = {}
    for k, r in zip(keys, ctx.run(tasks)):
        acc.setdefault(k, []).append(r)
    rows = []
    for n, rs in acc.items():
        row = {"n_evse": n, "sessions": sum(r["n"] for r in rs)}
        row.update(ctx.sl([r["mean_total"] for r in rs], "seed_mean_"))
        for name in ("mtls", "net_mtls", "pe_svc", "status"):
            row["mean_" + name] = float(np.mean([r["mean_" + name] for r in rs]))
        row["responder_wait_mean"] = float(np.nanmean([r["o_wait_mean"] for r in rs]))
        if "totals" in rs[0]:
            row.update(pcts(cat(rs, "totals"), "pooled_"))
        rows.append(row)
    rows.sort(key=lambda r: r["n_evse"])
    write_csv(ctx.path("C_s1_delay.csv"), rows)
    comps = np.concatenate([r["comps"] for r in acc[ctx.n_def]])
    names = ("mTLS compute", "mTLS network round trips", "PE decision", "OCSP wait", "OCSP service", "status stage (all)", "total")
    tot = comps[:, 6]
    crow = []
    for j, name in enumerate(names):
        crow.append({"n_evse": ctx.n_def, "component": name, "mean": float(comps[:, j].mean()), "sd": float(comps[:, j].std(ddof=1)),
                     "share_of_mean_pct": 100.0 * float(comps[:, j].mean()) / float(tot.mean()),
                     "share_of_variance_pct": 100.0 * float(comps[:, j].var()) / float(tot.var()) if tot.var() > 0 else float("nan")})
    write_csv(ctx.path("C_s1_components.csv"), crow)
    d = next(r for r in rows if r["n_evse"] == ctx.n_def)
    ctx.summary["s1"] = {"n_evse": ctx.n_def, "mean_ms": d.get("pooled_mean"), "p95_ms": d.get("pooled_p95"), "p99_ms": d.get("pooled_p99"),
                         "seed_mean_ci": [d["seed_mean_ci_low"], d["seed_mean_ci_high"]],
                         "compute_only_ms": float(comps[:, 0].mean() + comps[:, 2].mean() + comps[:, 5].mean()) - cfg["calibrated"]["network"]["backend_rtt_ms"],
                         "by_fleet": {str(r["n_evse"]): [r["seed_mean_mean"], r["seed_mean_sd"]] for r in rows}}


def block_network(ctx):
    cfg = ctx.cfg
    net, cal = cfg["calibrated"]["network"], cfg["calibrated"]
    variants = []
    for v in net["access_rtt_grid_ms"]:
        variants.append(("access_rtt_ms", v, dict(access_rtt=v * 1e-3)))
    for v in net["backend_rtt_grid_ms"]:
        variants.append(("backend_rtt_ms", v, dict(backend_rtt=v * 1e-3)))
    for key, label in (("mtls_scale", "mtls_compute_x"), ("ocsp_scale", "ocsp_service_x"), ("pe_scale", "pe_decision_x")):
        for f in cal["compute_scale_factors"]:
            variants.append((label, f, {key: f}))
    variants.append(("mtls_round_trips", 3, dict(mtls_rt=3)))
    variants.append(("loopback (no network)", 0, dict(access_rtt=0.0, backend_rtt=0.0)))
    tasks = [("cal_fleet", dict(n=ctx.n_def, seed=s, ov=ov, until=ctx.horizon, keep=("totals",)))
             for (_, _, ov) in variants for s in ctx.seeds]
    res = ctx.run(tasks)
    rows = []
    k = len(ctx.seeds)
    timeout = cfg["run"]["message_timeout_context_s"]
    for j, (param, val, ov) in enumerate(variants):
        rs = res[j * k:(j + 1) * k]
        row = {"n_evse": ctx.n_def, "parameter": param, "value": val}
        row.update(pcts(cat(rs, "totals"), "pooled_"))
        row.update(ctx.sl([r["mean_total"] for r in rs], "seed_mean_"))
        row["pct_message_timeout"] = 100.0 * row["pooled_mean"] / 1000.0 / timeout
        rows.append(row)
    write_csv(ctx.path("C_network_sensitivity.csv"), rows)
    ctx.summary["network"] = {f"{r['parameter']}={r['value']}": r["pooled_mean"] for r in rows}


def _burst_variants(ctx, fleets, variants, max_scale_seeds=None):
    """variants: list of (label dict, overrides, fraction, spread). Returns rows."""
    tasks, spans = [], []
    for n in fleets:
        for lab, ov, fr, sp in variants:
            seeds = ctx.seeds_for(n)
            if max_scale_seeds and n in ctx.scale_fleets:
                seeds = seeds[:max_scale_seeds]
            spans.append((n, lab, len(tasks), len(seeds), ov))
            for s in seeds:
                tasks.append(("cal_burst", dict(n=n, seed=s, ov=ov, fraction=fr, spread=sp)))
    res = ctx.run(tasks)
    rows = []
    for n, lab, start, k, ov in spans:
        rs = res[start:start + k]
        row = {"n_evse": n, **lab, "seeds": k}
        row.update(burst_row(ctx, rs, cluster=(n <= 1000)))
        rows.append((row, rs))
    return rows


def block_burst(ctx):
    cfg = ctx.cfg
    cal = cfg["calibrated"]
    s = cal["ocsp_service_ms"]["mean"]
    # requests reach the responder spread by the variability of the mTLS and PE compute times
    sigma_a = math.hypot(M.Dist(cal["mtls_compute_ms"], HERE).describe()["sd_ms"], M.Dist(cal["pe_decision_ms"], HERE).describe()["sd_ms"])
    fleets = ctx.fleets + ctx.scale_fleets
    variants = [({"ocsp_capacity": c}, dict(ocsp_capacity=c), ctx.frac, 0.0) for c in cal["ocsp_capacity_grid"]]
    out = []
    for row, rs in _burst_variants(ctx, fleets, variants):
        nb = int(row["n_evse"] * ctx.frac)
        c = row["ocsp_capacity"]
        row["requests_per_seed"] = nb
        row["formula_s(n/c+1)/2"] = S.simultaneous_mean_approx(nb, c, s)
        row["formula_exact_fixed_service"] = S.simultaneous_mean_det(nb, c, s)
        row["err_formula_pct"] = 100.0 * (row["formula_s(n/c+1)/2"] - row["responder_latency_mean"]) / row["responder_latency_mean"]
        row["formula_p95"] = S.simultaneous_quantile(nb, c, s, 0.95)
        closed = S.spread_mean_closed(nb, c, s, sigma_a)
        row["arrival_spread_sd"] = sigma_a
        row["formula_with_arrival_spread"] = closed if closed is not None else float("nan")
        row["err_formula_with_spread_pct"] = (100.0 * (closed - row["responder_latency_mean"]) / row["responder_latency_mean"]
                                              if closed is not None else float("nan"))
        w, sv = cat(rs, "b_wait"), cat(rs, "b_svc")
        row.update(S.variance_shares(w, sv))
        out.append(row)
    write_csv(ctx.path("C_burst.csv"), out)
    c0 = cal["ocsp_capacity"]
    ref = {r["n_evse"]: r for r in out if r["ocsp_capacity"] == c0}
    ctx.summary["burst"] = {str(n): {k: r[k] for k in ("responder_latency_mean", "responder_latency_p95", "wait_mean", "wait_p95",
                                                         "wait_p99", "service_mean", "queue_share_pct", "seed_p95_mean", "seed_p95_sd",
                                                         "formula_s(n/c+1)/2", "err_formula_pct", "session_total_mean",
                                                         "session_total_p95", "var_wait_share_pct")} for n, r in ref.items()}
    ctx.summary["burst_single_slot"] = {str(r["n_evse"]): {"responder_latency_mean": r["responder_latency_mean"],
                                                             "responder_latency_p95": r["responder_latency_p95"]}
                                        for r in out if r["ocsp_capacity"] == 1}


def block_workload(ctx):
    cfg = ctx.cfg
    bw, net = cfg["scenarios"]["burst_workload"], cfg["calibrated"]["network"]
    fleets = [ctx.fleets[-1]] + ctx.scale_fleets[-1:]
    variants = [({"parameter": "fraction", "value": f}, {}, f, 0.0) for f in bw["fraction_grid"]]
    variants += [({"parameter": "start_spread_s", "value": sp}, {}, ctx.frac, float(sp)) for sp in bw["start_spread_s_grid"]]
    variants += [({"parameter": "access_rtt_spread", "value": v}, dict(rtt_spread=v), ctx.frac, 0.0) for v in net["access_rtt_spread_grid"]]
    rows = [dict(inputs="calibrated", **row) for row, _ in _burst_variants(ctx, fleets, variants)]
    write_csv(ctx.path("C_burst_workload.csv"), rows)
    ctx.summary["workload"] = {f"{r['n_evse']}:{r['parameter']}={r['value']}": [r["responder_latency_p95"], r["seed_p95_sd"]] for r in rows}


def block_pe(ctx):
    cfg = ctx.cfg
    # (a) distributed starts, paired on the same random numbers
    tasks = []
    for pe_on in (False, True):
        for s in ctx.seeds:
            tasks.append(("cal_fleet", dict(n=ctx.n_def, seed=s, ov=dict(pe_enabled=pe_on), until=ctx.horizon, keep=("totals",))))
    res = ctx.run(tasks)
    k = len(ctx.seeds)
    off, on = res[:k], res[k:]
    rows = []
    a, b = cat(off, "totals"), cat(on, "totals")
    diff = [y["mean_total"] - x["mean_total"] for x, y in zip(off, on)]
    for label, arr, rs in (("protocol baseline: mTLS + certificate status", a, off), ("with PE decision", b, on)):
        row = {"workload": "distributed starts", "n_evse": ctx.n_def, "case": label}
        row.update(pcts(arr, "session_total_"))
        row.update(ctx.sl([r["mean_total"] for r in rs], "seed_mean_"))
        rows.append(row)
    inc = {"workload": "distributed starts", "n_evse": ctx.n_def, "case": "increment (paired by seed)",
           "session_total_mean": float(b.mean() - a.mean()),
           "session_total_p50": float(np.percentile(b, 50) - np.percentile(a, 50)),
           "session_total_p95": float(np.percentile(b, 95) - np.percentile(a, 95)),
           "session_total_p99": float(np.percentile(b, 99) - np.percentile(a, 99)),
           "increment_pct_of_baseline": 100.0 * float(b.mean() - a.mean()) / float(a.mean())}
    inc.update(ctx.sl(diff, "seed_mean_"))
    rows.append(inc)
    # (b) synchronized burst, PE with unlimited or finite capacity
    fleets = ctx.fleets + ctx.scale_fleets
    variants = [({"case": "protocol baseline: mTLS + certificate status", "pe_capacity": ""}, dict(pe_enabled=False), ctx.frac, 0.0)]
    for c in cfg["scenarios"]["pe_increment"]["pe_capacity_grid"]:
        variants.append(({"case": "with PE decision", "pe_capacity": "unlimited" if c is None else c}, dict(pe_capacity=c), ctx.frac, 0.0))
    base = {}
    for row, rs in _burst_variants(ctx, fleets, variants):
        n = row["n_evse"]
        means = [float(r["b_total"].mean()) for r in rs]
        if row["case"].startswith("protocol"):
            base[n] = (row["session_total_mean"], row["session_total_p95"], means)
        r2 = {"workload": "synchronized burst", "n_evse": n, "case": row["case"], "pe_capacity": row["pe_capacity"],
              "session_total_mean": row["session_total_mean"], "session_total_p50": row["session_total_p50"],
              "session_total_p95": row["session_total_p95"], "session_total_p99": row["session_total_p99"],
              "pe_wait_mean": row["pe_wait_mean"], "responder_latency_mean": row["responder_latency_mean"],
              "completion_mean": row["completion_mean"]}
        if not row["case"].startswith("protocol"):
            bm, bp, bmeans = base[n]
            r2["increment_mean"] = row["session_total_mean"] - bm
            r2["increment_p95"] = row["session_total_p95"] - bp
            r2["increment_pct_of_baseline"] = 100.0 * (row["session_total_mean"] - bm) / bm
            r2.update(ctx.sl([y - x for x, y in zip(bmeans, means)], "seed_mean_"))
        rows.append(r2)
    write_csv(ctx.path("C_pe_increment.csv"), rows)
    ctx.summary["pe"] = {"distributed_increment_mean_ms": inc["session_total_mean"], "distributed_increment_p95_ms": inc["session_total_p95"],
                         "distributed_increment_ci": [inc["seed_mean_ci_low"], inc["seed_mean_ci_high"]],
                         "baseline_mean_ms": float(a.mean()), "increment_pct": inc["increment_pct_of_baseline"]}


def _status_cases(cfg):
    st = cfg["scenarios"]["status"]
    cases = [("online lookup", dict(status_mode="online"))]
    for ttl in st["cache_ttl_s"]:
        cases.append((f"cache, validity {ttl} s", dict(status_mode="cache", cache_ttl=float(ttl))))
    cases.append((f"stapled, refresh {st['staple_refresh_s']} s, validity {st['staple_validity_s']} s", dict(status_mode="staple")))
    return cases


def block_status(ctx):
    cfg = ctx.cfg
    cases = _status_cases(cfg)
    c0 = cfg["calibrated"]["ocsp_capacity"]
    # (a) distributed starts over the whole horizon
    fleets_a = sorted({ctx.n_def, ctx.fleets[-1]})
    tasks, spans = [], []
    for n in fleets_a:
        for label, ov in cases:
            spans.append((n, label, len(tasks)))
            for s in ctx.seeds:
                tasks.append(("cal_fleet", dict(n=n, seed=s, ov=ov, until=ctx.horizon)))
    res = ctx.run(tasks)
    k = len(ctx.seeds)
    hours = ctx.horizon / 3600.0
    rows = []
    for n, label, start in spans:
        rs = res[start:start + k]
        tot = sum(r["n"] for r in rs)
        rows.append({"n_evse": n, "status_mode": label, "sessions": tot,
                     **ctx.sl([r["mean_total"] for r in rs], "session_total_seed_mean_"),
                     "status_stage_mean": float(np.mean([r["mean_status"] for r in rs])),
                     "served_without_lookup_pct": 100.0 * sum(r["n_cache"] + r["n_staple"] for r in rs) / tot,
                     "session_lookups_per_station_hour": sum(r["n_online"] for r in rs) / (k * n * hours),
                     "background_refreshes_per_station_hour": sum(r["n_refresh"] for r in rs) / (k * n * hours),
                     "responder_utilization_pct": 100.0 * float(np.mean([r["o_svc_sum_s"] for r in rs])) / (c0 * ctx.horizon),
                     "status_age_at_use_mean_s": float(np.nanmean([r["age_mean_s"] for r in rs])) if any(not math.isnan(r["age_mean_s"]) for r in rs) else 0.0,
                     "status_age_at_use_max_s": float(np.nanmax([r["age_max_s"] for r in rs])) if any(not math.isnan(r["age_max_s"]) for r in rs) else 0.0})
    write_csv(ctx.path("C_status_s1.csv"), rows)
    # (b) synchronized re-establishment on top of the running system
    until = ctx.t_event + 60.0
    bcases = [(label, ov, False) for label, ov in cases]
    bcases.append((cases[2][0] + ", state lost", cases[2][1], True))
    bcases.append((cases[-1][0] + ", state lost", cases[-1][1], True))
    tasks, spans = [], []
    for n in ctx.fleets:
        for label, ov, cold in bcases:
            spans.append((n, label, cold, len(tasks)))
            for s in ctx.seeds:
                tasks.append(("cal_fleet", dict(n=n, seed=s, ov=ov, until=until,
                                                burst=dict(at=ctx.t_event, fraction=ctx.frac, spread=0.0, cold=cold))))
    res = ctx.run(tasks)
    brows = []
    for n, label, cold, start in spans:
        rs = res[start:start + k]
        row = {"n_evse": n, "status_mode": label, "state_at_burst": "lost" if cold else "kept"}
        row.update(burst_row(ctx, rs))
        row.update(ctx.sl([p95_or_nan(r["b_status"]) for r in rs], "seed_status_p95_"))
        brows.append(row)
    write_csv(ctx.path("C_status_burst.csv"), brows)
    big = ctx.fleets[-1]
    ctx.summary["status"] = {
        "s1": {r["status_mode"]: {"mean_ms": r["session_total_seed_mean_mean"], "no_lookup_pct": r["served_without_lookup_pct"],
                                  "age_max_s": r["status_age_at_use_max_s"]} for r in rows if r["n_evse"] == ctx.n_def},
        "burst_" + str(big): {r["status_mode"]: {"online_lookup_pct": r["online_lookup_pct"], "status_stage_mean": r["status_stage_mean"],
                                                   "status_stage_p95": r["status_stage_p95"], "wait_mean": r["wait_mean"]}
                              for r in brows if r["n_evse"] == big}}


def block_outage(ctx):
    cfg = ctx.cfg
    oc = cfg["scenarios"]["outage"]
    n = ctx.fleets[-1] if ctx.quick else oc["fleet_size"]
    tasks, spans = [], []
    for d in oc["durations_s"]:
        for case in oc["status_cases"]:
            ov = dict(status_mode=case["mode"], ocsp_outages=((ctx.t_event, ctx.t_event + d),))
            if "cache_ttl_s" in case:
                ov["cache_ttl"] = float(case["cache_ttl_s"])
            spans.append((d, case["label"], len(tasks)))
            for s in ctx.seeds:
                tasks.append(("cal_fleet", dict(n=n, seed=s, ov=ov, until=ctx.t_event + d + oc["recovery_tail_s"], retry=True,
                                                window=(ctx.t_event, ctx.t_event + d))))
    res = ctx.run(tasks)
    k = len(ctx.seeds)
    rows = []
    for d, label, start in spans:
        rs = res[start:start + k]
        tot = sum(r["w_n"] for r in rs)
        delay = cat(rs, "w_delay_ms")
        rows.append({"n_evse": n, "outage_s": d, "status_mode": label, "sessions_in_outage": tot,
                     "sessions_in_outage_per_seed": tot / k,
                     "unaffected_pct": 100.0 * sum(r["w_unaffected"] for r in rs) / tot if tot else float("nan"),
                     "served_from_cache_or_staple_pct": 100.0 * sum(r["w_local"] for r in rs) / tot if tot else float("nan"),
                     "delayed_pct": 100.0 * sum(r["w_delayed"] for r in rs) / tot if tot else float("nan"),
                     "denied_pct": 100.0 * sum(r["w_denied"] for r in rs) / tot if tot else float("nan"),
                     "delayed_status_stage_mean_s": float(delay.mean()) / 1000.0 if delay.size else float("nan"),
                     "delayed_status_stage_p95_s": float(np.percentile(delay, 95)) / 1000.0 if delay.size else float("nan"),
                     **ctx.sl([r["w_recovery_s"] for r in rs], "last_delayed_admission_after_recovery_s_"),
                     "failed_staple_refreshes_per_seed": float(np.mean([r.get("n_refresh_fail", 0) for r in rs]))})
    write_csv(ctx.path("C_outage.csv"), rows)
    ctx.summary["outage"] = {f"{r['outage_s']}s|{r['status_mode']}": {"unaffected_pct": r["unaffected_pct"], "delayed_pct": r["delayed_pct"],
                                                                       "denied_pct": r["denied_pct"]} for r in rows}


def block_timeout(ctx):
    cfg = ctx.cfg
    tb, rt = cfg["scenarios"]["timeout_burst"], cfg["scenarios"]["retry"]
    fleets = [ctx.fleets[-1]] + ctx.scale_fleets[-1:] if ctx.quick else tb["fleet_sizes"]
    variants = []
    for cap in tb["capacity_grid"]:
        variants.append(({"ocsp_capacity": cap, "timeout_s": "none", "jitter": ""}, dict(ocsp_capacity=cap), ctx.frac, 0.0))
        for to in tb["timeout_s_grid"]:
            for jit in tb["jitter_grid"]:
                variants.append(({"ocsp_capacity": cap, "timeout_s": to, "jitter": "yes" if jit else "no"},
                                 dict(ocsp_capacity=cap, timeout=float(to), max_attempts=int(rt["max_attempts"]), jitter=bool(jit)),
                                 ctx.frac, 0.0))
    rows = []
    for row, rs in _burst_variants(ctx, fleets, variants, max_scale_seeds=tb.get("scaleup_seeds")):
        row["denied_pct"] = 100.0 - row["admitted_pct"]
        rows.append({k: row[k] for k in ("n_evse", "ocsp_capacity", "timeout_s", "jitter", "seeds", "sessions", "admitted_pct", "denied_pct",
                                         "retried_pct", "attempts_per_session", "status_stage_mean", "status_stage_p50", "status_stage_p95",
                                         "status_stage_p99", "session_total_mean", "session_total_p95", "completion_mean")})
    write_csv(ctx.path("C_timeout_burst.csv"), rows)
    ctx.summary["timeout"] = {f"{r['n_evse']}|c={r['ocsp_capacity']}|to={r['timeout_s']}|jit={r['jitter']}":
                              [r["denied_pct"], r["retried_pct"], r["status_stage_p95"]] for r in rows}


def block_command(ctx):
    cfg = ctx.cfg
    cm, cal = cfg["scenarios"]["command"], cfg["calibrated"]
    fleets = ctx.fleets if ctx.quick else cm["fleet_sizes"]
    s_pe, fixed, per = cal["pe_decision_ms"]["mean"], cal["gate"]["pep_fixed_ms"], cal["gate"]["pep_per_command_ms"]
    tasks, spans = [], []
    for design in cm["designs"]:
        for cpe in cm["pe_capacity_grid"]:
            for kf in fleets:
                spans.append((design, cpe, kf, None, len(tasks)))
                for s in ctx.seeds:
                    tasks.append(("cmd", dict(seed=s, design=design, pe_cap=cpe, k=kf)))
                for period in cm["periods_s"]:
                    spans.append((design, cpe, kf, period, len(tasks)))
                    for s in ctx.seeds:
                        tasks.append(("cmd", dict(seed=s, design=design, pe_cap=cpe, k=kf, period=float(period),
                                                  horizon=float(cm["periodic_horizon_s"]))))
    res = ctx.run(tasks)
    k = len(ctx.seeds)
    rows = []
    for design, cpe, kf, period, start in spans:
        rs = res[start:start + k]
        row = {"design": design, "pe_capacity": cpe, "commands_per_instruction": kf, "period_s": "single" if period is None else period}
        if period is None:
            lat = cat(rs, "routine")
            row.update(pcts(lat, "command_latency_"))
            row.update(ctx.sl([float(r["routine"].max()) for r in rs], "instruction_completion_seed_"))
        else:
            row["command_latency_mean"] = float(np.mean([r["mean"] for r in rs]))
            row["command_latency_p95"] = float(np.mean([r["p95"] for r in rs]))
            row.update(ctx.sl([r["max"] for r in rs], "instruction_completion_seed_"))
            row["first_instruction_completion"] = float(np.mean([r["first_complete"] for r in rs]))
            row["last_instruction_completion"] = float(np.mean([r["last_complete"] for r in rs]))
            row["offered_load"] = (kf * s_pe / (cpe * period * 1000.0)) if design == "per_command" else (kf * per + fixed) / (period * 1000.0)
        if design == "per_command":
            row["formula_mean"] = fixed + S.simultaneous_mean_approx(kf, cpe, s_pe)
            row["formula_completion"] = fixed + s_pe * math.ceil(kf / cpe)
        else:
            row["formula_mean"] = fixed + s_pe + per * (kf + 1) / 2.0
            row["formula_completion"] = fixed + s_pe + per * kf
        rows.append(row)
    write_csv(ctx.path("C_command.csv"), rows)
    ctx.summary["command"] = {f"{r['design']}|c={r['pe_capacity']}|k={r['commands_per_instruction']}|T={r['period_s']}":
                              [r["command_latency_mean"], r["command_latency_p95"], r["instruction_completion_seed_mean"]] for r in rows}


def block_emergency(ctx):
    cfg = ctx.cfg
    em, cm = cfg["scenarios"]["emergency"], cfg["scenarios"]["command"]
    fleets = ctx.fleets if ctx.quick else cm["fleet_sizes"]
    tasks, spans = [], []
    for design in cm["designs"]:
        for kf in fleets:
            for frac in em["target_fraction_grid"]:
                for disc in em["disciplines"]:
                    spans.append((design, kf, frac, disc, len(tasks)))
                    for s in ctx.seeds:
                        tasks.append(("cmd", dict(seed=s, design=design, pe_cap=em["pe_capacity"], k=kf, discipline=disc, emergency_frac=frac)))
    res = ctx.run(tasks)
    k = len(ctx.seeds)
    rows = []
    for design, kf, frac, disc, start in spans:
        rs = res[start:start + k]
        e, r = cat(rs, "emergency"), cat(rs, "routine")
        row = {"design": design, "pe_capacity": em["pe_capacity"], "routine_commands": kf,
               "emergency_commands": max(1, int(round(kf * frac))), "discipline": disc}
        row.update(pcts(e, "emergency_latency_"))
        row.update(ctx.sl([float(x["emergency"].max()) for x in rs], "emergency_completion_seed_"))
        row.update(pcts(r, "routine_latency_", qs=(95,)))
        row["routine_completion_mean"] = float(np.mean([x["routine"].max() for x in rs]))
        rows.append(row)
    write_csv(ctx.path("C_emergency_priority.csv"), rows)
    ctx.summary["emergency"] = {f"{r['design']}|k={r['routine_commands']}|ke={r['emergency_commands']}|{r['discipline']}":
                                [r["emergency_latency_mean"], r["emergency_latency_p95"], r["emergency_completion_seed_mean"]] for r in rows}


def block_failure(ctx):
    """Load-reducing commands during a PE outage: F1, the degraded mode F2b for each validity
    period of the pre-authorization, F2b for a group whose normal lower bound is above 0 kW
    (floor_cases), and F3."""
    cfg = ctx.cfg
    fp = cfg["scenarios"]["failure_policy"]
    ec = fp["emergency_command"]
    keys = ("preauth_ttl_s", "preauth_refresh_s", "floor_frac", "max_duration_s")
    main = {k: fp["F2b"][k] for k in keys}
    sets = [("F1", "", main)]
    for ttl in fp["preauth_ttl_grid_s"]:
        label = "unified parameters" + (" (default validity)" if ttl == main["preauth_ttl_s"] else "")
        sets.append(("F2b", label, dict(main, preauth_ttl_s=ttl)))
    for fc in fp.get("floor_cases", []):           # the floor is the lower bound of the group's normal envelope
        sets.append(("F2b", fc["label"], dict(main, floor_frac=fc["floor_frac"])))
    sets.append(("F3", "", main))
    tasks, spans = [], []
    for policy, label, f2n in sets:
        for d in fp["outage_durations_s"]:
            for x in ec["requested_limit_frac_grid"]:
                spans.append((policy, label, f2n, d, x, len(tasks)))
                for s in ctx.seeds:
                    tasks.append(("fp", dict(seed=s, policy=policy, outage_s=float(d), f2=f2n, limit_frac=float(x),
                                             duration_s=float(ec["requested_duration_s"]))))
    res = ctx.run(tasks)
    k = len(ctx.seeds)
    rows = []
    for policy, label, f2n, d, x, start in spans:
        a = np.concatenate(res[start:start + k])
        delay = a[:, 1]
        row = {"policy": policy, "parameter_set": label, "pe_outage_s": d, "requested_limit_frac": x,
               "requested_duration_s": ec["requested_duration_s"], "commands": int(a.shape[0]),
               "admitted_on_first_attempt_pct": 100.0 * float(np.mean(a[:, 2] == 1)),
               "admitted_in_degraded_mode_pct": 100.0 * float(np.mean(a[:, 3] == 1)),
               "admitted_before_pe_returns_pct": 100.0 * float(np.mean(a[:, 0] + delay < d)),
               "delay_to_admission_mean_s": float(delay.mean()), "delay_to_admission_p50_s": float(np.percentile(delay, 50)),
               "delay_to_admission_p95_s": float(np.percentile(delay, 95)), "delay_to_admission_max_s": float(delay.max())}
        if policy == "F2b":
            row.update(f2n)
        rows.append(row)
    write_csv(ctx.path("C_failure_policy.csv"), rows)
    ctx.summary["failure"] = {
        f"{r['policy']}{'|ttl=' + str(r['preauth_ttl_s']) + '|floor=' + str(r['floor_frac']) if r['policy'] == 'F2b' else ''}|D={r['pe_outage_s']}|x={r['requested_limit_frac']}":
        [r["admitted_before_pe_returns_pct"], r["delay_to_admission_mean_s"], r["delay_to_admission_p95_s"]] for r in rows}


def block_contention(ctx):
    """Where does a synchronized burst queue again? Service time x round-trip time x round-trip spread."""
    cfg = ctx.cfg
    cal, cn = cfg["calibrated"], cfg["scenarios"]["contention"]
    net = cal["network"]
    d0 = M.Dist(cal["ocsp_service_ms"], HERE).describe()
    s0 = cal["ocsp_service_ms"]["mean"]
    services = [s0] + list(cn["service_ms_above_measured"])
    fleets = (ctx.fleets[-1:] + ctx.scale_fleets) if ctx.quick else cn["fleet_sizes"]
    rt, ref = net["mtls_round_trips"], net["access_rtt_ms"]
    variants = []
    for c in cn["slots"]:
        for sv in services:
            base = dict(ocsp_capacity=c, ocsp_scale=sv / s0)
            variants.append(({"ocsp_capacity": c, "service_ms": sv, "access_rtt_ms": ref, "rtt_spread": 0.0}, dict(base), ctx.frac, 0.0))
            for sp in cn["rtt_spread_grid"]:
                for r in cn["access_rtt_grid_ms"]:
                    variants.append(({"ocsp_capacity": c, "service_ms": sv, "access_rtt_ms": r, "rtt_spread": sp},
                                     dict(base, access_rtt=r * 1e-3, rtt_spread=sp), ctx.frac, 0.0))
        for r in (0, max(cn["access_rtt_grid_ms"])):      # identical round-trip time only shifts the burst
            variants.append(({"ocsp_capacity": c, "service_ms": s0, "access_rtt_ms": r, "rtt_spread": 0.0},
                             dict(ocsp_capacity=c, access_rtt=r * 1e-3), ctx.frac, 0.0))
    rows = []
    for row, rs in _burst_variants(ctx, fleets, variants, max_scale_seeds=cn.get("scaleup_seeds")):
        n, c, sv = int(row["n_evse"] * ctx.frac), row["ocsp_capacity"], row["service_ms"]
        clear = n * sv / c
        window = rt * row["access_rtt_ms"] * 2.0 * row["rtt_spread"]
        no_wait = d0["p95_ms"] * sv / s0
        if window <= 0:
            f95, fmean = S.simultaneous_quantile(n, c, sv, 0.95), S.simultaneous_mean_approx(n, c, sv)
        else:                                             # arrivals uniform over the window, served at rate c/s
            f95 = 0.95 * (clear - window) + sv if clear > window else no_wait
            fmean = 0.5 * (clear - window) + sv if clear > window else sv
        rows.append({"n_evse": row["n_evse"], "ocsp_capacity": c, "service_ms": sv, "access_rtt_ms": row["access_rtt_ms"],
                     "rtt_spread": row["rtt_spread"], "seeds": row["seeds"], "requests_per_seed": n,
                     "clear_time_ms": clear, "arrival_window_ms": window,
                     "responder_latency_mean": row["responder_latency_mean"], "responder_latency_p95": row["responder_latency_p95"],
                     "seed_p95_mean": row["seed_p95_mean"], "seed_p95_sd": row["seed_p95_sd"],
                     "wait_mean": row["wait_mean"], "wait_p95": row["wait_p95"], "no_wait_p95": no_wait,
                     "p95_over_no_wait": row["responder_latency_p95"] / no_wait,
                     "formula_mean": fmean, "formula_p95": f95,
                     "err_formula_p95_pct": 100.0 * (f95 - row["responder_latency_p95"]) / row["responder_latency_p95"],
                     "session_total_mean": row["session_total_mean"], "session_total_p95": row["session_total_p95"]})
    write_csv(ctx.path("C_contention.csv"), rows)
    hom = [r for r in rows if r["rtt_spread"] == 0.0 and r["access_rtt_ms"] == ref]
    ctx.summary["contention"] = {f"{r['n_evse']}|c={r['ocsp_capacity']}|s={r['service_ms']:g}": [r["responder_latency_mean"], r["responder_latency_p95"]]
                                 for r in hom}


def block_threshold(ctx):
    """Thresholds read from C_contention.csv: the service time at which the burst p95 reaches each
    limit, checked by a run at the closed-form value, and the round-trip time at which
    station-to-station spread brings it back under the limit."""
    cfg = ctx.cfg
    cal, cn = cfg["calibrated"], cfg["scenarios"]["contention"]
    s0, rt = cal["ocsp_service_ms"]["mean"], cal["network"]["mtls_round_trips"]
    path = ctx.path("C_contention.csv")
    if not os.path.exists(path):
        print("  C_contention.csv not found: run the contention block first")
        return
    with open(path, newline="", encoding="utf-8") as f:
        data = [{k: (float(v) if v not in ("",) else float("nan")) for k, v in r.items()} for r in csv.DictReader(f)]
    ref = cal["network"]["access_rtt_ms"]
    limits = [float(t) for t in cn["thresholds_ms"]]
    fleets = sorted({int(r["n_evse"]) for r in data})
    slots = sorted({int(r["ocsp_capacity"]) for r in data})
    out, tasks, spans = [], [], []
    for n_evse in fleets:
        n = int(n_evse * ctx.frac)
        for c in slots:
            hom = sorted([r for r in data if r["n_evse"] == n_evse and r["ocsp_capacity"] == c and r["rtt_spread"] == 0.0
                          and r["access_rtt_ms"] == ref], key=lambda r: r["service_ms"])
            for lim in limits:
                below = [r for r in hom if r["responder_latency_p95"] < lim]
                above = [r for r in hom if r["responder_latency_p95"] >= lim]
                s_star = lim / math.ceil(0.95 * n / c)
                row = {"kind": "service time", "n_evse": n_evse, "ocsp_capacity": c, "limit_ms": lim,
                       "last_grid_value_below": below[-1]["service_ms"] if below else float("nan"),
                       "p95_there": below[-1]["responder_latency_p95"] if below else float("nan"),
                       "first_grid_value_at_or_above": above[0]["service_ms"] if above else float("nan"),
                       "p95_there_2": above[0]["responder_latency_p95"] if above else float("nan"),
                       "closed_form_threshold": s_star,
                       "note": ("already at or above the limit with the measured service time" if not below else
                                ("not reached up to the largest service time in the grid" if not above else ""))}
                seeds = ctx.seeds_for(n_evse)
                if n_evse in ctx.scale_fleets:
                    seeds = seeds[:cn.get("scaleup_seeds") or len(seeds)]
                spans.append((len(out), len(tasks), len(seeds)))
                for sd in seeds:
                    tasks.append(("cal_burst", dict(n=n_evse, seed=sd, ov=dict(ocsp_capacity=c, ocsp_scale=s_star / s0), fraction=ctx.frac)))
                out.append(row)
                # spread of round-trip times that brings the burst back under the limit
                for sv in sorted({r["service_ms"] for r in hom}):
                    h = next(r for r in hom if r["service_ms"] == sv)
                    if h["responder_latency_p95"] < lim:
                        continue
                    clear = n * sv / c
                    for sp in sorted({r["rtt_spread"] for r in data if r["rtt_spread"] > 0}):
                        ser = sorted([r for r in data if r["n_evse"] == n_evse and r["ocsp_capacity"] == c and r["service_ms"] == sv
                                      and r["rtt_spread"] == sp], key=lambda r: r["access_rtt_ms"])
                        ab = [r for r in ser if r["responder_latency_p95"] >= lim]
                        be = [r for r in ser if r["responder_latency_p95"] < lim]
                        out.append({"kind": "round-trip spread", "n_evse": n_evse, "ocsp_capacity": c, "limit_ms": lim,
                                    "service_ms": sv, "rtt_spread": sp, "clear_time_ms": clear,
                                    "p95_identical_round_trips": h["responder_latency_p95"],
                                    "last_grid_value_at_or_above": ab[-1]["access_rtt_ms"] if ab else float("nan"),
                                    "p95_there": ab[-1]["responder_latency_p95"] if ab else float("nan"),
                                    "first_grid_value_below": be[0]["access_rtt_ms"] if be else float("nan"),
                                    "p95_there_2": be[0]["responder_latency_p95"] if be else float("nan"),
                                    "closed_form_threshold": (clear - (lim - sv) / 0.95) / (rt * 2.0 * sp),
                                    "note": "" if be else "still at or above the limit at the largest round-trip time in the grid"})
    res = ctx.run(tasks)
    for i, start, k in spans:
        rs = res[start:start + k]
        lat = np.concatenate([r["b_wait"] + r["b_svc"] for r in rs])
        out[i]["simulated_p95_at_closed_form_threshold"] = float(np.percentile(lat, 95))
        out[i]["simulated_mean_at_closed_form_threshold"] = float(lat.mean())
    lp = ctx.path("L_burst_seed_summary.csv")
    if os.path.exists(lp):
        with open(lp, newline="", encoding="utf-8") as f:
            leg = [r for r in csv.DictReader(f)]
        big = max(leg, key=lambda r: float(r["n_evse"]))
        out.append({"kind": "assumed processing times", "n_evse": int(float(big["n_evse"])), "ocsp_capacity": cfg["legacy_baseline"]["ocsp_default_capacity"],
                    "service_ms": cfg["legacy_baseline"]["ocsp_service_s"]["mean"] * 1000.0,
                    "p95_there": float(big["pooled_p95"]), "simulated_mean_at_closed_form_threshold": float(big["pooled_mean"]),
                    "note": "assumed processing times: service 20 ms, handshake 150 +/- 30 ms spreads the arrivals; p95_there is the pooled p95 and simulated_mean_at_closed_form_threshold the pooled mean"})
    write_csv(ctx.path("C_contention_thresholds.csv"), out)
    ctx.summary["threshold"] = {f"{r['n_evse']}|c={r['ocsp_capacity']}|{r['limit_ms']:g}ms": [r["closed_form_threshold"], r.get("simulated_p95_at_closed_form_threshold")]
                                for r in out if r["kind"] == "service time"}


def block_samples(ctx):
    """One file of latency samples for the feeder study: one row per session or command."""
    cfg = ctx.cfg
    fp = cfg["scenarios"]["failure_policy"]
    n_big = ctx.fleets[-1]
    rng = np.random.default_rng(ctx.bseed)
    cases = []
    r = ctx.run([("cal_fleet", dict(n=ctx.n_def, seed=s, ov={}, until=ctx.horizon, keep=("totals",))) for s in ctx.seeds])
    cases.append(("session_distributed", f"session establishment, distributed starts, {ctx.n_def} stations, reference network", cat(r, "totals")))
    r = ctx.run([("cal_burst", dict(n=n_big, seed=s, ov={}, fraction=ctx.frac)) for s in ctx.seeds])
    cases.append((f"session_burst_{n_big}", f"session establishment, synchronized start of half of {n_big} stations", cat(r, "b_total")))
    for design in cfg["scenarios"]["command"]["designs"]:
        r = ctx.run([("cmd", dict(seed=s, design=design, pe_cap=1, k=n_big)) for s in ctx.seeds])
        cases.append((f"command_{design}_k{n_big}", f"authorization latency per command, one instruction to {n_big} stations, design {design}, one PE process", cat(r, "routine")))
    f2 = {k: fp["F2b"][k] for k in ("preauth_ttl_s", "preauth_refresh_s", "floor_frac", "max_duration_s")}
    x = fp["emergency_command"]["requested_limit_frac_grid"][0]
    for policy in ("F1", "F2b"):
        for d in fp["outage_durations_s"]:
            r = ctx.run([("fp", dict(seed=s, policy=policy, outage_s=float(d), f2=f2, limit_frac=float(x),
                                     duration_s=float(fp["emergency_command"]["requested_duration_s"]))) for s in ctx.seeds])
            cases.append((f"pe_outage_{policy}_{d}s", f"delay to admission of a load-reducing command issued during a {d} s PE outage, policy {policy}" + (f" with pre-authorizations valid for {f2['preauth_ttl_s']} s" if policy == "F2b" else "") + f", requested limit {x} of rating",
                          np.concatenate(r)[:, 1] * 1000.0))
    desc = []
    with open(ctx.path("C_delay_samples.csv"), "w", encoding="utf-8", newline="") as f:   # plain CSV: read directly by the feeder study
        f.write("case,latency_ms\n")
        for name, text, arr in cases:
            a = arr if arr.size <= 20000 else rng.choice(arr, 20000, replace=False)
            for v in a:
                f.write(f"{name},{v:.6f}\n")
            desc.append({"case": name, "description": text, "rows": int(a.size), "mean_ms": float(arr.mean()),
                         "p50_ms": float(np.percentile(arr, 50)), "p95_ms": float(np.percentile(arr, 95)), "p99_ms": float(np.percentile(arr, 99))})
    print("  wrote C_delay_samples.csv")
    write_csv(ctx.path("C_delay_cases.csv"), desc)
    ctx.summary["samples"] = {d["case"]: [d["mean_ms"], d["p95_ms"]] for d in desc}


BLOCKS = [("legacy", block_legacy), ("s1", block_s1), ("network", block_network), ("burst", block_burst),
          ("workload", block_workload), ("pe", block_pe), ("status", block_status), ("outage", block_outage),
          ("timeout", block_timeout), ("command", block_command), ("emergency", block_emergency),
          ("failure", block_failure), ("contention", block_contention), ("threshold", block_threshold), ("samples", block_samples)]


# =============================================================== metadata
def _memory_gb():
    try:
        import ctypes

        class MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong)] + \
                       [(n, ctypes.c_ulonglong) for n in ("ullTotalPhys", "ullAvailPhys", "ullTotalPageFile", "ullAvailPageFile",
                                                          "ullTotalVirtual", "ullAvailVirtual", "sullAvailExtendedVirtual")]
        ms = MS()
        ms.dwLength = ctypes.sizeof(MS)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))
        return round(ms.ullTotalPhys / 2 ** 30, 1)
    except Exception:
        try:
            return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2 ** 30, 1)
        except Exception:
            return None


def _cpu_name():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            return winreg.QueryValueEx(k, "ProcessorNameString")[0].strip()
    except Exception:
        return platform.processor()


def metadata(ctx, inputs_path, started, blocks):
    import simpy
    try:
        import matplotlib
        mpl = matplotlib.__version__
    except Exception:
        mpl = None
    return {"python": platform.python_version(), "implementation": platform.python_implementation(),
            "simpy": simpy.__version__, "numpy": np.__version__, "matplotlib": mpl,
            "os": platform.platform(), "cpu": _cpu_name(), "logical_processors": os.cpu_count(), "memory_gb": _memory_gb(),
            "worker_processes": ctx.workers, "quick_mode": ctx.quick, "seeds": [ctx.seeds[0], ctx.seeds[-1]],
            "scaleup_seeds": len(ctx.scale_seeds), "started": started, "finished": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "block_seconds": ctx.timing, "blocks": blocks, "inputs_file": os.path.basename(inputs_path)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", default="", help="comma-separated block names")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--workers", type=int, default=0, help="worker processes (0 = logical processors minus 2)")
    ap.add_argument("--inputs", default=os.environ.get("ZTA_INPUTS") or os.path.join(HERE, "model_inputs.json"))
    ap.add_argument("--results", default=os.environ.get("ZTA_RESULTS_DIR") or os.path.join(HERE, "results"))
    args = ap.parse_args(argv)
    if args.list:
        print("\n".join(name for name, _ in BLOCKS))
        return 0
    quick = args.quick or os.environ.get("ZTA_QUICK") == "1"
    with open(args.inputs, encoding="utf-8") as f:
        cfg = json.load(f)
    os.makedirs(args.results, exist_ok=True)
    workers = args.workers or max(1, (os.cpu_count() or 2) - 2)
    ctx = Ctx(cfg, quick, args.results, workers)
    _init(cfg, quick)
    want = [b.strip() for b in args.only.split(",") if b.strip()] or [name for name, _ in BLOCKS]
    unknown = [b for b in want if b not in dict(BLOCKS)]
    if unknown:
        ap.error("unknown block(s): " + ", ".join(unknown))
    started = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    print(f"=== {len(ctx.seeds)} seeds ({ctx.seeds[0]}-{ctx.seeds[-1]}), fleets {ctx.fleets} + {ctx.scale_fleets}, {workers} workers"
          f"{' [QUICK]' if quick else ''} ===", flush=True)
    try:
        for name, fn in BLOCKS:
            if name not in want:
                continue
            t0 = time.time()
            print(f"[{name}]", flush=True)
            fn(ctx)
            ctx.timing[name] = round(time.time() - t0, 1)
            print(f"  {ctx.timing[name]} s", flush=True)
    finally:
        if ctx.pool is not None:
            ctx.pool.close()
            ctx.pool.join()
    spath = ctx.path("summary.json")
    summary = {}
    if os.path.exists(spath):
        with open(spath, encoding="utf-8") as f:
            summary = json.load(f)
    summary.update(ctx.summary)
    with open(spath, "w", encoding="utf-8", newline="\n") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)
    mpath = ctx.path("run_metadata.json")
    meta = metadata(ctx, args.inputs, started, want)
    if os.path.exists(mpath) and len(want) < len(BLOCKS):
        with open(mpath, encoding="utf-8") as f:
            old = json.load(f)
        old.setdefault("block_seconds", {}).update(meta["block_seconds"])
        meta["block_seconds"] = old["block_seconds"]
        meta["blocks"] = sorted(set(old.get("blocks", [])) | set(want), key=[n for n, _ in BLOCKS].index)
        meta["started"] = old.get("started", meta["started"])
    with open(mpath, "w", encoding="utf-8", newline="\n") as f:
        json.dump(meta, f, indent=2, ensure_ascii=False)
    print("Saved:", spath)
    return 0


if __name__ == "__main__":
    sys.exit(main())
