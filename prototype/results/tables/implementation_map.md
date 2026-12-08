| 게이트 | 항 | Table S14 레코드 | 구현(파일:행, 함수) | 입력 속성 | 속성을 공급하는 구성요소 |
|---|---|---|---|---|---|
| A1 | baseline_1(x) | 공통 계약 | `zt/policy_a1.py:53-65` `baseline_1` | TLS 상대 인증 여부, 스키마 검증 결과, 요청 action | CSMS ingress의 TLS 종단, JSON Schema 검증기(`zt/csms.py:698-819` `Csms.ingress`) |
| A1 | bound_1(x) | 공통 계약 | `zt/policy_a1.py:68-101` `bound_1`, `zt/contract.py:145-154` `cert_status_term` | 정책 유효기간과 버전, PEP가 기대하는 정책 버전, 그룹 구성원 스냅샷과 버전, 운영 상태, envelope 바인딩, 인증서 상태 증거 | PE의 정책 저장소, PEP 설정, CSMS 그룹 레지스트리, 운영자 설정, OCSP(`zt/ocsp.py:199-228` `StatusChecker.check`) |
| A1 | scope(d,g,a) | A1-SCOPE, A1-ACTION | `zt/policy_a1.py:106-121` `scope` | 주체 d(검증된 서명자), 대상 그룹 g, action a, 주체별 그룹·action 권한 | 정보 어댑터의 출처 검증(`zt/sigenv.py:96-141` `OriginVerifier.verify`), 서명된 요청 본문, PE 정책 저장소(a1.subjects) |
| A1 | inBound(l,g,a) | A1-ENVELOPE | `zt/policy_a1.py:134-168` `in_bound` | 요청 한도와 방향, 유효 구간, 그룹 정격 합계, 운영 상태, 운영 한계(하한·상한 비율, 최대 기간) | 서명된 요청 본문, CSMS 그룹 레지스트리(구성원 정격), 운영자 설정, PE 정책 저장소(a1.envelopes) |
| A1 | freshIfRequired(x) | A1-FRESHNESS | `zt/policy_a1.py:171-181` `fresh_if_required`, `zt/contract.py:92-103` `origin_term`, `zt/contract.py:106-142` `freshness_terms` | 서명 검증 결과와 서명자, TLS 상대, 중계 허용 목록, 발행·만료 시각, 기준 시계, nonce의 재전송 여부 | 정보 어댑터, TLS 종단, PE 정책(a1.forwarders, a1.freshness), PE의 시계, PEP의 재전송 캐시(`zt/sigenv.py:168-177` `ReplayCache.check_and_add`) |
| A1 | grant 발급(PA) | - | `zt/grant.py:26-56` `issue_grant`, `zt/pe_service.py:42-65` `PolicyEngine.decide_a1` | 결정 ID, 정책 버전, 주체, 요청 해시, 구성원 스냅샷, action과 OCPP 대응, 한도, 유효기간 | PE의 결정, CSMS 그룹 레지스트리 스냅샷, PA 서명 키 |
| A1 | 송신 직전 검사 D1-D6 | - | `zt/dispatch_pep.py:169-203` `DispatchPep._check`, `zt/dispatch_pep.py:103-165` `DispatchPep.open` | grant(서명 검증 뒤), 번역된 명령의 대상·OCPP 메시지·한도·유효 구간·grant ID·요청 해시, 사용 기록 | PA가 서명한 grant, 번역기 출력(`zt/csms.py:316-361` `Csms.translate`), PEP의 사용 기록 |
| A2 | baseline_2(x) | 공통 계약 | `zt/policy_a2.py:44-57` `baseline_2` | TLS 상대 인증 여부, 스키마 검증 결과, 요청 action | 충전기 EMS 입력의 TLS 종단, JSON Schema 검증기(`zt/station.py:228-374` `Station.ems_intake`) |
| A2 | bound_2(x) | 공통 계약 | `zt/policy_a2.py:60-83` `bound_2` | 운영자 정책 번들의 존재·서명·유효기간, 충전기의 사이트 소속, 대상 제약의 존재, 인증서 상태 증거 | 운영자가 서명한 번들(`zt/station.py:417-428` `StationProcess.load_bundle`), 충전기에 설정된 소속, 합성기 상태, OCSP |
| A2 | EMSAuthority(d,site,target,a) | A2-SITE | `zt/policy_a2.py:88-119` `ems_authority` | 주체 d, 메시지의 사이트와 대상, 충전기 자신의 사이트와 ID, 사이트별 제어자 권한 | 출처 검증, 서명된 요청 본문, 충전기에 설정된 소속, 운영자 번들(sites.controllers) |
| A2 | originBound(x) | A2-PROVENANCE | `zt/policy_a2.py:122-130` `origin_bound`, `zt/contract.py:92-103` `origin_term` | 서명 검증 결과와 서명자, TLS 상대, 중계 허용 목록 | 출처 검증, TLS 종단, 운영자 번들(forwarders) |
| A2 | authorityChangeAllowed(x) | A2-PRECEDENCE | `zt/policy_a2.py:133-167` `authority_change_allowed` | 주체 d, action, 대상 제약의 현재 소유자, 이전 상대, 소유권 규칙(override, 승인된 이전 쌍) | 출처 검증, 요청 본문, 합성기의 활성 제약 표, 운영자 번들(sites.ownership) |
| A2 | freshIfRequired(x) | A2-PROVENANCE | `zt/policy_a2.py:170-179` `fresh_if_required`, `zt/contract.py:106-142` `freshness_terms` | 발행·만료 시각, 기준 시계, nonce의 재전송 여부 | 서명된 요청 본문, 충전기의 시계, 충전기의 재전송 캐시 |
| A2 | envelopeIfSelected(x) | A2-ENVELOPE | `zt/policy_a2.py:182-207` `envelope_if_selected` | 선택 여부, 요청 상한과 방향, 유효 구간, 사이트의 요청 한계 | 운영자 번들(sites.request_envelope), 요청 본문 |
| A1, A2 | allow = baseline AND bound AND pi | 식 (allow) | `zt/contract.py:79-83` `decide` | 위 항의 평가 결과 전부 | PE(A1), 충전기의 A2 PEP |
| A2 | 합성과 재계산 | - | `zt/composer.py:125-167` `Composer.recompute` | CSMS 프로파일, 수용된 외부 제약, 유효 구간, 정격 | OCPP SetChargingProfile, A2 PEP가 넘긴 제약 |
