"""Model with the assumed processing times (sensitivity case; L_* files in results/).

run_overhead and run_burst seed the global numpy and random generators at the start of every run,
so each seed gives the same values whatever else runs.
Every OCSP request carries its arrival, service-start and completion times,
and every session its component times. Recording draws no random numbers.
"""
from __future__ import annotations

import random

import numpy as np
import simpy


class AssumedInputs:
    def __init__(self, cfg: dict, quick: bool = False):
        lb = cfg["legacy_baseline"]
        run = cfg["run"]
        wl = cfg["workload"]
        self.mtls_mean = lb["mtls_processing_s"]["mean"]
        self.mtls_std = lb["mtls_processing_s"]["sd"]
        self.mtls_floor = lb["mtls_processing_s"]["floor"]
        self.pe_mean = lb["pe_processing_s"]["mean"]
        self.ocsp_mean = lb["ocsp_service_s"]["mean"]
        self.ocsp_std = lb["ocsp_service_s"]["sd"]
        self.ocsp_floor = lb["ocsp_service_s"]["floor"]
        self.ocsp_capacity = lb["ocsp_default_capacity"]
        self.cap_grid = list(lb["ocsp_capacity_grid"])
        self.reconnect_min = wl["reconnect_interval_s"]["minimum"]
        self.reconnect_max = wl["reconnect_interval_s"]["maximum"]
        self.initial_spread = wl["first_session_start_s"]["maximum"]
        self.sim_duration = run["quick"]["simulation_duration_s"] if quick else run["simulation_duration_s"]
        # quick mode shortens the horizon to 300 s
        if quick:
            self.sim_duration = 300


def run_overhead(P: AssumedInputs, n_evse, seed, mtls_mean=None, pe_mean=None, ocsp_mean=None, record=False):
    """Distributed-start session model. Returns total delays (s); with record=True
    also an array of (mtls, pe, ocsp_wait, ocsp_service) per session."""
    mtls_mean = P.mtls_mean if mtls_mean is None else mtls_mean
    pe_mean = P.pe_mean if pe_mean is None else pe_mean
    ocsp_mean = P.ocsp_mean if ocsp_mean is None else ocsp_mean
    np.random.seed(seed); random.seed(seed)
    env = simpy.Environment()
    ocsp = simpy.Resource(env, capacity=P.ocsp_capacity)
    over = []
    parts = []

    def session(env, initial_delay):
        yield env.timeout(initial_delay)
        while True:
            mtls = max(P.mtls_floor, np.random.normal(mtls_mean, P.mtls_std))
            yield env.timeout(mtls)
            pe = np.random.exponential(pe_mean)
            yield env.timeout(pe)
            t0 = env.now
            with ocsp.request() as req:
                yield req
                t1 = env.now
                svc = max(P.ocsp_floor, np.random.normal(ocsp_mean, P.ocsp_std))
                yield env.timeout(svc)
            ocsp_total = env.now - t0
            over.append(mtls + pe + ocsp_total)
            if record:
                parts.append((mtls, pe, t1 - t0, env.now - t1))
            yield env.timeout(random.uniform(P.reconnect_min, P.reconnect_max))

    for i in range(n_evse):
        env.process(session(env, random.uniform(0, P.initial_spread)))
    env.run(until=P.sim_duration)
    if record:
        return over, np.asarray(parts, float)
    return over


def run_burst(P: AssumedInputs, n_evse, seed, frac=0.5, cap=None, start_spread_s=0.0, simultaneous=False):
    """Synchronized-start burst. Returns an array with one row per OCSP request:
    (arrival, service start, completion), in seconds, in completion order.

    start_spread_s > 0 delays each start by U(0, start_spread_s).
    simultaneous=True drops the mTLS and PE stages so that all requests reach the
    responder at t = 0 (used only to check the closed-form expression).
    With the defaults neither option draws a random number.
    """
    cap = P.ocsp_capacity if cap is None else cap
    np.random.seed(seed); random.seed(seed)
    env = simpy.Environment()
    ocsp = simpy.Resource(env, capacity=cap)
    rows = []

    def burst_session(env, delay):
        if delay:
            yield env.timeout(delay)
        if not simultaneous:
            mtls = max(P.mtls_floor, np.random.normal(P.mtls_mean, P.mtls_std))
            yield env.timeout(mtls)
            yield env.timeout(np.random.exponential(P.pe_mean))
        t0 = env.now
        with ocsp.request() as req:
            yield req
            t1 = env.now
            yield env.timeout(max(P.ocsp_floor, np.random.normal(P.ocsp_mean, P.ocsp_std)))
        rows.append((t0, t1, env.now))

    n_burst = int(n_evse * frac)
    for i in range(n_burst):
        delay = random.uniform(0.0, start_spread_s) if start_spread_s else 0.0
        env.process(burst_session(env, delay))
    env.run()
    return np.asarray(rows, float)
