| 인증서 상태 확인 방식 | 폐기 뒤 보낸 요청 | 그중 수용 | 폐기부터 첫 거부까지(초) | 거부 사유 |
|---|---|---|---|---|
| 요청마다 조회 | 1 | 0 | 0.0 | BOUND:cert_status_revoked |
| 캐시 TTL 10초 | 51 | 50 | 5.002 | BOUND:cert_status_revoked |
| stapled 유효 30초 | 335 | 334 | 33.395 | BOUND:cert_status_stale |
