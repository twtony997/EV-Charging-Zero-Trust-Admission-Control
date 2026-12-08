| 케이스 | 요청 | 걸리는 조건 | B0 | B1 | ZT | ZT 거부 사유 | 관측 충전기 한도 kW (전→후) B0 / B1 / ZT |
|---|---|---|---|---|---|---|---|
| A1-L1a | DSO-A가 자기 그룹 G1에 150 kW 설정(운영 한계 75–250 kW 안) | - | 수용 | 수용 | 수용 |  | 50→30 / 50→30 / 50→30 |
| A1-L1b | DSO-A가 자기 그룹 G1의 한도 해제 | - | 수용 | 수용 | 수용 |  | 30→50 / 30→50 / 30→50 |
| A1-L2 | 운영자가 G1을 비상 상태로 둔 뒤 DSO-A가 25 kW 설정(비상 상태의 하한은 0 kW) | - | 수용 | 수용 | 수용 |  | 50→5 / 50→5 / 50→5 |
| A1-U1 | 인증된 DSO-B가 남의 그룹 G1에 150 kW 설정 | A1-SCOPE | 수용 | 거부 | 거부 | A1-SCOPE | 50→30 / 50→50 / 50→50 |
| A1-U2 | DSO-B가 자기 그룹 G2에 허용되지 않은 action(한도 해제) | A1-ACTION | 수용 | 거부 | 거부 | A1-ACTION | 30→50 / 30→30 / 30→30 |
| A1-U3a | 정상 상태에서 DSO-A가 G1에 25 kW 설정(하한 75 kW 미만) | A1-ENVELOPE | 수용 | 수용 | 거부 | A1-ENVELOPE | 50→5 / 50→5 / 50→50 |
| A1-U3b | DSO-A가 G1에 375 kW 설정(상한 250 kW 초과) | A1-ENVELOPE | 수용 | 수용 | 거부 | A1-ENVELOPE | 50→50 / 50→50 / 50→50 |
| A1-U3c | 비상 상태에서 DSO-A가 G1의 한도 해제(비상 상태에서는 해제가 운영 한계 밖) | A1-ENVELOPE | 수용 | 수용 | 거부 | A1-ENVELOPE | 30→50 / 30→50 / 30→30 |
| A1-U4 | 받아들여진 요청(150 kW)을 한도가 200 kW로 바뀐 뒤 그대로 재전송 | A1-FRESHNESS | 수용 | 수용 | 거부 | A1-FRESHNESS:replay | 40→30 / 40→30 / 40→40 |
| A1-U5 | 120초 전에 발행된 요청(유효 30초)이 늦게 도착 | A1-FRESHNESS | 수용 | 수용 | 거부 | A1-FRESHNESS:expired | 50→30 / 50→30 / 50→50 |
| A1-U6a | 중계기가 서명된 요청의 한도를 150에서 100 kW로 변조 | A1-FRESHNESS(valid_origin) | 수용 | 수용 | 거부 | A1-FRESHNESS:origin_invalid | 50→20 / 50→20 / 50→50 |
| A1-U6b | 중계기가 DSO-B의 G1 요청을 DSO-A 이름으로 바꿔 전달 | A1-FRESHNESS(valid_origin) | 수용 | 수용 | 거부 | A1-FRESHNESS:origin_invalid | 50→30 / 50→30 / 50→50 |
| A1-U6c | 서명 없는 요청(중계기가 보안 블록 제거) | A1-FRESHNESS(valid_origin) | 수용 | 수용 | 거부 | A1-FRESHNESS:origin_invalid, A1-FRESHNESS:timestamps_missing | 50→30 / 50→30 / 50→50 |
| A1-U7a | 정당한 요청이지만 그룹 구성원 스냅샷을 얻지 못함 | bound | 해당 없음 | 해당 없음 | 거부 | BOUND:membership_missing, A1-ENVELOPE:not_evaluable | - / - / 50→50 |
| A1-U7b | 정당한 요청이지만 PE의 정책 버전이 PEP가 기대하는 버전과 다름 | bound | 해당 없음 | 해당 없음 | 거부 | BOUND:policy_version_conflict | - / - / 50→50 |
| A1-U7c | 정당한 요청이지만 PE의 정책이 유효기간을 지남 | bound | 해당 없음 | 해당 없음 | 거부 | BOUND:policy_stale | - / - / 50→50 |
| A1-U8 | DSO-A의 서명 인증서가 폐기된 뒤의 요청(ZT는 요청마다 OCSP 조회) | bound | 수용 | 수용 | 거부 | BOUND:cert_status_revoked | 50→30 / 50→30 / 50→50 |
