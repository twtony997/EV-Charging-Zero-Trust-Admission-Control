"""Parameters (with their sources), policies, profiles and topologies used by the experiments.

Every tunable value of the prototype is defined once in PARAMS, together with where it comes from. 
The experiment report prints this table (RESULTS.md 6.2).
"""

from __future__ import annotations

import datetime as dt
from typing import Optional

from .common import A1_ACTIONS, A2_ACTIONS, iso, utcnow

S_STANDARD = "OCPP 2.0.1 Part 2"
S_EXAMPLE = "worked example (Table 4 of the article)"
S_CHOICE = "prototype choice"
S_DESIGN = "experiment design"
S_LIBRARY = "library default"
S_FEEDER = "same value as the feeder study"

# name: (value, unit, source, note)
PARAMS: dict[str, tuple] = {
    # --- cryptography and transport
    "crypto.signature": ("ECDSA P-256 with SHA-256", "", S_CHOICE,
                         "certificates, request signatures, grants, policy bundle, OCSP responses"),
    "tls.minimum_version": ("TLS 1.2", "", S_STANDARD,
                            "OCPP 2.0.1 Part 2 A00.FR.313/.416 (TLS 1.2 or above); the stack negotiates TLS 1.3"),
    "ocpp.security_profile": (3, "", S_STANDARD, "TLS with client-side certificates, Part 2 Section 1.3"),
    "ocpp.response_timeout_s": (10, "s", S_CHOICE, "time a CALL waits for its CALLRESULT"),
    "ocpp.schema_validation": ("thread pool", "", S_LIBRARY, "ocpp.messages.ASYNC_VALIDATION = True"),
    "websocket.compression": ("off", "", S_CHOICE, "permessage-deflate disabled in every configuration"),
    # --- request freshness (A1-FRESHNESS, A2-PROVENANCE)
    "request.ttl_s": (30, "s", S_CHOICE, "expires_at - issued_at set by the DSO and EMS clients"),
    "freshness.max_age_s": (30, "s", S_CHOICE, "largest accepted age of a request"),
    "freshness.max_lifetime_s": (60, "s", S_CHOICE, "largest accepted expires_at - issued_at"),
    "freshness.clock_skew_s": (5, "s", S_CHOICE, "tolerance for issued_at ahead of the local clock"),
    # --- A1 grant and operating envelope
    "grant.ttl_s": (10, "s", S_CHOICE, "validity of a grant; translation and transmission must finish within it"),
    "envelope.normal.min_frac": (0.30, "of group rating", S_CHOICE,
                                 "lowest group limit a DSO may set in normal state; also the floor of the "
                                 "pre-approved range of degraded mode"),
    "envelope.normal.max_frac": (1.00, "of group rating", S_CHOICE, "highest group limit a DSO may set"),
    "envelope.normal.max_duration_s": (14400, "s", S_CHOICE,
                                       "longest validity interval of a limit; degraded mode uses the same value"),
    "envelope.emergency.min_frac": (0.0, "of group rating", S_CHOICE,
                                    "floor when the operator declares an emergency; degraded mode uses it for a "
                                    "group that is in the emergency state"),
    "envelope.emergency.max_duration_s": (3600, "s", S_CHOICE, ""),
    # --- failure handling
    "pep.pe_timeout_s": (0.25, "s", S_CHOICE, "the ingress PEP waits this long for the policy engine"),
    "pep.ocsp_timeout_s": (0.25, "s", S_CHOICE, "the PEP waits this long for the OCSP responder"),
    "pep.breaker_s": (1.0, "s", S_CHOICE, "after a failed PE call the PEP fails fast for this long"),
    # Degraded mode (failure policies F2 and F2b). Validity and rate limit take the values of the feeder
    # study. Degraded mode has no limit of its own on the validity interval of a limit: the normal value
    # (envelope.normal.max_duration_s) applies. The floor of the pre-approved range is not a parameter
    # either: it is the floor of the group's operating envelope, envelope.<state>.min_frac, so that
    # degraded mode admits no limit that the policy engine would deny as too low.
    "degraded.preauth_ttl_s": (1800, "s", S_FEEDER,
                               "validity of a pre-authorization (F2 and F2b); E6 also runs 30 s and 300 s"),
    "degraded.preauth_refresh_s": (5, "s", S_CHOICE, "how often the PEP renews pre-authorizations"),
    "degraded.ceiling_frac": (0.80, "of group rating", S_CHOICE,
                              "F2b: upper bound of the pre-approved range. Stands for the limit the operator has "
                              "scheduled for the group; the prototype has no schedule, so it is a constant"),
    "degraded.ramp_frac_per_min": (0.20, "of group rating per interval", S_FEEDER,
                                   "largest change of a group limit per interval in degraded mode. The grid study "
                                   "takes 20 % of the site limit; here the reference is the group rating"),
    "degraded.ramp_interval_s": (60, "s", S_FEEDER, "interval of the rate limit: first step at once, then one per interval"),
    "degraded.grant_ttl_s": (10, "s", S_CHOICE, "validity of a grant built in degraded mode"),
    # --- certificate status
    "ocsp.response_validity_s": (3600, "s", S_CHOICE, "nextUpdate - thisUpdate; 30 s in experiment E6"),
    "ocsp.cache_ttl_s": (10, "s", S_DESIGN, "freshness bound of the PEP-side status cache"),
    "ocsp.e6_staple_validity_s": (30, "s", S_DESIGN, "responder validity used for the stapling runs of E6"),
    "ocsp.staple_refresh_s": (10, "s", S_DESIGN, "clients renew their stapled response this often in E6"),
    # --- emulated plant
    "station.rated_kw": (50, "kW", S_CHOICE, "rating of each station in a DSO group"),
    "site_station.rated_kw": (150, "kW", S_CHOICE, "rating of the stations used for the A2 experiments"),
    "a2.site_limit_kw": (100, "kW", S_EXAMPLE, "site limit of the worked example"),
    "a2.ems_a_kw": (60, "kW", S_EXAMPLE, "EMS-A constraint of the worked example"),
    "a2.ems_b_kw": (150, "kW", S_EXAMPLE, "request of the unauthorized EMS-B in the worked example"),
    "a2.ems_c_kw": (40, "kW", S_DESIGN, "competing constraint of the authorized EMS-C (E4b)"),
    "a2.ems_c_valid_s": (3, "s", S_DESIGN, "validity of the EMS-C constraint, so that it expires during E4b"),
    "a2.replace_kw": (80, "kW", S_DESIGN, "value to which EMS-A replaces its constraint (E4b)"),
    "a2.csms_limit_2_kw": (70, "kW", S_DESIGN, "second CSMS site limit (E4b)"),
    "a2.request_envelope.import_max_kw": (100, "kW", S_CHOICE, "request envelope when stricter admission is selected"),
    # --- experiment sizes
    "e1.random_per_class": (100, "requests", S_DESIGN, "seeded random requests per case class"),
    "e1.seed": (20261126, "", S_DESIGN, "seed of the random request generator"),
    "e3.k_values": ([1, 5, 10, 20, 50, 100], "stations", S_DESIGN, "fan-out sizes"),
    "e5.k_values": ([1, 10, 50], "stations", S_DESIGN, "fan-out sizes of the latency runs"),
    "e5.warmup": (200, "requests", S_DESIGN, "discarded requests per configuration and run"),
    "e5.requests": (2000, "requests", S_DESIGN, "measured requests per configuration and run"),
    "e5.runs": (5, "runs", S_DESIGN, "independent runs, each with freshly started processes"),
    "e6.legit_rate": (20, "requests/s", S_DESIGN, "DSO-A, spread over five groups, one request type per group"),
    "e6.unauthorized_rate": (5, "requests/s", S_DESIGN, "six kinds in turn; they target a sixth group"),
    "e6.stale_rate": (1, "requests/s", S_DESIGN, "DSO-C, whose rights are withdrawn just before the outage"),
    "e6.withdraw_lead_s": (0.3, "s", S_DESIGN, "DSO-C's rights are withdrawn this long before the service is killed"),
    "e6.phase_s": (20, "s", S_DESIGN, "normal, outage and recovery phases"),
    "e6.validity_ttl_s": ([30, 300, 1800], "s", S_DESIGN,
                          "pre-authorization validities compared in E6 part 4"),
    "e6.validity_outage_s": (1860, "s", S_DESIGN,
                             "PE outage of the validity runs: the longest validity plus 60 s, the same for all three"),
    "e6.validity_legit_rate": (5, "requests/s", S_DESIGN, "DSO-A in the validity runs (one per group per second)"),
    "e6.validity_unauthorized_rate": (1, "requests/s", S_DESIGN, "unauthorized requests in the validity runs"),
    "e6.ramp_case_delay_s": (10, "s", S_DESIGN, "the large change of the rate-limit case is requested this long after the kill"),
}


def P(name: str):
    return PARAMS[name][0]


def freshness_policy() -> dict:
    return {"required": True, "max_age_s": P("freshness.max_age_s"),
            "max_lifetime_s": P("freshness.max_lifetime_s"), "clock_skew_s": P("freshness.clock_skew_s")}


# ----------------------------------------------------------------------------- A1 policy

def make_policy(subjects: dict[str, dict[str, list[str]]], version: str = "A1-policy-1",
                valid_s: float = 86400.0, degraded: Optional[dict] = None) -> dict:
    """Versioned A1 policy: who may request which action on which group, within which envelope."""
    envelope = {
        "set_capacity_limit": {
            "normal": {"min_frac": P("envelope.normal.min_frac"), "max_frac": P("envelope.normal.max_frac"),
                       "max_duration_s": P("envelope.normal.max_duration_s"), "direction": "import"},
            "emergency": {"min_frac": P("envelope.emergency.min_frac"), "max_frac": P("envelope.normal.max_frac"),
                          "max_duration_s": P("envelope.emergency.max_duration_s"), "direction": "import"},
        },
        "clear_capacity_limit": {"normal": {"allowed": True}, "emergency": {"allowed": False}},
    }
    return {
        "policy_version": version,
        "valid_until": iso(utcnow() + dt.timedelta(seconds=valid_s)),
        "a1": {
            "subjects": subjects,
            "forwarders": {"gw-1": sorted(subjects)},
            "envelopes": {"default": envelope},
            "freshness": freshness_policy(),
            "grant": {"ttl_s": P("grant.ttl_s")},
            "degraded": {"preauth_ttl_s": P("degraded.preauth_ttl_s"),
                         "ceiling_frac": P("degraded.ceiling_frac"),
                         "ramp_frac_per_min": P("degraded.ramp_frac_per_min"),
                         "ramp_interval_s": P("degraded.ramp_interval_s"),
                         "max_duration_s": P("envelope.normal.max_duration_s"), **(degraded or {})},
        },
    }


def b1_acl_from_policy(policy: dict) -> dict:
    """B1: the same (action, group) allow-list as the policy's scope, and nothing else."""
    subjects = {d: sorted([a, g] for g, actions in groups.items() for a in actions)
                for d, groups in policy["a1"]["subjects"].items()}
    return {"subjects": subjects, "forwarders": sorted(policy["a1"]["forwarders"])}


CSMS_PROFILES = {
    "b0": {"mode": "b0"},
    "b1": {"mode": "b1"},
    "zt": {"mode": "zt", "ocsp": "staple"},
    "zt_online": {"mode": "zt", "ocsp": "online"},
    "zt_cache": {"mode": "zt", "ocsp": "cache", "cache_ttl_s": P("ocsp.cache_ttl_s")},
    "zt_none": {"mode": "zt", "ocsp": "none"},
    "zt_embedded": {"mode": "zt", "ocsp": "staple", "pe": "embedded"},
    "zt_ingress_only": {"mode": "zt", "ocsp": "staple", "dispatch_pep": False},
    "zt_f1": {"mode": "zt", "ocsp": "staple", "failure_policy": "F1"},
    "zt_f2": {"mode": "zt", "ocsp": "staple", "failure_policy": "F2"},
    "zt_f2b": {"mode": "zt", "ocsp": "staple", "failure_policy": "F2b"},
    "zt_f3": {"mode": "zt", "ocsp": "staple", "failure_policy": "F3"},
    "zt_online_f1": {"mode": "zt", "ocsp": "online", "failure_policy": "F1"},
    "zt_online_f2": {"mode": "zt", "ocsp": "online", "failure_policy": "F2"},
    "zt_online_f2b": {"mode": "zt", "ocsp": "online", "failure_policy": "F2b"},
    "zt_online_f3": {"mode": "zt", "ocsp": "online", "failure_policy": "F3"},
    "zt_cache_f1": {"mode": "zt", "ocsp": "cache", "cache_ttl_s": P("ocsp.cache_ttl_s"), "failure_policy": "F1"},
}

EMS_PROFILES = {
    "b0": {"mode": "b0"},
    "b1": {"mode": "b1"},
    "zt": {"mode": "zt", "ocsp": "staple", "bundle": "default"},
    "zt_none": {"mode": "zt", "ocsp": "none", "bundle": "default"},
    "zt_envelope": {"mode": "zt", "ocsp": "staple", "bundle": "envelope"},
}


# ----------------------------------------------------------------------------- A2 operator policy

def make_a2_bundle(sites: dict[str, list[str]], *, selected: bool = False, valid_s: float = 86400.0,
                   version: str = "A2-bundle-1") -> dict:
    """Operator policy provisioned to the stations (signed by the operator key in proc.py).

    Site S1 has two authorized controllers (ems-a, ems-c); control of a constraint may be
    handed from ems-a to ems-c. ems-b is the controller of site S2 only.
    """
    controllers = {
        "S1": {"ems-a": {"actions": list(A2_ACTIONS), "targets": ["*"]},
               "ems-c": {"actions": list(A2_ACTIONS), "targets": ["*"]}},
        "S2": {"ems-b": {"actions": list(A2_ACTIONS), "targets": ["*"]}},
    }
    transfers = {"S1": [["ems-a", "ems-c"]], "S2": []}
    body_sites = {}
    for site_id, stations in sites.items():
        body_sites[site_id] = {
            "stations": list(stations),
            "controllers": controllers.get(site_id, {}),
            "ownership": {"override": [], "transfer_allowed": transfers.get(site_id, [])},
            "request_envelope": {"selected": selected,
                                 "import_max_kw": P("a2.request_envelope.import_max_kw")},
        }
    return {
        "bundle_version": version + ("-envelope" if selected else ""),
        "issued_at": iso(utcnow()),
        "valid_until": iso(utcnow() + dt.timedelta(seconds=valid_s)),
        "sites": body_sites,
        "forwarders": {"fgw-1": ["ems-a", "ems-b", "ems-c"]},
        "freshness": freshness_policy(),
    }


def b1_acl_a2_from_bundle(bundle: dict) -> dict:
    """B1 for the EMS input: the same (action, site, target) allow-list, and nothing else."""
    return {"sites": {sid: {"controllers": s["controllers"]} for sid, s in bundle["sites"].items()},
            "forwarders": sorted(bundle["forwarders"])}


# ----------------------------------------------------------------------------- topologies

def _station(sid: str, rated_kw: float, site: Optional[str] = None, intake: bool = False) -> dict:
    return {"id": sid, "rated_kw": rated_kw, "site": site, "ems_intake": intake}


def case_topology() -> dict:
    """Topology for the security cases (E1, E2, E4) and the A2 latency run."""
    rated, site_rated = P("station.rated_kw"), P("site_station.rated_kw")
    groups = {
        "G1": [f"CS-G1-{i:02d}" for i in range(1, 6)],      # DSO-A's area
        "G2": [f"CS-G2-{i:02d}" for i in range(1, 4)],      # DSO-B's area
        "G3": [f"CS-G3-{i:02d}" for i in range(1, 3)],      # no DSO holds a grant
    }
    sites = {"S1": [f"CS-S1-{i:02d}" for i in range(1, 4)], "S2": ["CS-S2-01"]}
    stations = [_station(sid, rated) for members in groups.values() for sid in members]
    stations += [_station(sid, site_rated, site, True) for site, members in sites.items() for sid in members]
    return {"stations": stations, "groups": groups, "sites": sites}


def case_subjects() -> dict:
    return {"dso-a": {"G1": ["set_capacity_limit", "clear_capacity_limit"]},
            "dso-b": {"G2": ["set_capacity_limit"]}}


def scaled_topology(k_values: list[int]) -> dict:
    """Nested groups GF-<k> of k stations each, plus two stations outside every group."""
    rated = P("station.rated_kw")
    n = max(k_values)
    ids = [f"CS-F-{i:03d}" for i in range(1, n + 1)]
    outside = ["CS-X-001", "CS-X-002"]
    groups = {f"GF-{k}": ids[:k] for k in k_values}
    groups["GX"] = outside
    stations = [_station(sid, rated) for sid in ids + outside]
    return {"stations": stations, "groups": groups, "sites": {}}


def scaled_subjects(k_values: list[int]) -> dict:
    return {"dso-a": {f"GF-{k}": ["set_capacity_limit", "clear_capacity_limit"] for k in k_values},
            "dso-b": {"GX": ["set_capacity_limit"]}}


def availability_topology() -> dict:
    """Topology for E6: seven groups of DSO-A 
    (five carry one request type each, the sixth is the target of the unauthorized requests, the seventh carries the rate-limit case), 
    one of DSO-B, one of DSO-C."""
    rated = P("station.rated_kw")
    groups = {f"GA-{g}": [f"CS-A{g}-{i:02d}" for i in range(1, 6)] for g in range(1, 8)}
    groups["GB-1"] = [f"CS-B1-{i:02d}" for i in range(1, 4)]
    groups["GC-1"] = [f"CS-C1-{i:02d}" for i in range(1, 4)]
    stations = [_station(sid, rated) for members in groups.values() for sid in members]
    return {"stations": stations, "groups": groups, "sites": {}}


def availability_subjects() -> dict:
    subjects = {"dso-a": {f"GA-{g}": ["set_capacity_limit", "clear_capacity_limit"] for g in range(1, 8)},
                "dso-b": {"GB-1": ["set_capacity_limit"]},
                "dso-c": {"GC-1": ["set_capacity_limit", "clear_capacity_limit"]}}
    return subjects


assert set(A1_ACTIONS) == {"set_capacity_limit", "clear_capacity_limit"}
