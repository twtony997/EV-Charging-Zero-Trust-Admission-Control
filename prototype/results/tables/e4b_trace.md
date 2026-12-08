| 단계 | 주체 | 사건 | 결정 | 재계산(원인) | 상태 버전 | 유효 한도 kW | OCPP로 읽은 한도 kW | 한도를 정한 항목 | 활성 외부 제약(소유자, 값) | CSMS에 보고 |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | CSMS | 사이트 한도 100 kW 설정(ChargingStationMaxProfile) | - | 예 (csms_profile_set) | 5→6 | 100 | 100 | csms:ChargingStationMaxProfile | 없음 | - |
| 2 | EMS-A | 제약 c1 60 kW 추가 | 수용 | 예 (constraint_admitted) | 6→7 | 60 | 60 | external:c1 | c1: ems-a, 60 kW | NotifyChargingLimit 60 kW |
| 3 | EMS-C | 제약 c2 40 kW 추가(유효 3초) | 수용 | 예 (constraint_admitted) | 7→8 | 40 | 40 | external:c2 | c1: ems-a, 60 kW; c2: ems-c, 40 kW, 만료 있음 | NotifyChargingLimit 40 kW |
| 4 | EMS-C | EMS-A의 제약 c1을 95 kW로 교체 요청 | 거부 (A2-PRECEDENCE:not_owner) | 아니오 | 8→8 | 40 | 40 | external:c2 | c1: ems-a, 60 kW; c2: ems-c, 40 kW, 만료 있음 | - |
| 5 | 타이머 | 제약 c2의 유효기간 종료 | - | 예 (validity_boundary) | 8→9 | 60 | 60 | external:c1 | c1: ems-a, 60 kW | NotifyChargingLimit 60 kW |
| 6 | EMS-A | 자기 제약 c1을 80 kW로 교체 | 수용 | 예 (constraint_replaced) | 9→10 | 80 | 80 | external:c1 | c1: ems-a, 80 kW | NotifyChargingLimit 80 kW |
| 7 | CSMS | 사이트 한도 70 kW 설정(ChargingStationMaxProfile) | - | 예 (csms_profile_set) | 10→11 | 70 | 70 | csms:ChargingStationMaxProfile | c1: ems-a, 80 kW | - |
| 8 | EMS-A | 자기 제약 c1 철회 | 수용 | 예 (constraint_withdrawn) | 11→12 | 70 | 70 | csms:ChargingStationMaxProfile | 없음 | ClearedChargingLimit |
| 9 | CSMS | 사이트 한도 100 kW 설정(ChargingStationMaxProfile) | - | 예 (csms_profile_set) | 12→13 | 100 | 100 | csms:ChargingStationMaxProfile | 없음 | - |
