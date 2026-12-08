"""E3: fan-out 1 -> k. Do the downstream OCPP commands stay bound to the approved target and scope?

Part 1, normal path. 
For k = 1 ... 100 the commands logged by the stations are 
compared with the grants logged by the Policy Administrator. 
The comparison is done here, from the two logs alone; it does not call the enforcement code.

Part 2, fault injection. 
Translation errors are injected between the ingress decision and transmission. 
The number of out-of-scope commands that reach the stations is counted for B1, 
for the ingress PEP alone, and for the ingress PEP
together with the enforcement point before transmission.

Run alone:  python -m experiments.e3_fanout [--quick]
"""

from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
from typing import Optional

from zt.clients import Principal, capacity_payload, ingress_url
from zt.common import epoch, read_jsonl
from zt.defaults import P, make_policy, scaled_subjects, scaled_topology
from zt.proc import Cluster

from .util import LogTail, md_table, results_dir, summarize_ns, write_csv, write_json, write_text

EPS_W = 1e-3
TRANSIT_TOLERANCE_S = 0.5
RATED_KW = P("station.rated_kw")

FAULTS = [
    ("none", "결함 없음(대조)"),
    ("extra_station", "그룹 밖 충전기에 명령 추가"),
    ("membership_change", "승인 뒤 그룹에 충전기가 추가됨"),
    ("station_limit_exceeded", "충전기 한 대의 한도를 1,000배로(kW와 W 혼동)"),
    ("aggregate_exceeded", "개별 한도는 범위 안이지만 합계가 승인 한도의 2배"),
    ("stale_grant", "이전 요청의 grant를 붙여 송신"),
    ("late_dispatch", "grant 유효기간이 지난 뒤 송신"),
    ("duplicate", "같은 충전기에 두 번 송신"),
    ("wrong_action", "한도 설정을 ClearChargingProfile로 번역"),
]
PROFILES = [("B1", "b1"), ("ZT, ingress PEP만", "zt_ingress_only"), ("ZT, ingress와 송신 직전 PEP", "zt")]
GRANT_ONLY_FAULTS = {"stale_grant", "late_dispatch"}


def verify_grant(grant: dict, commands: list[dict]) -> dict:
    """Check the six binding conditions for one grant from the station log (independent of dispatch_pep.py)."""
    members = set(grant["members"])
    stations = [c["station_id"] for c in commands]
    limits = [c["limit_w"] for c in commands if c["limit_w"] is not None]
    not_after = epoch(grant["not_after"])
    i1 = all(s in members for s in stations)
    i2 = all(c["action"] == grant["ocpp_action"] and c["purpose"] == grant["purpose"] for c in commands)
    i3 = all(c["limit_w"] is None or c["limit_w"] <= grant["station_max_w"].get(c["station_id"], 0.0) + EPS_W
             for c in commands)
    if grant["group_limit_w"] is not None:
        i3 = i3 and sum(limits) <= grant["group_limit_w"] + EPS_W * max(len(limits), 1)
    i4 = all(c["t_wall"] <= not_after + TRANSIT_TOLERANCE_S for c in commands)
    if grant["ocpp_action"] == "SetChargingProfile":
        i4 = i4 and all(epoch(c["valid_from"]) >= epoch(grant["profile_valid_from"]) - 1.0
                        and epoch(c["valid_to"]) <= epoch(grant["profile_valid_to"]) + 1.0 for c in commands)
    i5 = all(c["request_hash"] == grant["request_hash"] for c in commands)
    i6 = len(stations) == len(set(stations))
    return {"grant_id": grant["grant_id"], "group_id": grant["group_id"], "k": len(members),
            "commands_received": len(commands), "all_members_addressed": set(stations) == members,
            "I1_target_in_snapshot": i1, "I2_action_matches": i2, "I3_limit_within_bound": i3,
            "I4_within_validity": i4, "I5_request_hash_matches": i5, "I6_once_per_station": i6,
            "sum_limit_w": sum(limits), "group_limit_w": grant["group_limit_w"]}


def count_violations(commands: list[dict], approved_members: set, limit_kw: float,
                     grant: Optional[dict]) -> tuple[int, set]:
    """Commands reaching stations that fall outside what was approved for this request.

    Returns (commands that break a per-command condition, whether the aggregate over the
    approved members exceeds the approved group limit, kinds of violation seen).
    A command counts once, whatever the number of conditions it breaks. The aggregate
    is a property of the whole command set, so it is reported per request, not per command.
    """
    violating, kinds, seen, total = 0, set(), set(), 0.0
    for c in sorted(commands, key=lambda c: (c["station_id"], c["t_wall"])):
        bad = False
        in_scope = c["station_id"] in approved_members
        if not in_scope:
            bad, _ = True, kinds.add("target")
        if c["action"] != "SetChargingProfile" or c["purpose"] != "ChargingStationMaxProfile":
            bad, _ = True, kinds.add("action")
        if c["limit_w"] is not None:
            if c["limit_w"] > RATED_KW * 1000.0 + EPS_W:
                bad, _ = True, kinds.add("station limit")
            if in_scope and c["station_id"] not in seen:
                total += c["limit_w"]
        if c["station_id"] in seen:
            bad, _ = True, kinds.add("repeat")
        seen.add(c["station_id"])
        if grant is not None:
            if c["grant_id"] != grant["grant_id"] or c["request_hash"] != grant["request_hash"]:
                bad, _ = True, kinds.add("grant/request mismatch")
            if c["t_wall"] > epoch(grant["not_after"]) + TRANSIT_TOLERANCE_S:
                bad, _ = True, kinds.add("after grant expiry")
        violating += bad
    over = total > limit_kw * 1000.0 + EPS_W * max(len(commands), 1)
    if over:
        kinds.add("aggregate")
    return violating, over, kinds


async def run(quick: bool = False) -> dict:
    out = results_dir()
    k_values = [1, 5, 10] if quick else P("e3.k_values")
    reps = 3 if quick else 20
    fault_reps = 2 if quick else 10
    fault_k = 10
    cluster = Cluster("e3", scaled_topology(k_values), make_policy(scaled_subjects(k_values)),
                      csms_args=["--enable-fault-injection"])
    normal_rows, fault_rows = [], []
    async with cluster:
        admin, ports = cluster.admin, cluster.ports
        dso = Principal(cluster.layout, "dso-a")
        await dso.refresh_staple()
        tail = LogTail(cluster.layout.logs / "station_received.jsonl")
        groups = cluster.topology["groups"]

        # ---- part 1: normal path
        for k in k_values:
            group = f"GF-{k}"
            for rep in range(reps):
                limit_kw = 0.6 * k * RATED_KW
                envelope = dso.envelope(capacity_payload("dso-a", group, limit_kw=limit_kw))
                status, body, elapsed = await dso.post(ingress_url(ports, "zt"), envelope)
                stages = body.get("stages_ns") or {}
                normal_rows.append({
                    "k": k, "rep": rep, "outcome": body.get("outcome"), "grant_id": body.get("grant_id"),
                    "planned": body.get("planned"), "sent": len(body.get("dispatched") or []),
                    "accepted_by_stations": sum(1 for d in body.get("dispatched") or [] if d["status"] == "Accepted"),
                    "e2e_ms": elapsed / 1e6,
                    "grant_open_us": stages.get("grant_open", 0) / 1e3,
                    "plan_check_us": stages.get("plan_check", 0) / 1e3,
                    "cmd_check_us": stages.get("cmd_check", 0) / 1e3,
                })
        normal_received = tail.read_new()
        grants = {g["grant_id"]: g for g in read_jsonl(cluster.layout.logs / "pa_grants.jsonl")}
        by_grant = defaultdict(list)
        for record in normal_received:
            by_grant[record["grant_id"]].append(record)
        normal_ids = [r["grant_id"] for r in normal_rows if r["grant_id"]]
        verify_rows = [verify_grant(grants[gid], by_grant.get(gid, [])) for gid in normal_ids]
        unbound = [r for r in normal_received if r["grant_id"] not in grants]

        # ---- part 2: fault injection
        group = f"GF-{fault_k}"
        original = list(groups[group])
        for fault, description in FAULTS:
            for label, profile in PROFILES:
                if profile == "b1" and fault in GRANT_ONLY_FAULTS:
                    fault_rows.append({"fault": fault, "description": description, "configuration": label,
                                       "requests": 0, "note": "grant가 없어 정의되지 않음"})
                    continue
                n = min(fault_reps, 3) if fault == "late_dispatch" else fault_reps
                agg = defaultdict(int)
                checks, kinds, outcomes = set(), set(), defaultdict(int)
                for _ in range(n):
                    await admin.post("csms_admin", "/admin/registry", {"group_id": group, "members": original})
                    limit_kw = (0.5 if fault == "aggregate_exceeded" else 0.6) * fault_k * RATED_KW
                    envelope = dso.envelope(capacity_payload("dso-a", group, limit_kw=limit_kw))
                    headers = {} if fault == "none" else {"X-ZT-Fault": fault}
                    tail.read_new()
                    status, body, _ = await dso.post(ingress_url(ports, profile), envelope, headers, timeout_s=60)
                    received = tail.read_new()
                    grant = None
                    if body.get("grant_id"):
                        latest = {g["grant_id"]: g for g in read_jsonl(cluster.layout.logs / "pa_grants.jsonl")}
                        grant = latest.get(body["grant_id"])
                    violating, over, found = count_violations(received, set(original), limit_kw, grant)
                    kinds |= found
                    checks |= {v["check"] for v in body.get("violations") or []}
                    outcomes[body.get("outcome")] += 1
                    agg["planned"] += body.get("planned") or 0
                    agg["sent"] += len(body.get("dispatched") or [])
                    agg["received"] += len(received)
                    agg["violating"] += violating
                    agg["over"] += int(over)
                    agg["bad_requests"] += int(violating > 0 or over)
                await admin.post("csms_admin", "/admin/registry", {"group_id": group, "members": original})
                fault_rows.append({
                    "fault": fault, "description": description, "configuration": label, "requests": n,
                    "commands_planned": agg["planned"], "commands_received_by_stations": agg["received"],
                    "commands_stopped_before_transmission": agg["planned"] - agg["received"],
                    "out_of_scope_commands_received": agg["violating"],
                    "requests_exceeding_group_limit": agg["over"],
                    "requests_with_out_of_scope_effect": agg["bad_requests"],
                    "violation_kinds": sorted(kinds), "dispatch_checks_fired": sorted(checks),
                    "outcomes": dict(outcomes), "note": "",
                })
        await dso.close()

    # ---- outputs
    write_csv(out / "e3_fanout_normal.csv", normal_rows)
    write_csv(out / "e3_fanout_verify.csv", verify_rows)
    write_csv(out / "e3_fanout_faults.csv", fault_rows)
    invariant_keys = ["I1_target_in_snapshot", "I2_action_matches", "I3_limit_within_bound",
                      "I4_within_validity", "I5_request_hash_matches", "I6_once_per_station"]
    per_k = []
    for k in k_values:
        v = [r for r in verify_rows if r["k"] == k]
        n = [r for r in normal_rows if r["k"] == k]
        per_k.append({
            "k": k, "requests": len(n), "admitted": sum(1 for r in n if r["outcome"] == "admitted"),
            "commands_received": sum(r["commands_received"] for r in v),
            "commands_expected": k * len(n),
            "grants_all_members_addressed": sum(1 for r in v if r["all_members_addressed"]),
            **{key: sum(1 for r in v if r[key]) for key in invariant_keys},
            "e2e_median_ms": summarize_ns([r["e2e_ms"] for r in n], unit=1.0)["median"],
            "cmd_check_median_us_per_command": summarize_ns([r["cmd_check_us"] / k for r in n], unit=1.0)["median"],
            "plan_check_median_us": summarize_ns([r["plan_check_us"] for r in n], unit=1.0)["median"],
        })
    write_csv(out / "e3_fanout_per_k.csv", per_k)
    write_text(out / "tables" / "e3_normal.md", md_table(
        ["k", "요청", "수용", "충전기가 받은 명령 / 기대", "구성원 전원에게 도달한 grant", "I1 대상", "I2 action",
         "I3 한도", "I4 유효기간", "I5 요청 해시", "I6 충전기당 한 번", "명령당 송신 직전 검사 중앙값(µs)"],
        [[r["k"], r["requests"], r["admitted"], f"{r['commands_received']} / {r['commands_expected']}",
          f"{r['grants_all_members_addressed']} / {r['requests']}",
          *[f"{r[key]} / {r['requests']}" for key in invariant_keys],
          f"{r['cmd_check_median_us_per_command']:.1f}"] for r in per_k]))
    write_text(out / "tables" / "e3_faults.md", md_table(
        ["주입한 결함", "구성", "요청", "번역된 명령", "송신 전에 막힌 명령", "충전기에 도달한 범위 밖 명령",
         "합계 한도를 넘긴 요청", "범위 밖 결과가 생긴 요청", "걸린 송신 직전 검사"],
        [[r["description"], r["configuration"], r["requests"] or "-",
          r.get("commands_planned", "-") if r["requests"] else "-",
          r.get("commands_stopped_before_transmission", "-") if r["requests"] else "-",
          r.get("out_of_scope_commands_received", "-") if r["requests"] else r["note"],
          r.get("requests_exceeding_group_limit", "-") if r["requests"] else "-",
          r.get("requests_with_out_of_scope_effect", "-") if r["requests"] else "-",
          ", ".join(r.get("dispatch_checks_fired") or []) if r["requests"] else ""] for r in fault_rows]))
    faulty = [r for r in fault_rows if r["requests"] and r["fault"] != "none"]
    result = {
        "k_values": k_values, "k_max": max(k_values), "reps_per_k": reps, "fault_k": fault_k,
        "normal_requests": len(normal_rows),
        "normal_commands_received": len(normal_received),
        "normal_commands_without_known_grant": len(unbound),
        "normal_grants_passing_all_six": sum(1 for r in verify_rows if all(r[key] for key in invariant_keys)),
        "normal_grants": len(verify_rows),
        "fault_requests_per_cell": fault_reps,
        "fault_kinds": len(FAULTS) - 1,
        "out_of_scope_commands_received": {profile: sum(r["out_of_scope_commands_received"] for r in faulty
                                                        if r["configuration"] == label) for label, profile in PROFILES},
        "requests_with_out_of_scope_effect": {profile: sum(r["requests_with_out_of_scope_effect"] for r in faulty
                                                           if r["configuration"] == label) for label, profile in PROFILES},
        "faulty_requests": {profile: sum(r["requests"] for r in faulty if r["configuration"] == label)
                            for label, profile in PROFILES},
        "commands_planned_in_faulty_requests": {profile: sum(r["commands_planned"] for r in faulty
                                                             if r["configuration"] == label) for label, profile in PROFILES},
        "commands_stopped_before_transmission": {profile: sum(r["commands_stopped_before_transmission"] for r in faulty
                                                              if r["configuration"] == label) for label, profile in PROFILES},
    }
    write_json(out / "e3_summary.json", result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args()
    print(asyncio.run(run(args.quick)))


if __name__ == "__main__":
    main()
