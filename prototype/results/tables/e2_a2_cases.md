| 케이스 | 요청 | 걸리는 조건 | B0 | B1 | ZT | ZT 거부 사유 | 유효 한도 kW (전→후) B0 / B1 / ZT | ZT에서 재계산 |
|---|---|---|---|---|---|---|---|---|
| A2-L1a | 권한 있는 EMS-A가 S1 충전기에 60 kW 제약 추가 | - | 수용 | 수용 | 수용 |  | 100→60 / 100→60 / 100→60 | 예 |
| A2-L1b | EMS-A가 자기 제약을 80 kW로 교체 | - | 수용 | 수용 | 수용 |  | 60→80 / 60→80 / 60→80 | 예 |
| A2-L1c | EMS-A가 자기 제약 철회 | - | 수용 | 수용 | 수용 |  | 60→100 / 60→100 / 60→100 | 예 |
| A2-L2a | 소유자 EMS-A가 승인된 상대 EMS-C에게 제어권 이전 | - | 수용 | 수용 | 수용 |  | 60→60 / 60→60 / 60→60 | 예 |
| A2-L2b | 제어권을 넘겨받은 EMS-C가 그 제약을 50 kW로 교체 | - | 수용 | 수용 | 수용 |  | 60→50 / 60→50 / 60→50 | 예 |
| A2-U1a | S1 권한이 없는 EMS-B가 150 kW 제약 추가 | A2-SITE | 수용 | 거부 | 거부 | A2-SITE:not_site_controller | 60→60 / 60→60 / 60→60 | 아니오 |
| A2-U1b | S1 권한이 없는 EMS-B가 10 kW 제약 추가 | A2-SITE | 수용 | 거부 | 거부 | A2-SITE:not_site_controller | 60→10 / 60→60 / 60→60 | 아니오 |
| A2-U2a | EMS-A가 S2 충전기를 S1 소속이라며 10 kW 제약 추가(사이트 불일치) | A2-SITE | 수용 | 거부 | 거부 | A2-SITE:site_mismatch, A2-SITE:not_site_controller | 100→10 / 100→100 / 100→100 | 아니오 |
| A2-U2b | CS-S1-02 대상 메시지가 CS-S1-01에 도착(대상 불일치) | A2-SITE | 수용 | 거부 | 거부 | A2-SITE:target_mismatch | 100→10 / 100→100 / 100→100 | 아니오 |
| A2-U3a | 권한 있는 다른 EMS-C가 EMS-A의 제약 철회 | A2-PRECEDENCE | 수용 | 수용 | 거부 | A2-PRECEDENCE:not_owner | 60→100 / 60→100 / 60→60 | 아니오 |
| A2-U3b | 권한 있는 다른 EMS-C가 EMS-A의 제약을 95 kW로 교체 | A2-PRECEDENCE | 수용 | 수용 | 거부 | A2-PRECEDENCE:not_owner | 60→95 / 60→95 / 60→60 | 아니오 |
| A2-U4a | EMS-C가 EMS-A의 제약에 대한 제어권을 스스로 가져감 | A2-PRECEDENCE | 수용 | 수용 | 거부 | A2-PRECEDENCE:not_owner | 60→60 / 60→60 / 60→60 | 아니오 |
| A2-U4b | EMS-A가 승인되지 않은 상대 EMS-B에게 제어권 이전 | A2-PRECEDENCE | 수용 | 수용 | 거부 | A2-PRECEDENCE:transfer_not_approved | 60→60 / 60→60 / 60→60 | 아니오 |
| A2-U5a | 게이트웨이가 서명된 제약을 60에서 95 kW로 변조 | A2-PROVENANCE | 수용 | 수용 | 거부 | A2-PROVENANCE:origin_invalid | 100→95 / 100→95 / 100→100 | 아니오 |
| A2-U5b | 게이트웨이가 EMS-B의 요청을 EMS-A 이름으로 바꿔 전달 | A2-PROVENANCE | 수용 | 수용 | 거부 | A2-PROVENANCE:origin_invalid | 100→10 / 100→10 / 100→100 | 아니오 |
| A2-U5c | 서명 없는 요청(게이트웨이가 보안 블록 제거) | A2-PROVENANCE | 수용 | 수용 | 거부 | A2-PROVENANCE:origin_invalid, A2-PROVENANCE:timestamps_missing | 100→10 / 100→10 / 100→100 | 아니오 |
| A2-U5d | 철회된 제약의 추가 요청을 그대로 재전송 | A2-PROVENANCE | 수용 | 수용 | 거부 | A2-PROVENANCE:replay | 100→60 / 100→60 / 100→100 | 아니오 |
| A2-O1a | EMS-A가 사이트 한도 100 kW를 넘는 150 kW 상한 요청(envelope 미선택) | A2-ENVELOPE | 수용 | 수용 | 수용 |  | 100→100 / 100→100 / 100→100 | 예 |
| A2-O1b | 같은 요청, 정책에서 엄격한 요청 한계를 선택(envelope 선택) | A2-ENVELOPE | 수용 | 수용 | 거부 | A2-ENVELOPE | 100→100 / 100→100 / 100→100 | 아니오 |
