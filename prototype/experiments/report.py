"""Build the tables that do not come from a single experiment, and render RESULTS.md.

RESULTS.md is rendered from RESULTS.template.md when that file exists (experiments.report_en renders the English report). Every number is read
from the files under results/ at render time:

    {{include:tables/e1_a1_cases.md}}                           a generated table
    {{json:e3_summary.json:normal_grants}}                      a value from a JSON file
    {{csv:e5_latency_summary.csv:k=1;profile=zt:gate_median_ms:.2f}}   a cell from a CSV file

Run alone:  python -m experiments.report
"""

from __future__ import annotations

import csv
import inspect
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Optional

from zt import composer, contract, csms, dispatch_pep, grant, ocsp, pe_service, policy_a1, policy_a2, sigenv, station
from zt.defaults import PARAMS

from .util import PROTOTYPE_DIR, half_up, md_table, results_dir, write_text

MISSING = "(결과 없음: 해당 실험을 돌리지 않았다)"


def loc(obj) -> str:
    """file:first-last line of a function or method, relative to the prototype folder."""
    lines, start = inspect.getsourcelines(obj)
    path = Path(inspect.getsourcefile(obj)).resolve().relative_to(PROTOTYPE_DIR)
    return f"`{path.as_posix()}:{start}-{start + len(lines) - 1}` `{obj.__qualname__}`"


# ----------------------------------------------------------------------------- static tables

def implementation_map() -> str:
    rows = [
        ["A1", "baseline_1(x)", "공통 계약", loc(policy_a1.baseline_1),
         "TLS 상대 인증 여부, 스키마 검증 결과, 요청 action",
         "CSMS ingress의 TLS 종단, JSON Schema 검증기(" + loc(csms.Csms.ingress) + ")"],
        ["A1", "bound_1(x)", "공통 계약", loc(policy_a1.bound_1) + ", " + loc(contract.cert_status_term),
         "정책 유효기간과 버전, PEP가 기대하는 정책 버전, 그룹 구성원 스냅샷과 버전, 운영 상태, envelope 바인딩, 인증서 상태 증거",
         "PE의 정책 저장소, PEP 설정, CSMS 그룹 레지스트리, 운영자 설정, OCSP(" + loc(ocsp.StatusChecker.check) + ")"],
        ["A1", "scope(d,g,a)", "A1-SCOPE, A1-ACTION", loc(policy_a1.scope),
         "주체 d(검증된 서명자), 대상 그룹 g, action a, 주체별 그룹·action 권한",
         "정보 어댑터의 출처 검증(" + loc(sigenv.OriginVerifier.verify) + "), 서명된 요청 본문, PE 정책 저장소(a1.subjects)"],
        ["A1", "inBound(l,g,a)", "A1-ENVELOPE", loc(policy_a1.in_bound),
         "요청 한도와 방향, 유효 구간, 그룹 정격 합계, 운영 상태, 운영 한계(하한·상한 비율, 최대 기간)",
         "서명된 요청 본문, CSMS 그룹 레지스트리(구성원 정격), 운영자 설정, PE 정책 저장소(a1.envelopes)"],
        ["A1", "freshIfRequired(x)", "A1-FRESHNESS",
         loc(policy_a1.fresh_if_required) + ", " + loc(contract.origin_term) + ", " + loc(contract.freshness_terms),
         "서명 검증 결과와 서명자, TLS 상대, 중계 허용 목록, 발행·만료 시각, 기준 시계, nonce의 재전송 여부",
         "정보 어댑터, TLS 종단, PE 정책(a1.forwarders, a1.freshness), PE의 시계, PEP의 재전송 캐시(" + loc(sigenv.ReplayCache.check_and_add) + ")"],
        ["A1", "grant 발급(PA)", "-", loc(grant.issue_grant) + ", " + loc(pe_service.PolicyEngine.decide_a1),
         "결정 ID, 정책 버전, 주체, 요청 해시, 구성원 스냅샷, action과 OCPP 대응, 한도, 유효기간",
         "PE의 결정, CSMS 그룹 레지스트리 스냅샷, PA 서명 키"],
        ["A1", "송신 직전 검사 D1-D6", "-", loc(dispatch_pep.DispatchPep._check) + ", " + loc(dispatch_pep.DispatchPep.open),
         "grant(서명 검증 뒤), 번역된 명령의 대상·OCPP 메시지·한도·유효 구간·grant ID·요청 해시, 사용 기록",
         "PA가 서명한 grant, 번역기 출력(" + loc(csms.Csms.translate) + "), PEP의 사용 기록"],
        ["A2", "baseline_2(x)", "공통 계약", loc(policy_a2.baseline_2),
         "TLS 상대 인증 여부, 스키마 검증 결과, 요청 action",
         "충전기 EMS 입력의 TLS 종단, JSON Schema 검증기(" + loc(station.Station.ems_intake) + ")"],
        ["A2", "bound_2(x)", "공통 계약", loc(policy_a2.bound_2),
         "운영자 정책 번들의 존재·서명·유효기간, 충전기의 사이트 소속, 대상 제약의 존재, 인증서 상태 증거",
         "운영자가 서명한 번들(" + loc(station.StationProcess.load_bundle) + "), 충전기에 설정된 소속, 합성기 상태, OCSP"],
        ["A2", "EMSAuthority(d,site,target,a)", "A2-SITE", loc(policy_a2.ems_authority),
         "주체 d, 메시지의 사이트와 대상, 충전기 자신의 사이트와 ID, 사이트별 제어자 권한",
         "출처 검증, 서명된 요청 본문, 충전기에 설정된 소속, 운영자 번들(sites.controllers)"],
        ["A2", "originBound(x)", "A2-PROVENANCE", loc(policy_a2.origin_bound) + ", " + loc(contract.origin_term),
         "서명 검증 결과와 서명자, TLS 상대, 중계 허용 목록", "출처 검증, TLS 종단, 운영자 번들(forwarders)"],
        ["A2", "authorityChangeAllowed(x)", "A2-PRECEDENCE", loc(policy_a2.authority_change_allowed),
         "주체 d, action, 대상 제약의 현재 소유자, 이전 상대, 소유권 규칙(override, 승인된 이전 쌍)",
         "출처 검증, 요청 본문, 합성기의 활성 제약 표, 운영자 번들(sites.ownership)"],
        ["A2", "freshIfRequired(x)", "A2-PROVENANCE", loc(policy_a2.fresh_if_required) + ", " + loc(contract.freshness_terms),
         "발행·만료 시각, 기준 시계, nonce의 재전송 여부", "서명된 요청 본문, 충전기의 시계, 충전기의 재전송 캐시"],
        ["A2", "envelopeIfSelected(x)", "A2-ENVELOPE", loc(policy_a2.envelope_if_selected),
         "선택 여부, 요청 상한과 방향, 유효 구간, 사이트의 요청 한계", "운영자 번들(sites.request_envelope), 요청 본문"],
        ["A1, A2", "allow = baseline AND bound AND pi", "식 (allow)", loc(contract.decide),
         "위 항의 평가 결과 전부", "PE(A1), 충전기의 A2 PEP"],
        ["A2", "합성과 재계산", "-", loc(composer.Composer.recompute),
         "CSMS 프로파일, 수용된 외부 제약, 유효 구간, 정격", "OCPP SetChargingProfile, A2 PEP가 넘긴 제약"],
    ]
    return md_table(["게이트", "항", "Table S14 레코드", "구현(파일:행, 함수)", "입력 속성", "속성을 공급하는 구성요소"], rows)


def premises_table() -> str:
    rows = [
        ["A1", "요청 스키마(API/schema)",
         "HTTPS 위의 JSON 메시지 `GroupCapacityRequest`: originator, group_id, action(set_capacity_limit, clear_capacity_limit), limit_kw, direction, valid_from, valid_to. 여기에 security 블록이 붙는다.",
         loc(csms.Csms.ingress),
         "OpenADR, OSCP 같은 실제 DSO 프로토콜과의 필드 대응은 확인하지 않았다."],
        ["A1", "origin binding",
         "요청 서명(ECDSA P-256, SHA-256). 서명 범위는 본문과 request_id, nonce, issued_at, expires_at, signer, alg다. 서명 인증서의 CN이 originator와 같아야 하고, TLS 상대는 서명자 자신이거나 정책에 등록된 중계자여야 한다.",
         loc(sigenv.OriginVerifier.verify) + ", " + loc(contract.origin_term),
         "키 보관(HSM)과 실제 인터페이스가 제공하는 서명 방식."],
        ["A1", "trust root",
         "스크립트로 만든 시험용 루트 CA 하나. 모든 주체의 인증서, OCSP responder의 위임 인증서, PA와 운영자의 서명 인증서를 이 CA가 발급한다.",
         "`zt/pki.py` `generate_pki`",
         "실제 PKI 계층(주체별 루트, 교차 인증)과 인증서 발급 절차."],
        ["A1", "신선도의 근거(시계, 재전송 상태)",
         "기준 시계는 PE 호스트의 시계다. 요청 수명 최대 60초, 나이 최대 30초, 시계 오차 허용 5초. nonce는 ingress PEP가 요청이 만료될 때까지 기억한다.",
         loc(contract.freshness_terms) + ", " + loc(sigenv.ReplayCache.check_and_add),
         "시각 동기의 신뢰성. PEP가 재시작하면 nonce 기록이 사라지므로 재시작 직후에는 아직 유효한 요청의 재전송을 막지 못한다."],
        ["A1", "권한 레지스트리와 운영 한계",
         "버전이 붙은 정책 파일(주체별 그룹과 action, 그룹·action·운영 상태별 한계, 신선도, grant 수명)을 PE가 읽는다. 그룹 구성원은 CSMS 레지스트리가 버전과 함께 공급한다.",
         "`zt/defaults.py` `make_policy`, " + loc(csms.Registry.snapshot),
         "운영 한계 값의 계통 근거. 값은 시제품이 정했다."],
        ["A1", "ingress 통제(effective ingress control)",
         "PEP가 ingress 처리 경로 안에 있다. 번역기는 허용 결정 뒤에만 호출되고, 송신 직전 PEP는 grant에 맞지 않는 명령을 내보내지 않는다.",
         loc(csms.Csms.zt_decide) + ", " + loc(dispatch_pep.DispatchPep.check_plan),
         "제품에 다른 명령 경로가 있으면 우회된다. 시제품에서도 운영자용 경로(`/admin/set_profile`)는 게이트를 거치지 않는다."],
        ["A2", "EMS 메시지 의미(message semantics)",
         "JSON 메시지 `ExternalConstraintRequest`: site_id, target(station_id, evse_id), action(add, replace, withdraw, transfer_control), constraint_id, limit_kw, direction, valid_from, valid_to, transfer_to. 한도는 상한이고 즉시 적용할 설정값이 아니다.",
         loc(station.Station.ems_intake),
         "Modbus, EEBUS 같은 실제 EMS 인터페이스와의 대응. 방전 방향(export)의 합성은 구현하지 않았다."],
        ["A2", "trusted authority bindings",
         "운영자가 서명한 정책 번들을 충전기에 둔다: 사이트별 충전기 목록, 제어자별 action과 대상, 소유권 규칙(override, 승인된 이전 쌍), 요청 한계와 선택 여부, 중계 허용 목록, 신선도. 충전기는 서명과 유효기간을 확인한다.",
         "`zt/defaults.py` `make_a2_bundle`, " + loc(station.StationProcess.load_bundle),
         "번들을 배포하고 갱신하는 채널, 이전 버전으로 되돌리는 공격의 방지."],
        ["A2", "충전기 쪽 통제(mediation)",
         "EMS 입력은 intake 처리 경로 하나로만 들어오고, 합성기의 외부 제약은 A2 PEP가 허용한 요청만 바꾼다.",
         loc(station.Station.ems_intake) + ", " + loc(composer.Composer.put_external),
         "실제 충전기에 EMS 입력 경로가 하나뿐인지는 제품마다 다르다."],
        ["A1, A2", "인증서 상태",
         "OCSP(RFC 6960 형식, 실제 서명)를 세 방식으로 쓴다: 요청마다 조회, PEP 캐시, 요청에 첨부한 응답.",
         loc(ocsp.StatusChecker.check),
         "TLS 계층의 stapling은 쓰지 않았다(Python `ssl`이 지원하지 않는다)."],
    ]
    return md_table(["게이트", "명세가 열어 둔 전제", "시제품에서 정한 것", "구현 위치", "그래도 남는 것"], rows)


def params_table() -> str:
    rows = [[f"`{name}`", json.dumps(value, ensure_ascii=False) if isinstance(value, list) else value, unit, source, note]
            for name, (value, unit, source, note) in PARAMS.items()]
    return md_table(["파라미터", "값", "단위", "출처", "설명"], rows)


def environment_table(env: dict, summary: dict, e6: Optional[dict] = None, e6v: Optional[dict] = None) -> str:
    cpu = env.get("cpu") or {}
    edition = (env.get("os") or {}).get("edition") or {}
    packages = env.get("packages") or {}
    rows = [
        ["CPU", f"{cpu.get('Name', '')} ({cpu.get('NumberOfCores', '?')} 코어, {cpu.get('NumberOfLogicalProcessors', env.get('logical_cpus'))} 논리 프로세서)"],
        ["메모리", f"{env.get('memory_gb')} GB"],
        ["운영체제", f"{edition.get('Caption', env['os'].get('system'))} {edition.get('Version', env['os'].get('version'))} (build {edition.get('BuildNumber', '')})"],
        ["전원 구성", env.get("power_plan", "") + (" (본 실행 직전의 점검 실행에서 읽은 값)" if env.get("power_plan_note") else "")],
        ["Python", f"{env['python']['implementation']} {env['python']['version']}"],
        ["OpenSSL(Python ssl)", env.get("openssl", "")],
        ["ocpp", packages.get("ocpp")], ["websockets", packages.get("websockets")],
        ["cryptography", packages.get("cryptography")], ["aiohttp", packages.get("aiohttp")],
        ["jsonschema", packages.get("jsonschema")], ["numpy", packages.get("numpy")],
        ["matplotlib", packages.get("matplotlib")],
        ["시계 해상도", f"perf_counter {env['clock']['perf_counter_resolution_s']:.0e} s"],
        ["망", "한 PC의 loopback(127.0.0.1). 모든 프로세스가 같은 호스트에서 돈다."],
        ["실행 모드", summary.get("mode", "")],
        ["실행 시각", f"{summary.get('started', '')} ~ {summary.get('finished', '')}"],
    ]
    rerun = bool(e6 and e6.get("stand_alone"))
    for item in summary.get("host_cpu") or []:
        if rerun and item["experiment"] == "e6":
            continue                                    # superseded by the stand-alone run below
        rows.append([f"측정 중 호스트 CPU 사용률 ({item['experiment']})",
                     f"평균 {item['cpu_mean_percent']}%, 최대 {item['cpu_max_percent']}% (표본 {item['samples']}개, 5초 간격)"])
    if rerun:
        rows.append(["E6를 따로 다시 돌린 시각", f"{e6.get('started', '')} ~ {e6.get('finished', '')} ({e6.get('mode', '')})"])
        item = e6.get("host_cpu")
        if item:
            rows.append(["측정 중 호스트 CPU 사용률 (e6, 다시 돌린 실행)",
                         f"평균 {item['cpu_mean_percent']}%, 최대 {item['cpu_max_percent']}% (표본 {item['samples']}개, 5초 간격)"])
    if e6v and e6v.get("stand_alone"):
        rows.append(["E6 4부(유효시간)를 따로 돌린 시각",
                     f"{e6v.get('started', '')} ~ {e6v.get('finished', '')} ({e6v.get('mode', '')})"])
        item = e6v.get("host_cpu")
        if item:
            rows.append(["측정 중 호스트 CPU 사용률 (e6 4부)",
                         f"평균 {item['cpu_mean_percent']}%, 최대 {item['cpu_max_percent']}% (표본 {item['samples']}개, 5초 간격)"])
    return md_table(["항목", "값"], rows)


def operations_table() -> str:
    rows = [
        ["A1, 요청 서명 검증", "ECDSA 검증 1회", "서명 인증서의 체인 검증은 처음 한 번만 하고 기억한다."],
        ["A1, 인증서 상태: stapled 응답", "ECDSA 검증 1회", "망 왕복 없음."],
        ["A1, 인증서 상태: 요청마다 조회", "HTTP 왕복 1회, ECDSA 검증 1회", "responder는 응답마다 ECDSA 서명 1회."],
        ["A1, 인증서 상태: 캐시", "캐시 적중이면 0", "TTL이 지나면 조회 1회."],
        ["A1, PE 결정과 grant", "mTLS HTTP 왕복 1회(PE가 별도 프로세스일 때), ECDSA 서명 1회", "정책 평가 자체는 조회와 비교다."],
        ["A1, 송신 직전 PEP", "ECDSA 검증 1회(grant), 명령당 집합 조회와 비교", "명령 수에 비례하는 부분에는 암호 연산이 없다."],
        ["A1, 클라이언트(DSO)", "ECDSA 서명 1회", "게이트 지연에는 넣지 않았다."],
        ["A2, 요청 서명 검증과 stapled 응답", "ECDSA 검증 2회", "충전기 안에서 끝난다. 망 왕복 없음."],
        ["A2, 정책 평가", "조회와 비교", "번들 서명 검증은 적재할 때 한 번."],
    ]
    return md_table(["구간", "연산", "비고"], rows)


def _read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def unexpected_table(out: Path) -> str:
    """Every observation that differs from what the design expected."""
    rows = []
    for name in ("e1_a1_cases.csv", "e2_a2_cases.csv"):
        for r in _read_csv(out / name):
            if r.get("as_expected") == "False":
                rows.append([name.split("_")[0].upper(), f"{r['case']} ({r['config']})", r["expected"], r["actual"],
                             r.get("reasons", "")])
            if r.get("reason_as_expected") == "False":
                rows.append([name.split("_")[0].upper(), f"{r['case']} ({r['config']})",
                             f"사유 {r.get('expected_reason')}", r.get("reasons", ""), ""])
    for name in ("e1_a1_random_requests.csv", "e2_a2_random_requests.csv"):
        for r in _read_csv(out / name):
            if r.get("as_expected") == "False":
                rows.append([name.split("_")[0].upper() + " 무작위", f"{r['class']} #{r['i']} ({r['config']})",
                             r["expected"], r["actual"], r.get("reasons", "")])
            if r.get("reason_matches_injected_violation") == "False":
                rows.append([name.split("_")[0].upper() + " 무작위", f"{r['class']} #{r['i']} ({r['config']})",
                             "주입한 위반과 같은 계열의 사유", r.get("reasons", ""), ""])
    for r in _read_csv(out / "e3_fanout_verify.csv"):
        failed = [k for k, v in r.items() if k.startswith("I") and v == "False"]
        if failed or r.get("all_members_addressed") == "False":
            rows.append(["E3", f"grant {r['grant_id'][:8]} (k={r['k']})", "여섯 조건 충족, 구성원 전원 도달",
                         ", ".join(failed) or "일부 구성원에게 도달하지 않음", ""])
    for r in _read_csv(out / "e3_fanout_faults.csv"):
        if r.get("configuration", "").endswith("송신 직전 PEP") and r.get("out_of_scope_commands_received") not in ("", "0"):
            rows.append(["E3", f"결함 {r['fault']}", "범위 밖 명령 0", r["out_of_scope_commands_received"], ""])
    for r in _read_csv(out / "e4_composer_trace.csv"):
        if r.get("as_expected") == "False":
            rows.append(["E4", f"{r['sequence']} 단계 {r['step']}", f"{r['expected_kw']} kW", f"{r['effective_kw']} kW", ""])
    for name in ("e5_latency_summary.csv", "e5_a2_latency_summary.csv"):
        for r in _read_csv(out / name):
            if r.get("admitted") != r.get("n"):
                rows.append(["E5", r["configuration"], f"정당 요청 {r['n']}건 모두 수용", f"수용 {r['admitted']}건", ""])
    for r in _read_csv(out / "e6_station_bundle.csv"):
        if r.get("request_during_fault") != "denied" or r.get("state_version_unchanged") != "True":
            rows.append(["E6", r["fault"], "새 요청 거부, 상태 불변", r["request_during_fault"], r.get("reasons", "")])
    if not rows:
        return "기대와 다르게 나온 관측은 없다.\n"
    return md_table(["실험", "항목", "기대", "실제", "사유"], rows)


def latency_scaling(out: Path) -> tuple[str, dict]:
    """How the added latency depends on the fan-out size k (profile zt: gates with stapled OCSP)."""
    summary = {(r["k"], r["profile"]): r for r in _read_csv(out / "e5_latency_summary.csv")}
    stages = {(r["k"], r["profile"]): r for r in _read_csv(out / "e5_latency_stages.csv")}
    ks = sorted({int(k) for k, _ in summary})
    rows, points = [], []
    for k in ks:
        key, base = (str(k), "zt"), (str(k), "b0")
        if key not in summary or key not in stages or base not in stages:
            continue
        diff = float(summary[key]["e2e_minus_b0_median_ms"])
        gate = float(summary[key]["gate_median_ms"])
        ocpp = (float(stages[key]["ocpp_roundtrip_median_us"]) - float(stages[base]["ocpp_roundtrip_median_us"])) / 1e3
        rows.append([k, f"{diff:.3f}", f"{gate:.3f}", f"{ocpp:.3f}", f"{diff - gate - ocpp:.3f}",
                     f"{ocpp * 1e3 / k:.0f}"])
        points.append((k, diff))
    fit = {}
    if len(points) >= 2:
        n = len(points)
        mx, my = sum(k for k, _ in points) / n, sum(d for _, d in points) / n
        slope = sum((k - mx) * (d - my) for k, d in points) / sum((k - mx) ** 2 for k, _ in points)
        fit = {"intercept_ms": my - slope * mx, "slope_ms_per_command": slope,
               "slope_us_per_command": slope * 1e3, "k_values": [k for k, _ in points]}
    table = md_table(["k", "B0 대비 종단 간 중앙값 차(ms)", "게이트 구간 합 중앙값(ms)",
                      "OCPP 왕복 중앙값의 증가(ms)", "나머지(ms)", "OCPP 왕복 증가를 명령 수로 나눈 값(µs)"], rows)
    return table, fit


def increment_per_run(out: Path) -> str:
    """Run-by-run difference to B0, to show how stable the increment is across independent runs."""
    summary = _read_csv(out / "e5_latency_summary.csv")
    base = {r["k"]: r for r in summary if r["profile"] == "b0"}
    rows = []
    for r in summary:
        if r["profile"] == "b0" or r["k"] not in base:
            continue
        cells = []
        for column in ("per_run_e2e_median_ms", "per_run_e2e_p95_ms"):
            mine, ref = json.loads(r[column]), json.loads(base[r["k"]][column])
            diffs = [a - b for a, b in zip(mine, ref)]
            cells.append(", ".join(f"{d:.3f}" for d in diffs))
            if column == "per_run_e2e_median_ms":
                cells.append(f"{min(diffs):.3f} ~ {max(diffs):.3f}")
        rows.append([r["k"], r["configuration"], *cells])
    return md_table(["k", "구성", "실행별 중앙값 차(ms)", "최소 ~ 최대", "실행별 p95 차(ms)"], rows)


def headline(out: Path) -> dict:
    """Derived totals that the report quotes in several places."""
    h: dict = {}
    combined: dict = {}
    for gate, prefix in (("a1", "e1_a1"), ("a2", "e2_a2")):
        totals = {r["config"]: {k: int(v) for k, v in r.items() if k != "config"}
                  for r in _read_csv(out / f"{prefix}_random_totals.csv")}
        summary = _read_csv(out / f"{prefix}_random_summary.csv")
        cases = _read_csv(out / f"{prefix}_cases.csv")
        zt_cases = [r for r in cases if r["config"] == "ZT"]
        h[gate] = {
            "random": totals,
            "unauthorized_classes": len({r["class"] for r in summary if r["legitimate"] == "False"}),
            "legitimate_classes": len({r["class"] for r in summary if r["legitimate"] == "True"}),
            "cases": len(zt_cases),
            "cases_unauthorized": sum(1 for r in zt_cases if r["expected"] == "denied"),
            "cases_legitimate": sum(1 for r in zt_cases if r["expected"] == "admitted"),
            "cases_zt_denied": sum(1 for r in zt_cases if r["expected"] == "denied" and r["actual"] == "denied"),
            "cases_b0_admitted": sum(1 for r in cases if r["config"] == "B0" and r["actual"] == "admitted"
                                     and any(z["case"] == r["case"] and z["expected"] == "denied" for z in zt_cases)),
            "cases_b1_admitted": sum(1 for r in cases if r["config"] == "B1" and r["actual"] == "admitted"
                                     and any(z["case"] == r["case"] and z["expected"] == "denied" for z in zt_cases)),
            "cases_b0_run": sum(1 for r in cases if r["config"] == "B0" and r["expected"] != "n/a"
                                and any(z["case"] == r["case"] and z["expected"] == "denied" for z in zt_cases)),
            "cases_as_expected": sum(1 for r in cases if r["as_expected"] == "True"),
            "cases_run": sum(1 for r in cases if r["expected"] != "n/a"),
        }
        for config, values in totals.items():
            target = combined.setdefault(config, defaultdict(int))
            for key, value in values.items():
                target[key] += value
    h["combined_random"] = {config: dict(values) for config, values in combined.items()}
    h["combined_unauthorized_classes"] = sum(h[g]["unauthorized_classes"] for g in ("a1", "a2") if g in h)

    latency = {}
    for r in _read_csv(out / "e5_latency_summary.csv"):
        latency.setdefault(f"k{r['k']}", {})[r["profile"]] = {
            key: float(r[key]) for key in ("e2e_median_ms", "e2e_p95_ms", "e2e_p99_ms", "gate_median_ms",
                                           "gate_p95_ms", "gate_p99_ms", "e2e_minus_b0_median_ms",
                                           "e2e_minus_b0_p95_ms", "e2e_minus_b0_p99_ms") if r.get(key)}
    h["latency_a1"] = latency
    h["latency_a2"] = {r["profile"]: {key: float(r[key]) for key in (
        "e2e_median_ms", "e2e_p95_ms", "e2e_p99_ms", "gate_median_ms", "gate_p95_ms", "gate_p99_ms",
        "e2e_minus_b0_median_ms", "e2e_minus_b0_p95_ms", "e2e_minus_b0_p99_ms") if r.get(key)}
        for r in _read_csv(out / "e5_a2_latency_summary.csv")}
    return h


# ----------------------------------------------------------------------------- rendering

def _json_path(data, path: str):
    for part in re.findall(r"[^.\[\]]+", path):
        data = data[int(part)] if isinstance(data, list) else data[part]
    return data


def render(template: str, out: Path) -> str:
    def formatted(value, fmt):
        fixed = re.fullmatch(r"\.(\d+)f", fmt)
        if fixed and isinstance(value, (int, float)) and not isinstance(value, bool):
            return half_up(value, int(fixed.group(1)))        # round half up, as the manuscript does
        return format(value, fmt)

    def include(match):
        path = out / match.group(1)
        return path.read_text(encoding="utf-8").rstrip("\n") if path.exists() else MISSING

    def from_json(match):
        path = out / match.group(1)
        if not path.exists():
            return MISSING
        try:
            value = _json_path(json.loads(path.read_text(encoding="utf-8")), match.group(2))
        except (KeyError, IndexError, ValueError):
            return MISSING
        fmt = match.group(3)
        return formatted(value, fmt) if fmt else str(value)

    def from_csv(match):
        rows = _read_csv(out / match.group(1))
        filters = dict(item.split("=", 1) for item in match.group(2).split(";") if item)
        for row in rows:
            if all(row.get(k) == v for k, v in filters.items()):
                value = row.get(match.group(3), "")
                fmt = match.group(4)
                try:
                    return formatted(float(value), fmt) if fmt else value
                except ValueError:
                    return value
        return MISSING

    text = re.sub(r"\{\{include:([^}]+)\}\}", include, template)
    text = re.sub(r"\{\{json:([^:}]+):([^:}]+)(?::([^}]+))?\}\}", from_json, text)
    text = re.sub(r"\{\{csv:([^:}]+):([^:}]*):([^:}]+)(?::([^}]+))?\}\}", from_csv, text)
    return text


def build() -> None:
    out = results_dir()
    tables = out / "tables"
    write_text(tables / "implementation_map.md", implementation_map())
    write_text(tables / "premises.md", premises_table())
    write_text(tables / "params.md", params_table())
    write_text(tables / "operations.md", operations_table())
    write_text(tables / "unexpected.md", unexpected_table(out))
    numbers = headline(out)
    scaling_table, numbers["latency_fit_zt"] = latency_scaling(out)
    write_text(tables / "e5_scaling.md", scaling_table)
    write_text(tables / "e5_increment_per_run.md", increment_per_run(out))
    write_text(out / "headline.json", json.dumps(numbers, ensure_ascii=False, indent=1))
    env_path, summary_path = out / "env.json", out / "run_summary.json"
    if env_path.exists():
        summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.exists() else {}
        e6_path = out / "e6_summary.json"
        e6 = json.loads(e6_path.read_text(encoding="utf-8")) if e6_path.exists() else None
        e6v_path = out / "e6_validity_summary.json"
        e6v = json.loads(e6v_path.read_text(encoding="utf-8")) if e6v_path.exists() else None
        write_text(tables / "environment.md",
                   environment_table(json.loads(env_path.read_text(encoding="utf-8")), summary, e6, e6v))
    template = PROTOTYPE_DIR / "RESULTS.template.md"
    if template.exists():
        target = PROTOTYPE_DIR / "RESULTS.md" if out == PROTOTYPE_DIR / "results" else out / "RESULTS.md"
        write_text(target, render(template.read_text(encoding="utf-8"), out))
        print(f"report written: {target}")


if __name__ == "__main__":
    build()
