| 단계 | 주체 | 사건 | 결정 | 재계산(원인) | 상태 버전 | 유효 한도 kW | OCPP로 읽은 한도 kW | 한도를 정한 항목 | 활성 외부 제약(소유자, 값) | CSMS에 보고 |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | CSMS | 사이트 한도 100 kW 설정(ChargingStationMaxProfile) | - | 예 (csms_profile_set) | 1→2 | 100 | 100 | csms:ChargingStationMaxProfile | 없음 | - |
| 2 | EMS-A | 제약 c1 60 kW 추가 | 수용 | 예 (constraint_admitted) | 2→3 | 60 | 60 | external:c1 | c1: ems-a, 60 kW | NotifyChargingLimit 60 kW |
| 3 | EMS-B | 제약 c2 150 kW 추가 요청(S1 권한 없음) | 거부 (A2-SITE:not_site_controller) | 아니오 | 3→3 | 60 | 60 | external:c1 | c1: ems-a, 60 kW | - |
| 4 | EMS-B | EMS-A의 제약 c1 철회 요청 | 거부 (A2-SITE:not_site_controller, A2-PRECEDENCE:not_owner) | 아니오 | 3→3 | 60 | 60 | external:c1 | c1: ems-a, 60 kW | - |
| 5 | EMS-A | 자기 제약 c1 철회 | 수용 | 예 (constraint_withdrawn) | 3→4 | 100 | 100 | csms:ChargingStationMaxProfile | 없음 | ClearedChargingLimit |
