"""Session-level EV charging model for the charging hubs.

Every hub holds `evse_per_hub` AC chargers. Two session populations arrive each day (evening/overnight and morning/daytime). 
A hub shares its power limit equally among the connected vehicles that still need energy (each capped by the charger rating),
so energy that is deferred by a low limit stays as latent demand.
"""
from __future__ import annotations

import math

import numpy as np

DAY = 86400.0


def _trunc_normal(rng, mean, sd, lo, hi, n):
    out = rng.normal(mean, sd, n)
    bad = (out < lo) | (out > hi)
    while bad.any():
        out[bad] = rng.normal(mean, sd, int(bad.sum()))
        bad = (out < lo) | (out > hi)
    return out


def _lognormal_mean_median(rng, mean, median, n):
    sigma = math.sqrt(2.0 * math.log(mean / median))
    return rng.lognormal(math.log(median), sigma, n)


def waterfill(cap: np.ndarray, limit: float) -> np.ndarray:
    """Equal sharing of `limit` among sessions with individual caps (sum(cap) > limit)."""
    order = np.argsort(cap)
    c = cap[order]
    n = c.size
    prev = np.concatenate(([0.0], np.cumsum(c)[:-1]))
    share = (limit - prev) / (n - np.arange(n))
    k = int(np.argmax(c > share))
    p_sorted = c.copy()
    p_sorted[k:] = share[k]
    p = np.empty(n)
    p[order] = p_sorted
    return p


class Fleet:
    def __init__(self, cfg: dict, seed: int, n_days: int):
        ev = cfg["ev"]
        step = float(cfg["sim"]["step_s"])
        rng = np.random.default_rng([int(seed), 1001])
        self.n_hubs = len(ev["hub_buses"])
        self.p_max = float(ev["evse_kw"])
        self.n_evse = int(ev["evse_per_hub"])
        scale = float(ev.get("energy_scale", 1.0))
        e_lo, e_hi = ev["energy_bounds_kwh"]["min"], ev["energy_bounds_kwh"]["max"]
        hub, ta, td, en, kind = [], [], [], [], []
        for d in range(n_days):
            for h in range(self.n_hubs):
                c = ev["night"]
                n = int(rng.poisson(c["sessions_per_hub"]))
                a = _trunc_normal(rng, c["arr_mean_h"], c["arr_sd_h"], c["arr_min_h"], c["arr_max_h"], n)
                dep = _trunc_normal(rng, c["dep_mean_h"], c["dep_sd_h"], c["dep_min_h"], c["dep_max_h"], n)
                e = _lognormal_mean_median(rng, c["energy_mean_kwh"], c["energy_median_kwh"], n)
                hub += [h] * n
                ta += list(d * DAY + a * 3600.0)
                td += list((d + 1) * DAY + dep * 3600.0)
                en += list(e)
                kind += [0] * n
                c = ev["day"]
                n = int(rng.poisson(c["sessions_per_hub"]))
                a = _trunc_normal(rng, c["arr_mean_h"], c["arr_sd_h"], c["arr_min_h"], c["arr_max_h"], n)
                dur = _trunc_normal(rng, c["dur_mean_h"], c["dur_sd_h"], c["dur_min_h"], c["dur_max_h"], n)
                e = _lognormal_mean_median(rng, c["energy_mean_kwh"], c["energy_median_kwh"], n)
                hub += [h] * n
                ta += list(d * DAY + a * 3600.0)
                td += list(d * DAY + (a + dur) * 3600.0)
                en += list(e)
                kind += [1] * n
        hub = np.asarray(hub, dtype=int)
        ta = np.ceil(np.asarray(ta) / step) * step          # align to the step grid
        td = np.floor(np.asarray(td) / step) * step
        en = np.clip(np.asarray(en) * scale, e_lo, e_hi)
        en = np.minimum(en, self.p_max * (td - ta) / 3600.0)  # cannot need more than full-power dwell
        kind = np.asarray(kind, dtype=int)
        order = np.argsort(ta, kind="stable")
        hub, ta, td, en, kind = hub[order], ta[order], td[order], en[order], kind[order]
        # a vehicle that finds every charger of its hub occupied is turned away
        keep = np.ones(hub.size, dtype=bool)
        for h in range(self.n_hubs):
            deps: list[float] = []
            for i in np.flatnonzero(hub == h):
                deps = [x for x in deps if x > ta[i]]
                if len(deps) >= self.n_evse:
                    keep[i] = False
                else:
                    deps.append(td[i])
        self.blocked = int((~keep).sum())
        self.hub, self.t_arr, self.t_dep = hub[keep], ta[keep], td[keep]
        self.e_need, self.kind = en[keep], kind[keep]
        self.e_rem = self.e_need.copy()
        self.hub_idx = [np.flatnonzero(self.hub == h) for h in range(self.n_hubs)]
        self.demand = np.zeros(self.n_hubs)     # unconstrained demand in the last segment (kW)
        self.connected = np.zeros(self.n_hubs)  # vehicles still needing energy in the last segment

    def reset(self) -> None:
        self.e_rem = self.e_need.copy()

    def snapshot(self) -> np.ndarray:
        return self.e_rem.copy()

    def restore(self, snap: np.ndarray) -> None:
        self.e_rem = snap.copy()

    def step(self, t0: float, t1: float, limits_kw: np.ndarray, llf: bool = False) -> np.ndarray:
        """Advance from t0 to t1 with the given hub limits; returns average hub power (kW).
        llf=False: equal sharing. 
        llf=True: least-laxity-first (the vehicle with the least spare time before departure is served first), used by PV-following charging."""
        dt_h = (t1 - t0) / 3600.0
        p_hub = np.zeros(self.n_hubs)
        for h in range(self.n_hubs):
            idx = self.hub_idx[h]
            act = idx[(self.t_arr[idx] <= t0) & (self.t_dep[idx] > t0) & (self.e_rem[idx] > 1e-9)]
            self.connected[h] = act.size
            if act.size == 0:
                self.demand[h] = 0.0
                continue
            cap = np.minimum(self.p_max, self.e_rem[act] / dt_h)
            tot = float(cap.sum())
            self.demand[h] = tot
            lim = max(float(limits_kw[h]), 0.0)
            if tot <= lim + 1e-12:
                p = cap
            elif llf:
                lax = (self.t_dep[act] - t0) / 3600.0 - self.e_rem[act] / self.p_max
                order = np.argsort(lax, kind="stable")
                room = lim - np.concatenate(([0.0], np.cumsum(cap[order])[:-1]))
                p = np.empty_like(cap)
                p[order] = np.clip(room, 0.0, cap[order])
            else:
                p = waterfill(cap, lim)
            self.e_rem[act] -= p * dt_h
            p_hub[h] = float(p.sum())
        return p_hub

    def deadline_need(self, t: float, slack_s: float) -> np.ndarray:
        """Hub power (kW) needed now for every connected session to finish `slack_s`
        before its departure when charged at a constant rate from now on."""
        need = np.zeros(self.n_hubs)
        for h in range(self.n_hubs):
            idx = self.hub_idx[h]
            act = idx[(self.t_arr[idx] <= t) & (self.t_dep[idx] > t) & (self.e_rem[idx] > 1e-9)]
            if act.size:
                left_h = np.maximum(self.t_dep[act] - slack_s - t, 300.0) / 3600.0
                need[h] = float(np.minimum(self.p_max, self.e_rem[act] / left_h).sum())
        return need

    def flex_kwh(self, t: float) -> np.ndarray:
        """Energy still to be delivered to the vehicles connected at time t, per hub (kWh)."""
        out = np.zeros(self.n_hubs)
        for h in range(self.n_hubs):
            idx = self.hub_idx[h]
            act = idx[(self.t_arr[idx] <= t) & (self.t_dep[idx] > t)]
            out[h] = float(self.e_rem[act].sum())
        return out

    def unmet_kwh(self, t_from: float, t_to: float, kind: int | None = None) -> float:
        """Energy not delivered to sessions that departed within [t_from, t_to)."""
        m = (self.t_dep >= t_from) & (self.t_dep < t_to)
        if kind is not None:
            m &= self.kind == kind
        return float(self.e_rem[m].sum())

    def need_kwh(self, t_from: float, t_to: float, kind: int | None = None) -> float:
        m = (self.t_dep >= t_from) & (self.t_dep < t_to)
        if kind is not None:
            m &= self.kind == kind
        return float(self.e_need[m].sum())
