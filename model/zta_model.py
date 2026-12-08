"""Fleet-scale latency model.

Three simulators, all driven by model_inputs.json:

FleetSim            session establishment (mTLS, PE decision, certificate status)
                    for a fleet, with a shared OCSP responder, network round
                    trips, caching, stapling, responder outage, timeout and retry
CommandSim          authorization of control commands after fan-out, 
                    with first-come-first-served or priority handling
failure_policy_run  admission of load-reducing commands while the PE is down,
                    under the failure policies F1, F2b and F3

Random numbers come from independent streams per component, and the values for
station i and session k are fixed before the run starts. Two variants of a
scenario that share a seed therefore see the same handshake, decision and
service times (common random numbers), so their difference is not blurred by
sampling noise.

Times inside the simulators are seconds; model_inputs.json gives milliseconds
for processing times and the results are reported in milliseconds.
"""
from __future__ import annotations

import collections
import csv
import math
import os

import numpy as np
import simpy

INF = float("inf")
NAN = float("nan")
Z95 = 1.6448536269514722
STREAM_TAG = 20261127

# record columns of FleetSim
COLS = ("evse", "slot", "burst", "t0", "mtls", "net_mtls", "pe_wait", "pe_svc", "src", "attempts", "ok",
        "o_wait", "o_svc", "status", "total", "age", "t_arr", "t_beg", "t_end")
C = {name: i for i, name in enumerate(COLS)}
SRC_ONLINE, SRC_CACHE, SRC_STAPLE, SRC_NONE = 0, 1, 2, 3


class FifoQueue(collections.deque):
    """Waiting line for a simpy.Resource with constant-time removal at the head.
    (The default list makes a burst of 50,000 waiting requests quadratic.)"""

    def pop(self, index=-1):
        if index == 0:
            return self.popleft()
        if index == -1:
            return super().pop()
        item = self[index]
        del self[index]
        return item


def fifo_resource(env, capacity):
    res = simpy.Resource(env, capacity=int(capacity))
    res.put_queue = FifoQueue()
    return res


def lognormal_params(mean: float, p95: float):
    """mu, sigma of the lognormal with the given mean and 95th percentile."""
    c = math.log(p95 / mean)
    disc = Z95 * Z95 - 2.0 * c
    if c <= 0 or disc < 0:
        raise ValueError("p95 must exceed the mean and be attainable by a lognormal")
    sigma = Z95 - math.sqrt(disc)
    return math.log(mean) - 0.5 * sigma * sigma, sigma


class Dist:
    """A processing-time distribution from model_inputs.json (values in ms)."""

    def __init__(self, spec, root: str = "."):
        if isinstance(spec, (int, float)):
            spec = {"distribution": "const", "value": spec}
        self.spec = spec
        self.kind = spec["distribution"]
        if self.kind == "lognormal_mean_p95":
            self.mu, self.sigma = lognormal_params(spec["mean"], spec["p95"])
            self.mean_ms = float(spec["mean"])
        elif self.kind == "const":
            self.mean_ms = float(spec["value"])
        elif self.kind == "normal":
            self.mean_ms = float(spec["mean"])
        elif self.kind == "exponential":
            self.mean_ms = float(spec["mean"])
        elif self.kind == "empirical":
            scale = {"ms": 1.0, "s": 1e3, "us": 1e-3, "ns": 1e-6}[spec.get("unit", "ms")]
            where = spec.get("where", {})
            vals = []
            with open(os.path.join(root, spec["csv"]), newline="", encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    if all(str(row.get(k)) == str(v) for k, v in where.items()):
                        vals.append(float(row[spec["column"]]) * scale)
            if not vals:
                raise ValueError("no samples selected for empirical distribution")
            self.samples = np.asarray(vals, float)
            self.mean_ms = float(self.samples.mean())
        else:
            raise ValueError("unknown distribution " + self.kind)

    def draw(self, rng: np.random.Generator, size, scale: float = 1.0) -> np.ndarray:
        """Samples in seconds."""
        s = self.spec
        if self.kind == "lognormal_mean_p95":
            x = rng.lognormal(self.mu, self.sigma, size)
        elif self.kind == "const":
            x = np.full(size, float(s["value"]))
        elif self.kind == "normal":
            x = np.maximum(s.get("floor", 0.0), rng.normal(s["mean"], s["sd"], size))
        elif self.kind == "exponential":
            x = rng.exponential(s["mean"], size)
        else:
            x = rng.choice(self.samples, size)
        return x * (scale * 1e-3)

    def describe(self) -> dict:
        d = {"distribution": self.kind, "mean_ms": self.mean_ms}
        if self.kind == "lognormal_mean_p95":
            d.update(mu=self.mu, sigma=self.sigma, median_ms=math.exp(self.mu),
                     p95_ms=math.exp(self.mu + Z95 * self.sigma),
                     p99_ms=math.exp(self.mu + 2.3263478740408408 * self.sigma),
                     sd_ms=self.mean_ms * math.sqrt(math.exp(self.sigma ** 2) - 1.0))
        return d


class Params:
    """Scenario parameters: calibrated defaults plus keyword overrides."""

    def __init__(self, cfg: dict, **ov):
        cal, net, sc = cfg["calibrated"], cfg["calibrated"]["network"], cfg["scenarios"]
        wl = cfg["workload"]
        self.access_rtt = net["access_rtt_ms"] * 1e-3
        self.backend_rtt = net["backend_rtt_ms"] * 1e-3
        self.rtt_spread = float(net["access_rtt_spread"])
        self.mtls_rt = net["mtls_round_trips"]
        self.ocsp_rt = net["ocsp_round_trips"]
        self.pe_rt = net["pe_round_trips"]
        self.mtls_scale = self.pe_scale = self.ocsp_scale = 1.0
        self.pe_enabled = True
        self.pe_capacity = cal["pe_capacity"]
        self.ocsp_capacity = cal["ocsp_capacity"]
        self.status_mode = "online"
        self.cache_ttl = INF
        self.staple_refresh = float(sc["status"]["staple_refresh_s"])
        self.staple_validity = float(sc["status"]["staple_validity_s"])
        self.staple_retry = float(sc["status"]["staple_refresh_retry_s"])
        self.timeout = None
        self.max_attempts = 1
        self.backoff_base = float(sc["retry"]["backoff_base_s"])
        self.backoff_factor = float(sc["retry"]["backoff_factor"])
        self.jitter = bool(sc["retry"]["jitter"])
        self.ocsp_outages = ()
        self.init_max = float(wl["first_session_start_s"]["maximum"])
        self.gap_min = float(wl["reconnect_interval_s"]["minimum"])
        self.gap_max = float(wl["reconnect_interval_s"]["maximum"])
        for k, v in ov.items():
            if not hasattr(self, k):
                raise KeyError("unknown scenario parameter " + k)
            setattr(self, k, v)

    def use_retry(self, cfg: dict):
        r = cfg["scenarios"]["retry"]
        self.timeout = float(r["timeout_s"])
        self.max_attempts = int(r["max_attempts"])
        return self


class FleetSim:
    def __init__(self, cfg: dict, seed: int, n_evse: int, slots: int, root: str = ".", **ov):
        self.p = p = Params(cfg, **ov)
        cal = cfg["calibrated"]
        self.n, self.m = n, m = int(n_evse), int(slots)
        ss = np.random.SeedSequence([int(seed), STREAM_TAG])
        (r_mtls, r_pe, r_svc, r_ver, r_vst, r_gap, r_init, r_rtt, r_retry, r_burst, r_phase) = \
            [np.random.default_rng(s) for s in ss.spawn(11)]
        self.mtls = Dist(cal["mtls_compute_ms"], root).draw(r_mtls, (n, m), p.mtls_scale)
        self.pe_d = Dist(cal["pe_decision_ms"], root).draw(r_pe, (n, m), p.pe_scale)
        self.svc = Dist(cal["ocsp_service_ms"], root).draw(r_svc, (n, m), p.ocsp_scale)
        self.ver = Dist(cal["ocsp_verify_online_ms"], root).draw(r_ver, (n, m))
        self.ver_st = Dist(cal["ocsp_verify_staple_ms"], root).draw(r_vst, (n, m))
        self.o_over = Dist(cal["ocsp_client_overhead_ms"], root).mean_ms * 1e-3
        self.cache_lookup = Dist(cal["cache_lookup_ms"], root).mean_ms * 1e-3
        self.gap = r_gap.uniform(p.gap_min, p.gap_max, (n, m))
        self.init = r_init.uniform(0.0, p.init_max, n)
        self.rtt = p.access_rtt * (1.0 + p.rtt_spread * r_rtt.uniform(-1.0, 1.0, n))
        self.burst_u = r_burst.uniform(0.0, 1.0, n)
        self.rng_retry = r_retry
        self.cache_t = np.full(n, -INF)
        # stapling starts warm: every holder has a response of age U(0, refresh)
        self.staple_t = -r_phase.uniform(0.0, p.staple_refresh, n)
        self.env = env = simpy.Environment()
        self.ocsp = fifo_resource(env, p.ocsp_capacity)
        self.pe = None if p.pe_capacity is None else fifo_resource(env, p.pe_capacity)
        self.has_outage = bool(p.ocsp_outages)
        self.ocsp_down_until = -INF
        self.ocsp_fail_ev = env.event()
        self.rec = []
        self.n_refresh = 0
        self.n_refresh_fail = 0

    # ------------------------------------------------------------ responder
    def _outage(self, t0, t1):
        yield self.env.timeout(t0)
        self.ocsp_down_until = t1
        ev, self.ocsp_fail_ev = self.ocsp_fail_ev, self.env.event()
        ev.succeed()

    def _drop(self, req):
        req.cancel()
        self.ocsp.release(req)

    def _hold(self, req, dur):
        yield self.env.timeout(dur)
        self.ocsp.release(req)

    def _online(self, i, slot, prio):
        """One certificate-status lookup at the responder, with timeout and retry.
        Returns (ok, attempts, (arrival, service start, completion) of the answered attempt)."""
        p, env, m = self.p, self.env, self.m
        half = 0.5 * p.backend_rtt * p.ocsp_rt
        post = half + self.ver[i, slot % m] + self.o_over
        a = 0
        while True:
            deadline = env.now + p.timeout if p.timeout is not None else INF
            if half > 0:
                yield env.timeout(half)
            got = None
            if env.now >= self.ocsp_down_until:
                svc = self.svc[i, (slot + a) % m]
                t_arr = env.now
                req = self.ocsp.request()
                if deadline == INF and not self.has_outage:
                    yield req
                    t_beg = env.now
                    yield env.timeout(svc)
                    self.ocsp.release(req)
                    got = (t_arr, t_beg, env.now)
                else:
                    # the outage event joins the wait only when the scenario has an outage
                    fail = self.ocsp_fail_ev if self.has_outage else None
                    lim = deadline - post          # latest completion that still answers in time
                    waits = [req] if fail is None else [req, fail]
                    if deadline != INF:
                        waits.append(env.timeout(max(0.0, lim - env.now)))
                    yield simpy.AnyOf(env, waits)
                    if (fail is not None and fail.triggered) or not req.triggered:
                        self._drop(req)            # responder died, or the client gave up in the queue
                    else:
                        t_beg = env.now
                        if t_beg + svc <= lim:
                            if fail is None:
                                yield env.timeout(svc)
                            else:
                                yield simpy.AnyOf(env, [env.timeout(svc), fail])
                            if fail is not None and fail.triggered:
                                self._drop(req)
                            else:
                                self.ocsp.release(req)
                                got = (t_arr, t_beg, env.now)
                        else:                      # answer would be late: the slot stays busy, the client times out
                            env.process(self._hold(req, svc))
            if got is not None:
                yield env.timeout(post)
                return True, a + 1, got
            if deadline == INF:                    # no client timeout configured: wait for the responder
                yield env.timeout(max(self.ocsp_down_until - env.now, 0.0) + 1e-9)
                continue
            yield env.timeout(max(0.0, deadline - env.now))
            a += 1
            if a >= p.max_attempts:
                return False, a, None
            b = p.backoff_base * p.backoff_factor ** (a - 1)
            if p.jitter:
                b *= 1.0 + self.rng_retry.random()
            yield env.timeout(b)

    def _status(self, i, slot, prio):
        """Certificate-status stage. Returns (ok, source, attempts, wait, service, age, t_arr, t_beg, t_end)."""
        p, env = self.p, self.env
        mode = p.status_mode
        if mode == "cache":
            age = env.now - self.cache_t[i]
            if age < p.cache_ttl:
                if self.cache_lookup > 0:
                    yield env.timeout(self.cache_lookup)
                return 1, SRC_CACHE, 0, 0.0, 0.0, age, NAN, NAN, NAN
        elif mode == "staple":
            age = env.now - self.staple_t[i]
            if age < p.staple_validity:
                yield env.timeout(self.ver_st[i, slot % self.m])
                return 1, SRC_STAPLE, 0, 0.0, 0.0, age, NAN, NAN, NAN
        elif mode == "none":
            return 1, SRC_NONE, 0, 0.0, 0.0, 0.0, NAN, NAN, NAN
        ok, att, got = yield from self._online(i, slot, prio)
        if not ok:
            return 0, SRC_ONLINE, att, NAN, NAN, NAN, NAN, NAN, NAN
        self.cache_t[i] = got[2]
        self.staple_t[i] = got[2]
        return 1, SRC_ONLINE, att, got[1] - got[0], got[2] - got[1], 0.0, got[0], got[1], got[2]

    def _refresher(self, i):
        """Background renewal of a stapled response by its holder."""
        p, env = self.p, self.env
        yield env.timeout(max(0.0, self.staple_t[i] + p.staple_refresh - env.now))
        j = 0
        while True:
            ok, _, got = yield from self._online(i, j, 1)
            j += 1
            if ok:
                self.staple_t[i] = got[2]
                self.n_refresh += 1
                yield env.timeout(p.staple_refresh)
            else:
                self.n_refresh_fail += 1
                yield env.timeout(p.staple_retry)

    # ------------------------------------------------------------- sessions
    def _session(self, i, slot, burst):
        p, env, m = self.p, self.env, self.m
        t0 = env.now
        mt = self.mtls[i, slot % m]
        net = p.mtls_rt * self.rtt[i]
        yield env.timeout(mt + net)
        pw = ps = 0.0
        if p.pe_enabled:
            ps = self.pe_d[i, slot % m]
            pe_net = p.pe_rt * p.backend_rtt       # zero unless the PE is placed behind a network hop
            if self.pe is None:
                yield env.timeout(ps + pe_net)
                pw = pe_net
            else:
                t = env.now
                if pe_net > 0:
                    yield env.timeout(0.5 * pe_net)
                req = self.pe.request()
                yield req
                yield env.timeout(ps)
                self.pe.release(req)
                if pe_net > 0:
                    yield env.timeout(0.5 * pe_net)
                pw = env.now - t - ps              # queueing plus any PE round trip
        ts = env.now
        ok, src, att, ow, osv, age, ta, tb, te = yield from self._status(i, slot, 1)
        self.rec.append((i, slot, burst, t0, mt, net, pw, ps, src, att, ok, ow, osv,
                         env.now - ts, env.now - t0, age, ta, tb, te))

    def _evse(self, i):
        env = self.env
        yield env.timeout(self.init[i])
        k = 0
        while True:
            yield from self._session(i, k, 0)
            yield env.timeout(self.gap[i, k % self.m])
            k += 1

    def _burst_session(self, i, delay):
        if delay > 0:
            yield self.env.timeout(delay)
        yield from self._session(i, self.m - 1, 1)

    def _burst_event(self, at, fraction, spread, cold):
        yield self.env.timeout(at)
        nb = int(self.n * fraction)
        if cold:                                   # cached and stapled status of the cohort is lost
            self.cache_t[:nb] = -INF
            self.staple_t[:nb] = -INF
        for i in range(nb):
            self.env.process(self._burst_session(i, self.burst_u[i] * spread))

    def records(self) -> np.ndarray:
        if not self.rec:
            return np.empty((0, len(COLS)))
        return np.asarray(self.rec, float)

    def run_fleet(self, until, burst=None) -> np.ndarray:
        """Distributed starts for `until` seconds. burst = dict(at, fraction, spread, cold) adds a
        synchronized re-establishment of part of the fleet on top of the running system."""
        env = self.env
        for i in range(self.n):
            env.process(self._evse(i))
        if self.p.status_mode == "staple":
            for i in range(self.n):
                env.process(self._refresher(i))
        for t0, t1 in self.p.ocsp_outages:
            env.process(self._outage(t0, t1))
        if burst:
            env.process(self._burst_event(**burst))
        env.run(until=until)
        return self.records()

    def run_burst(self, fraction, spread=0.0) -> np.ndarray:
        """Stand-alone burst from a cold state: int(n * fraction) stations start at t = 0
        (or at U(0, spread)) and the run ends when every session has finished."""
        self.cache_t[:] = -INF
        self.staple_t[:] = -INF
        for t0, t1 in self.p.ocsp_outages:
            self.env.process(self._outage(t0, t1))
        for i in range(int(self.n * fraction)):
            self.env.process(self._burst_session(i, self.burst_u[i] * spread))
        self.env.run()
        return self.records()


# ---------------------------------------------------------------- commands
class CommandSim:
    """Authorization of the commands produced by fan-out of DSO instructions.

    per_command   PEP ingress processing once, then one PE decision for every command.
    grant_bound   PEP ingress processing once, one PE decision for the instruction, then a
                  check of each command against the grant at the PEP before transmission.
    The PE has pe_capacity servers and the PEP pep_capacity. With discipline "priority"
    emergency instructions are served before routine ones (non-preemptive).
    """

    def __init__(self, cfg: dict, seed: int, design: str, pe_capacity: int, discipline: str = "fifo", root: str = "."):
        cal = cfg["calibrated"]
        self.design, self.discipline = design, discipline
        ss = np.random.SeedSequence([int(seed), STREAM_TAG, 7])
        self.rng = np.random.default_rng(ss)
        self.pe_dist = Dist(cal["pe_decision_ms"], root)
        self.fixed = cal["gate"]["pep_fixed_ms"] * 1e-3
        self.per_cmd = cal["gate"]["pep_per_command_ms"] * 1e-3
        self.env = env = simpy.Environment()
        self.pe = simpy.PriorityResource(env, capacity=int(pe_capacity))
        self.pep = simpy.PriorityResource(env, capacity=int(cfg["scenarios"]["command"]["pep_capacity"]))
        self.rec = []          # (instruction, emergency, latency s)
        self.n_inst = 0

    def _job(self, res, dur, prio):
        req = res.request(priority=prio)
        yield req
        yield self.env.timeout(dur)
        res.release(req)

    def _command(self, inst, emerg, t0, svc, prio):
        yield from self._job(self.pe, svc, prio)
        self.rec.append((inst, emerg, self.env.now - t0))

    def _instruction(self, inst, at, k, emerg, svc):
        env = self.env
        yield env.timeout(at)
        t0 = env.now
        prio = 0 if (emerg and self.discipline == "priority") else 1
        yield from self._job(self.pep, self.fixed, prio)
        if self.design == "per_command":
            for j in range(k):
                env.process(self._command(inst, emerg, t0, svc[j], prio))
        else:
            yield from self._job(self.pe, svc[0], prio)
            for j in range(k):
                yield from self._job(self.pep, self.per_cmd, prio)
                self.rec.append((inst, emerg, env.now - t0))

    def add(self, at: float, k: int, emergency: bool = False):
        svc = self.pe_dist.draw(self.rng, k)       # drawn at scheduling time: same values under FIFO and priority
        self.env.process(self._instruction(self.n_inst, at, k, int(emergency), svc))
        self.n_inst += 1

    def run(self) -> np.ndarray:
        self.env.run()
        return np.asarray(self.rec, float).reshape(-1, 3)


# ---------------------------------------------------------- failure policy
def failure_policy_run(cfg: dict, seed: int, policy: str, outage_s: float, f2: dict,
                       limit_frac: float, duration_s: float, root: str = "."):
    """Load-reducing commands issued while the PE is down.

    The PEP calls the PE; when the PE does not answer within pe_timeout_s the call fails and
    a breaker makes later calls fail at once for breaker_s. A failed call is then handled by
    the policy: F1 denies; F2b (and F2, which coincides with it for the load-reducing commands
    issued here) admits a command if a pre-authorization is still valid and the request stays
    inside the pre-authorized range (floor, maximum interval; a limit below the floor is
    denied whatever its direction, and every command here is a reduction); F3 admits. A denied
    command is sent again every retry_interval_s until it is admitted.

    Returns rows (offset into outage, delay to admission, attempts, admitted in degraded mode).
    """
    fp = cfg["scenarios"]["failure_policy"]
    cal = cfg["calibrated"]
    rng = np.random.default_rng(np.random.SeedSequence([int(seed), STREAM_TAG, 9]))
    n = int(fp["commands_per_seed"])
    t_out = 100.0
    t_back = t_out + outage_s
    last_refresh = t_out - rng.uniform(0.0, f2["preauth_refresh_s"])
    offs = np.sort(rng.uniform(0.0, outage_s, n))
    svc = Dist(cal["pe_decision_ms"], root).draw(rng, n) + cal["gate"]["pep_fixed_ms"] * 1e-3
    applied = fp["emergency_command"]["applied_limit_frac"]
    in_envelope = (limit_frac <= applied and limit_frac >= f2["floor_frac"] and duration_s <= f2["max_duration_s"])
    env = simpy.Environment()
    state = {"breaker_until": -INF}
    rows = []

    def command(j):
        yield env.timeout(t_out + offs[j])
        t0 = env.now
        attempts = 0
        degraded = 0
        while True:
            attempts += 1
            if env.now < state["breaker_until"]:
                failed = True
            elif env.now < t_back:
                yield env.timeout(fp["pe_timeout_s"])
                state["breaker_until"] = env.now + fp["breaker_s"]
                failed = True
            else:
                yield env.timeout(svc[j])
                failed = False
            if not failed:
                break
            if policy == "F3":
                degraded = 1
                break
            if policy in ("F2", "F2b") and in_envelope and (env.now - last_refresh) < f2["preauth_ttl_s"]:
                degraded = 1
                break
            yield env.timeout(fp["retry_interval_s"])
        rows.append((offs[j], env.now - t0, attempts, degraded))

    for j in range(n):
        env.process(command(j))
    env.run()
    return np.asarray(rows, float)
