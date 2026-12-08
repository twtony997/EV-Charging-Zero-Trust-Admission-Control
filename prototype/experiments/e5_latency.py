"""E5: per-command latency with and without the gates, and component timings.

A1  Closed loop, one request in flight. 
    In every iteration each configuration sends one legitimate request for the same group, 
    in random order, so slow drift of the host affects all configurations alike. 
    Measured per request:
    end-to-end time at the DSO client (request sent -> all k OCPP responses in),
    and the CSMS's own stage timings.
A2  Same scheme against one station's EMS intake.
    Components that correspond to the assumed processing times of the latency model:
    mutual-TLS session establishment, policy-engine decision, OCSP round trip.

Each run starts fresh processes with a fresh PKI.

Run alone:  python -m experiments.e5_latency [--quick]
"""

from __future__ import annotations

import argparse
import asyncio
import random
import ssl
import time
from collections import defaultdict

import numpy as np
from ocpp.v201 import ChargePoint as OcppChargePoint
from ocpp.v201 import call, datatypes, enums
from websockets.asyncio.client import connect

from zt.clients import Principal, capacity_payload, constraint_payload, ingress_url, intake_url
from zt.common import HOST, client_ssl_context, perf_ns
from zt.defaults import P, case_subjects, case_topology, make_policy, scaled_subjects, scaled_topology
from zt.ocsp import ResponseVerifier, StatusChecker
from zt.pki import load_cert
from zt.proc import Cluster

from .util import bootstrap_ci, md_table, results_dir, summarize_ns, write_csv, write_json, write_text

A1_PROFILES = [
    ("b0", "B0: mTLS, 스키마 검증, OCPP"),
    ("b1", "B1: B0 + 허용 목록"),
    ("zt_none", "ZT: 인증서 상태 확인 없음"),
    ("zt", "ZT: stapled OCSP 응답"),
    ("zt_cache", "ZT: OCSP 캐시(TTL 10초)"),
    ("zt_online", "ZT: 요청마다 OCSP 조회"),
    ("zt_embedded", "ZT: stapled, PE 내장"),
]
A2_PROFILES = [
    ("b0", "B0: mTLS, 스키마 검증"),
    ("b1", "B1: B0 + 허용 목록"),
    ("zt_none", "ZT: 인증서 상태 확인 없음"),
    ("zt", "ZT: stapled OCSP 응답"),
]
A1_GATE_STAGES = ["origin_verify", "cert_status", "attributes", "pe_roundtrip", "grant_open", "plan_check", "cmd_check"]
A1_BASE_STAGES = ["parse_schema", "translate", "ocpp_roundtrip", "audit"]
A1_STAGES = ["parse_schema", "b1_acl", *A1_GATE_STAGES, "pe_server_eval", "translate", "ocpp_roundtrip", "audit"]
A2_GATE_STAGES = ["origin_verify", "cert_status", "attributes", "pe_evaluate"]
A2_STAGES = ["parse_schema", "b1_acl", *A2_GATE_STAGES, "compose", "audit"]
STATION = "CS-S1-01"


# ----------------------------------------------------------------------------- A1

async def a1_run(run: int, k_values: list[int], warmup: int, n: int, rng: random.Random) -> tuple[list, list]:
    rows, components = [], []
    cluster = Cluster(f"e5-a1-run{run}", scaled_topology(k_values), make_policy(scaled_subjects(k_values)),
                      station_args=["--no-received-log"])
    async with cluster:
        dso = Principal(cluster.layout, "dso-a")
        await dso.refresh_staple()
        names = [p for p, _ in A1_PROFILES]
        for k in k_values:
            group, limit_kw = f"GF-{k}", 0.6 * k * P("station.rated_kw")
            for i in range(-warmup, n):
                order = names[:]
                rng.shuffle(order)
                for position, profile in enumerate(order):
                    envelope = dso.envelope(capacity_payload("dso-a", group, limit_kw=limit_kw))
                    status, body, elapsed = await dso.post(ingress_url(cluster.ports, profile), envelope)
                    if i < 0:
                        continue
                    stages = body.get("stages_ns") or {}
                    row = {"run": run, "k": k, "profile": profile, "i": i, "position": position,
                           "status": status, "outcome": body.get("outcome"),
                           "accepted_by_stations": sum(1 for d in body.get("dispatched") or []
                                                       if d["status"] == "Accepted"),
                           "e2e_ns": elapsed, "server_ns": body.get("total_ns")}
                    for stage in A1_STAGES:
                        row[f"{stage}_ns"] = stages.get(stage, 0)
                    row["gate_ns"] = sum(stages.get(s, 0) for s in A1_GATE_STAGES) + stages.get("b1_acl", 0)
                    rows.append(row)
        components += await e0_components(cluster, run, quick=n < 500)
        await dso.close()
    return rows, components


# ----------------------------------------------------------------------------- A2

async def a2_run(run: int, warmup: int, n: int, rng: random.Random) -> list:
    rows = []
    cluster = Cluster(f"e5-a2-run{run}", case_topology(), make_policy(case_subjects()),
                      station_args=["--no-received-log"])
    async with cluster:
        ems = Principal(cluster.layout, "ems-a")
        await ems.refresh_staple()
        await cluster.admin.post("csms_admin", "/admin/set_profile",
                                 {"station_id": STATION, "limit_w": P("a2.site_limit_kw") * 1000.0})
        first = ems.envelope(constraint_payload("ems-a", "S1", STATION, "add", "c1", limit_kw=P("a2.ems_a_kw")))
        await ems.post(intake_url(cluster.ports, STATION, "zt"), first)
        names = [p for p, _ in A2_PROFILES]
        for i in range(-warmup, n):
            order = names[:]
            rng.shuffle(order)
            for position, profile in enumerate(order):
                payload = constraint_payload("ems-a", "S1", STATION, "replace", "c1",
                                             limit_kw=float(rng.randint(40, 90)))
                status, body, elapsed = await ems.post(intake_url(cluster.ports, STATION, profile),
                                                       ems.envelope(payload))
                if i < 0:
                    continue
                stages = body.get("stages_ns") or {}
                row = {"run": run, "profile": profile, "i": i, "position": position, "status": status,
                       "outcome": body.get("outcome"), "e2e_ns": elapsed, "server_ns": body.get("total_ns")}
                for stage in A2_STAGES:
                    row[f"{stage}_ns"] = stages.get(stage, 0)
                row["gate_ns"] = sum(stages.get(s, 0) for s in A2_GATE_STAGES) + stages.get("b1_acl", 0)
                rows.append(row)
        await ems.close()
    return rows


# ----------------------------------------------------------------------------- components

class _Probe(OcppChargePoint):
    pass


async def e0_components(cluster: Cluster, run: int, quick: bool) -> list[dict]:
    """Session establishment, PE decision and OCSP timings on this host."""
    layout, ports = cluster.layout, cluster.ports
    n_tls, n_ws, n_ocsp = (30, 20, 100) if quick else (300, 100, 1000)
    out: list[dict] = []

    def add(cid: str, component: str, samples: list[int], **extra) -> None:
        s = summarize_ns(samples)
        out.append({"run": run, "id": cid, "component": component, **extra, "n": s["n"], "median_ms": s["median"],
                    "p95_ms": s["p95"], "p99_ms": s["p99"], "mean_ms": s["mean"], "max_ms": s["max"],
                    "samples_ns": samples})

    # (a) mutual-TLS handshake against the CSMS ingress, fresh connection each time
    for label, max_version in (("TLS 1.3", None), ("TLS 1.2", ssl.TLSVersion.TLSv1_2)):
        ctx = client_ssl_context(layout, "dso-a", max_version=max_version)
        samples, negotiated, cipher = [], None, None
        for _ in range(n_tls):
            t0 = perf_ns()
            reader, writer = await asyncio.open_connection(HOST, ports["csms_ingress"], ssl=ctx,
                                                           server_hostname=HOST)
            samples.append(perf_ns() - t0)
            ssl_object = writer.get_extra_info("ssl_object")
            negotiated, cipher = ssl_object.version(), ssl_object.cipher()[0]
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
        add("mtls_" + label.replace(" ", "").replace(".", "").lower(), f"mTLS handshake, new TCP connection ({label})",
            samples, tls_version=negotiated, cipher=cipher)

    # (b) OCPP session establishment by a station: TCP + mTLS + WebSocket upgrade, then BootNotification
    ctx = client_ssl_context(layout, "CS-PROBE")
    uri = f"wss://{HOST}:{ports['csms_ocpp']}/ocpp/CS-PROBE"
    open_samples, boot_samples = [], []
    for _ in range(n_ws):
        t0 = perf_ns()
        ws = await connect(uri, ssl=ctx, subprotocols=["ocpp2.0.1"], compression=None)
        open_samples.append(perf_ns() - t0)
        probe = _Probe("CS-PROBE", ws)
        reader_task = asyncio.ensure_future(probe.start())
        t1 = perf_ns()
        await probe.call(call.BootNotification(
            charging_station=datatypes.ChargingStationType(vendor_name="zt-prototype", model="probe"),
            reason=enums.BootReasonEnumType.power_up))
        boot_samples.append(perf_ns() - t1)
        reader_task.cancel()
        await ws.close()
    add("ocpp_session", "OCPP session establishment: TCP + mTLS + WebSocket upgrade", open_samples)
    add("boot_notification", "BootNotification round trip on a new session", boot_samples)

    # (c) OCSP: client round trip with a nonce, response verification, responder service time
    ca = load_cert(layout.ca)
    cert = load_cert(layout.cert("dso-a"))
    checker = StatusChecker(ca, f"http://{HOST}:{ports['ocsp']}/", timeout_s=2.0)
    await cluster.admin.get("ocsp", "/admin/timings", reset="1")
    lookups, verifies = [], []
    for _ in range(n_ocsp):
        evidence = await checker.check(cert, "online")
        lookups.append(evidence.lookup_ns)
        verifies.append(evidence.verify_ns)
    staple = await checker.fetch(cert)
    verifier = ResponseVerifier(ca)
    staple_verify = []
    for _ in range(n_ocsp):
        staple_verify.append(verifier.verify(staple, cert, "staple").verify_ns)
    service = (await cluster.admin.get("ocsp", "/admin/timings"))["service_ns"]
    await checker.close()
    add("ocsp_roundtrip", "OCSP query round trip (HTTP, keep-alive, nonce)", lookups)
    add("ocsp_verify_online", "OCSP response verification (online, with nonce)", verifies)
    add("ocsp_verify_staple", "Stapled OCSP response verification (no network)", staple_verify)
    add("ocsp_service", "OCSP responder service time (build and sign response)", service)

    # (d) policy-engine decision including grant signing, measured inside the PE
    pe = (await cluster.admin.get("pe_admin", "/admin/timings"))["eval_ns"]
    add("pe_decision", "PE decision with grant issuance (inside the PE process)", pe)
    return out


# ----------------------------------------------------------------------------- summaries

def a1_summary(rows: list[dict]) -> list[dict]:
    out = []
    by = defaultdict(list)
    for r in rows:
        by[(r["k"], r["profile"])].append(r)
    for k in sorted({r["k"] for r in rows}):
        base = by[(k, "b0")]
        base_e2e = summarize_ns([r["e2e_ns"] for r in base])
        base_index = {(r["run"], r["i"]): r["e2e_ns"] for r in base}
        for profile, label in A1_PROFILES:
            sel = by[(k, profile)]
            if not sel:
                continue
            e2e = summarize_ns([r["e2e_ns"] for r in sel])
            server = summarize_ns([r["server_ns"] for r in sel])
            gate = summarize_ns([r["gate_ns"] for r in sel])
            paired = [r["e2e_ns"] - base_index[(r["run"], r["i"])] for r in sel if (r["run"], r["i"]) in base_index]
            ci = bootstrap_ci([r["gate_ns"] for r in sel], 50) if profile != "b0" else (0.0, 0.0)
            per_run = defaultdict(list)
            for r in sel:
                per_run[r["run"]].append(r)
            out.append({
                "k": k, "profile": profile, "configuration": label, "n": e2e["n"], "runs": len(per_run),
                "admitted": sum(1 for r in sel if r["outcome"] == "admitted"),
                "e2e_median_ms": e2e["median"], "e2e_p95_ms": e2e["p95"], "e2e_p99_ms": e2e["p99"],
                "server_median_ms": server["median"], "server_p95_ms": server["p95"], "server_p99_ms": server["p99"],
                "gate_median_ms": gate["median"], "gate_p95_ms": gate["p95"], "gate_p99_ms": gate["p99"],
                "gate_median_ci95_low_ms": ci[0], "gate_median_ci95_high_ms": ci[1],
                "e2e_minus_b0_median_ms": e2e["median"] - base_e2e["median"],
                "e2e_minus_b0_p95_ms": e2e["p95"] - base_e2e["p95"],
                "e2e_minus_b0_p99_ms": e2e["p99"] - base_e2e["p99"],
                "paired_difference_median_ms": float(np.median(paired)) / 1e6 if paired else None,
                "gate_share_of_e2e_median_pct": 100.0 * gate["median"] / e2e["median"] if e2e["median"] else None,
                "per_run_e2e_median_ms": [summarize_ns([r["e2e_ns"] for r in v])["median"] for _, v in sorted(per_run.items())],
                "per_run_e2e_p95_ms": [summarize_ns([r["e2e_ns"] for r in v])["p95"] for _, v in sorted(per_run.items())],
                "per_run_e2e_p99_ms": [summarize_ns([r["e2e_ns"] for r in v])["p99"] for _, v in sorted(per_run.items())],
                "per_run_gate_median_ms": [summarize_ns([r["gate_ns"] for r in v])["median"] for _, v in sorted(per_run.items())],
                "per_run_gate_p95_ms": [summarize_ns([r["gate_ns"] for r in v])["p95"] for _, v in sorted(per_run.items())],
                "per_run_gate_p99_ms": [summarize_ns([r["gate_ns"] for r in v])["p99"] for _, v in sorted(per_run.items())],
            })
    return out


def stage_summary(rows: list[dict], stages: list[str], profiles: list, keyed_by_k: bool) -> list[dict]:
    out = []
    keys = sorted({r["k"] for r in rows}) if keyed_by_k else [None]
    for k in keys:
        for profile, label in profiles:
            sel = [r for r in rows if r["profile"] == profile and (k is None or r["k"] == k)]
            if not sel:
                continue
            row = {"profile": profile, "configuration": label, "n": len(sel)}
            if k is not None:
                row = {"k": k, **row}
            for stage in stages:
                s = summarize_ns([r[f"{stage}_ns"] for r in sel], unit=1e3)
                row[f"{stage}_median_us"] = s["median"]
                row[f"{stage}_p95_us"] = s["p95"]
            out.append(row)
    return out


def a2_summary(rows: list[dict]) -> list[dict]:
    out = []
    base = [r for r in rows if r["profile"] == "b0"]
    base_e2e = summarize_ns([r["e2e_ns"] for r in base])
    for profile, label in A2_PROFILES:
        sel = [r for r in rows if r["profile"] == profile]
        if not sel:
            continue
        e2e = summarize_ns([r["e2e_ns"] for r in sel])
        gate = summarize_ns([r["gate_ns"] for r in sel])
        per_run = defaultdict(list)
        for r in sel:
            per_run[r["run"]].append(r)
        out.append({
            "profile": profile, "configuration": label, "n": e2e["n"], "runs": len(per_run),
            "admitted": sum(1 for r in sel if r["outcome"] == "admitted"),
            "e2e_median_ms": e2e["median"], "e2e_p95_ms": e2e["p95"], "e2e_p99_ms": e2e["p99"],
            "gate_median_ms": gate["median"], "gate_p95_ms": gate["p95"], "gate_p99_ms": gate["p99"],
            "e2e_minus_b0_median_ms": e2e["median"] - base_e2e["median"],
            "e2e_minus_b0_p95_ms": e2e["p95"] - base_e2e["p95"],
            "e2e_minus_b0_p99_ms": e2e["p99"] - base_e2e["p99"],
            "per_run_e2e_median_ms": [summarize_ns([r["e2e_ns"] for r in v])["median"] for _, v in sorted(per_run.items())],
            "per_run_gate_median_ms": [summarize_ns([r["gate_ns"] for r in v])["median"] for _, v in sorted(per_run.items())],
        })
    return out


def component_summary(components: list[dict]) -> list[dict]:
    out = []
    for name in dict.fromkeys(c["component"] for c in components):
        sel = [c for c in components if c["component"] == name]
        samples = [s for c in sel for s in c["samples_ns"]]
        s = summarize_ns(samples)
        out.append({"id": sel[0]["id"], "component": name, "runs": len(sel), "n": s["n"], "median_ms": s["median"],
                    "p95_ms": s["p95"], "p99_ms": s["p99"], "mean_ms": s["mean"], "max_ms": s["max"],
                    "tls_version": sel[0].get("tls_version", ""), "cipher": sel[0].get("cipher", ""),
                    "per_run_median_ms": [c["median_ms"] for c in sel]})
    return out


def figures(rows: list[dict], out) -> list[str]:
    """Empirical distribution of per-command latency, with and without the gates."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:
        return []
    made = []
    shown = [("b0", "Baseline (mTLS + OCPP)", "#1f2933", "-"),
             ("b1", "Baseline + allow-list", "#7b8794", "--"),
             ("zt", "Gates, stapled OCSP", "#0b6e4f", "-"),
             ("zt_cache", "Gates, cached OCSP", "#2a9d8f", "--"),
             ("zt_online", "Gates, OCSP per request", "#c8553d", "-")]
    k_values = sorted({r["k"] for r in rows})
    fig, axes = plt.subplots(1, len(k_values), figsize=(4.4 * len(k_values), 3.6), squeeze=False)
    for ax, k in zip(axes[0], k_values):
        hi = 0.0
        for profile, label, color, style in shown:
            data = np.sort(np.array([r["e2e_ns"] for r in rows if r["k"] == k and r["profile"] == profile]) / 1e6)
            if data.size == 0:
                continue
            ax.plot(data, np.arange(1, data.size + 1) / data.size, color=color, linestyle=style,
                    linewidth=1.4, label=label)
            hi = max(hi, float(np.percentile(data, 99.5)))
        ax.set_xlim(0, hi * 1.05 if hi else 1)
        ax.set_ylim(0, 1)
        ax.set_xlabel("End-to-end latency per command (ms)")
        ax.set_title(f"fan-out k = {k}", fontsize=10)
        ax.grid(True, linewidth=0.3, alpha=0.6)
    axes[0][0].set_ylabel("Cumulative fraction of requests")
    axes[0][-1].legend(fontsize=7, loc="lower right", frameon=False)
    fig.tight_layout()
    for ext in ("png", "pdf"):
        path = out / "figures" / f"e5_latency_ecdf.{ext}"
        path.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(path, dpi=300)
        made.append(path.name)
    plt.close(fig)
    return made


def f3(x) -> str:
    return "" if x is None else f"{x:.3f}"


async def run(quick: bool = False) -> dict:
    out = results_dir()
    k_values = [1, 10] if quick else P("e5.k_values")
    warmup = 20 if quick else P("e5.warmup")
    n = 100 if quick else P("e5.requests")
    runs = 1 if quick else P("e5.runs")
    rng = random.Random(P("e1.seed"))
    a1_rows, a2_rows, components = [], [], []
    started = time.time()
    for r in range(1, runs + 1):
        rows, comps = await a1_run(r, k_values, warmup, n, rng)
        a1_rows += rows
        components += comps
        a2_rows += await a2_run(r, warmup, n, rng)

    summary = a1_summary(a1_rows)
    stages = stage_summary(a1_rows, A1_STAGES, A1_PROFILES, keyed_by_k=True)
    a2 = a2_summary(a2_rows)
    a2_stages = stage_summary(a2_rows, A2_STAGES, A2_PROFILES, keyed_by_k=False)
    comp = component_summary(components)

    write_csv(out / "e5_latency_raw.csv.gz", a1_rows, gz=True)
    write_csv(out / "e5_latency_summary.csv", summary)
    write_csv(out / "e5_latency_stages.csv", stages)
    write_csv(out / "e5_a2_latency_raw.csv.gz", a2_rows, gz=True)
    write_csv(out / "e5_a2_latency_summary.csv", a2)
    write_csv(out / "e5_a2_latency_stages.csv", a2_stages)
    write_csv(out / "e5_components.csv", [{k: v for k, v in c.items() if k != "samples_ns"} for c in components])
    write_csv(out / "e5_components_summary.csv", comp)

    write_text(out / "tables" / "e5_latency.md", md_table(
        ["k", "구성", "n", "종단 간 중앙값", "p95", "p99", "게이트 구간 합 중앙값", "p95", "p99",
         "B0 대비 중앙값 차", "p95 차", "p99 차"],
        [[s["k"], s["configuration"], s["n"], f3(s["e2e_median_ms"]), f3(s["e2e_p95_ms"]), f3(s["e2e_p99_ms"]),
          f3(s["gate_median_ms"]), f3(s["gate_p95_ms"]), f3(s["gate_p99_ms"]),
          f3(s["e2e_minus_b0_median_ms"]), f3(s["e2e_minus_b0_p95_ms"]), f3(s["e2e_minus_b0_p99_ms"])]
         for s in summary]))
    write_text(out / "tables" / "e5_latency_per_run.md", md_table(
        ["k", "구성", "실행별 종단 간 중앙값(ms)", "실행별 p95", "실행별 p99", "실행별 게이트 구간 합 중앙값(ms)"],
        [[s["k"], s["configuration"], ", ".join(f3(x) for x in s["per_run_e2e_median_ms"]),
          ", ".join(f3(x) for x in s["per_run_e2e_p95_ms"]), ", ".join(f3(x) for x in s["per_run_e2e_p99_ms"]),
          ", ".join(f3(x) for x in s["per_run_gate_median_ms"])] for s in summary]))
    stage_cols = ["parse_schema", "origin_verify", "cert_status", "attributes", "pe_roundtrip", "pe_server_eval",
                  "grant_open", "plan_check", "cmd_check", "translate", "ocpp_roundtrip", "audit"]
    write_text(out / "tables" / "e5_stages.md", md_table(
        ["k", "구성", *[c.replace("_", " ") for c in stage_cols]],
        [[s["k"], s["configuration"], *[f"{s[c + '_median_us']:.0f}" for c in stage_cols]] for s in stages]))
    write_text(out / "tables" / "e5_a2_latency.md", md_table(
        ["구성", "n", "종단 간 중앙값", "p95", "p99", "게이트 구간 합 중앙값", "p95", "p99", "B0 대비 중앙값 차",
         "p95 차", "p99 차"],
        [[s["configuration"], s["n"], f3(s["e2e_median_ms"]), f3(s["e2e_p95_ms"]), f3(s["e2e_p99_ms"]),
          f3(s["gate_median_ms"]), f3(s["gate_p95_ms"]), f3(s["gate_p99_ms"]), f3(s["e2e_minus_b0_median_ms"]),
          f3(s["e2e_minus_b0_p95_ms"]), f3(s["e2e_minus_b0_p99_ms"])] for s in a2]))
    a2_cols = ["parse_schema", "origin_verify", "cert_status", "attributes", "pe_evaluate", "compose", "audit"]
    write_text(out / "tables" / "e5_a2_stages.md", md_table(
        ["구성", *[c.replace("_", " ") for c in a2_cols]],
        [[s["configuration"], *[f"{s[c + '_median_us']:.0f}" for c in a2_cols]] for s in a2_stages]))
    write_text(out / "tables" / "e5_components.md", md_table(
        ["구성요소", "n", "중앙값(ms)", "p95", "p99", "평균", "실행별 중앙값(ms)", "비고"],
        [[c["component"], c["n"], f3(c["median_ms"]), f3(c["p95_ms"]), f3(c["p99_ms"]), f3(c["mean_ms"]),
          ", ".join(f3(x) for x in c["per_run_median_ms"]),
          " ".join(x for x in (c["tls_version"], c["cipher"]) if x)] for c in comp]))
    made = figures(a1_rows, out)
    not_admitted = sum(1 for r in a1_rows + a2_rows if r["outcome"] != "admitted")
    result = {"k_values": k_values, "warmup": warmup, "requests_per_configuration_per_run": n, "runs": runs,
              "a1_rows": len(a1_rows), "a2_rows": len(a2_rows), "requests_not_admitted": not_admitted,
              "figures": made, "duration_s": round(time.time() - started, 1)}
    write_json(out / "e5_summary.json", result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args()
    print(asyncio.run(run(args.quick)))


if __name__ == "__main__":
    main()
