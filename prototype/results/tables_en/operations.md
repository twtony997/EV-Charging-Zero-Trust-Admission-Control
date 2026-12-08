| Phase | Operations | Remark |
|---|---|---|
| A1, signature of the request | 1 ECDSA verification | Chain of the signing certificate verified once and kept. |
| A1, certificate status, stapled response | 1 ECDSA verification | No network round trip. |
| A1, certificate status, query per request | 1 HTTP round trip, 1 ECDSA verification | The responder signs every response (1 ECDSA signature). |
| A1, certificate status, status cache | none on a cache hit | One query when the entry has expired. |
| A1, policy decision and grant | 1 mutual-TLS HTTP round trip (separate PE), 1 ECDSA signature | The evaluation itself consists of look-ups and comparisons. |
| A1, check before transmission | 1 ECDSA verification (grant); per command only set look-ups and comparisons | The part proportional to the number of commands contains no cryptographic operation. |
| A1, DSO client | 1 ECDSA signature | Not part of the measured latency. |
| A2, signature and stapled response | 2 ECDSA verifications | Inside the station, no network round trip. |
| A2, policy evaluation | look-ups and comparisons | Bundle signature verified once when loaded. |
