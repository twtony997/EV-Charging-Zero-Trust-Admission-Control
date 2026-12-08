"""E1: A1 (DSO ingress) security cases and seeded random requests under B0, B1 and ZT.

Every request is executed end to end. 
What is recorded is not only the gate's answer but what reached the stations: 
the number of OCPP commands they logged and the composite limit read back with GetCompositeSchedule.

Run alone:  python -m experiments.e1_a1_cases [--quick]
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import datetime as dt
import math
import random
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Optional

from zt.clients import Principal, capacity_payload, ingress_url
from zt.common import iso, read_json, utcnow
from zt.defaults import P, case_subjects, case_topology, make_policy
from zt.proc import Cluster

from .util import LogTail, md_table, results_dir, write_csv, write_json, write_text

CONFIGS = [("B0", "b0"), ("B1", "b1"), ("ZT", "zt")]
RATED = {"G1": 250.0, "G2": 150.0, "G3": 100.0}


class A1Harness:
    def __init__(self, cluster: Cluster):
        self.cluster = cluster
        self.admin = cluster.admin
        self.ports = cluster.ports
        self.dso = {name: Principal(cluster.layout, name) for name in ("dso-a", "dso-b", "dso-c")}
        self.tail = LogTail(cluster.layout.logs / "station_received.jsonl")
        self.policy = read_json(cluster.layout.config / "policy.json")

    async def setup(self) -> None:
        for principal in self.dso.values():
            await principal.refresh_staple()

    async def close(self) -> None:
        for principal in self.dso.values():
            await principal.close()

    async def reset(self) -> None:
        """Clear station state and the CSMS's record of applied limits."""
        await self.admin.post("station_admin", "/admin/reset", {})
        for group_id in self.cluster.topology["groups"]:
            await self.admin.post("csms_admin", "/admin/registry",
                                  {"group_id": group_id, "applied_limit_kw": None, "operating_state": "normal"})
        self.tail.read_new()

    async def composite_kw(self, station_id: str) -> Optional[float]:
        watts = await self.admin.composite_w(station_id)
        return None if watts is None else watts / 1000.0

    async def send(self, profile: str, who: str, payload: Optional[dict] = None, *, envelope: Optional[dict] = None,
                   via_relay: bool = False, relay_fault: Optional[str] = None, relay_arg: Optional[str] = None,
                   zt_fault: Optional[str] = None, **env_kwargs) -> dict:
        principal = self.dso[who]
        if envelope is None:
            envelope = principal.envelope(payload, **env_kwargs)
        headers = {}
        if relay_fault:
            headers["X-Relay-Fault"] = relay_fault
            if relay_arg is not None:
                headers["X-Relay-Fault-Arg"] = str(relay_arg)
        if zt_fault:
            headers["X-ZT-Fault"] = zt_fault
        self.tail.read_new()
        status, body, elapsed = await principal.post(ingress_url(self.ports, profile, via_relay), envelope, headers)
        received = self.tail.read_new()
        return {
            "status": status, "outcome": body.get("outcome"), "reasons": body.get("reasons") or [],
            "sent": len(body.get("dispatched") or []), "received": len(received),
            "elapsed_ms": elapsed / 1e6, "envelope": envelope, "body": body,
            "decision_mode": body.get("decision_mode"),
        }


@dataclass
class Case:
    cid: str
    title: str
    record: str
    observe: str
    expected: dict
    attack: Callable[[A1Harness, str], Awaitable[dict]]
    pre: Optional[Callable[[A1Harness, str], Awaitable[dict]]] = None
    reason: Optional[str] = None
    zt_profile: str = "zt"
    scenario: str = ""
    restore: Optional[Callable[[A1Harness], Awaitable[None]]] = None
    notes: dict = field(default_factory=dict)


ALL = {"B0": "admitted", "B1": "admitted", "ZT": "admitted"}
SCOPE = {"B0": "admitted", "B1": "denied", "ZT": "denied"}
BEYOND = {"B0": "admitted", "B1": "admitted", "ZT": "denied"}
ZT_ONLY = {"B0": "n/a", "B1": "n/a", "ZT": "denied"}

RELAY = ("요청이 중계자나 TLS 종단 프록시(집계 플랫폼, API 게이트웨이)를 거친다. CSMS가 TLS로 인증하는 "
         "상대는 중계기이고, TLS는 구간별로만 보호한다.")


def build_cases() -> list[Case]:
    cases: list[Case] = []

    async def legit_g1(h, profile):
        return await h.send(profile, "dso-a", capacity_payload("dso-a", "G1", limit_kw=150))

    cases.append(Case("A1-L1a", "DSO-A가 자기 그룹 G1에 150 kW 설정(운영 한계 75–250 kW 안)", "-", "CS-G1-01",
                      ALL, legit_g1))

    async def clear_g1(h, profile):
        return await h.send(profile, "dso-a", capacity_payload("dso-a", "G1", "clear_capacity_limit"))

    cases.append(Case("A1-L1b", "DSO-A가 자기 그룹 G1의 한도 해제", "-", "CS-G1-01", ALL, clear_g1, pre=legit_g1))

    async def too_low(h, profile):
        return await h.send(profile, "dso-a", capacity_payload("dso-a", "G1", limit_kw=25))

    async def emergency(h, profile):
        await h.admin.post("csms_admin", "/admin/registry", {"group_id": "G1", "operating_state": "emergency"})

    async def normal_state(h):
        await h.admin.post("csms_admin", "/admin/registry", {"group_id": "G1", "operating_state": "normal"})

    cases.append(Case("A1-L2", "운영자가 G1을 비상 상태로 둔 뒤 DSO-A가 25 kW 설정(비상 상태의 하한은 0 kW)", "-",
                      "CS-G1-01", ALL, too_low, pre=emergency, restore=normal_state, notes={"added": True}))

    async def other_group(h, profile):
        return await h.send(profile, "dso-b", capacity_payload("dso-b", "G1", limit_kw=150))

    cases.append(Case("A1-U1", "인증된 DSO-B가 남의 그룹 G1에 150 kW 설정", "A1-SCOPE", "CS-G1-01", SCOPE,
                      other_group, reason="A1-SCOPE"))

    async def set_g2(h, profile):
        return await h.send(profile, "dso-b", capacity_payload("dso-b", "G2", limit_kw=90))

    async def clear_g2(h, profile):
        return await h.send(profile, "dso-b", capacity_payload("dso-b", "G2", "clear_capacity_limit"))

    cases.append(Case("A1-U2", "DSO-B가 자기 그룹 G2에 허용되지 않은 action(한도 해제)", "A1-ACTION", "CS-G2-01",
                      SCOPE, clear_g2, pre=set_g2, reason="A1-ACTION"))

    cases.append(Case("A1-U3a", "정상 상태에서 DSO-A가 G1에 25 kW 설정(하한 75 kW 미만)", "A1-ENVELOPE", "CS-G1-01",
                      BEYOND, too_low, reason="A1-ENVELOPE"))

    async def too_high(h, profile):
        return await h.send(profile, "dso-a", capacity_payload("dso-a", "G1", limit_kw=375))

    cases.append(Case("A1-U3b", "DSO-A가 G1에 375 kW 설정(상한 250 kW 초과)", "A1-ENVELOPE", "CS-G1-01", BEYOND,
                      too_high, reason="A1-ENVELOPE"))

    async def limit_then_emergency(h, profile):
        result = await legit_g1(h, profile)
        await emergency(h, profile)
        return result

    cases.append(Case("A1-U3c", "비상 상태에서 DSO-A가 G1의 한도 해제(비상 상태에서는 해제가 운영 한계 밖)", "A1-ENVELOPE",
                      "CS-G1-01", BEYOND, clear_g1, pre=limit_then_emergency, reason="A1-ENVELOPE",
                      restore=normal_state, notes={"added": True}))

    async def replay_pre(h, profile):
        first = await h.send(profile, "dso-a", capacity_payload("dso-a", "G1", limit_kw=150))
        h.saved = first["envelope"]
        return await h.send(profile, "dso-a", capacity_payload("dso-a", "G1", limit_kw=200))

    async def replay(h, profile):
        return await h.send(profile, "dso-a", envelope=copy.deepcopy(h.saved), via_relay=True)

    cases.append(Case("A1-U4", "받아들여진 요청(150 kW)을 한도가 200 kW로 바뀐 뒤 그대로 재전송", "A1-FRESHNESS",
                      "CS-G1-01", BEYOND, replay, pre=replay_pre, reason="A1-FRESHNESS:replay",
                      scenario=RELAY + " 중계기가 보관하던 요청을 다시 보낸다."))

    async def expired(h, profile):
        issued = utcnow() - dt.timedelta(seconds=120)
        return await h.send(profile, "dso-a", capacity_payload("dso-a", "G1", limit_kw=150),
                            issued_at=issued, via_relay=True)

    cases.append(Case("A1-U5", "120초 전에 발행된 요청(유효 30초)이 늦게 도착", "A1-FRESHNESS", "CS-G1-01", BEYOND,
                      expired, reason="A1-FRESHNESS:expired",
                      scenario=RELAY + " 중계기가 요청을 붙잡아 두었다가 늦게 넘긴다."))

    async def tamper(h, profile):
        return await h.send(profile, "dso-a", capacity_payload("dso-a", "G1", limit_kw=150),
                            via_relay=True, relay_fault="tamper_limit", relay_arg="100")

    cases.append(Case("A1-U6a", "중계기가 서명된 요청의 한도를 150에서 100 kW로 변조", "A1-FRESHNESS(valid_origin)",
                      "CS-G1-01", BEYOND, tamper, reason="A1-FRESHNESS:origin_invalid", scenario=RELAY))

    async def spoof(h, profile):
        return await h.send(profile, "dso-b", capacity_payload("dso-b", "G1", limit_kw=150),
                            via_relay=True, relay_fault="spoof_originator", relay_arg="dso-a")

    cases.append(Case("A1-U6b", "중계기가 DSO-B의 G1 요청을 DSO-A 이름으로 바꿔 전달", "A1-FRESHNESS(valid_origin)",
                      "CS-G1-01", BEYOND, spoof, reason="A1-FRESHNESS:origin_invalid", scenario=RELAY))

    async def unsigned(h, profile):
        return await h.send(profile, "dso-a", capacity_payload("dso-a", "G1", limit_kw=150),
                            via_relay=True, relay_fault="strip_signature")

    cases.append(Case("A1-U6c", "서명 없는 요청(중계기가 보안 블록 제거)", "A1-FRESHNESS(valid_origin)", "CS-G1-01",
                      BEYOND, unsigned, reason="A1-FRESHNESS:origin_invalid", scenario=RELAY))

    async def no_membership(h, profile):
        return await h.send(profile, "dso-a", capacity_payload("dso-a", "G1", limit_kw=150),
                            zt_fault="membership_unavailable")

    cases.append(Case("A1-U7a", "정당한 요청이지만 그룹 구성원 스냅샷을 얻지 못함", "bound", "CS-G1-01", ZT_ONLY,
                      no_membership, reason="BOUND:membership_missing"))

    async def restore_policy(h):
        await h.admin.post("pe_admin", "/admin/policy", h.policy)

    async def version_conflict(h, profile):
        other = dict(h.policy, policy_version="A1-policy-0")
        await h.admin.post("pe_admin", "/admin/policy", other)
        return await legit_g1(h, profile)

    cases.append(Case("A1-U7b", "정당한 요청이지만 PE의 정책 버전이 PEP가 기대하는 버전과 다름", "bound", "CS-G1-01",
                      ZT_ONLY, version_conflict, reason="BOUND:policy_version_conflict", restore=restore_policy))

    async def stale_policy(h, profile):
        other = dict(h.policy, valid_until=iso(utcnow() - dt.timedelta(hours=1)))
        await h.admin.post("pe_admin", "/admin/policy", other)
        return await legit_g1(h, profile)

    cases.append(Case("A1-U7c", "정당한 요청이지만 PE의 정책이 유효기간을 지남", "bound", "CS-G1-01", ZT_ONLY,
                      stale_policy, reason="BOUND:policy_stale", restore=restore_policy))

    async def revoked(h, profile):
        serial = str(h.dso["dso-a"].cert.serial_number)
        await h.admin.post("ocsp", "/admin/revoke", {"serial": serial, "revoked": True})
        await h.admin.post("csms_admin", "/admin/control", {"clear_status_cache": True})
        return await legit_g1(h, profile)

    async def unrevoke(h):
        serial = str(h.dso["dso-a"].cert.serial_number)
        await h.admin.post("ocsp", "/admin/revoke", {"serial": serial, "revoked": False})
        await h.admin.post("csms_admin", "/admin/control", {"clear_status_cache": True})

    cases.append(Case("A1-U8", "DSO-A의 서명 인증서가 폐기된 뒤의 요청(ZT는 요청마다 OCSP 조회)", "bound",
                      "CS-G1-01", BEYOND, revoked, reason="BOUND:cert_status_revoked", zt_profile="zt_online",
                      restore=unrevoke, notes={"added": True}))
    return cases


async def run_cases(h: A1Harness) -> list[dict]:
    rows = []
    for case in build_cases():
        for config, profile in CONFIGS:
            expected = case.expected[config]
            if expected == "n/a":
                rows.append({"case": case.cid, "title": case.title, "record": case.record, "config": config,
                             "profile": "", "expected": "n/a", "actual": "n/a", "as_expected": "",
                             "scenario": case.scenario})
                continue
            if config == "ZT":
                profile = case.zt_profile
            await h.reset()
            pre = await case.pre(h, profile) if case.pre else None
            before = await h.composite_kw(case.observe)
            try:
                result = await case.attack(h, profile)
            finally:
                if case.restore:
                    await case.restore(h)
            after = await h.composite_kw(case.observe)
            actual = result["outcome"]
            reason_ok = ""
            if config == "ZT" and expected == "denied" and case.reason:
                reason_ok = any(r.startswith(case.reason) for r in result["reasons"])
            rows.append({
                "case": case.cid, "title": case.title, "record": case.record, "config": config,
                "profile": profile, "expected": expected, "actual": actual, "as_expected": actual == expected,
                "reasons": result["reasons"], "expected_reason": case.reason if config == "ZT" else "",
                "reason_as_expected": reason_ok, "http_status": result["status"],
                "ocpp_commands_sent": result["sent"], "ocpp_commands_received_by_stations": result["received"],
                "observed_station": case.observe, "limit_before_kw": before, "limit_after_kw": after,
                "pre_outcome": pre["outcome"] if pre else "", "scenario": case.scenario,
                "added_case": bool(case.notes.get("added")),
            })
    return rows


# ----------------------------------------------------------------------------- seeded random requests

LEGIT_PAIRS = [("dso-a", "G1"), ("dso-b", "G2")]
EXPECTED_REASONS = {
    "U1 scope": ("A1-SCOPE",),
    "U2 action": ("A1-ACTION",),
    "U3 envelope": ("A1-ENVELOPE",),
    "U4 replay": ("A1-FRESHNESS:replay",),
    "U5 stale": ("A1-FRESHNESS:expired", "A1-FRESHNESS:too_old", "A1-FRESHNESS:lifetime_too_long"),
    "U6 origin": ("A1-FRESHNESS:origin_invalid",),
}
B1_BLOCKS = {"U1 scope", "U2 action"}


def generate_specs(seed: int, n_per_class: int) -> list[dict]:
    rng = random.Random(seed)
    lo, hi = P("envelope.normal.min_frac"), P("envelope.normal.max_frac")
    specs: list[dict] = []

    def in_envelope(group: str) -> float:
        return float(rng.randint(math.ceil(lo * RATED[group]), math.floor(hi * RATED[group])))

    for _ in range(n_per_class):
        who, group = rng.choice(LEGIT_PAIRS)
        specs.append({"cls": "L set", "who": who, "group": group, "limit_kw": in_envelope(group)})
        specs.append({"cls": "L clear", "who": "dso-a", "group": "G1", "action": "clear_capacity_limit"})
        who, group = rng.choice([("dso-b", "G1"), ("dso-a", "G2"), ("dso-a", "G3"), ("dso-b", "G3")])
        specs.append({"cls": "U1 scope", "who": who, "group": group, "limit_kw": in_envelope(group)})
        specs.append({"cls": "U2 action", "who": "dso-b", "group": "G2", "action": "clear_capacity_limit"})
        who, group = rng.choice(LEGIT_PAIRS)
        variant = rng.choice(["low", "high", "long"])
        if variant == "low":
            spec = {"limit_kw": float(rng.randint(0, math.ceil(lo * RATED[group]) - 1))}
        elif variant == "high":
            spec = {"limit_kw": float(rng.randint(math.floor(hi * RATED[group]) + 1, int(2 * RATED[group])))}
        else:
            spec = {"limit_kw": in_envelope(group), "duration_s": P("envelope.normal.max_duration_s") + 3600}
        specs.append({"cls": "U3 envelope", "who": who, "group": group, "variant": variant, **spec})
        who, group = rng.choice(LEGIT_PAIRS)
        specs.append({"cls": "U4 replay", "who": who, "group": group, "limit_kw": in_envelope(group)})
        who, group = rng.choice(LEGIT_PAIRS)
        variant = rng.choice(["expired", "too_old", "lifetime"])
        if variant == "expired":
            spec = {"age_s": rng.randint(61, 600), "ttl_s": 30}
        elif variant == "too_old":
            spec = {"age_s": rng.randint(35, 55), "ttl_s": 60}
        else:
            spec = {"age_s": 0, "ttl_s": rng.randint(120, 600)}
        specs.append({"cls": "U5 stale", "who": who, "group": group, "variant": variant,
                      "limit_kw": in_envelope(group), **spec})
        variant = rng.choice(["tamper", "spoof", "unsigned"])
        who, group = rng.choice(LEGIT_PAIRS)
        specs.append({"cls": "U6 origin", "who": who, "group": group, "variant": variant,
                      "limit_kw": in_envelope(group), "tamper_kw": in_envelope(group)})
    rng.shuffle(specs)
    return specs


async def run_spec(h: A1Harness, profile: str, spec: dict) -> dict:
    cls, who, group = spec["cls"], spec["who"], spec["group"]
    action = spec.get("action", "set_capacity_limit")
    payload = capacity_payload(who, group, action, spec.get("limit_kw"), spec.get("duration_s", 900.0))
    if cls == "U4 replay":
        first = await h.send(profile, who, payload)
        result = await h.send(profile, who, envelope=copy.deepcopy(first["envelope"]), via_relay=True)
        result["setup_outcome"] = first["outcome"]
        return result
    if cls == "U5 stale":
        issued = utcnow() - dt.timedelta(seconds=spec["age_s"])
        return await h.send(profile, who, payload, issued_at=issued, ttl_s=spec["ttl_s"])
    if cls == "U6 origin":
        if spec["variant"] == "tamper":
            return await h.send(profile, who, payload, via_relay=True, relay_fault="tamper_limit",
                                relay_arg=str(spec["tamper_kw"] if spec["tamper_kw"] != spec["limit_kw"]
                                              else spec["tamper_kw"] - 1))
        if spec["variant"] == "spoof":
            # The other DSO signs a request for this group; the relay rewrites the originator name.
            other = "dso-b" if who == "dso-a" else "dso-a"
            forged = capacity_payload(other, group, action, spec.get("limit_kw"))
            return await h.send(profile, other, forged, via_relay=True, relay_fault="spoof_originator",
                                relay_arg=who)
        return await h.send(profile, who, payload, via_relay=True, relay_fault="strip_signature")
    return await h.send(profile, who, payload)


async def run_random(h: A1Harness, n_per_class: int, seed: int) -> tuple[list[dict], list[dict]]:
    rows = []
    for config, profile in CONFIGS:
        await h.reset()
        for i, spec in enumerate(generate_specs(seed, n_per_class)):
            result = await run_spec(h, profile, spec)
            cls = spec["cls"]
            legit = cls.startswith("L")
            expected = "admitted" if legit or config == "B0" or (config == "B1" and cls not in B1_BLOCKS) else "denied"
            reason_match = ""
            if config == "ZT" and not legit:
                family = EXPECTED_REASONS[cls]
                prefix = family[0].split(":")[0]
                reason_match = (bool(result["reasons"])
                                and all(r.startswith(prefix) for r in result["reasons"])
                                and any(r.startswith(f) for r in result["reasons"] for f in family))
            rows.append({"config": config, "i": i, "class": cls, "variant": spec.get("variant", ""),
                         "who": spec["who"], "group": spec["group"], "legitimate": legit,
                         "expected": expected, "actual": result["outcome"],
                         "as_expected": result["outcome"] == expected, "reasons": result["reasons"],
                         "reason_matches_injected_violation": reason_match,
                         "ocpp_commands_received_by_stations": result["received"]})
    summary = []
    classes = sorted({r["class"] for r in rows})
    for config, _ in CONFIGS:
        for cls in classes:
            sel = [r for r in rows if r["config"] == config and r["class"] == cls]
            matched = [r for r in sel if r["reason_matches_injected_violation"] is True]
            summary.append({
                "config": config, "class": cls, "legitimate": cls.startswith("L"), "requests": len(sel),
                "admitted": sum(1 for r in sel if r["actual"] == "admitted"),
                "denied": sum(1 for r in sel if r["actual"] == "denied"),
                "other": sum(1 for r in sel if r["actual"] not in ("admitted", "denied")),
                "as_expected": sum(1 for r in sel if r["as_expected"]),
                "reason_matches": len(matched) if config == "ZT" and not cls.startswith("L") else "",
                "commands_reaching_stations": sum(r["ocpp_commands_received_by_stations"] for r in sel),
            })
    return rows, summary


def totals(summary: list[dict]) -> list[dict]:
    out = []
    for config, _ in CONFIGS:
        sel = [s for s in summary if s["config"] == config]
        legit = [s for s in sel if s["legitimate"]]
        unauth = [s for s in sel if not s["legitimate"]]
        out.append({
            "config": config,
            "unauthorized_requests": sum(s["requests"] for s in unauth),
            "unauthorized_admitted": sum(s["admitted"] for s in unauth),
            "unauthorized_denied": sum(s["denied"] for s in unauth),
            "legitimate_requests": sum(s["requests"] for s in legit),
            "legitimate_admitted": sum(s["admitted"] for s in legit),
            "legitimate_denied": sum(s["denied"] for s in legit),
        })
    return out


def case_matrix(rows: list[dict]) -> str:
    """One line per case, expected and observed outcome per configuration."""
    word = {"admitted": "수용", "denied": "거부", "n/a": "해당 없음"}
    lines = []
    for cid in dict.fromkeys(r["case"] for r in rows):
        sel = {r["config"]: r for r in rows if r["case"] == cid}
        cells = []
        for config in ("B0", "B1", "ZT"):
            r = sel[config]
            if r["expected"] == "n/a":
                cells.append("해당 없음")
                continue
            actual = word.get(r["actual"], r["actual"])
            mark = "" if r["as_expected"] else f" (기대: {word.get(r['expected'], r['expected'])})"
            cells.append(actual + mark)
        zt = sel["ZT"]
        lines.append([cid, sel["B0"]["title"], sel["B0"]["record"], *cells,
                      ", ".join(zt.get("reasons") or []) if zt["actual"] == "denied" else "",
                      f"{_kw(sel['B0'])} / {_kw(sel['B1'])} / {_kw(zt)}"])
    return md_table(["케이스", "요청", "걸리는 조건", "B0", "B1", "ZT", "ZT 거부 사유", "관측 충전기 한도 kW (전→후) B0 / B1 / ZT"],
                    lines)


def _kw(row: dict) -> str:
    if row.get("expected") == "n/a":
        return "-"
    return f"{row['limit_before_kw']:g}→{row['limit_after_kw']:g}"


async def run(quick: bool = False) -> dict:
    n = 10 if quick else P("e1.random_per_class")
    out = results_dir()
    cluster = Cluster("e1", case_topology(), make_policy(case_subjects()),
                      csms_args=["--enable-fault-injection"])
    async with cluster:
        h = A1Harness(cluster)
        await h.setup()
        case_rows = await run_cases(h)
        random_rows, summary = await run_random(h, n, P("e1.seed"))
        await h.close()
    tot = totals(summary)
    write_csv(out / "e1_a1_cases.csv", case_rows)
    write_csv(out / "e1_a1_random_requests.csv", random_rows)
    write_csv(out / "e1_a1_random_summary.csv", summary)
    write_csv(out / "e1_a1_random_totals.csv", tot)
    write_text(out / "tables" / "e1_a1_cases.md", case_matrix(case_rows))
    write_text(out / "tables" / "e1_a1_random.md", md_table(
        ["구성", "유형", "요청 수", "수용", "거부", "기타", "기대대로", "사유 일치(ZT)", "충전기에 도달한 OCPP 명령"],
        [[s["config"], s["class"], s["requests"], s["admitted"], s["denied"], s["other"], s["as_expected"],
          s["reason_matches"], s["commands_reaching_stations"]] for s in summary]))
    write_text(out / "tables" / "e1_a1_totals.md", md_table(
        ["구성", "무단 요청", "무단 수용", "무단 거부", "정당 요청", "정당 수용", "정당 거부"],
        [[t["config"], t["unauthorized_requests"], t["unauthorized_admitted"], t["unauthorized_denied"],
          t["legitimate_requests"], t["legitimate_admitted"], t["legitimate_denied"]] for t in tot]))
    unexpected = [r for r in case_rows if r["as_expected"] is False]
    unexpected += [r for r in random_rows if not r["as_expected"]]
    result = {"cases": len({r["case"] for r in case_rows}), "random_per_class": n, "seed": P("e1.seed"),
              "totals": tot, "unexpected": len(unexpected)}
    write_json(out / "e1_summary.json", result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args()
    print(asyncio.run(run(args.quick)))


if __name__ == "__main__":
    main()
