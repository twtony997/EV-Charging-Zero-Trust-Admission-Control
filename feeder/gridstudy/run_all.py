"""Run every scenario and write results/runs.csv, results/summary.csv and time series.

  python -m gridstudy.run_all                 full run
  python -m gridstudy.run_all --seeds 2       quick check with 2 seeds per scenario
  python -m gridstudy.run_all --groups S1 S3  only some groups
"""
from __future__ import annotations

import argparse
import json
import pathlib
import platform
import sys
import time
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pandas as pd

from . import network as nw
from .config import load_config, with_overrides
from .delays import DelayModel
from .scenarios import build
from .sim import run_one

REC_COLS = ["t0", "t1", "vmin", "vmax", "line_max", "trafo_max", "ev_kw", "pv_kw", "pv_curt_kw", "load_kw",
            "limit_kw", "auth_kw", "demand_kw", "grid_kw"]

_CFG = None
_GRIDS: dict = {}
_SCHED: dict = {}


def _init(cfg: dict) -> None:
    global _CFG
    _CFG = cfg
    nw._init_worker(cfg)


def _grid(cfg: dict, rating: str):
    key = (rating, cfg["ev"]["trafo_kva"])
    if key not in _GRIDS:
        g = nw.Grid(cfg)
        if rating == "uniform300":      # alternative thermal rating used in the literature
            g.net.line["max_i_ka"] = 0.3
        _GRIDS[key] = g
    return _GRIDS[key]


def _job(args):
    group, sc, seed = args
    cfg = with_overrides(_CFG, sc.overrides)
    if sc.day not in _SCHED:
        _SCHED[sc.day] = nw.schedules(_CFG, sc.day)
    m, rec = run_one(cfg, _grid(cfg, sc.tag.get("rating", "default")), _SCHED[sc.day], seed, sc)
    vm = m.pop("vm_at_min")
    row = {"group": group, "name": sc.name, "seed": seed, **{f"tag_{k}": v for k, v in sc.tag.items()},
           **{k: float(v) if isinstance(v, (float, np.floating)) else v for k, v in m.items()}}
    keep = sc.record and seed == 0
    return row, (np.asarray(rec) if keep else None), (vm if keep else None)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=None)
    ap.add_argument("--groups", nargs="*", default=None)
    ap.add_argument("--workers", type=int, default=None)
    ap.add_argument("--out", default="results")
    a = ap.parse_args()
    cfg = load_config()
    root = pathlib.Path(cfg["_root"])
    out = root / a.out
    (out / "ts").mkdir(parents=True, exist_ok=True)
    workers = a.workers or int(cfg["sim"]["workers"])
    t0 = time.time()
    jobs = []
    for group, sc, seeds in build(cfg):
        if a.groups and group not in a.groups:
            continue
        for seed in range(min(seeds, a.seeds) if a.seeds else seeds):
            jobs.append((group, sc, seed))
    print(f"{len(jobs)} runs, {workers} workers", flush=True)
    rows, vprof = [], {}
    with ProcessPoolExecutor(workers, initializer=_init, initargs=(cfg,)) as pool:
        for lab in ("peak", "pv"):
            s = nw.schedules(cfg, lab, pool)
            pd.DataFrame({k: s[k] for k in ("m", "pv", "alpha_norm", "alpha_post", "follow_kw")}).to_csv(
                out / f"schedule_{lab}.csv", index_label="slot")
        jobs.sort(key=lambda j: -(j[1].window[1] - j[1].window[0]))
        for i, (row, rec, vm) in enumerate(pool.map(_job, jobs, chunksize=1)):
            rows.append(row)
            if rec is not None and len(rec):
                n_extra = rec.shape[1] - len(REC_COLS)
                cols = REC_COLS + [f"hub{j}_kw" for j in range(n_extra // 2)] + [f"trafo{j}_pct" for j in range(n_extra // 2)]
                pd.DataFrame(rec, columns=cols).to_csv(out / "ts" / f"{row['name']}.csv", index=False)
                vprof[row["name"]] = vm
            if (i + 1) % 200 == 0:
                print(f"  {i + 1}/{len(jobs)}  {time.time() - t0:.0f} s", flush=True)
    df = pd.DataFrame(rows)
    if a.groups and (out / "runs.csv").exists():      # keep rows of the groups that were not re-run
        old = pd.read_csv(out / "runs.csv")
        df = pd.concat([old[~old.group.isin(a.groups)], df], ignore_index=True)
    df = df.sort_values(["group", "name", "seed"])
    df.to_csv(out / "runs.csv", index=False)
    num = [c for c in df.columns if c not in ("group", "name", "seed") and not c.startswith("tag_")
           and pd.api.types.is_numeric_dtype(df[c])]
    tags = [c for c in df.columns if c.startswith("tag_")]
    g = df.groupby(["group", "name"], sort=False)
    summ = g[num].agg(["mean", "std", "min", "max"])
    summ.columns = [f"{c}_{s}" for c, s in summ.columns]
    summ.insert(0, "n_seeds", g.size())
    summ = g[tags].first().join(summ)
    summ.to_csv(out / "summary.csv")
    if vprof:
        pd.DataFrame(vprof, index=range(1, 34)).to_csv(out / "voltage_profiles.csv", index_label="bus")
    delays = [DelayModel(k, cfg).describe(n=20000) for k in cfg["delay"]]
    pd.DataFrame(delays).to_csv(out / "delay_cases.csv", index=False)
    import matplotlib
    import pandapower
    env = {"python": sys.version.split()[0], "platform": platform.platform(), "processor": platform.processor(),
           "pandapower": pandapower.__version__, "numpy": np.__version__, "pandas": pd.__version__,
           "matplotlib": matplotlib.__version__, "runs": len(jobs), "workers": workers,
           "wall_time_s": round(time.time() - t0, 1), "finished": time.strftime("%Y-%m-%d %H:%M:%S")}
    info = "run_info.json" if not a.groups else "run_info_" + "_".join(a.groups) + ".json"
    (out / info).write_text(json.dumps(env, indent=2), encoding="utf-8")
    print(f"done: {len(jobs)} runs in {time.time() - t0:.0f} s -> {out}", flush=True)


if __name__ == "__main__":
    main()
