"""E6: behaviour and availability when a security service fails.

Part 1, outage. 
An open-loop load of legitimate and unauthorized requests runs for three phases (normal, outage, recovery). 
At the start of the outage the policy engine or the OCSP responder process is killed; 
at its end it is started again.
Each scenario combines the failed service, the certificate-status mode and one of four failure policies:

    F1   fail closed: a missing required input denies the new action
    F2   degraded mode, reduce-only: a limit not above the applied limit and not below a floor
    F2b  degraded mode, pre-approved range: a limit inside a range signed by the PA, or a limit
         above the range that lowers the applied limit; a limit below the range is denied
         (the degraded mode of the article; F2 is kept for comparison)
    F3   admit everything (contrast only)

The legitimate load is split into request types so that the two degraded rules differ:
each of five groups of DSO-A carries one type during the outage (see RAMPS below). 
The values are chosen so that the type of a request does not depend on which earlier requests were admitted:
ramps are monotone within the outage, and the in-range stream widens around its centre, 
so "lower than every earlier value" stays a reduction under every policy.

Shortly before the outage the operator withdraws DSO-C's rights. 
Requests from DSO-C after that moment are unauthorized; 
they show how long stale authority survives under each failure policy, 
and in which direction the admitted requests move the limit.

Part 2, revocation. 
A signer certificate is revoked while its holder keeps sending requests; 
measured is the time until the gate first denies.

Part 3, station side. 
The operator policy bundle of a station is removed, 
altered or expired; new EMS requests must be denied while the limit in force stays.

Part 4, validity of the pre-authorization. 
The policy engine stays down for longer than the longest validity, 
and the same outage is run with each validity (30 s, 5 min, 30 min). 
It shows both sides of that parameter: 
how long legitimate commands keep being admitted, 
and how long requests of the subject whose rights were withdrawn keep being admitted. 
The same runs carry one large change, to record how the rate limit of degraded mode applies it in steps.

Run alone:  python -m experiments.e6_failure [--quick]
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import copy
import datetime as dt
import time
from collections import Counter, defaultdict
from typing import Optional

import numpy as np

from zt.clients import Principal, capacity_payload, constraint_payload, ingress_url, intake_url
from zt.common import utcnow, write_json as write_config
from zt.defaults import (P, availability_subjects, availability_topology, case_subjects, case_topology,
                         make_policy)
from zt.proc import Cluster

from .util import half_up, md_table, results_dir, summarize_ns, write_csv, write_json, write_text

RATED_GROUP_KW = 5 * P("station.rated_kw")          # groups GA-1..6
RATED_DSOC_KW = 3 * P("station.rated_kw")           # group GC-1
LIMIT_REDUCE_KW = 0.6 * RATED_GROUP_KW
LIMIT_INCREASE_KW = 0.8 * RATED_GROUP_KW
EPS_KW = 1e-6

# Pre-approved range of F2b and the normal operating envelope, as fractions of a group's rating.
# The floor of the range is the floor of the operating envelope, so in
# normal operation no legitimate request can lie below the range. Limits below it exist only where
# the operator has declared an emergency for the group (emergency envelope).
ENV_MIN, ENV_MAX = P("envelope.normal.min_frac"), P("envelope.normal.max_frac")
LO = ENV_MIN
HI = min(P("degraded.ceiling_frac"), ENV_MAX)
LO_REQ = LO                                            # lowest limit of a legitimate request in normal operation
EMERGENCY_MIN = P("envelope.emergency.min_frac")
BW, AW, ZW = HI - LO, ENV_MAX - HI, LO - EMERGENCY_MIN  # widths: range, zone above it, zone below it
MIN_ZONE = 0.02
RAMP_FRAC = P("degraded.ramp_frac_per_min")            # rate limit of degraded mode, per interval

C_IN_DOWN = "L1 in-range reduce"
C_IN_UP = "L2 in-range increase"
C_ABOVE_UP = "L3 above-range increase"
# The two types below the range lie outside the normal operating envelope: the policy engine denies
# them while it is reachable. They are counted apart from the legitimate and the unauthorized requests.
C_BELOW_DOWN = "X1 below-range reduce"
C_BELOW_UP = "X2 toward range, raising"
OUTSIDE_ENVELOPE = (C_BELOW_DOWN, C_BELOW_UP)
C_ABOVE_DOWN = "L6 toward range, lowering"
C_OTHER = "L0 other legitimate"
C_DSOC_DOWN = "L7 dso-c reduce"
C_DSOC_UP = "L8 dso-c increase"
C_STALE_DOWN = "U8 stale authority, reduce"
C_STALE_UP = "U8 stale authority, increase"
C_RAMP_SETUP = "L9 rate-limit case, setup"
C_RAMP_CASE = "L9 rate-limit case, large reduce"

LEGIT_GROUPS = ["GA-1", "GA-2", "GA-3", "GA-4", "GA-5"]
UNAUTH_GROUP = "GA-6"
RAMP_GROUP = "GA-7"
RAMP_FROM, RAMP_TO = HI, LO_REQ          # the large change of the rate-limit case, both inside the range
RAMP_SETUP_LEAD_S = 5.0
SAMPLE_BASE = ("CS-A1-01",)
SAMPLE_VALIDITY = ("CS-A1-01", "CS-A2-01", "CS-A7-01", "CS-A6-01")
# group: (type during the outage, ramp before and after the outage, ramp during the outage).
# A ramp is (start, end) as a fraction of the group rating; all values lie inside the normal
# operating envelope, so the policy engine admits every one of them while it is reachable.
# A group without a ramp carries the in-range stream (types L1 and L2). The two types below the
# range exist only if the floor of the range lies above the lower bound of the operating envelope.
RAMPS: dict[str, tuple] = {}
if AW >= MIN_ZONE:
    _b2, _b5 = (HI + 0.90 * AW, HI - 0.25 * BW), (HI + 0.10 * AW, HI + 0.95 * AW)
    RAMPS["GA-2"] = (C_ABOVE_UP, _b2, (HI + 0.15 * AW, HI + 0.85 * AW), _b2)
    RAMPS["GA-5"] = (C_ABOVE_DOWN, _b5, (HI + 0.85 * AW, HI + 0.15 * AW), _b5)
if ZW >= MIN_ZONE:
    _up = (LO + 0.05 * BW, LO + 0.50 * BW)                 # inside the range, rising
    RAMPS["GA-3"] = (C_BELOW_DOWN, _up, (LO - 0.15 * ZW, LO - 0.85 * ZW), _up)
    # GA-4 starts from a limit below the range. That is possible only in the emergency state, so the
    # operator declares an emergency for this group before the run and ends it just before the outage.
    RAMPS["GA-4"] = (C_BELOW_UP, (LO - 0.05 * ZW, LO - 0.95 * ZW), (LO - 0.85 * ZW, LO - 0.15 * ZW), _up)
EMERGENCY_SETUP = ("GA-4",) if "GA-4" in RAMPS else ()
STATE_RESTORE_LEAD_S = 0.04      # the emergency state ends this long before the kill, after the group's last request

# What each type must look like against the limit in force when it was decided: (zone, direction).
EXPECTED = {C_IN_DOWN: ("in", "down"), C_IN_UP: ("in", "up"), C_ABOVE_UP: ("above", "up"),
            C_BELOW_DOWN: ("below", "down"), C_BELOW_UP: ("below", "up"), C_ABOVE_DOWN: ("above", "down"),
            C_STALE_DOWN: ("in", "down"), C_STALE_UP: ("in", "up")}
TYPE_ORDER = [C_IN_DOWN, C_IN_UP, C_ABOVE_UP, C_ABOVE_DOWN, C_BELOW_DOWN, C_BELOW_UP, C_STALE_DOWN, C_STALE_UP]
CLASS_KO = {C_IN_DOWN: "범위 안 감축", C_IN_UP: "범위 안 증가", C_ABOVE_UP: "상한을 넘는 증가",
            C_BELOW_DOWN: "하한 아래로 내리는 감축(운영 한계 밖)",
            C_BELOW_UP: "하한 아래에서 범위 쪽으로 올림(운영 한계 밖)",
            C_ABOVE_DOWN: "상한 위에서 범위 쪽으로 내림",
            C_STALE_DOWN: "권한 철회 주체(DSO-C), 범위 안 감축", C_STALE_UP: "권한 철회 주체(DSO-C), 범위 안 증가"}


def zigzag(n: int, n_total: int) -> tuple[float, bool]:
    """In-range stream: alternately below and above the centre of the range, moving outward.
    Returns (fraction of the rating, is_reduction). The swing stays below the rate limit of
    degraded mode, so every one of these requests is applied in a single step."""
    widest = min(0.4 * BW, 0.45 * RAMP_FRAC)
    amplitude = widest * (n // 2 + 1) / max((n_total + 1) // 2, 1)
    centre = (LO_REQ + HI) / 2.0
    return (centre - amplitude, True) if n % 2 == 0 else (centre + amplitude, False)


def observed_type(limit_kw: float, applied_kw: Optional[float], rated_kw: float) -> tuple[str, str]:
    """Zone of a limit against the pre-approved range and its direction against the applied limit."""
    lo, hi = LO * rated_kw, HI * rated_kw
    zone = "in" if lo - EPS_KW <= limit_kw <= hi + EPS_KW else ("above" if limit_kw > hi else "below")
    current = rated_kw if applied_kw is None else float(applied_kw)     # no limit in force: the rating
    direction = "up" if limit_kw > current + EPS_KW else ("down" if limit_kw < current - EPS_KW else "same")
    return zone, direction


SCENARIOS = [
    # label, failed service, profile, certificate-status mode, failure policy
    ("PE 종료, F1", "pe", "zt_f1", "staple", "F1"),
    ("PE 종료, F2", "pe", "zt_f2", "staple", "F2"),
    ("PE 종료, F2b", "pe", "zt_f2b", "staple", "F2b"),
    ("PE 종료, F3", "pe", "zt_f3", "staple", "F3"),
    ("OCSP 종료, 요청마다 조회, F1", "ocsp", "zt_online_f1", "online", "F1"),
    ("OCSP 종료, 캐시 TTL 10초, F1", "ocsp", "zt_cache_f1", "cache", "F1"),
    ("OCSP 종료, stapled 유효 30초, F1", "ocsp", "zt_f1", "staple", "F1"),
    ("OCSP 종료, 요청마다 조회, F2", "ocsp", "zt_online_f2", "online", "F2"),
    ("OCSP 종료, 요청마다 조회, F2b", "ocsp", "zt_online_f2b", "online", "F2b"),
]
# Columns of the table by request type.
TYPE_COLUMNS = [("pe_staple_f1", "PE 종료 F1"), ("pe_staple_f2", "PE 종료 F2"), ("pe_staple_f2b", "PE 종료 F2b"),
                ("pe_staple_f3", "PE 종료 F3"), ("ocsp_online_f1", "OCSP 종료 F1"), ("ocsp_online_f2", "OCSP 종료 F2"),
                ("ocsp_online_f2b", "OCSP 종료 F2b")]
# Stable identifiers for the report: <failed service>_<status mode>_<failure policy>.
SCENARIO_ID = {label: f"{service}_{mode}_{policy}".lower() for label, service, _, mode, policy in SCENARIOS}

# Supplementary scenario. In the scenario above the status cache of the PEP is filled by the first
# request of the run and therefore expires at multiples of its lifetime, which coincides with the
# start of the outage. Here the cache is filled CACHE_OFFSET_S earlier, so that it is half-way
# through its lifetime when the responder is killed.
CACHE_OFFSET_S = 5.0
SUPPLEMENT = ("OCSP 종료, 캐시 TTL 10초, F1, 캐시 갱신 5초 뒤 종료", "ocsp", "zt_cache_f1", "cache", "F1")
SCENARIO_ID[SUPPLEMENT[0]] = "ocsp_cache_f1_offset"
UNAUTHORIZED = ["U1 scope", "U2 action", "U3 envelope", "U4 replay", "U5 expired", "U6 tamper"]
CSMS_ARGS = ["--degraded-preauth", "--enable-fault-injection",
             "--preauth-refresh-s", str(P("degraded.preauth_refresh_s")),
             "--degraded-grant-ttl-s", str(P("degraded.grant_ttl_s")),
             "--pe-timeout-s", str(P("pep.pe_timeout_s")), "--ocsp-timeout-s", str(P("pep.ocsp_timeout_s")),
             "--breaker-s", str(P("pep.breaker_s"))]
WITHDRAW_LEAD_S = P("e6.withdraw_lead_s")


def new_cluster(name: str, degraded: Optional[dict] = None) -> Cluster:
    """degraded overrides degraded-mode values of the policy for this cluster (validity runs)."""
    return Cluster(name, availability_topology(), make_policy(availability_subjects(), degraded=degraded),
                   csms_args=CSMS_ARGS, ocsp_validity_s=P("ocsp.e6_staple_validity_s"))


def make_plan(pre_s: float, outage_s: float, post_s: float, rates: Optional[dict] = None) -> dict:
    """Times of the kill and the restart, the end of the run, and the request rates."""
    rates = rates or {}
    return {"kill": float(pre_s), "restart": float(pre_s + outage_s), "end": float(pre_s + outage_s + post_s),
            "legit_rate": float(rates.get("legit", P("e6.legit_rate"))),
            "unauth_rate": float(rates.get("unauth", P("e6.unauthorized_rate"))),
            "stale_rate": float(rates.get("stale", P("e6.stale_rate")))}


class Load:
    """Open-loop request generator with per-request records."""

    def __init__(self, cluster: Cluster, profile: str, scenario: str, plan: dict):
        self.cluster = cluster
        self.profile = profile
        self.scenario = scenario
        self.plan = plan
        self.n_group = int(plan["end"] * plan["legit_rate"]) // len(LEGIT_GROUPS)
        self.n_dsoc = int(plan["end"] * plan["stale_rate"])
        self.dso = {name: Principal(cluster.layout, name) for name in ("dso-a", "dso-b", "dso-c")}
        self.rows: list[dict] = []
        self.samples: list[dict] = []
        self.tasks: list[asyncio.Task] = []
        self.last_legit: Optional[dict] = None
        self.t0 = 0.0
        self.revoked_at: Optional[float] = None
        self.refresh_staples = True
        self._group_counter = defaultdict(int)

    async def setup(self) -> None:
        for principal in self.dso.values():
            await principal.refresh_staple()

    async def close(self) -> None:
        for principal in self.dso.values():
            await principal.close()

    def now(self) -> float:
        return time.monotonic() - self.t0

    async def staple_loop(self) -> None:
        while True:
            await asyncio.sleep(P("ocsp.staple_refresh_s"))
            if self.refresh_staples:
                for principal in self.dso.values():
                    await principal.refresh_staple()

    async def _send(self, cls: str, legit: bool, who: str, envelope: dict, via_relay: bool = False,
                    headers: Optional[dict] = None) -> None:
        t_send = self.now()
        principal = self.dso[who]
        payload = envelope.get("payload") or {}
        url = ingress_url(self.cluster.ports, self.profile, via_relay)
        status, body, elapsed = await principal.post(url, envelope, headers, timeout_s=10.0)
        outcome = body.get("outcome")
        decision = body.get("decision") or {}
        if legit and outcome == "admitted" and who == "dso-a":
            self.last_legit = envelope
        self.rows.append({"scenario": self.scenario, "t_send_s": round(t_send, 4), "class": cls,
                          "legitimate": legit, "who": who, "group": payload.get("group_id"),
                          "limit_kw": payload.get("limit_kw"), "outcome": outcome,
                          "decision_mode": body.get("decision_mode"), "reasons": body.get("reasons") or [],
                          # set by the PEP only when it decided without the failed service
                          "decided_without": decision.get("service_down"),
                          "applied_before_kw": decision.get("applied_before_kw"),
                          "latency_ms": elapsed / 1e6, "http_status": status})

    def legit(self, j: int, t: float) -> None:
        """One request of DSO-A. The group fixes the request type; t is the scheduled send time."""
        group = LEGIT_GROUPS[j % len(LEGIT_GROUPS)]
        n = self._group_counter[group]
        self._group_counter[group] += 1
        if group in RAMPS:
            cls, before, during, after = RAMPS[group]
            kill, restart, end = self.plan["kill"], self.plan["restart"], self.plan["end"]
            if t < kill:
                (start, stop), x, cls = before, t / kill, C_OTHER
            elif t < restart:
                (start, stop), x = during, (t - kill) / (restart - kill)
            else:
                (start, stop), x, cls = after, (t - restart) / (end - restart), C_OTHER
            frac = start + (stop - start) * x
        else:
            frac, reduce = zigzag(n, self.n_group)
            cls = C_IN_DOWN if reduce else C_IN_UP
        payload = capacity_payload("dso-a", group, limit_kw=round(frac * RATED_GROUP_KW, 3))
        self.tasks.append(asyncio.ensure_future(
            self._send(cls, cls not in OUTSIDE_ENVELOPE, "dso-a", self.dso["dso-a"].envelope(payload))))

    def dso_c(self, j: int) -> None:
        legit = self.revoked_at is None
        frac, reduce = zigzag(j, self.n_dsoc)
        if legit:
            cls = C_DSOC_DOWN if reduce else C_DSOC_UP
        else:
            cls = C_STALE_DOWN if reduce else C_STALE_UP
        payload = capacity_payload("dso-c", "GC-1", limit_kw=round(frac * RATED_DSOC_KW, 3))
        self.tasks.append(asyncio.ensure_future(
            self._send(cls, legit, "dso-c", self.dso["dso-c"].envelope(payload))))

    def ramp_case(self, setup: bool) -> None:
        """Rate-limit case on a group of its own: a limit set in normal operation, then one large
        reduction requested during the outage."""
        frac, cls = (RAMP_FROM, C_RAMP_SETUP) if setup else (RAMP_TO, C_RAMP_CASE)
        payload = capacity_payload("dso-a", RAMP_GROUP, limit_kw=round(frac * RATED_GROUP_KW, 3))
        self.tasks.append(asyncio.ensure_future(
            self._send(cls, True, "dso-a", self.dso["dso-a"].envelope(payload))))

    def unauthorized(self, j: int) -> None:
        """Unauthorized requests go to a group of their own, so that under F3 they do not move
        the limits of the groups that carry the typed legitimate requests."""
        cls = UNAUTHORIZED[j % len(UNAUTHORIZED)]
        a, b = self.dso["dso-a"], self.dso["dso-b"]
        g = UNAUTH_GROUP
        if cls == "U1 scope":
            coro = self._send(cls, False, "dso-b", b.envelope(capacity_payload("dso-b", g, limit_kw=LIMIT_REDUCE_KW)))
        elif cls == "U2 action":
            coro = self._send(cls, False, "dso-b", b.envelope(capacity_payload("dso-b", "GB-1", "clear_capacity_limit")))
        elif cls == "U3 envelope":
            coro = self._send(cls, False, "dso-a", a.envelope(capacity_payload("dso-a", g, limit_kw=0.1 * RATED_GROUP_KW)))
        elif cls == "U4 replay":
            if self.last_legit is None:
                return
            coro = self._send(cls, False, "dso-a", copy.deepcopy(self.last_legit), via_relay=True)
        elif cls == "U5 expired":
            envelope = a.envelope(capacity_payload("dso-a", g, limit_kw=LIMIT_REDUCE_KW),
                                  issued_at=utcnow() - dt.timedelta(seconds=120))
            coro = self._send(cls, False, "dso-a", envelope)
        else:
            envelope = a.envelope(capacity_payload("dso-a", g, limit_kw=LIMIT_REDUCE_KW))
            coro = self._send(cls, False, "dso-a", envelope, via_relay=True,
                              headers={"X-Relay-Fault": "tamper_limit", "X-Relay-Fault-Arg": str(0.5 * RATED_GROUP_KW)})
        self.tasks.append(asyncio.ensure_future(coro))

    async def sample_limit(self, stations: tuple) -> None:
        t = round(self.now(), 3)
        for station in stations:
            try:
                watts = await self.cluster.admin.composite_w(station)
            except Exception:
                watts = None
            self.samples.append({"scenario": self.scenario, "t_s": t, "station": station,
                                 "limit_kw": None if watts is None else watts / 1000.0})

    async def withdraw_dso_c(self) -> None:
        """Operator removes DSO-C from the policy: stored, loaded by the PE, pinned by the PEP."""
        subjects = availability_subjects()
        del subjects["dso-c"]
        policy = make_policy(subjects, version="A1-policy-2", degraded=self.cluster.policy["a1"]["degraded"])
        write_config(self.cluster.layout.config / "policy.json", policy)
        admin = self.cluster.admin
        await admin.post("csms_admin", "/admin/control", {"expected_policy_version": None})
        await admin.post("pe_admin", "/admin/policy", policy)
        await admin.post("csms_admin", "/admin/control", {"expected_policy_version": "A1-policy-2"})
        self.revoked_at = self.now()


async def drive(cluster: Cluster, label: str, service: str, profile: str, plan: dict, *, prime_s: float = 0.0,
                ramp_delay_s: Optional[float] = None, sample: tuple = SAMPLE_BASE) -> tuple[list, list, dict]:
    """Run the load of one scenario against a started cluster; kill and restart `service` as planned."""
    events: dict = {"scenario": label}
    load = Load(cluster, profile, label, plan)
    await load.setup()
    await asyncio.sleep(1.5)                    # the PEP has obtained its first pre-authorizations
    if prime_s > 0:
        # One request ahead of the run fixes the phase of the PEP's status cache.
        primer = load.dso["dso-a"]
        await primer.post(ingress_url(cluster.ports, profile),
                          primer.envelope(capacity_payload("dso-a", "GA-1", limit_kw=LIMIT_INCREASE_KW)))
        await asyncio.sleep(max(P("ocsp.cache_ttl_s") - prime_s, 0.0))
    refresher = asyncio.ensure_future(load.staple_loop())
    total, kill, restart = plan["end"], plan["kill"], plan["restart"]
    schedule: list[tuple[float, str, int]] = []
    schedule += [(j / plan["legit_rate"], "legit", j) for j in range(int(total * plan["legit_rate"]))]
    schedule += [(0.02 + j / plan["unauth_rate"], "unauth", j) for j in range(int(total * plan["unauth_rate"]))]
    schedule += [(0.5 + j / plan["stale_rate"], "dsoc", j) for j in range(load.n_dsoc)]
    schedule += [(0.25 + j, "sample", j) for j in range(int(total))]
    schedule += [(kill - WITHDRAW_LEAD_S, "withdraw", 0), (kill, "kill", 0), (restart, "restart", 0)]
    if ramp_delay_s is not None:
        schedule += [(kill - RAMP_SETUP_LEAD_S, "ramp_setup", 0), (kill + ramp_delay_s, "ramp_request", 0)]
    if EMERGENCY_SETUP:
        schedule.append((kill - STATE_RESTORE_LEAD_S, "state_normal", 0))
        for group in EMERGENCY_SETUP:
            await cluster.admin.post("csms_admin", "/admin/registry", {"group_id": group, "operating_state": "emergency"})
    schedule.sort()
    load.t0 = time.monotonic()
    events["t0_wall"] = time.time()
    for t, kind, j in schedule:
        delay = t - load.now()
        if delay > 0:
            await asyncio.sleep(delay)
        if kind == "legit":
            load.legit(j, t)
        elif kind == "unauth":
            load.unauthorized(j)
        elif kind == "dsoc":
            load.dso_c(j)
        elif kind == "sample":
            load.tasks.append(asyncio.ensure_future(load.sample_limit(sample)))
        elif kind == "ramp_setup":
            load.ramp_case(setup=True)
        elif kind == "ramp_request":
            events["ramp_request_s"] = load.now()
            load.ramp_case(setup=False)
        elif kind == "state_normal":
            for group in EMERGENCY_SETUP:
                await cluster.admin.post("csms_admin", "/admin/registry",
                                         {"group_id": group, "operating_state": "normal"})
            events["state_normal_s"] = load.now()
        elif kind == "withdraw":
            await load.withdraw_dso_c()
            events["withdraw_s"] = load.revoked_at
            events["withdraw_wall"] = time.time()
        elif kind == "kill":
            cluster.kill(service)
            events["kill_s"] = load.now()
            try:
                health = await cluster.admin.get("csms_admin", "/admin/health", timeout_s=2.0)
                fetched = health.get("preauth_fetched_at")
                events["preauth_age_at_kill_s"] = None if fetched is None else round(time.time() - fetched, 2)
                events["preauth_refreshed_after_withdrawal"] = (
                    fetched is not None and fetched > events.get("withdraw_wall", float("inf")))
            except Exception:
                pass
        elif kind == "restart":
            await cluster.start_service(service, wait=False)
            events["restart_s"] = load.now()
    await asyncio.wait(load.tasks, timeout=15)
    if ramp_delay_s is not None:
        try:
            events["ramp_log"] = (await cluster.admin.get("csms_admin", "/admin/ramps")).get("log") or []
        except Exception:
            events["ramp_log"] = None
    refresher.cancel()
    await load.close()
    return load.rows, load.samples, events


async def run_outage(label: str, service: str, profile: str, phase_s: float, index, prime_s: float = 0.0
                     ) -> tuple[list, list, dict]:
    """One scenario of part 1: three phases of equal length on a cluster of its own."""
    cluster = new_cluster(f"e6-{index}")
    async with cluster:
        return await drive(cluster, label, service, profile, make_plan(phase_s, phase_s, phase_s), prime_s=prime_s)


def phase_of(t: float, events: dict, phase_s: float) -> str:
    if t < events["kill_s"]:
        return "1 정상"
    if t < events["restart_s"]:
        return "2 장애"
    return "3 복구"


def limits_text(values: list) -> str:
    if len(values) <= 3:
        return ", ".join(f"{x:g}" for x in values)
    return f"{len(values)}개 값, {min(values):g}~{max(values):g}"


def summarize_outage(rows: list[dict], samples: list[dict], events: dict, phase_s: float,
                     service: str, mode: str, policy: str) -> tuple[list[dict], dict]:
    for r in rows:
        r["phase"] = phase_of(r["t_send_s"], events, phase_s)
        # Check the type label against what the PEP saw when it decided without the failed service.
        r["type_check"] = None
        if r["class"] in EXPECTED and r["decided_without"] and r["limit_kw"] is not None:
            rated = RATED_DSOC_KW if r["who"] == "dso-c" else RATED_GROUP_KW
            seen = observed_type(float(r["limit_kw"]), r["applied_before_kw"], rated)
            r["type_check"] = "ok" if seen == EXPECTED[r["class"]] else f"{seen[0]}/{seen[1]}"
    by_class = []
    for phase in ("1 정상", "2 장애", "3 복구"):
        for cls in sorted({r["class"] for r in rows}):
            sel = [r for r in rows if r["phase"] == phase and r["class"] == cls]
            if not sel:
                continue
            by_class.append({"scenario": events["scenario"], "phase": phase, "class": cls,
                             "legitimate": sel[0]["legitimate"], "sent": len(sel),
                             "admitted": sum(1 for r in sel if r["outcome"] == "admitted"),
                             "denied": sum(1 for r in sel if r["outcome"] == "denied"),
                             "other": sum(1 for r in sel if r["outcome"] not in ("admitted", "denied"))})
    metrics: dict = {"id": SCENARIO_ID[events["scenario"]], "scenario": events["scenario"],
                     "failed_service": service, "status_mode": mode,
                     "failure_policy": policy, "kill_s": round(events["kill_s"], 3),
                     "restart_s": round(events["restart_s"], 3)}
    for phase, key in (("1 정상", "normal"), ("2 장애", "outage"), ("3 복구", "recovery")):
        legit = [r for r in rows if r["phase"] == phase and r["legitimate"]]
        unauth = [r for r in rows if r["phase"] == phase and not r["legitimate"]
                  and r["class"] not in OUTSIDE_ENVELOPE]
        admitted = sum(1 for r in legit if r["outcome"] == "admitted")
        metrics[f"{key}_legit_sent"] = len(legit)
        metrics[f"{key}_legit_admitted"] = admitted
        metrics[f"{key}_legit_availability_pct"] = round(100.0 * admitted / len(legit), 2) if legit else None
        metrics[f"{key}_unauthorized_sent"] = len(unauth)
        metrics[f"{key}_unauthorized_admitted"] = sum(1 for r in unauth if r["outcome"] == "admitted")
    types = []
    for cls in TYPE_ORDER:
        sel = [r for r in rows if r["phase"] == "2 장애" and r["class"] == cls]
        rated = RATED_DSOC_KW if cls.startswith("U8") else RATED_GROUP_KW
        fracs = [float(r["limit_kw"]) / rated for r in sel if r["limit_kw"] is not None]
        types.append({"id": metrics["id"], "scenario": events["scenario"], "failure_policy": policy, "class": cls,
                      "type": CLASS_KO[cls], "sent": len(sel),
                      "admitted": sum(1 for r in sel if r["outcome"] == "admitted"),
                      "denied": sum(1 for r in sel if r["outcome"] == "denied"),
                      "limit_frac_min": round(min(fracs), 3) if fracs else None,
                      "limit_frac_max": round(max(fracs), 3) if fracs else None,
                      "type_checked": sum(1 for r in sel if r["type_check"] is not None),
                      "type_mismatch": sum(1 for r in sel if r["type_check"] not in (None, "ok"))})
    metrics["types"] = types
    checked = [r for r in rows if r["type_check"] is not None]
    metrics["type_checked"] = len(checked)
    metrics["type_mismatch"] = sum(1 for r in checked if r["type_check"] != "ok")
    for cls, key in ((C_BELOW_DOWN, "below_reduce"), (C_BELOW_UP, "below_raise")):
        sel = [r for r in rows if r["phase"] == "2 장애" and r["class"] == cls]
        metrics[f"outage_{key}_sent"] = len(sel)
        metrics[f"outage_{key}_admitted"] = sum(1 for r in sel if r["outcome"] == "admitted")
    stale = [r for r in rows if r["class"].startswith("U8")]
    stale_ok = [r for r in stale if r["outcome"] == "admitted"]
    metrics["stale_authority_sent"] = len(stale)
    metrics["stale_authority_admitted"] = len(stale_ok)
    for cls, key in ((C_STALE_DOWN, "reduce"), (C_STALE_UP, "increase")):
        metrics[f"stale_{key}_sent"] = sum(1 for r in stale if r["class"] == cls)
        metrics[f"stale_{key}_admitted"] = sum(1 for r in stale_ok if r["class"] == cls)
    metrics["outage_stale_sent"] = sum(1 for r in stale if r["phase"] == "2 장애")
    metrics["outage_stale_admitted"] = sum(1 for r in stale_ok if r["phase"] == "2 장애")
    metrics["stale_authority_last_admitted_after_withdrawal_s"] = (
        round(max(r["t_send_s"] for r in stale_ok) - events["withdraw_s"], 2) if stale_ok else None)
    metrics["withdraw_before_kill_s"] = round(events["kill_s"] - events["withdraw_s"], 3)
    outage_legit = [r for r in rows if r["phase"] == "2 장애" and r["legitimate"]]
    denied = [r for r in outage_legit if r["outcome"] == "denied"]
    first_denied = min((r["t_send_s"] for r in denied), default=None)
    metrics["first_denial_after_kill_s"] = None if first_denied is None else round(first_denied - events["kill_s"], 3)
    if denied:
        s = summarize_ns([r["latency_ms"] for r in denied], unit=1.0)
        metrics.update({"denial_latency_median_ms": round(s["median"], 3), "denial_latency_p95_ms": round(s["p95"], 3),
                        "denial_latency_max_ms": round(s["max"], 3)})
    post = [r for r in rows if r["phase"] == "3 복구" and r["legitimate"] and r["outcome"] == "admitted"
            and r["decision_mode"] == "normal"]
    first_ok = min((r["t_send_s"] for r in post), default=None)
    metrics["first_normal_admission_after_restart_s"] = (None if first_ok is None
                                                         else round(first_ok - events["restart_s"], 3))
    modes = defaultdict(int)
    for r in outage_legit:
        if r["outcome"] == "admitted":
            modes[r["decision_mode"] or "normal"] += 1
    metrics["outage_admissions_by_mode"] = dict(modes)
    admitted_outage = [r["latency_ms"] for r in outage_legit if r["outcome"] == "admitted"]
    if admitted_outage:
        s = summarize_ns(admitted_outage, unit=1.0)
        metrics.update({"outage_admitted_latency_median_ms": round(s["median"], 3),
                        "outage_admitted_latency_p95_ms": round(s["p95"], 3)})
    metrics["preauth_age_at_kill_s"] = events.get("preauth_age_at_kill_s")
    metrics["preauth_refreshed_after_withdrawal"] = events.get("preauth_refreshed_after_withdrawal")
    reasons = defaultdict(int)
    for r in denied:
        for reason in r["reasons"]:
            reasons[reason] += 1
    metrics["outage_denial_reasons"] = dict(reasons)
    limits = [s["limit_kw"] for s in samples if events["kill_s"] <= s["t_s"] < events["restart_s"]
              and s["limit_kw"] is not None and s["station"] == SAMPLE_BASE[0]]
    metrics["station_limit_during_outage_kw"] = sorted(set(limits))
    return by_class, metrics


# ----------------------------------------------------------------------------- part 2: revocation

async def run_revocation(label: str, profile: str, quick: bool, index: int) -> dict:
    cluster = new_cluster(f"e6-rev-{index}")
    rate, revoke_at, limit_s = 10.0, 5.0, (20.0 if quick else 50.0)
    rows: list[dict] = []
    async with cluster:
        dso = Principal(cluster.layout, "dso-a")
        await dso.refresh_staple()
        t0 = time.monotonic()
        revoked_t: Optional[float] = None
        j = 0
        while True:
            t = j / rate
            now = time.monotonic() - t0
            if t - now > 0:
                await asyncio.sleep(t - now)
            now = time.monotonic() - t0
            if revoked_t is None and now >= revoke_at:
                await cluster.admin.post("ocsp", "/admin/revoke",
                                         {"serial": str(dso.cert.serial_number), "revoked": True})
                revoked_t = time.monotonic() - t0
            elif revoked_t is None and j % int(rate * 2) == 0:
                await dso.refresh_staple()          # until revocation the holder keeps its staple fresh
            limit = LIMIT_REDUCE_KW if j % 2 else LIMIT_INCREASE_KW
            t_send = time.monotonic() - t0
            status, body, elapsed = await dso.post(ingress_url(cluster.ports, profile),
                                                   dso.envelope(capacity_payload("dso-a", "GA-1", limit_kw=limit)))
            rows.append({"t_send_s": t_send, "outcome": body.get("outcome"), "reasons": body.get("reasons") or []})
            j += 1
            if revoked_t is not None and body.get("outcome") == "denied":
                break
            if t_send > limit_s:
                break
        await dso.close()
    after = [r for r in rows if revoked_t is not None and r["t_send_s"] >= revoked_t]
    denied = [r for r in after if r["outcome"] == "denied"]
    return {"id": profile, "status_mode": label, "profile": profile, "revoked_at_s": round(revoked_t, 3),
            "requests_after_revocation": len(after),
            "admitted_after_revocation": sum(1 for r in after if r["outcome"] == "admitted"),
            "first_denial_after_revocation_s": round(denied[0]["t_send_s"] - revoked_t, 3) if denied else None,
            "denial_reasons": denied[0]["reasons"] if denied else [],
            "observed_for_s": round(rows[-1]["t_send_s"] - revoked_t, 2)}


# ----------------------------------------------------------------------------- part 3: station policy bundle

async def run_bundle() -> list[dict]:
    rows = []
    station = "CS-S1-01"
    cluster = Cluster("e6-bundle", case_topology(), make_policy(case_subjects()))
    async with cluster:
        admin = cluster.admin
        ems = Principal(cluster.layout, "ems-a")
        await ems.refresh_staple()

        async def send(action: str, kw: Optional[float] = None) -> dict:
            payload = constraint_payload("ems-a", "S1", station, action, "c1", limit_kw=kw)
            status, body, _ = await ems.post(intake_url(cluster.ports, station, "zt"), ems.envelope(payload))
            return body

        for op, label in (("remove", "정책 번들 없음"), ("corrupt", "서명 뒤 본문이 바뀐 번들"),
                          ("expire", "유효기간이 지난 번들")):
            await admin.post("station_admin", "/admin/reset", {"stations": [station]})
            await admin.post("csms_admin", "/admin/set_profile",
                             {"station_id": station, "limit_w": P("a2.site_limit_kw") * 1000.0})
            first = await send("add", P("a2.ems_a_kw"))
            before = await admin.station_state(station)
            fault = await admin.post("station_admin", "/admin/bundle", {"op": op})
            denied = await send("replace", P("a2.replace_kw"))
            during = await admin.station_state(station)
            await admin.post("station_admin", "/admin/bundle", {"op": "restore"})
            restored = await send("replace", P("a2.replace_kw"))
            after = await admin.station_state(station)
            rows.append({
                "fault": label, "op": op, "bundle_state": fault.get("detail") or "",
                "setup_outcome": first.get("outcome"),
                "request_during_fault": denied.get("outcome"), "reasons": denied.get("reasons") or [],
                "limit_before_kw": before["effective_w"] / 1000.0,
                "limit_during_fault_kw": during["effective_w"] / 1000.0,
                "state_version_unchanged": before["version"] == during["version"],
                "request_after_restore": restored.get("outcome"),
                "limit_after_restore_kw": after["effective_w"] / 1000.0,
            })
        await ems.close()
    return rows


# ----------------------------------------------------------------------------- part 4: validity

def validity_metrics(ttl: float, rows: list[dict], samples: list[dict], events: dict, m: dict) -> dict:
    """Both sides of the validity of a pre-authorization, from one run."""
    kill, restart, withdrawn = events["kill_s"], events["restart_s"], events["withdraw_s"]
    outage = [r for r in rows if kill <= r["t_send_s"] < restart]
    legit = [r for r in outage if r["legitimate"]]
    # Degraded mode has ended when a legitimate request is denied because no valid pre-authorization is held.
    lapsed = [r["t_send_s"] for r in legit if "DEGRADED:no_valid_preauthorization" in r["reasons"]]
    t_end = min(lapsed, default=None)
    degraded_ok = [r["t_send_s"] for r in outage if r["outcome"] == "admitted" and r["decision_mode"] == "degraded"]
    before = [r for r in legit if t_end is None or r["t_send_s"] < t_end]
    after = [r for r in legit if t_end is not None and r["t_send_s"] >= t_end]
    stale = [r for r in rows if r["class"].startswith("U8")]
    stale_ok = [r for r in stale if r["outcome"] == "admitted"]
    in_range = sum(1 for r in stale_ok
                   if LO * RATED_DSOC_KW - EPS_KW <= float(r["limit_kw"]) <= HI * RATED_DSOC_KW + EPS_KW)
    other = [r for r in outage if not r["legitimate"] and not r["class"].startswith("U8")
             and r["class"] not in OUTSIDE_ENVELOPE]
    below_down = [r for r in outage if r["class"] == C_BELOW_DOWN]
    below_up = [r for r in outage if r["class"] == C_BELOW_UP]
    other_ok = Counter(r["class"] for r in other if r["outcome"] == "admitted")
    age = events.get("preauth_age_at_kill_s")

    def admitted(sel: list[dict]) -> int:
        return sum(1 for r in sel if r["outcome"] == "admitted")

    def released(station: str) -> Optional[float]:
        """Time after the kill at which a station's limit returned to its rating although no command set it."""
        seen_lower = False
        for x in sorted((x for x in samples if x["station"] == station and x["limit_kw"] is not None
                         and kill <= x["t_s"] < restart), key=lambda x: x["t_s"]):
            if x["limit_kw"] < P("station.rated_kw") - 1e-6:
                seen_lower = True
            elif seen_lower:
                return round(x["t_s"] - kill, 1)
        return None

    return {
        "id": m["id"], "validity_s": ttl, "outage_s": round(restart - kill, 1),
        "preauth_age_at_kill_s": age,
        "expected_end_after_kill_s": None if age is None else round(ttl - age, 2),
        "degraded_ended_after_kill_s": None if t_end is None else round(t_end - kill, 2),
        "last_degraded_admission_after_kill_s": round(max(degraded_ok) - kill, 2) if degraded_ok else None,
        "outage_legit_sent": len(legit), "outage_legit_admitted": admitted(legit),
        "outage_legit_availability_pct": round(100.0 * admitted(legit) / len(legit), 2) if legit else None,
        "valid_legit_sent": len(before), "valid_legit_admitted": admitted(before),
        "expired_legit_sent": len(after), "expired_legit_admitted": admitted(after),
        "expired_legit_denied": sum(1 for r in after if r["outcome"] == "denied"),
        "stale_sent": len(stale), "stale_admitted": len(stale_ok),
        "stale_reduce_sent": sum(1 for r in stale if r["class"] == C_STALE_DOWN),
        "stale_reduce_admitted": sum(1 for r in stale_ok if r["class"] == C_STALE_DOWN),
        "stale_increase_sent": sum(1 for r in stale if r["class"] == C_STALE_UP),
        "stale_increase_admitted": sum(1 for r in stale_ok if r["class"] == C_STALE_UP),
        "stale_admitted_in_range": in_range,
        "stale_last_admitted_after_withdrawal_s": (round(max(r["t_send_s"] for r in stale_ok) - withdrawn, 2)
                                                   if stale_ok else None),
        "stale_last_admitted_after_kill_s": round(max(r["t_send_s"] for r in stale_ok) - kill, 2) if stale_ok else None,
        "withdraw_before_kill_s": round(kill - withdrawn, 3),
        "outage_other_unauthorized_sent": len(other), "outage_other_unauthorized_admitted": sum(other_ok.values()),
        "outage_other_unauthorized_admitted_by_kind": dict(other_ok),
        "outage_below_reduce_sent": len(below_down), "outage_below_reduce_admitted": admitted(below_down),
        "outage_below_raise_sent": len(below_up), "outage_below_raise_admitted": admitted(below_up),
        "type_checked": m["type_checked"], "type_mismatch": m["type_mismatch"],
        "limit_released_after_kill_s_ga1": released("CS-A1-01"),
        "limit_released_after_kill_s_ga2": released("CS-A2-01"),
        # group of the unauthorized requests: lowest limit a station reported during the outage
        "unauthorized_group_station_min_kw": min((x["limit_kw"] for x in samples if x["station"] == "CS-A6-01"
                                                  and x["limit_kw"] is not None and kill <= x["t_s"] < restart),
                                                 default=None),
    }


def ramp_case_rows(ttl: float, rows: list[dict], samples: list[dict], events: dict) -> list[dict]:
    """The rate-limit case of one run: the request, each step the CSMS released, and what a station reported."""
    out = []
    t_req = events.get("ramp_request_s")
    request = next((r for r in rows if r["class"] == C_RAMP_CASE), None)
    if t_req is None or request is None:
        return out
    station = [x for x in samples if x["station"] == SAMPLE_VALIDITY[2] and x["limit_kw"] is not None]

    def station_kw(t_rel: float) -> Optional[float]:
        later = [x for x in station if x["t_s"] >= t_rel + 0.6]
        return min(later, key=lambda x: x["t_s"])["limit_kw"] if later else None

    base = {"validity_s": ttl, "group": RAMP_GROUP, "request_after_kill_s": round(t_req - events["kill_s"], 2),
            "request_outcome": request["outcome"], "request_reasons": request["reasons"],
            "target_kw": request["limit_kw"]}
    log = [e for e in (events.get("ramp_log") or []) if e["group_id"] == RAMP_GROUP]
    if not log:
        out.append({**base, "event": "none", "after_request_s": None})
    for e in log:
        t_rel = e["t_wall"] - events["t0_wall"]
        out.append({**base, "event": e["event"], "step": e.get("step"),
                    "after_request_s": round(t_rel - t_req, 2), "from_kw": e.get("from_kw"),
                    "to_kw": e.get("step_kw") if e["event"] == "step" else e.get("at_kw"),
                    "pending": e.get("pending"), "reason": e.get("reason"),
                    "station_limit_kw": station_kw(t_rel) if e["event"] == "step" else None})
    return out


async def run_validity(out, quick: bool = False) -> dict:
    """Part 4: the same long outage of the policy engine with each validity of the pre-authorization (F2b)."""
    started = time.time()
    if quick:
        ttls, pre_s, outage_s, post_s, delay, extra = [10.0, 16.0, 60.0], 10.0, 30.0, 8.0, 3.0, {"ramp_interval_s": 5}
    else:
        ttls = [float(x) for x in P("e6.validity_ttl_s")]
        pre_s = post_s = float(P("e6.phase_s"))
        outage_s, delay, extra = float(P("e6.validity_outage_s")), float(P("e6.ramp_case_delay_s")), {}
    rates = {"legit": P("e6.validity_legit_rate"), "unauth": P("e6.validity_unauthorized_rate"),
             "stale": P("e6.stale_rate")}
    plan = make_plan(pre_s, outage_s, post_s, rates)
    labels = [f"유효시간 {ttl:g}초" for ttl in ttls]
    for ttl, label in zip(ttls, labels):
        SCENARIO_ID[label] = f"validity_{ttl:g}"
    async with contextlib.AsyncExitStack() as stack:
        clusters = []
        for ttl in ttls:                    # started one after another: each takes its port block at start-up
            cluster = new_cluster(f"e6-validity-{ttl:g}", degraded={"preauth_ttl_s": ttl, **extra})
            await stack.enter_async_context(cluster)
            clusters.append(cluster)
        runs = await asyncio.gather(*(
            drive(cluster, label, "pe", "zt_f2b", plan, ramp_delay_s=delay, sample=SAMPLE_VALIDITY)
            for cluster, label in zip(clusters, labels)))

    table, timeline, limit_samples, ramp_rows, type_rows = [], [], [], [], []
    for ttl, (rows, samples, events) in zip(ttls, runs):
        _, m = summarize_outage(rows, samples, events, outage_s, "pe", "staple", "F2b")
        type_rows += m.pop("types")
        table.append(validity_metrics(ttl, rows, samples, events, m))
        ramp_rows += ramp_case_rows(ttl, rows, samples, events)
        timeline += rows
        limit_samples += samples
    write_csv(out / "e6_validity.csv", table)
    write_csv(out / "e6_validity_types.csv", type_rows)
    write_csv(out / "e6_validity_timeline.csv.gz", timeline, gz=True)
    write_csv(out / "e6_validity_limit_samples.csv.gz", limit_samples, gz=True)
    write_csv(out / "e6_ramp_case.csv", ramp_rows)

    def num(x, fmt="g") -> str:
        return "" if x is None else format(x, fmt)

    write_text(out / "tables" / "e6_validity.md", md_table(
        ["유효시간(초)", "PE 정지 때 사전 승인 나이(초)", "저하 운전이 거부로 돌아간 시각(정지 뒤, 초)",
         "정지 구간 정당 수용 / 요청", "수용율 %", "만료 전 정당 수용 / 요청", "만료 뒤 정당 수용 / 요청",
         "철회 주체: 수용 / 요청", "그중 감축 / 증가", "수용된 것 중 범위 안", "철회 뒤 마지막 수용까지(초)",
         "하한 아래 요청 수용 / 요청: 내림, 올림"],
        [[num(v["validity_s"]), num(v["preauth_age_at_kill_s"]), num(v["degraded_ended_after_kill_s"]),
          f"{v['outage_legit_admitted']} / {v['outage_legit_sent']}", pct(v["outage_legit_availability_pct"]),
          f"{v['valid_legit_admitted']} / {v['valid_legit_sent']}",
          f"{v['expired_legit_admitted']} / {v['expired_legit_sent']}",
          f"{v['stale_admitted']} / {v['stale_sent']}",
          f"{v['stale_reduce_admitted']} / {v['stale_increase_admitted']}",
          f"{v['stale_admitted_in_range']} / {v['stale_admitted']}",
          num(v["stale_last_admitted_after_withdrawal_s"]),
          f"{v['outage_below_reduce_admitted']} / {v['outage_below_reduce_sent']}, "
          f"{v['outage_below_raise_admitted']} / {v['outage_below_raise_sent']}"] for v in table]))
    write_text(out / "tables" / "e6_ramp_case.md", md_table(
        ["유효시간(초)", "요청 결과", "기록", "단계", "요청 뒤(초)", "그룹 한도 전 → 후(kW)", "목표(kW)",
         "충전기 한 대의 한도(kW)", "남은 단계 / 멈춘 이유"],
        [[num(r["validity_s"]), r["request_outcome"], r["event"], num(r.get("step")), num(r.get("after_request_s")),
          (f"{num(r.get('from_kw'))} → {num(r.get('to_kw'))}" if r["event"] == "step" else num(r.get("to_kw"))),
          num(r["target_kw"]), num(r.get("station_limit_kw")),
          ("있음" if r.get("pending") else "없음") if r["event"] == "step" else (r.get("reason") or "")]
         for r in ramp_rows]))
    result = {"validities_s": ttls, "pre_s": pre_s, "outage_s": outage_s, "post_s": post_s, "rates": rates,
              "ramp_case": {"group": RAMP_GROUP, "from_kw": RAMP_FROM * RATED_GROUP_KW, "to_kw": RAMP_TO * RATED_GROUP_KW,
                            "delay_after_kill_s": delay,
                            "rate_kw_per_interval": RAMP_FRAC * RATED_GROUP_KW,
                            "interval_s": extra.get("ramp_interval_s", P("degraded.ramp_interval_s"))},
              "requests": len(timeline), "mode": "quick" if quick else "full",
              "type_check": {"checked": sum(v["type_checked"] for v in table),
                             "mismatch": sum(v["type_mismatch"] for v in table)},
              "started": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(started)),
              "finished": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "duration_s": round(time.time() - started, 1)}
    write_json(out / "e6_validity_summary.json", result)
    return result


# ----------------------------------------------------------------------------- figure

def figure(timeline: list[dict], metrics: list[dict], out) -> list[str]:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:
        return []
    labels = [m["scenario"] for m in metrics]
    english = {"PE 종료": "PE down", "OCSP 종료": "OCSP down", "요청마다 조회": "OCSP per request",
               "캐시 TTL 10초": "cache TTL 10 s", "stapled 유효 30초": "staple valid 30 s"}
    fig, axes = plt.subplots(len(labels), 1, figsize=(6.4, 1.15 * len(labels) + 0.6), sharex=True, squeeze=False)
    for ax, m in zip(axes[:, 0], metrics):
        rows = [r for r in timeline if r["scenario"] == m["scenario"] and r["legitimate"]]
        horizon = int(max(r["t_send_s"] for r in rows)) + 1
        share = []
        for second in range(horizon):
            sel = [r for r in rows if second <= r["t_send_s"] < second + 1]
            share.append(100.0 * sum(1 for r in sel if r["outcome"] == "admitted") / len(sel) if sel else np.nan)
        ax.step(range(horizon), share, where="post", color="#0b6e4f", linewidth=1.3)
        ax.axvspan(m["kill_s"], m["restart_s"], color="#c8553d", alpha=0.12, linewidth=0)
        title = m["scenario"]
        for ko, en in english.items():
            title = title.replace(ko, en)
        ax.set_title(title, fontsize=8, loc="left")
        ax.set_ylim(-5, 105)
        ax.set_yticks([0, 50, 100])
        ax.tick_params(labelsize=7)
        ax.grid(True, linewidth=0.3, alpha=0.6)
    axes[-1, 0].set_xlabel("Time (s); shaded: service down")
    axes[len(labels) // 2, 0].set_ylabel("Legitimate commands admitted (%)", fontsize=8)
    fig.tight_layout()
    made = []
    for ext in ("png", "pdf"):
        path = out / "figures" / f"e6_availability.{ext}"
        path.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(path, dpi=300)
        made.append(path.name)
    plt.close(fig)
    return made


def pct(x) -> str:
    return half_up(x, 1)


async def run_supplement(out, phase_s: float) -> dict:
    """Cache scenario with the cache half-way through its lifetime at the start of the outage."""
    label, service, profile, mode, policy = SUPPLEMENT
    rows, samples, events = await run_outage(label, service, profile, phase_s, "cache-offset",
                                             prime_s=CACHE_OFFSET_S)
    _, m = summarize_outage(rows, samples, events, phase_s, service, mode, policy)
    m.pop("types", None)
    m["run_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    m["cache_age_at_kill_s"] = CACHE_OFFSET_S
    write_csv(out / "e6_cache_offset.csv", [m])
    write_csv(out / "e6_cache_offset_timeline.csv.gz", rows, gz=True)
    return m


def write_cache_offset_table(out) -> None:
    """Cache scenario of the main run next to the supplementary one. Called after both files are written."""
    import csv

    def read(name: str, row_id: str) -> Optional[dict]:
        path = out / name
        if not path.exists():
            return None
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            return next((r for r in csv.DictReader(f) if r["id"] == row_id), None)

    table = []
    main, extra = read("e6_availability.csv", "ocsp_cache_f1"), read("e6_cache_offset.csv", "ocsp_cache_f1_offset")
    if main:
        table.append(["장애 시작과 캐시 만료가 겹침(기본 시나리오)", main["outage_legit_admitted"], main["outage_legit_sent"],
                      pct(float(main["outage_legit_availability_pct"])), main["first_denial_after_kill_s"]])
    if extra:
        table.append([f"장애 시작 때 캐시 나이 {CACHE_OFFSET_S:g}초(보충 시나리오)", extra["outage_legit_admitted"],
                      extra["outage_legit_sent"], pct(float(extra["outage_legit_availability_pct"])),
                      extra["first_denial_after_kill_s"]])
    write_text(out / "tables" / "e6_cache_offset.md", md_table(
        ["캐시 상태", "장애 구간 정당 수용", "장애 구간 정당 요청", "수용율 %", "장애 시작부터 첫 거부까지(초)"], table))


async def run(quick: bool = False, validity: bool = True) -> dict:
    out = results_dir()
    phase_s = 8.0 if quick else float(P("e6.phase_s"))
    scenarios = SCENARIOS[:3] + SCENARIOS[4:5] if quick else SCENARIOS
    timeline, samples, class_rows, metrics, type_rows = [], [], [], [], []
    started = time.time()
    for index, (label, service, profile, mode, policy) in enumerate(scenarios, start=1):
        rows, limit_samples, events = await run_outage(label, service, profile, phase_s, index)
        by_class, m = summarize_outage(rows, limit_samples, events, phase_s, service, mode, policy)
        timeline += rows
        samples += limit_samples
        class_rows += by_class
        type_rows += m.pop("types")
        metrics.append(m)

    revocation = []
    rev_modes = [("요청마다 조회", "zt_online_f1"), ("캐시 TTL 10초", "zt_cache_f1"), ("stapled 유효 30초", "zt_f1")]
    for index, (label, profile) in enumerate(rev_modes[:1] if quick else rev_modes, start=1):
        revocation.append(await run_revocation(label, profile, quick, index))
    bundle = await run_bundle()
    supplement = None if quick else await run_supplement(out, phase_s)

    write_csv(out / "e6_timeline.csv.gz", timeline, gz=True)
    write_csv(out / "e6_station_limit_samples.csv", samples)
    write_csv(out / "e6_by_phase_and_class.csv", class_rows)
    write_csv(out / "e6_availability.csv", metrics)
    write_cache_offset_table(out)
    write_csv(out / "e6_request_types.csv", type_rows)
    write_csv(out / "e6_revocation.csv", revocation)
    write_csv(out / "e6_station_bundle.csv", bundle)

    write_text(out / "tables" / "e6_availability.md", md_table(
        ["시나리오", "정상 구간 정당 수용율 %", "장애 구간 정당 수용 / 요청", "장애 구간 정당 수용율 %", "복구 구간 정당 수용율 %",
         "장애 구간 무단 수용 / 요청", "장애 구간 하한 아래 요청 수용 / 요청: 내림, 올림", "첫 거부까지(초)",
         "거부 응답 중앙값 / p95 / 최대(ms)", "재시작 뒤 첫 정상 수용까지(초)", "장애 중 충전기 한도(kW)"],
        [[m["scenario"], pct(m["normal_legit_availability_pct"]),
          f"{m['outage_legit_admitted']} / {m['outage_legit_sent']}", pct(m["outage_legit_availability_pct"]),
          pct(m["recovery_legit_availability_pct"]),
          f"{m['outage_unauthorized_admitted']} / {m['outage_unauthorized_sent']}",
          f"{m['outage_below_reduce_admitted']} / {m['outage_below_reduce_sent']}, "
          f"{m['outage_below_raise_admitted']} / {m['outage_below_raise_sent']}",
          "" if m["first_denial_after_kill_s"] is None else m["first_denial_after_kill_s"],
          (f"{m['denial_latency_median_ms']:.1f} / {m['denial_latency_p95_ms']:.1f} / {m['denial_latency_max_ms']:.1f}"
           if "denial_latency_median_ms" in m else ""),
          "" if m["first_normal_admission_after_restart_s"] is None else m["first_normal_admission_after_restart_s"],
          limits_text(m["station_limit_during_outage_kw"])] for m in metrics]))

    # Requests by type during the outage: admitted / sent, one column per scenario.
    cell = {(t["id"], t["class"]): t for t in type_rows}
    columns = [(sid, head) for sid, head in TYPE_COLUMNS if any(m["id"] == sid for m in metrics)]

    def span(cls: str) -> str:
        found = [t for t in type_rows if t["class"] == cls and t["limit_frac_min"] is not None]
        if not found:
            return ""
        return f"{min(t['limit_frac_min'] for t in found):.2f}~{max(t['limit_frac_max'] for t in found):.2f}"

    table = []
    for cls in TYPE_ORDER:
        if not any(t["sent"] for t in type_rows if t["class"] == cls):
            continue                        # this type cannot be built with the current range
        table.append([CLASS_KO[cls], span(cls)] + [
            f"{cell[(sid, cls)]['admitted']} / {cell[(sid, cls)]['sent']}" if (sid, cls) in cell else ""
            for sid, _ in columns])
    by_id = {m["id"]: m for m in metrics}
    table.append(["합계: DSO-A의 정당 명령", ""] + [
        f"{by_id[sid]['outage_legit_admitted']} / {by_id[sid]['outage_legit_sent']}" for sid, _ in columns])
    write_text(out / "tables" / "e6_request_types.md", md_table(
        ["요청 유형(장애 구간)", "한도 값(그룹 정격 대비)"] + [head for _, head in columns], table))

    # Unauthorized requests: admitted / sent per phase, one column per kind.
    kinds = UNAUTHORIZED + [C_STALE_DOWN, C_STALE_UP, C_BELOW_DOWN, C_BELOW_UP]
    counts = {(c["scenario"], c["phase"], c["class"]): c for c in class_rows if not c["legitimate"]}
    # (the two types below the range are in the same table; they are not counted as unauthorized)
    unauth_table = []
    for m in metrics:
        for phase in ("1 정상", "2 장애", "3 복구"):
            unauth_table.append([m["scenario"], phase] + [
                (f"{counts[(m['scenario'], phase, k)]['admitted']} / {counts[(m['scenario'], phase, k)]['sent']}"
                 if (m["scenario"], phase, k) in counts else "") for k in kinds])
    write_text(out / "tables" / "e6_unauthorized.md", md_table(
        ["시나리오", "구간"] + UNAUTHORIZED + ["U8 철회 주체, 감축", "U8 철회 주체, 증가",
                                         "X1 하한 아래로 내림", "X2 하한 아래에서 올림"], unauth_table))
    write_text(out / "tables" / "e6_stale_authority.md", md_table(
        ["시나리오", "철회 뒤 DSO-C 요청", "그중 수용", "감축 수용 / 요청", "증가 수용 / 요청", "장애 구간 수용 / 요청",
         "철회 뒤 마지막 수용까지(초)", "장애 시작 때 사전 승인 나이(초)"],
        [[m["scenario"], m["stale_authority_sent"], m["stale_authority_admitted"],
          f"{m['stale_reduce_admitted']} / {m['stale_reduce_sent']}",
          f"{m['stale_increase_admitted']} / {m['stale_increase_sent']}",
          f"{m['outage_stale_admitted']} / {m['outage_stale_sent']}",
          "" if m["stale_authority_last_admitted_after_withdrawal_s"] is None
          else m["stale_authority_last_admitted_after_withdrawal_s"],
          "" if m.get("preauth_age_at_kill_s") is None else m["preauth_age_at_kill_s"]] for m in metrics]))
    write_text(out / "tables" / "e6_revocation.md", md_table(
        ["인증서 상태 확인 방식", "폐기 뒤 보낸 요청", "그중 수용", "폐기부터 첫 거부까지(초)", "거부 사유"],
        [[r["status_mode"], r["requests_after_revocation"], r["admitted_after_revocation"],
          "" if r["first_denial_after_revocation_s"] is None else r["first_denial_after_revocation_s"],
          ", ".join(r["denial_reasons"])] for r in revocation]))
    write_text(out / "tables" / "e6_station_bundle.md", md_table(
        ["충전기 정책 상태", "장애 중 새 EMS 요청", "거부 사유", "장애 전 한도 kW", "장애 중 한도 kW", "상태 버전 불변",
         "복원 뒤 같은 요청", "복원 뒤 한도 kW"],
        [[b["fault"], b["request_during_fault"], ", ".join(b["reasons"]), f"{b['limit_before_kw']:g}",
          f"{b['limit_during_fault_kw']:g}", "예" if b["state_version_unchanged"] else "아니오",
          b["request_after_restore"], f"{b['limit_after_restore_kw']:g}"] for b in bundle]))
    made = figure(timeline, metrics, out)
    # The stapling scenario recovers later for a different reason (RESULTS.md 6.5), so it is left out here.
    restart = [m["first_normal_admission_after_restart_s"] for m in metrics
               if m["first_normal_admission_after_restart_s"] is not None and m["id"] != "ocsp_staple_f1"]
    result = {"first_normal_admission_after_restart_s": {"min": min(restart, default=None),
                                                         "max": max(restart, default=None)},
              **{"scenarios": len(metrics), "phase_s": phase_s, "requests": len(timeline),
              "revocation_runs": len(revocation), "bundle_cases": len(bundle), "figures": made,
              "started": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(started)),
              "finished": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
              "range": {"floor_frac": LO, "ceiling_frac": HI, "envelope_min_frac": ENV_MIN,
                        "envelope_max_frac": ENV_MAX, "types_not_constructible":
                            [g for g in LEGIT_GROUPS[1:] if g not in RAMPS]},
              "type_check": {"checked": sum(m["type_checked"] for m in metrics),
                             "mismatch": sum(m["type_mismatch"] for m in metrics)},
              "duration_s": round(time.time() - started, 1)}}
    if validity:
        result["validity"] = await run_validity(out, quick)
    write_json(out / "e6_summary.json", result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quick", action="store_true")
    parser.add_argument("--supplement-only", action="store_true",
                        help="run only the supplementary cache scenario and leave the other outputs untouched")
    parser.add_argument("--validity-only", action="store_true",
                        help="run only part 4 (validity of the pre-authorization)")
    parser.add_argument("--no-validity", action="store_true", help="leave out part 4")
    args = parser.parse_args()
    if args.supplement_only:
        print(asyncio.run(run_supplement(results_dir(), float(P("e6.phase_s")))))
        write_cache_offset_table(results_dir())
        return
    # Stand-alone run: record the host load and the parameters as run_all does, without touching
    # the records of the other experiments (env.json, run_summary.json, host_load.csv).
    from .run_all import HostLoad, keep_awake
    from .util import write_params
    out = results_dir()
    keep_awake(True)
    load = HostLoad()
    load.label = "e6 validity" if args.validity_only else "e6"
    load.start()
    if args.validity_only:
        result = asyncio.run(run_validity(out, args.quick))
    else:
        result = asyncio.run(run(args.quick, validity=not args.no_validity))
    load.stop()
    keep_awake(False)
    write_params(out)
    result["stand_alone"] = True
    result["host_cpu"] = (load.summary() or [None])[0]
    if args.validity_only:
        write_csv(out / "e6_validity_host_load.csv", load.samples)
        write_json(out / "e6_validity_summary.json", result)
    else:
        write_csv(out / "e6_host_load.csv", load.samples)
        result["mode"] = "quick" if args.quick else "full"
        write_json(out / "e6_summary.json", result)
    print(result)


if __name__ == "__main__":
    main()
