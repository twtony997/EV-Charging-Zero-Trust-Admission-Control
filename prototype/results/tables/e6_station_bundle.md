| 충전기 정책 상태 | 장애 중 새 EMS 요청 | 거부 사유 | 장애 전 한도 kW | 장애 중 한도 kW | 상태 버전 불변 | 복원 뒤 같은 요청 | 복원 뒤 한도 kW |
|---|---|---|---|---|---|---|---|
| 정책 번들 없음 | denied | BOUND:policy_bundle_missing | 60 | 60 | 예 | admitted | 80 |
| 서명 뒤 본문이 바뀐 번들 | denied | BOUND:policy_bundle_unverifiable | 60 | 60 | 예 | admitted | 80 |
| 유효기간이 지난 번들 | denied | BOUND:policy_bundle_stale | 60 | 60 | 예 | admitted | 80 |
