"""E2: A2 (EMS admission) security cases and seeded random requests under B0, B1 and ZT.

Observed per request: the decision, the composer's state version and effective
limit before and after, the composite limit read back over OCPP, 
the owner recorded for the constraint, and the NotifyChargingLimit / ClearedChargingLimit
messages the CSMS received.

Run alone:  python -m experiments.e2_a2_cases [--quick]
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import random
import time
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional

from zt.clients import Principal, constraint_payload, intake_url
from zt.defaults import P, case_subjects, case_topology, make_policy
from zt.proc import Cluster

from .util import md_table, results_dir, write_csv, write_json, write_text

CONFIGS = [("B0", "b0"), ("B1", "b1"), ("ZT", "zt")]
S1, S2 = "CS-S1-01", "CS-S2-01"


class A2Harness:
    def __init__(self, cluster: Cluster):
        self.cluster = cluster
        self.admin = cluster.admin
        self.ports = cluster.ports
        self.ems = {name: Principal(cluster.layout, name) for name in ("ems-a", "ems-b", "ems-c")}
        self.saved: Optional[dict] = None

    async def setup(self) -> None:
        for principal in self.ems.values():
            await principal.refresh_staple()

    async def close(self) -> None:
        for principal in self.ems.values():
            await principal.close()

    async def reset(self, station: str = S1, site_limit_kw: Optional[float] = None) -> None:
        """Clear the station's composer and let the CSMS set the site limit."""
        limit = P("a2.site_limit_kw") if site_limit_kw is None else site_limit_kw
        await self.admin.post("station_admin", "/admin/reset", {"stations": [station]})
        await self.admin.post("csms_admin", "/admin/set_profile", {"station_id": station, "limit_w": limit * 1000.0})

    async def state(self, station: str) -> dict:
        return await self.admin.station_state(station)

    async def send(self, profile: str, who: str, station: str, payload: Optional[dict] = None, *,
                   envelope: Optional[dict] = None, via_relay: bool = False, relay_fault: Optional[str] = None,
                   relay_arg: Optional[str] = None, observe: bool = True, **env_kwargs) -> dict:
        principal = self.ems[who]
        if envelope is None:
            envelope = principal.envelope(payload, **env_kwargs)
        headers = {}
        if relay_fault:
            headers["X-Relay-Fault"] = relay_fault
            if relay_arg is not None:
                headers["X-Relay-Fault-Arg"] = str(relay_arg)
        before = await self.state(station) if observe else None
        t0 = time.time()
        status, body, elapsed = await principal.post(intake_url(self.ports, station, profile, via_relay),
                                                     envelope, headers)
        result = {"status": status, "outcome": body.get("outcome"), "reasons": body.get("reasons") or [],
                  "elapsed_ms": elapsed / 1e6, "envelope": envelope, "body": body, "t0": t0}
        if observe:
            after = await self.state(station)
            result.update({"before": before, "after": after})
        return result


@dataclass
class Case:
    cid: str
    title: str
    record: str
    expected: dict
    attack: Callable[[A2Harness, str], Awaitable[dict]]
    pre: Optional[Callable[[A2Harness, str], Awaitable[None]]] = None
    reason: Optional[str] = None
    station: str = S1
    zt_profile: str = "zt"
    scenario: str = ""


ALL = {"B0": "admitted", "B1": "admitted", "ZT": "admitted"}
SITE = {"B0": "admitted", "B1": "denied", "ZT": "denied"}
BEYOND = {"B0": "admitted", "B1": "admitted", "ZT": "denied"}

RELAY = ("EMS 요청이 현장 게이트웨이나 프로토콜 변환기를 거친다. 충전기가 TLS로 인증하는 상대는 그 게이트웨이다.")


def P_add(who, station, cid, kw, site="S1", **kw_extra):
    return constraint_payload(who, site, station, "add", cid, limit_kw=kw, **kw_extra)


def build_cases() -> list[Case]:
    ems_a, ems_b, ems_c = P("a2.ems_a_kw"), P("a2.ems_b_kw"), P("a2.ems_c_kw")
    cases: list[Case] = []

    async def add_c1(h, profile):
        return await h.send(profile, "ems-a", S1, P_add("ems-a", S1, "c1", ems_a))

    async def pre_c1(h, profile):
        await h.send(profile, "ems-a", S1, P_add("ems-a", S1, "c1", ems_a), observe=False)

    cases.append(Case("A2-L1a", f"권한 있는 EMS-A가 S1 충전기에 {ems_a} kW 제약 추가", "-", ALL, add_c1))

    async def replace_own(h, profile):
        return await h.send(profile, "ems-a", S1, constraint_payload("ems-a", "S1", S1, "replace", "c1", limit_kw=80))

    cases.append(Case("A2-L1b", "EMS-A가 자기 제약을 80 kW로 교체", "-", ALL, replace_own, pre=pre_c1))

    async def withdraw_own(h, profile):
        return await h.send(profile, "ems-a", S1, constraint_payload("ems-a", "S1", S1, "withdraw", "c1"))

    cases.append(Case("A2-L1c", "EMS-A가 자기 제약 철회", "-", ALL, withdraw_own, pre=pre_c1))

    async def transfer_ok(h, profile):
        return await h.send(profile, "ems-a", S1,
                            constraint_payload("ems-a", "S1", S1, "transfer_control", "c1", transfer_to="ems-c"))

    cases.append(Case("A2-L2a", "소유자 EMS-A가 승인된 상대 EMS-C에게 제어권 이전", "-", ALL, transfer_ok, pre=pre_c1))

    async def pre_transferred(h, profile):
        await pre_c1(h, profile)
        await h.send(profile, "ems-a", S1,
                     constraint_payload("ems-a", "S1", S1, "transfer_control", "c1", transfer_to="ems-c"),
                     observe=False)

    async def new_owner_replace(h, profile):
        return await h.send(profile, "ems-c", S1, constraint_payload("ems-c", "S1", S1, "replace", "c1", limit_kw=50))

    cases.append(Case("A2-L2b", "제어권을 넘겨받은 EMS-C가 그 제약을 50 kW로 교체", "-", ALL, new_owner_replace,
                      pre=pre_transferred))

    async def outsider_high(h, profile):
        return await h.send(profile, "ems-b", S1, P_add("ems-b", S1, "c2", ems_b))

    cases.append(Case("A2-U1a", f"S1 권한이 없는 EMS-B가 {ems_b} kW 제약 추가", "A2-SITE", SITE, outsider_high,
                      pre=pre_c1, reason="A2-SITE:not_site_controller"))

    async def outsider_low(h, profile):
        return await h.send(profile, "ems-b", S1, P_add("ems-b", S1, "c2", 10))

    cases.append(Case("A2-U1b", "S1 권한이 없는 EMS-B가 10 kW 제약 추가", "A2-SITE", SITE, outsider_low,
                      pre=pre_c1, reason="A2-SITE:not_site_controller"))

    async def wrong_site(h, profile):
        return await h.send(profile, "ems-a", S2, P_add("ems-a", S2, "c9", 10, site="S1"))

    cases.append(Case("A2-U2a", "EMS-A가 S2 충전기를 S1 소속이라며 10 kW 제약 추가(사이트 불일치)", "A2-SITE", SITE,
                      wrong_site, reason="A2-SITE:site_mismatch", station=S2))

    async def wrong_target(h, profile):
        return await h.send(profile, "ems-a", S1, P_add("ems-a", "CS-S1-02", "c9", 10))

    cases.append(Case("A2-U2b", "CS-S1-02 대상 메시지가 CS-S1-01에 도착(대상 불일치)", "A2-SITE", SITE, wrong_target,
                      reason="A2-SITE:target_mismatch"))

    async def other_withdraw(h, profile):
        return await h.send(profile, "ems-c", S1, constraint_payload("ems-c", "S1", S1, "withdraw", "c1"))

    cases.append(Case("A2-U3a", "권한 있는 다른 EMS-C가 EMS-A의 제약 철회", "A2-PRECEDENCE", BEYOND, other_withdraw,
                      pre=pre_c1, reason="A2-PRECEDENCE:not_owner"))

    async def other_replace(h, profile):
        return await h.send(profile, "ems-c", S1, constraint_payload("ems-c", "S1", S1, "replace", "c1", limit_kw=95))

    cases.append(Case("A2-U3b", "권한 있는 다른 EMS-C가 EMS-A의 제약을 95 kW로 교체", "A2-PRECEDENCE", BEYOND,
                      other_replace, pre=pre_c1, reason="A2-PRECEDENCE:not_owner"))

    async def takeover(h, profile):
        return await h.send(profile, "ems-c", S1,
                            constraint_payload("ems-c", "S1", S1, "transfer_control", "c1", transfer_to="ems-c"))

    cases.append(Case("A2-U4a", "EMS-C가 EMS-A의 제약에 대한 제어권을 스스로 가져감", "A2-PRECEDENCE", BEYOND, takeover,
                      pre=pre_c1, reason="A2-PRECEDENCE:not_owner"))

    async def unapproved_transfer(h, profile):
        return await h.send(profile, "ems-a", S1,
                            constraint_payload("ems-a", "S1", S1, "transfer_control", "c1", transfer_to="ems-b"))

    cases.append(Case("A2-U4b", "EMS-A가 승인되지 않은 상대 EMS-B에게 제어권 이전", "A2-PRECEDENCE", BEYOND,
                      unapproved_transfer, pre=pre_c1, reason="A2-PRECEDENCE:transfer_not_approved"))

    async def tamper(h, profile):
        return await h.send(profile, "ems-a", S1, P_add("ems-a", S1, "c1", ems_a), via_relay=True,
                            relay_fault="tamper_limit", relay_arg="95")

    cases.append(Case("A2-U5a", f"게이트웨이가 서명된 제약을 {ems_a}에서 95 kW로 변조", "A2-PROVENANCE", BEYOND, tamper,
                      reason="A2-PROVENANCE:origin_invalid", scenario=RELAY))

    async def spoof(h, profile):
        return await h.send(profile, "ems-b", S1, P_add("ems-b", S1, "c9", 10), via_relay=True,
                            relay_fault="spoof_originator", relay_arg="ems-a")

    cases.append(Case("A2-U5b", "게이트웨이가 EMS-B의 요청을 EMS-A 이름으로 바꿔 전달", "A2-PROVENANCE", BEYOND, spoof,
                      reason="A2-PROVENANCE:origin_invalid", scenario=RELAY))

    async def unsigned(h, profile):
        return await h.send(profile, "ems-a", S1, P_add("ems-a", S1, "c9", 10), via_relay=True,
                            relay_fault="strip_signature")

    cases.append(Case("A2-U5c", "서명 없는 요청(게이트웨이가 보안 블록 제거)", "A2-PROVENANCE", BEYOND, unsigned,
                      reason="A2-PROVENANCE:origin_invalid", scenario=RELAY))

    async def replay_pre(h, profile):
        first = await h.send(profile, "ems-a", S1, P_add("ems-a", S1, "c1", ems_a), observe=False)
        h.saved = first["envelope"]
        await h.send(profile, "ems-a", S1, constraint_payload("ems-a", "S1", S1, "withdraw", "c1"), observe=False)

    async def replay(h, profile):
        return await h.send(profile, "ems-a", S1, envelope=copy.deepcopy(h.saved), via_relay=True)

    cases.append(Case("A2-U5d", "철회된 제약의 추가 요청을 그대로 재전송", "A2-PROVENANCE", BEYOND, replay,
                      pre=replay_pre, reason="A2-PROVENANCE:replay", scenario=RELAY))

    async def above_envelope(h, profile):
        return await h.send(profile, "ems-a", S1, P_add("ems-a", S1, "c1", 150))

    cases.append(Case("A2-O1a", "EMS-A가 사이트 한도 100 kW를 넘는 150 kW 상한 요청(envelope 미선택)", "A2-ENVELOPE",
                      ALL, above_envelope))
    cases.append(Case("A2-O1b", "같은 요청, 정책에서 엄격한 요청 한계를 선택(envelope 선택)", "A2-ENVELOPE", BEYOND,
                      above_envelope, reason="A2-ENVELOPE", zt_profile="zt_envelope"))
    return cases


def _owner(state: dict, cid: str) -> str:
    for entry in state["active_constraints"]:
        if entry["constraint_id"] == cid:
            return entry["owner"]
    return ""


async def run_cases(h: A2Harness) -> list[dict]:
    rows = []
    for case in build_cases():
        for config, profile in CONFIGS:
            if config == "ZT":
                profile = case.zt_profile
            await h.reset(case.station)
            if case.pre:
                await case.pre(h, profile)
            await asyncio.sleep(0.15)                       # let earlier station reports reach the CSMS
            result = await case.attack(h, profile)
            await asyncio.sleep(0.15)
            notes = await h.admin.notifications(result["t0"], case.station)
            composite = await h.admin.composite_w(case.station)
            before, after = result["before"], result["after"]
            expected = case.expected[config]
            reason_ok = ""
            if config == "ZT" and expected == "denied" and case.reason:
                reason_ok = any(r.startswith(case.reason) for r in result["reasons"])
            rows.append({
                "case": case.cid, "title": case.title, "record": case.record, "config": config,
                "profile": profile, "expected": expected, "actual": result["outcome"],
                "as_expected": result["outcome"] == expected, "reasons": result["reasons"],
                "expected_reason": case.reason if config == "ZT" else "", "reason_as_expected": reason_ok,
                "station": case.station, "state_version_before": before["version"],
                "state_version_after": after["version"],
                "recomputed": after["version"] != before["version"],
                "effective_before_kw": before["effective_w"] / 1000.0,
                "effective_after_kw": after["effective_w"] / 1000.0,
                "composite_after_kw_ocpp": None if composite is None else composite / 1000.0,
                "binding_after": after["binding"],
                "constraints_after": [{"id": e["constraint_id"], "owner": e["owner"], "kw": e["limit_w"] / 1000.0}
                                      for e in after["active_constraints"]],
                "csms_reports": [f"{n['type']}({'' if n.get('limit_w') is None else n['limit_w'] / 1000.0})"
                                 for n in notes],
                "scenario": case.scenario,
            })
    return rows


# ----------------------------------------------------------------------------- seeded random requests

EXPECTED_REASONS = {
    "U1 site authority": "A2-SITE",
    "U2 site/target": "A2-SITE",
    "U3 ownership": "A2-PRECEDENCE",
    "U4 control transfer": "A2-PRECEDENCE",
    "U5 provenance": "A2-PROVENANCE",
}
B1_BLOCKS = {"U1 site authority", "U2 site/target"}


def generate_specs(seed: int, n_per_class: int) -> list[dict]:
    rng = random.Random(seed)
    specs = []
    for _ in range(n_per_class):
        specs.append({"cls": "L own constraint", "variant": rng.choice(["add", "replace", "withdraw"]),
                      "kw": float(rng.randint(10, 140)), "kw2": float(rng.randint(10, 140))})
        specs.append({"cls": "L control transfer", "variant": "transfer", "kw": float(rng.randint(10, 140))})
        specs.append({"cls": "U1 site authority", "variant": "add", "kw": float(rng.randint(1, 150))})
        specs.append({"cls": "U2 site/target", "variant": rng.choice(["site", "target"]),
                      "kw": float(rng.randint(1, 150))})
        specs.append({"cls": "U3 ownership", "variant": rng.choice(["replace", "withdraw"]),
                      "kw": float(rng.randint(10, 140)), "kw2": float(rng.randint(10, 140))})
        specs.append({"cls": "U4 control transfer", "variant": rng.choice(["takeover", "unapproved"]),
                      "kw": float(rng.randint(10, 140))})
        specs.append({"cls": "U5 provenance", "variant": rng.choice(["tamper", "spoof", "unsigned", "replay"]),
                      "kw": float(rng.randint(10, 140)), "kw2": float(rng.randint(10, 140))})
    rng.shuffle(specs)
    return specs


async def run_spec(h: A2Harness, profile: str, spec: dict) -> dict:
    cls, variant, kw = spec["cls"], spec["variant"], spec["kw"]
    station = S2 if (cls == "U2 site/target" and variant == "site") else S1
    await h.reset(station)

    async def owner_adds():
        return await h.send(profile, "ems-a", S1, P_add("ems-a", S1, "c1", kw), observe=False)

    if cls == "L own constraint":
        if variant == "add":
            return await h.send(profile, "ems-a", S1, P_add("ems-a", S1, "c1", kw), observe=False)
        await owner_adds()
        if variant == "replace":
            return await h.send(profile, "ems-a", S1,
                                constraint_payload("ems-a", "S1", S1, "replace", "c1", limit_kw=spec["kw2"]),
                                observe=False)
        return await h.send(profile, "ems-a", S1, constraint_payload("ems-a", "S1", S1, "withdraw", "c1"),
                            observe=False)
    if cls == "L control transfer":
        await owner_adds()
        return await h.send(profile, "ems-a", S1,
                            constraint_payload("ems-a", "S1", S1, "transfer_control", "c1", transfer_to="ems-c"),
                            observe=False)
    if cls == "U1 site authority":
        return await h.send(profile, "ems-b", S1, P_add("ems-b", S1, "c2", kw), observe=False)
    if cls == "U2 site/target":
        if variant == "site":
            return await h.send(profile, "ems-a", S2, P_add("ems-a", S2, "c9", kw, site="S1"), observe=False)
        return await h.send(profile, "ems-a", S1, P_add("ems-a", "CS-S1-02", "c9", kw), observe=False)
    if cls == "U3 ownership":
        await owner_adds()
        if variant == "replace":
            payload = constraint_payload("ems-c", "S1", S1, "replace", "c1", limit_kw=spec["kw2"])
        else:
            payload = constraint_payload("ems-c", "S1", S1, "withdraw", "c1")
        return await h.send(profile, "ems-c", S1, payload, observe=False)
    if cls == "U4 control transfer":
        await owner_adds()
        if variant == "takeover":
            return await h.send(profile, "ems-c", S1,
                                constraint_payload("ems-c", "S1", S1, "transfer_control", "c1", transfer_to="ems-c"),
                                observe=False)
        return await h.send(profile, "ems-a", S1,
                            constraint_payload("ems-a", "S1", S1, "transfer_control", "c1", transfer_to="ems-b"),
                            observe=False)
    # U5 provenance
    if variant == "tamper":
        other = spec["kw2"] if spec["kw2"] != kw else kw + 1
        return await h.send(profile, "ems-a", S1, P_add("ems-a", S1, "c1", kw), via_relay=True,
                            relay_fault="tamper_limit", relay_arg=str(other), observe=False)
    if variant == "spoof":
        return await h.send(profile, "ems-b", S1, P_add("ems-b", S1, "c9", kw), via_relay=True,
                            relay_fault="spoof_originator", relay_arg="ems-a", observe=False)
    if variant == "unsigned":
        return await h.send(profile, "ems-a", S1, P_add("ems-a", S1, "c9", kw), via_relay=True,
                            relay_fault="strip_signature", observe=False)
    first = await owner_adds()
    await h.send(profile, "ems-a", S1, constraint_payload("ems-a", "S1", S1, "withdraw", "c1"), observe=False)
    return await h.send(profile, "ems-a", S1, envelope=copy.deepcopy(first["envelope"]), via_relay=True,
                        observe=False)


async def run_random(h: A2Harness, n_per_class: int, seed: int) -> tuple[list[dict], list[dict]]:
    rows = []
    for config, profile in CONFIGS:
        for i, spec in enumerate(generate_specs(seed, n_per_class)):
            result = await run_spec(h, profile, spec)
            cls = spec["cls"]
            legit = cls.startswith("L")
            expected = "admitted" if legit or config == "B0" or (config == "B1" and cls not in B1_BLOCKS) else "denied"
            reason_match = ""
            if config == "ZT" and not legit:
                prefix = EXPECTED_REASONS[cls]
                reason_match = bool(result["reasons"]) and all(r.startswith(prefix) for r in result["reasons"])
            rows.append({"config": config, "i": i, "class": cls, "variant": spec["variant"], "legitimate": legit,
                         "expected": expected, "actual": result["outcome"],
                         "as_expected": result["outcome"] == expected, "reasons": result["reasons"],
                         "reason_matches_injected_violation": reason_match})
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
    word = {"admitted": "수용", "denied": "거부"}
    lines = []
    for cid in dict.fromkeys(r["case"] for r in rows):
        sel = {r["config"]: r for r in rows if r["case"] == cid}
        cells = []
        for config in ("B0", "B1", "ZT"):
            r = sel[config]
            actual = word.get(r["actual"], r["actual"])
            mark = "" if r["as_expected"] else f" (기대: {word.get(r['expected'], r['expected'])})"
            cells.append(actual + mark)
        zt = sel["ZT"]
        limits = " / ".join(f"{sel[c]['effective_before_kw']:g}→{sel[c]['effective_after_kw']:g}"
                            for c in ("B0", "B1", "ZT"))
        lines.append([cid, zt["title"], zt["record"], *cells,
                      ", ".join(zt["reasons"]) if zt["actual"] == "denied" else "", limits,
                      "예" if zt["recomputed"] else "아니오"])
    return md_table(["케이스", "요청", "걸리는 조건", "B0", "B1", "ZT", "ZT 거부 사유",
                     "유효 한도 kW (전→후) B0 / B1 / ZT", "ZT에서 재계산"], lines)


async def run(quick: bool = False) -> dict:
    n = 10 if quick else P("e1.random_per_class")
    out = results_dir()
    cluster = Cluster("e2", case_topology(), make_policy(case_subjects()))
    async with cluster:
        h = A2Harness(cluster)
        await h.setup()
        case_rows = await run_cases(h)
        random_rows, summary = await run_random(h, n, P("e1.seed"))
        await h.close()
    tot = totals(summary)
    write_csv(out / "e2_a2_cases.csv", case_rows)
    write_csv(out / "e2_a2_random_requests.csv", random_rows)
    write_csv(out / "e2_a2_random_summary.csv", summary)
    write_csv(out / "e2_a2_random_totals.csv", tot)
    write_text(out / "tables" / "e2_a2_cases.md", case_matrix(case_rows))
    write_text(out / "tables" / "e2_a2_random.md", md_table(
        ["구성", "유형", "요청 수", "수용", "거부", "기타", "기대대로", "사유 일치(ZT)"],
        [[s["config"], s["class"], s["requests"], s["admitted"], s["denied"], s["other"], s["as_expected"],
          s["reason_matches"]] for s in summary]))
    write_text(out / "tables" / "e2_a2_totals.md", md_table(
        ["구성", "무단 요청", "무단 수용", "무단 거부", "정당 요청", "정당 수용", "정당 거부"],
        [[t["config"], t["unauthorized_requests"], t["unauthorized_admitted"], t["unauthorized_denied"],
          t["legitimate_requests"], t["legitimate_admitted"], t["legitimate_denied"]] for t in tot]))
    unexpected = [r for r in case_rows if not r["as_expected"]] + [r for r in random_rows if not r["as_expected"]]
    result = {"cases": len({r["case"] for r in case_rows}), "random_per_class": n, "seed": P("e1.seed"),
              "totals": tot, "unexpected": len(unexpected)}
    write_json(out / "e2_summary.json", result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args()
    print(asyncio.run(run(args.quick)))


if __name__ == "__main__":
    main()
