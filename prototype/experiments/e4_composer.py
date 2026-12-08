"""E4: which state the composer retains and when it recomputes the effective limit.

Two event sequences are replayed against one station with the A2 gate enabled.

E4a  the worked example of the article (Table 4): site limit, an admitted
     constraint, two denied requests by a principal without authority, withdrawal.
E4b  an extension with two authorized principals whose constraints compete, an
     expiring constraint, a replacement and a change of the CSMS limit.

After every event the script records the decision, 
whether the composer recomputed and why, the state version, the effective limit 
(from the station and, independently, through OCPP GetCompositeSchedule), 
the active constraints with their owners, and what the station reported to the CSMS.

Run alone:  python -m experiments.e4_composer
"""

from __future__ import annotations

import argparse
import asyncio
import time
from typing import Optional

from zt.clients import constraint_payload
from zt.defaults import P, case_subjects, case_topology, make_policy
from zt.proc import Cluster

from .e2_a2_cases import A2Harness
from .util import LogTail, md_table, results_dir, write_csv, write_json, write_text

STATION = "CS-S1-01"
PROFILE = "zt"


class Trace:
    def __init__(self, h: A2Harness, name: str, events_tail: LogTail):
        self.h = h
        self.name = name
        self.tail = events_tail
        self.rows: list[dict] = []
        self.raw_events: list[dict] = []
        self.step = 0

    async def _record(self, actor: str, event: str, expected_kw: float, before: dict, t0: float,
                      decision: str = "", reasons: Optional[list] = None) -> None:
        await asyncio.sleep(0.2)                              # let the station's report reach the CSMS
        after = await self.h.state(STATION)
        composite = await self.h.admin.composite_w(STATION)
        notes = await self.h.admin.notifications(t0, STATION)
        events = [e for e in self.tail.read_new() if e["station_id"] == STATION]
        self.raw_events += events
        self.step += 1
        self.rows.append({
            "sequence": self.name, "step": self.step, "actor": actor, "event": event,
            "decision": decision, "reasons": reasons or [],
            "recomputed": after["version"] != before["version"],
            "recompute_cause": [e["cause"] for e in events],
            "state_version_before": before["version"], "state_version_after": after["version"],
            "effective_kw": after["effective_w"] / 1000.0,
            "composite_kw_via_ocpp": None if composite is None else composite / 1000.0,
            "expected_kw": expected_kw,
            "as_expected": abs(after["effective_w"] / 1000.0 - expected_kw) < 1e-6,
            "binding": after["binding"],
            "active_constraints": [{"id": e["constraint_id"], "owner": e["owner"], "purpose": e["purpose"],
                                    "kw": e["limit_w"] / 1000.0, "valid_to": e["valid_to"],
                                    "grant": (e["grant"] or "")[:8]} for e in after["active_constraints"]],
            "csms_profiles": [{"purpose": p["purpose"], "stack_level": p["stack_level"],
                               "kw": p["limit_w"] / 1000.0} for p in after["csms_profiles"]],
            "reported_to_csms": [f"{n['type']}" + ("" if n.get("limit_w") is None else f" {n['limit_w'] / 1000.0:g} kW")
                                 for n in notes],
        })

    async def csms_limit(self, kw: float, expected_kw: float) -> None:
        before = await self.h.state(STATION)
        t0 = time.time()
        await self.h.admin.post("csms_admin", "/admin/set_profile", {"station_id": STATION, "limit_w": kw * 1000.0})
        await self._record("CSMS", f"사이트 한도 {kw:g} kW 설정(ChargingStationMaxProfile)", expected_kw, before, t0)

    async def ems(self, who: str, label: str, payload: dict, expected_kw: float) -> None:
        result = await self.h.send(PROFILE, who, STATION, payload)
        word = {"admitted": "수용", "denied": "거부"}.get(result["outcome"], result["outcome"])
        await self._record(who.upper(), label, expected_kw, result["before"], result["t0"], word, result["reasons"])

    async def wait_for_timer(self, label: str, expected_kw: float, timeout_s: float = 10.0) -> None:
        before = await self.h.state(STATION)
        t0 = time.time()
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if (await self.h.state(STATION))["version"] != before["version"]:
                break
            await asyncio.sleep(0.05)
        await self._record("타이머", label, expected_kw, before, t0)


def add(who: str, cid: str, kw: float, valid_for_s: Optional[float] = None) -> dict:
    return constraint_payload(who, "S1", STATION, "add", cid, limit_kw=kw, valid_for_s=valid_for_s)


async def sequence_a(h: A2Harness, tail: LogTail) -> Trace:
    site, a, b = P("a2.site_limit_kw"), P("a2.ems_a_kw"), P("a2.ems_b_kw")
    await h.admin.post("station_admin", "/admin/reset", {"stations": [STATION]})
    tail.read_new()
    t = Trace(h, "E4a", tail)
    await t.csms_limit(site, site)
    await t.ems("ems-a", f"제약 c1 {a:g} kW 추가", add("ems-a", "c1", a), a)
    await t.ems("ems-b", f"제약 c2 {b:g} kW 추가 요청(S1 권한 없음)", add("ems-b", "c2", b), a)
    await t.ems("ems-b", "EMS-A의 제약 c1 철회 요청", constraint_payload("ems-b", "S1", STATION, "withdraw", "c1"), a)
    await t.ems("ems-a", "자기 제약 c1 철회", constraint_payload("ems-a", "S1", STATION, "withdraw", "c1"), site)
    return t


async def sequence_b(h: A2Harness, tail: LogTail) -> Trace:
    site, a, c = P("a2.site_limit_kw"), P("a2.ems_a_kw"), P("a2.ems_c_kw")
    replaced, site2, ttl = P("a2.replace_kw"), P("a2.csms_limit_2_kw"), P("a2.ems_c_valid_s")
    await h.admin.post("station_admin", "/admin/reset", {"stations": [STATION]})
    tail.read_new()
    t = Trace(h, "E4b", tail)
    await t.csms_limit(site, site)
    await t.ems("ems-a", f"제약 c1 {a:g} kW 추가", add("ems-a", "c1", a), a)
    await t.ems("ems-c", f"제약 c2 {c:g} kW 추가(유효 {ttl:g}초)", add("ems-c", "c2", c, valid_for_s=ttl), c)
    await t.ems("ems-c", "EMS-A의 제약 c1을 95 kW로 교체 요청",
                constraint_payload("ems-c", "S1", STATION, "replace", "c1", limit_kw=95), c)
    await t.wait_for_timer("제약 c2의 유효기간 종료", a)
    await t.ems("ems-a", f"자기 제약 c1을 {replaced:g} kW로 교체",
                constraint_payload("ems-a", "S1", STATION, "replace", "c1", limit_kw=replaced), replaced)
    await t.csms_limit(site2, site2)
    await t.ems("ems-a", "자기 제약 c1 철회", constraint_payload("ems-a", "S1", STATION, "withdraw", "c1"), site2)
    await t.csms_limit(site, site)
    return t


def table(rows: list[dict]) -> str:
    def constraints(row: dict) -> str:
        items = [f"{c['id']}: {c['owner']}, {c['kw']:g} kW" + (", 만료 있음" if c["valid_to"] else "")
                 for c in row["active_constraints"]]
        return "; ".join(items) if items else "없음"

    def recompute(row: dict) -> str:
        if not row["recomputed"]:
            return "아니오"
        return "예 (" + ", ".join(row["recompute_cause"]) + ")"

    lines = []
    for r in rows:
        decision = r["decision"] + (f" ({', '.join(r['reasons'])})" if r["reasons"] else "")
        lines.append([r["step"], r["actor"], r["event"], decision or "-", recompute(r),
                      f"{r['state_version_before']}→{r['state_version_after']}",
                      f"{r['effective_kw']:g}" + ("" if r["as_expected"] else f" (기대 {r['expected_kw']:g})"),
                      f"{r['composite_kw_via_ocpp']:g}" if r["composite_kw_via_ocpp"] is not None else "",
                      r["binding"], constraints(r), ", ".join(r["reported_to_csms"]) or "-"])
    return md_table(["단계", "주체", "사건", "결정", "재계산(원인)", "상태 버전", "유효 한도 kW", "OCPP로 읽은 한도 kW",
                     "한도를 정한 항목", "활성 외부 제약(소유자, 값)", "CSMS에 보고"], lines)


async def run(quick: bool = False) -> dict:
    out = results_dir()
    cluster = Cluster("e4", case_topology(), make_policy(case_subjects()))
    async with cluster:
        h = A2Harness(cluster)
        await h.setup()
        tail = LogTail(cluster.layout.logs / "composer_events.jsonl")
        a = await sequence_a(h, tail)
        b = await sequence_b(h, tail)
        await h.close()
    rows = a.rows + b.rows
    write_csv(out / "e4_composer_trace.csv", rows)
    write_json(out / "e4_composer_events.json", {"E4a": a.raw_events, "E4b": b.raw_events})
    write_text(out / "tables" / "e4a_trace.md", table(a.rows))
    write_text(out / "tables" / "e4b_trace.md", table(b.rows))
    result = {"steps": {"E4a": len(a.rows), "E4b": len(b.rows)},
              "as_expected": sum(1 for r in rows if r["as_expected"]), "total": len(rows),
              "denied_without_recompute": sum(1 for r in rows if r["decision"] == "거부" and not r["recomputed"]),
              "denied": sum(1 for r in rows if r["decision"] == "거부")}
    write_json(out / "e4_summary.json", result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args()
    print(asyncio.run(run(args.quick)))


if __name__ == "__main__":
    main()
