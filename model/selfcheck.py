"""Quick consistency checks of the model (a few seconds, no output files).

    python model/selfcheck.py

Each check prints PASS or FAIL; the exit code is the number of failures.
"""
from __future__ import annotations

import json
import math
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import zta_assumed as L  # noqa: E402
import zta_model as M  # noqa: E402
import zta_stats as S  # noqa: E402

C = M.C
fails = 0


def check(name, ok, detail=""):
    global fails
    print(("PASS  " if ok else "FAIL  ") + name + ("  " + detail if detail else ""))
    fails += 0 if ok else 1


def main():
    with open(os.path.join(HERE, "model_inputs.json"), encoding="utf-8") as f:
        cfg = json.load(f)
    P = L.AssumedInputs(cfg)

    # 1. burst with the assumed processing times: saved per-seed value (seed 0, 1,000 EVSEs) and timestamp consistency
    rows = L.run_burst(P, 1000, 0)
    lat = (rows[:, 2] - rows[:, 0]) * 1000.0
    saved = os.path.join(HERE, "results", "L_burst_seed_percentiles.csv")
    if os.path.exists(saved):
        import csv
        with open(saved, newline="", encoding="utf-8") as f:
            want = next(float(r["mean"]) for r in csv.DictReader(f) if r["seed"] == "0" and r["n_evse"] == "1000")
        check("burst with the assumed processing times reproduces the saved seed-0 mean", abs(lat.mean() - want) < 1e-6,
              f"{lat.mean():.6f} vs {want:.6f}")
    wait, svc = rows[:, 1] - rows[:, 0], rows[:, 2] - rows[:, 1]
    check("arrival <= service start <= completion", bool(np.all(wait >= 0) and np.all(svc > 0)))

    # 2. closed form for simultaneous arrivals (assumed processing times)
    sim = np.concatenate([(lambda r: (r[:, 2] - r[:, 0]) * 1000.0)(L.run_burst(P, 1000, s, simultaneous=True)) for s in range(20)])
    f = S.simultaneous_mean_approx(500, 8, 20.0)
    check("simultaneous arrivals match s(n/c+1)/2 within 1%", abs(sim.mean() - f) / f < 0.01, f"{sim.mean():.2f} vs {f:.2f}")

    # 3. calibrated model: same random numbers with and without the PE decision
    a = M.FleetSim(cfg, 3, 50, 80, root=HERE, pe_enabled=False).run_fleet(1800)
    b = M.FleetSim(cfg, 3, 50, 80, root=HERE).run_fleet(1800)
    n = min(len(a), len(b))
    d = (b[:n, C["total"]] - a[:n, C["total"]]) * 1000.0
    check("PE on/off differ by exactly the PE decision time (paired)", np.allclose(d, b[:n, C["pe_svc"]] * 1000.0, atol=1e-9),
          f"mean increment {d.mean():.4f} ms")

    # 4. session total equals the sum of its stages
    tot = b[:, C["mtls"]] + b[:, C["net_mtls"]] + b[:, C["pe_wait"]] + b[:, C["pe_svc"]] + b[:, C["status"]]
    check("session total = mTLS + network + PE + status stage", np.allclose(tot, b[:, C["total"]], atol=1e-12))

    # 5. cache: first lookup of every station is online; no cached answer is older than its validity
    c = M.FleetSim(cfg, 3, 50, 80, root=HERE, status_mode="cache", cache_ttl=300.0).run_fleet(1800)
    first = {}
    for r in c:
        first.setdefault(int(r[C["evse"]]), r[C["src"]])
    hits = c[c[:, C["src"]] == M.SRC_CACHE]
    check("cache starts cold and respects its validity", all(v == M.SRC_ONLINE for v in first.values()) and float(hits[:, C["age"]].max()) < 300.0,
          f"{len(hits)} hits, oldest {hits[:, C['age']].max():.1f} s")

    # 6. outage: fail-closed denial after max_attempts, nothing admitted while the responder is down
    sim6 = M.FleetSim(cfg, 3, 200, 80, root=HERE, ocsp_outages=((600.0, 900.0),))
    sim6.p.use_retry(cfg)
    o = sim6.run_fleet(1500)
    te = o[:, C["t_end"]]
    served_in_outage = np.sum((te >= 600.0) & (te < 900.0))
    denied = o[o[:, C["ok"]] == 0]
    check("no lookup is answered during the outage", served_in_outage == 0)
    check("denied sessions used every attempt", len(denied) > 0 and bool(np.all(denied[:, C["attempts"]] == cfg["scenarios"]["retry"]["max_attempts"])),
          f"{len(denied)} denied")

    # 7. commands: priority never makes the emergency instruction slower; single PE matches the closed form
    def cmd(design, disc):
        s = M.CommandSim(cfg, 5, design, 1, disc, root=HERE)
        s.add(0.0, 500)
        s.add(0.001, 50, emergency=True)
        r = s.run()
        return r[r[:, 1] == 1, 2].max(), r[r[:, 1] == 0, 2].max()
    ok = True
    for design in ("per_command", "grant_bound"):
        ef, _ = cmd(design, "fifo")
        ep, _ = cmd(design, "priority")
        ok &= ep <= ef + 1e-12
    check("priority handling does not delay the emergency instruction", ok)
    s = M.CommandSim(cfg, 5, "per_command", 1, root=HERE)
    s.add(0.0, 1000)
    r = s.run()
    cal = cfg["calibrated"]
    f = cal["gate"]["pep_fixed_ms"] + 1000 * cal["pe_decision_ms"]["mean"]
    check("per-command completion ~ fixed + k * mean PE time (3%)", abs(r[:, 2].max() * 1000.0 - f) / f < 0.03,
          f"{r[:, 2].max() * 1000.0:.1f} vs {f:.1f} ms")

    # 8. failure policies: F1 admits nothing before the PE returns; F3 admits within one PE timeout
    fp = cfg["scenarios"]["failure_policy"]
    f2 = {k: fp["F2b"][k] for k in ("preauth_ttl_s", "preauth_refresh_s", "floor_frac", "max_duration_s")}
    f2["preauth_ttl_s"] = 30                       # shorter than the 60 s outage used below
    r1 = M.failure_policy_run(cfg, 1, "F1", 60.0, f2, 0.5, 900.0, root=HERE)
    r3 = M.failure_policy_run(cfg, 1, "F3", 60.0, f2, 0.5, 900.0, root=HERE)
    r2 = M.failure_policy_run(cfg, 1, "F2b", 60.0, f2, 0.5, 900.0, root=HERE)
    check("F1 admits only after the PE is back", bool(np.all(r1[:, 0] + r1[:, 1] >= 60.0)))
    check("F3 admits within one PE timeout", bool(np.all(r3[:, 1] <= fp["pe_timeout_s"] + 0.01)))
    late = r2[r2[:, 0] > f2["preauth_ttl_s"]]
    check("F2b stops admitting once the pre-authorization has expired", len(late) > 0 and bool(np.all(late[:, 3] == 0)),
          f"{int(r2[:, 3].sum())} of {len(r2)} admitted in degraded mode")
    return fails


if __name__ == "__main__":
    sys.exit(main())
