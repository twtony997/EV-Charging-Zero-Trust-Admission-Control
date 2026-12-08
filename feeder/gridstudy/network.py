"""Feeder model (pandapower): IEEE 33-bus with EV hubs behind MV/LV transformers and PV."""
from __future__ import annotations

import hashlib
import json
import pathlib
import warnings

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")
import pandapower as pp  # noqa: E402
import pandapower.networks as pn  # noqa: E402

N_MV = 33
SLOT_S = 300


def _find_line(net, f: int, t: int) -> int:
    """Index of the line between buses f and t (1-based numbers)."""
    a, b = f - 1, t - 1
    m = ((net.line.from_bus == a) & (net.line.to_bus == b)) | ((net.line.from_bus == b) & (net.line.to_bus == a))
    idx = net.line.index[m]
    if len(idx) != 1:
        raise ValueError(f"line {f}-{t} not found")
    return int(idx[0])


class Grid:
    """Holds the network and solves one operating point at a time (results are cached)."""

    def __init__(self, cfg: dict):
        g, ev, pv = cfg["grid"], cfg["ev"], cfg["pv"]
        net = pn.case33bw()
        net.ext_grid["vm_pu"] = g["v_slack_pu"]
        n_head = int(g["rating_head_branches"])
        rating = np.full(len(net.line), g["rating_rest_a"] / 1000.0)
        rating[:n_head] = g["rating_head_a"] / 1000.0
        net.line["max_i_ka"] = rating
        self.n_base_loads = len(net.load)
        self.p0 = net.load.p_mw.to_numpy().copy()
        self.q0 = net.load.q_mvar.to_numpy().copy()
        std = pp.load_std_type(net, ev["trafo_std"], "trafo")   # per-unit data of a standard unit
        s_mva = ev["trafo_kva"] / 1000.0
        self.hub_buses = list(ev["hub_buses"])
        for b in self.hub_buses:
            lb = pp.create_bus(net, vn_kv=0.4, name=f"hub{b}_lv")
            pp.create_transformer_from_parameters(
                net, hv_bus=b - 1, lv_bus=lb, sn_mva=s_mva, vn_hv_kv=12.66, vn_lv_kv=0.4,
                vk_percent=std["vk_percent"], vkr_percent=std["vkr_percent"],
                pfe_kw=std["pfe_kw"] * s_mva / std["sn_mva"], i0_percent=std["i0_percent"],
                shift_degree=0, name=f"T{b}")  # phase shift is irrelevant in a balanced study
            pp.create_load(net, lb, p_mw=0.0, q_mvar=0.0, name=f"hub{b}")
        self.pv_buses = list(pv["buses"])
        self.pv_mwp = np.asarray(pv["p_mwp"], dtype=float)
        for b in self.pv_buses:
            pp.create_sgen(net, b - 1, p_mw=0.0, q_mvar=0.0, name=f"pv{b}")
        c = cfg["contingency"]
        self.line_out = _find_line(net, c["out_from"], c["out_to"])
        self.line_tie = _find_line(net, c["tie_from"], c["tie_to"])
        self.net = net
        self.v_min, self.v_max = g["v_min_pu"], g["v_max_pu"]
        self.margin = g["envelope_margin_pu"]
        self.p_rated_kw = ev["evse_per_hub"] * ev["evse_kw"]
        self.site_kw = ev["site_limit_kw"]
        self.trafo_kva = ev["trafo_kva"]
        self.topo = "normal"
        self._first = True
        self.cache: dict = {}
        self.n_pf = 0

    def set_rating_scale(self, scale: float) -> None:
        self.net.line["max_i_ka"] = self.net.line["max_i_ka"] * scale
        self.cache.clear()

    def _set_topo(self, topo: str) -> None:
        if topo == self.topo:
            return
        post = topo == "post"
        self.net.line.at[self.line_out, "in_service"] = not post
        self.net.line.at[self.line_tie, "in_service"] = post
        self.topo = topo
        self._first = True

    def solve(self, m: float, pv_kw, hub_kw, topo: str = "normal") -> dict:
        """m: multiplier on the benchmark loads; pv_kw: PV injection per plant (kW);
        hub_kw: hub charging power per hub (kW, at the LV side)."""
        key = (topo, round(float(m), 6), tuple(np.round(pv_kw, 2)), tuple(np.round(hub_kw, 2)))
        hit = self.cache.get(key)
        if hit is not None:
            return hit
        self._set_topo(topo)
        net = self.net
        n = self.n_base_loads
        p = net.load.p_mw.to_numpy(copy=True)
        q = net.load.q_mvar.to_numpy(copy=True)
        p[:n] = self.p0 * m
        q[:n] = self.q0 * m
        p[n:] = np.asarray(hub_kw, dtype=float) / 1000.0
        net.load["p_mw"] = p
        net.load["q_mvar"] = q
        net.sgen["p_mw"] = np.asarray(pv_kw, dtype=float) / 1000.0
        try:
            pp.runpp(net, init="auto" if self._first else "results", check_connectivity=self._first)
        except Exception:
            pp.runpp(net, init="auto", max_iteration=50)
        self._first = False
        self.n_pf += 1
        vm = net.res_bus.vm_pu.to_numpy()[:N_MV].copy()
        ll = net.res_line.loading_percent.to_numpy(copy=True)
        ll[~net.line.in_service.to_numpy()] = 0.0
        tl = net.res_trafo.loading_percent.to_numpy(copy=True)
        s_kva = 1000.0 * np.hypot(net.res_trafo.p_hv_mw.to_numpy(), net.res_trafo.q_hv_mvar.to_numpy())
        out = {"vm": vm, "vmin": float(vm.min()), "vmax": float(vm.max()), "line": ll,
               "line_max": float(np.nanmax(ll)), "trafo": tl, "trafo_max": float(tl.max()),
               "trafo_kva": s_kva, "p_grid_kw": float(net.res_ext_grid.p_mw.iloc[0] * 1000.0),
               "loss_kw": float((net.res_line.pl_mw.sum() + net.res_trafo.pl_mw.sum()) * 1000.0)}
        if len(self.cache) > 200_000:
            self.cache.clear()
        self.cache[key] = out
        return out

    # ------------------------------------------------------------ limit calculations
    def alpha_import(self, m: float, pv_kw, topo: str = "normal", iters: int = 10) -> float:
        """Largest common fraction of hub rated power that keeps every MV bus at or above
        v_min + margin and every line at or below 100 % loading.
        Returns -1 if even zero hub power violates the limits."""
        def ok(a: float) -> bool:
            r = self.solve(m, pv_kw, [a * self.p_rated_kw] * len(self.hub_buses), topo)
            return r["vmin"] >= self.v_min + self.margin and r["line_max"] <= 100.0
        if not ok(0.0):
            return -1.0
        if ok(1.0):
            return 1.0
        lo, hi = 0.0, 1.0
        for _ in range(iters):
            mid = 0.5 * (lo + hi)
            if ok(mid):
                lo = mid
            else:
                hi = mid
        return lo

    def follow_kw(self, m: float, pv_kw, iters: int = 9) -> float:
        """Smallest common hub power (kW, capped at the site limit) that 
        keeps the highest MV voltage at or below v_max - margin with the full PV output."""
        target = self.v_max - self.margin
        def ok(p: float) -> bool:
            return self.solve(m, pv_kw, [p] * len(self.hub_buses))["vmax"] <= target
        if ok(0.0):
            return 0.0
        if not ok(self.site_kw):
            return self.site_kw
        lo, hi = 0.0, self.site_kw
        for _ in range(iters):
            mid = 0.5 * (lo + hi)
            if ok(mid):
                hi = mid
            else:
                lo = mid
        return hi

    def curtail(self, m: float, pv_avail_kw, hub_kw, topo: str = "normal") -> tuple[float, dict]:
        """Smallest uniform PV curtailment fraction that 
        brings the highest MV voltage to v_max and every line to 100 % loading. Returns (fraction, solution)."""
        pv_avail_kw = np.asarray(pv_avail_kw, dtype=float)
        r0 = self.solve(m, pv_avail_kw, hub_kw, topo)
        def viol(r: dict) -> float:
            return max(r["vmax"] - self.v_max, (r["line_max"] - 100.0) / 1000.0)
        if pv_avail_kw.sum() <= 0.0 or viol(r0) <= 0.0:
            return 0.0, r0
        r1 = self.solve(m, pv_avail_kw * 0.0, hub_kw, topo)
        if viol(r1) > 0.0:
            return 1.0, r1
        lo, flo, hi, fhi, rhi = 0.0, viol(r0), 1.0, viol(r1), r1
        for _ in range(12):
            c = lo + (hi - lo) * flo / (flo - fhi)          # regula falsi
            c = min(max(c, lo + 1e-4), hi - 1e-4) if hi - lo > 2e-4 else 0.5 * (lo + hi)
            r = self.solve(m, pv_avail_kw * (1.0 - c), hub_kw, topo)
            f = viol(r)
            if f > 0.0:
                lo, flo = c, f
            else:
                hi, fhi, rhi = c, f, r
                if f > -2e-5:
                    break
            if hi - lo < 1e-4:
                break
        return hi, rhi


# ---------------------------------------------------------------- profiles and schedules
def load_profiles(cfg: dict, label: str) -> dict:
    df = pd.read_csv(pathlib.Path(cfg["_root"]) / cfg["profiles"]["file"])
    d = df[df.label == label].sort_values("t_s")
    return {"label": label, "date": str(d.analysis_date.iloc[0]),
            "m": d.load_pu.to_numpy(), "pv": d.pv_pu.to_numpy()}


def _sched_key(cfg: dict, label: str) -> str:
    rel = {k: cfg[k] for k in ("grid", "pv", "contingency")}
    rel["ev"] = {k: cfg["ev"][k] for k in ("hub_buses", "evse_per_hub", "evse_kw", "trafo_kva", "trafo_std", "site_limit_kw")}
    rel["label"] = label
    return hashlib.sha1(json.dumps(rel, sort_keys=True).encode()).hexdigest()[:12]


_G: Grid | None = None


def _init_worker(cfg: dict) -> None:
    global _G
    _G = Grid(cfg)


def _sched_job(args):
    m, pv_pu = args
    pv_kw = _G.pv_mwp * 1000.0 * pv_pu
    return (_G.alpha_import(m, pv_kw, "normal"), _G.alpha_import(m, pv_kw, "post"), _G.follow_kw(m, pv_kw))


def schedules(cfg: dict, label: str, pool=None) -> dict:
    """Per 5-minute slot: 
    load multiplier, PV per unit, the DSO import fraction for the normal and the post-contingency topology, and the PV-absorption hub power."""
    prof = load_profiles(cfg, label)
    cache = pathlib.Path(cfg["_root"]) / "results" / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    f = cache / f"schedule_{label}_{_sched_key(cfg, label)}.npz"
    if f.exists():
        z = np.load(f)
        return {"label": label, "date": prof["date"], **{k: z[k] for k in z.files}}
    jobs = list(zip(prof["m"].tolist(), prof["pv"].tolist()))
    if pool is None:
        _init_worker(cfg)
        res = [_sched_job(j) for j in jobs]
    else:
        res = list(pool.map(_sched_job, jobs, chunksize=16))
    arr = np.asarray(res)
    out = {"m": prof["m"], "pv": prof["pv"], "alpha_norm": arr[:, 0], "alpha_post": arr[:, 1], "follow_kw": arr[:, 2]}
    np.savez(f, **out)
    return {"label": label, "date": prof["date"], **out}
