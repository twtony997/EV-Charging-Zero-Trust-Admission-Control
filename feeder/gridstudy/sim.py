"""Event-driven quasi-static time-series engine.

Time is in seconds from 00:00 of day 0 (warm-up day); day 1 is the analysis day.
The state is piecewise constant between breakpoints (1-minute grid plus the exact times at which commands take effect), 
so sub-second delays are integrated exactly.

Command path modelled here
  DSO limit      -> A1 gate at CSMS ingress -> per-hub limit register `dso`
  site EMS limit -> A2 gate at the station  -> per-hub limit register `site`
  hub power = min(demand, dso, site, rating)          (lowest limit wins, as in OCPP SC.01)

Admission
  gate=False                 baseline configuration: every well-formed command executes
  gate=True, service up      legitimate commands are admitted after the authorization
                             delay; unauthorized commands are denied
  gate=True, service down    failure contract F1 / F2 / F2b / F3 (see `_outage_admit`)

Execution rules while the service is unavailable (Scenario fields `priority`, `ramp`, `expiry`)
  priority   an admitted unauthorized request either overrides the operator's limit until its end time
             ("override", a higher-priority profile) or has the operator's priority, so that the next
             admitted legitimate command replaces it ("same")
  ramp       an admitted change is applied at the bounded rate, or at once
  expiry     every command is denied once the pre-authorization has expired, or admission continues
  Defaults: F3 uses override, no ramp, no expiry; F2 and F2b use same, ramp, expiry.
"""
from __future__ import annotations

import heapq
from dataclasses import dataclass, field

import numpy as np

from .delays import make_delay
from .ev import DAY, Fleet
from .network import Grid, SLOT_S

T_END = 2 * DAY + 12 * 3600.0


def day1(h: float) -> float:
    """Absolute time of hour h on the analysis day."""
    return DAY + h * 3600.0


@dataclass
class Scenario:
    name: str
    day: str = "peak"
    gate: bool = True
    delay: object = None                 # delay case name or seconds (None: sim.default_delay)
    deny_prob: float = 0.0               # probability that a legitimate command is denied
    mode: str = "envelope"               # "envelope" or "follow" (PV-following charging)
    hold: bool = True                    # keep the evening peak window at its tightest limit
    contingency_t: float | None = None
    emergency_cmd: bool = True           # DSO issues a curtailment when the contingency occurs
    outage: tuple | None = None          # (start, end) of the security-service outage
    policy: str = "F1"                   # F1, F2, F2b, F3
    priority: str | None = None          # "override" or "same" (None: override under F3, same under F2 and F2b)
    ramp: bool | None = None             # bounded rate of admitted changes (None: False under F3, True under F2 and F2b)
    expiry: bool | None = None           # deny everything after expiry (None: False under F3, True under F2 and F2b)
    preauth_left_s: float | None = None  # validity left when the service fails (None: the full validity period)
    ceiling: str = "schedule"            # upper bound of the pre-approved range: "schedule", "frozen" or "site"
    attacks: list = field(default_factory=list)
    window: tuple = (day1(12.0), T_END)  # power flow and metrics window
    unmet: tuple = (day1(12.0), T_END, None)   # (from, to, session kind) for unmet energy
    record: bool = False
    overrides: dict = field(default_factory=dict)   # dotted config overrides
    tag: dict = field(default_factory=dict)         # free labels copied to the result row


class Run:
    def __init__(self, cfg: dict, grid: Grid, sched: dict, seed: int, sc: Scenario):
        self.cfg, self.g, self.s, self.sc = cfg, grid, sched, sc
        self.rng = np.random.default_rng([int(seed), 2002])
        self.fleet = Fleet(cfg, seed, 3)
        self.H = self.fleet.n_hubs
        self.pr = grid.p_rated_kw
        self.site = grid.site_kw
        self.delay = make_delay(sc.delay if sc.delay is not None else cfg["sim"]["default_delay"], cfg)
        dg = cfg["degraded"]
        self.ramp_kw = dg["ramp_frac_per_min"] * self.site
        self.validity = dg["validity_s"]
        self.floor = dg["floor_kw"]
        f3 = sc.policy == "F3"
        self.x_priority = sc.priority or ("override" if f3 else "same")
        self.x_ramp = (not f3) if sc.ramp is None else bool(sc.ramp)
        self.x_expiry = (not f3) if sc.expiry is None else bool(sc.expiry)
        left = self.validity if sc.preauth_left_s is None else float(sc.preauth_left_s)
        self.t_exp = sc.outage[0] + left if sc.outage else np.inf   # end of the pre-authorization
        self.unauth_ramp: set = set()                 # hubs whose change in progress is an unauthorized one
        self.step = float(cfg["sim"]["step_s"])
        self.tick_s = float(cfg["sim"]["control_interval_s"])
        self.slack = float(cfg["s4"]["finish_slack_s"])
        # registers
        self.L_dso = np.full(self.H, self.pr)
        self.auth = np.full(self.H, self.pr)          # limit the DSO currently intends
        self.last = np.full(self.H, np.nan)           # last value issued per hub
        self.pin_dso = np.full(self.H, np.nan)        # unauthorized override, if any
        self.pin_dso_until = np.zeros(self.H)
        self.pin_site_until = np.zeros(self.H)
        self.ramps: dict = {}                         # hub -> target of a rate-limited change
        self.ramp_id = np.zeros(self.H, dtype=int)    # number of the change in progress at each hub
        self.pending = np.zeros(self.H, dtype=int)    # admitted commands not yet applied
        self.topo = "normal"
        self.heap: list = []
        self.seq = 0
        self.cnt = dict(legit_issued=0, legit_denied=0, unauth_tried=0, unauth_admitted=0)
        self.rec: list = []

    # ------------------------------------------------------------------ helpers
    def push(self, t: float, kind: str, data=None) -> None:
        self.seq += 1
        heapq.heappush(self.heap, (t, 1 if kind == "attack" else 0, self.seq, kind, data))

    def slot(self, t: float) -> int:
        return min(int(t // SLOT_S), len(self.s["m"]) - 1)

    def service_up(self, t: float) -> bool:
        o = self.sc.outage
        return not (o and o[0] <= t < o[1])

    def env_kw(self, t: float, topo: str | None = None) -> float:
        """DSO limit per hub (kW). With `hold`, the limit inside the evening peak window is
        the tightest 5-minute value of that window (peak-avoidance deferral)."""
        arr = self.s["alpha_post" if (topo or self.topo) == "post" else "alpha_norm"]
        k = self.slot(t)
        a = arr[k]
        if self.sc.hold:
            h0, h1 = self.cfg["grid"]["peak_window_h"]
            d = int(t // DAY)
            per_day = int(DAY // SLOT_S)
            k0, k1 = d * per_day + int(h0 * 3600 // SLOT_S), d * per_day + int(h1 * 3600 // SLOT_S)
            if k0 <= k < k1:
                a = arr[k0:k1].min()
        return max(float(a), 0.0) * self.pr

    def band(self, t: float) -> tuple[float, float]:
        """Pre-approved range of the degraded mode F2b: lower bound = configured floor,
        upper bound = the limit scheduled for the normal topology (capped by the site limit).
        The pre-authorization carries this schedule for its validity period ("schedule").
        "frozen" keeps the value scheduled for the time at which the service fails, "site" uses the site limit."""
        if self.sc.ceiling == "site":
            return self.floor, self.site
        tc = self.sc.outage[0] if self.sc.ceiling == "frozen" else t
        hi = min(self.site, self.env_kw(tc, "normal"))
        return self.floor, hi

    def eff_limits(self, t: float) -> np.ndarray:
        dso = np.where((t < self.pin_dso_until) & ~np.isnan(self.pin_dso), self.pin_dso, self.L_dso)
        site = np.where(t < self.pin_site_until, np.inf, self.site)
        return np.minimum(np.minimum(dso, site), self.pr)

    # ------------------------------------------------------------------ admission
    def _outage_admit(self, t: float, h: int, value: float, actor: str, cur: float) -> bool:
        """Failure contracts while the security service is unavailable.
        F1  deny every new command (fail closed)
        F2  admit only reductions, from a principal holding a valid pre-authorization
        F2b admit a new limit inside the pre-approved range; above its upper bound only if
            it is lower than the applied limit; below its lower bound never
        F3  admit everything (fail-open, for contrast)"""
        pol = self.sc.policy
        if pol == "F1" or (self.x_expiry and t >= self.t_exp):
            return False
        if pol == "F3":
            return True
        if actor not in ("dso", "compromised"):
            return False
        if pol == "F2":
            return value <= cur + 1e-9
        lo, hi = self.band(t)
        if value < lo - 1e-9:
            return False                      # below the lower bound: denied in either direction
        if value > hi + 1e-9:
            return value < cur - 1e-9
        return True

    def submit(self, t: float, h: int, value: float) -> None:
        """A legitimate DSO limit for hub h enters the A1 gate at time t."""
        self.cnt["legit_issued"] += 1
        if not self.sc.gate:
            self._schedule(t, h, value)
        elif self.service_up(t):
            if self.sc.deny_prob and self.rng.random() < self.sc.deny_prob:
                self.cnt["legit_denied"] += 1
            else:
                self._schedule(t + self.delay.sample(self.rng), h, value)
        elif self._outage_admit(t, h, value, "dso", float(self.eff_limits(t)[h])):
            if self.x_ramp:
                self.unauth_ramp.discard(h)
                self.start_ramp(t, h, value)
            else:
                self._schedule(t, h, value)
        else:
            self.cnt["legit_denied"] += 1

    def _schedule(self, t: float, h: int, value: float) -> None:
        self.pending[h] += 1
        self.push(t, "apply", (h, value))

    def start_ramp(self, t: float, h: int, target: float) -> None:
        """A degraded-mode change of hub h is applied at a bounded rate: the first step at once, 
        then one step per minute, each at most ramp_kw, starting from the limit applied at the hub."""
        self.L_dso[h] = float(self.eff_limits(t)[h])
        self.ramps[h] = target
        self.ramp_id[h] += 1
        self._step(h)
        if h in self.ramps:
            self.push(t + 60.0, "ramp", (h, int(self.ramp_id[h])))

    def _step(self, h: int) -> None:
        target, cur = self.ramps[h], self.L_dso[h]
        self.L_dso[h] = max(target, cur - self.ramp_kw) if target < cur else min(target, cur + self.ramp_kw)
        if abs(self.L_dso[h] - target) < 1e-9:
            del self.ramps[h]
            self.unauth_ramp.discard(h)

    def _ramp_step(self, t: float, h: int, ramp_id: int) -> None:
        """The next step of the change in progress at hub h, one minute after its previous step;
        none after the pre-authorization has expired, and none for a change that was replaced."""
        if h not in self.ramps or ramp_id != self.ramp_id[h]:
            return
        if self.x_expiry and t >= self.t_exp:
            del self.ramps[h]
            self.unauth_ramp.discard(h)
            return
        self._step(h)
        if h in self.ramps:
            self.push(t + 60.0, "ramp", (h, ramp_id))

    # ------------------------------------------------------------------ controller
    def tick(self, t: float, force: bool = False) -> None:
        env = self.env_kw(t)
        k = self.slot(t)
        if self.sc.mode == "follow" and self.s["pv"][k] > 0.0:
            # PV-following: defer charging to the hours in which PV would otherwise be
            # curtailed; spread the flexible energy over the remaining absorption need and
            # never fall behind the rate needed to finish before departure.
            need = 1.2 * self.fleet.deadline_need(t, self.slack)
            k_end = (int(t // DAY) + 1) * int(DAY // SLOT_S)
            e_abs = float(self.s["follow_kw"][k:k_end].sum()) * SLOT_S / 3600.0
            kappa = np.clip(self.fleet.flex_kwh(t) / max(e_abs, 1e-9), 0.0, 1.0)
            target = np.minimum(env, np.maximum(kappa * float(self.s["follow_kw"][k]), need))
        else:
            target = np.full(self.H, env)
        self.auth = target.copy()
        for h in range(self.H):
            own_ramp = h in self.ramps and h not in self.unauth_ramp
            drift = abs(self.L_dso[h] - target[h]) > 0.5 and self.pending[h] == 0 and not own_ramp
            if force or np.isnan(self.last[h]) or abs(target[h] - self.last[h]) > 0.5 or drift:
                self.last[h] = target[h]
                self.submit(t, h, float(target[h]))

    def attack(self, t: float, a: dict) -> None:
        """a: hubs (indices), path 'A1'|'A2'|'both', kind 'raise'|'curtail',
        actor 'out_of_scope'|'compromised'|'rogue_ems', until (absolute time).
        Without the gate, and under fail-open (F3) with priority "override", the unauthorized value overrides the legitimate one until `until` (a higher-priority profile). 
        Under F2/F2b an admitted request is bound to the pre-authorization: 
        it is rate limited and the next legitimate command can replace it.
        Under F3 with priority "same" the admitted value has the operator's priority and the next legitimate command replaces it."""
        for h in a["hubs"]:
            down = self.sc.gate and not self.service_up(t)
            open_path = not self.sc.gate or (down and self.sc.policy == "F3" and self.x_priority == "override")
            if a["path"] in ("A2", "both"):
                self.cnt["unauth_tried"] += 1
                if open_path:
                    self.pin_site_until[h] = a["until"]
                    self.cnt["unauth_admitted"] += 1
                elif down and self.sc.policy == "F3":
                    raise NotImplementedError("priority 'same' is modelled for the DSO path only")
            if a["path"] in ("A1", "both"):
                self.cnt["unauth_tried"] += 1
                first = self.pr if a["kind"] == "raise" else 0.0
                if open_path:
                    self.pin_dso[h] = first
                    self.pin_dso_until[h] = a["until"]
                    self.cnt["unauth_admitted"] += 1
                elif down:
                    cur = float(self.eff_limits(t)[h])
                    lo, hi = self.band(t)
                    for v in (first, hi if a["kind"] == "raise" else lo):
                        if abs(v - cur) > 1e-6 and self._outage_admit(t, h, v, a["actor"], cur):
                            self.cnt["unauth_admitted"] += 1
                            if self.x_ramp:
                                self.start_ramp(t, h, v)
                                if h in self.ramps:
                                    self.unauth_ramp.add(h)
                            else:                     # applied at once, with the operator's priority
                                self.L_dso[h] = v
                                self.ramps.pop(h, None)
                            break

    # ------------------------------------------------------------------ main loop
    def run(self) -> dict:
        sc, g = self.sc, self.g
        w0, w1 = sc.window
        t = 0.0
        self.push(0.0, "tick")
        if sc.contingency_t is not None:
            self.push(sc.contingency_t, "topo")
        if sc.outage:
            self.push(sc.outage[1], "recover")
        for a in sc.attacks:
            self.push(a["t"], "attack", a)
            self.push(a["until"], "tick_force")
        nb0 = int(w0 // 600)
        nbins = int(np.ceil((w1 - w0) / 600)) + 1
        vsum = np.zeros((nbins, 33))
        tsum = np.zeros(nbins)
        M = dict(vmin=9.0, vmax=0.0, line_max=0.0, trafo_max=0.0, t_under_s=0.0, t_over_s=0.0,
                 under_pu_s=0.0, t_line_over_s=0.0, t_trafo_over_s=0.0, trafo_over_kvah=0.0,
                 over_limit_kwh=0.0, ev_kwh=0.0, pv_avail_kwh=0.0, pv_curt_kwh=0.0, ev_peak_kw=0.0)
        vm_at_min = None
        pv_cap = g.pv_mwp * 1000.0
        while t < T_END - 1e-9:
            while self.heap and self.heap[0][0] <= t + 1e-9:
                _, _, _, kind, data = heapq.heappop(self.heap)
                if kind == "tick":
                    self.tick(t)
                    self.push(t + self.tick_s, "tick")
                elif kind == "tick_force":
                    self.tick(t, force=True)
                elif kind == "apply":
                    self.L_dso[data[0]] = data[1]
                    self.pending[data[0]] -= 1
                    self.ramps.pop(data[0], None)
                    self.unauth_ramp.discard(data[0])
                elif kind == "ramp":
                    self._ramp_step(t, *data)
                elif kind == "topo":
                    self.topo = "post"
                    if sc.emergency_cmd:
                        self.tick(t, force=True)
                elif kind == "recover":
                    self.pin_dso_until[:] = np.minimum(self.pin_dso_until, t)
                    self.pin_site_until[:] = np.minimum(self.pin_site_until, t)
                    self.tick(t, force=True)
                elif kind == "attack":
                    self.attack(t, data)
            t_next = (np.floor(t / self.step + 1e-9) + 1.0) * self.step
            if self.heap and self.heap[0][0] < t_next - 1e-9:
                t_next = self.heap[0][0]
            t_next = min(t_next, T_END)
            lim = self.eff_limits(t)
            p_hub = self.fleet.step(t, t_next, lim, llf=sc.mode == "follow")
            if w0 - 1e-9 <= t < w1:
                dt = t_next - t
                k = self.slot(t)
                m = float(self.s["m"][k])
                pv_av = pv_cap * float(self.s["pv"][k])
                c, r = g.curtail(m, pv_av, p_hub, self.topo)
                b = int(t // 600) - nb0
                vsum[b] += r["vm"] * dt
                tsum[b] += dt
                if r["vmin"] < M["vmin"]:
                    M["vmin"], vm_at_min = r["vmin"], r["vm"]
                M["vmax"] = max(M["vmax"], r["vmax"])
                M["line_max"] = max(M["line_max"], r["line_max"])
                M["trafo_max"] = max(M["trafo_max"], r["trafo_max"])
                if r["vmin"] < g.v_min - 1e-6:
                    M["t_under_s"] += dt
                    M["under_pu_s"] += (g.v_min - r["vmin"]) * dt
                if r["vmax"] > g.v_max + 1e-6:
                    M["t_over_s"] += dt
                if r["line_max"] > 100.0 + 1e-6:
                    M["t_line_over_s"] += dt
                if r["trafo_max"] > 100.0 + 1e-6:
                    M["t_trafo_over_s"] += dt
                M["trafo_over_kvah"] += float(np.maximum(r["trafo_kva"] - g.trafo_kva, 0.0).sum()) * dt / 3600.0
                auth = np.minimum(self.auth, self.site)
                M["over_limit_kwh"] += float(np.maximum(p_hub - auth, 0.0).sum()) * dt / 3600.0
                ev = float(p_hub.sum())
                M["ev_kwh"] += ev * dt / 3600.0
                M["ev_peak_kw"] = max(M["ev_peak_kw"], ev)
                M["pv_avail_kwh"] += float(pv_av.sum()) * dt / 3600.0
                M["pv_curt_kwh"] += c * float(pv_av.sum()) * dt / 3600.0
                if sc.record:
                    self.rec.append((t, t_next, r["vmin"], r["vmax"], r["line_max"], r["trafo_max"], ev,
                                     float(pv_av.sum()) * (1 - c), c * float(pv_av.sum()),
                                     m * 3715.0, float(lim.sum()), float(auth.sum()),
                                     float(self.fleet.demand.sum()), r["p_grid_kw"], *p_hub, *r["trafo"]))
            t = t_next
        ok = tsum > 599.0
        if ok.any():
            v10 = vsum[ok] / tsum[ok, None]
            M["v10_min"] = float(v10.min())
            M["v10_max"] = float(v10.max())
            M["t10_under_min"] = 10.0 * int((v10.min(axis=1) < g.v_min - 1e-6).sum())
        else:
            M["v10_min"], M["v10_max"], M["t10_under_min"] = np.nan, np.nan, 0.0
        u0, u1, uk = sc.unmet
        M["unmet_kwh"] = self.fleet.unmet_kwh(u0, u1, uk)
        M["need_kwh"] = self.fleet.need_kwh(u0, u1, uk)
        M["blocked"] = self.fleet.blocked
        M.update(self.cnt)
        for key in ("t_under_s", "t_over_s", "t_line_over_s", "t_trafo_over_s"):
            M[key.replace("_s", "_min")] = M.pop(key) / 60.0
        M["vm_at_min"] = vm_at_min
        return M


def run_one(cfg: dict, grid: Grid, sched: dict, seed: int, sc: Scenario):
    r = Run(cfg, grid, sched, seed, sc)
    m = r.run()
    return m, r.rec
