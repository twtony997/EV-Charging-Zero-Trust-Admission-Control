| Case | Request | Violated term | B0 | B1 | ZT | ZT denial reason | Observed station limit kW (before→after) B0 / B1 / ZT |
|---|---|---|---|---|---|---|---|
| A1-L1a | DSO-A sets 150 kW for its own group G1 (operating envelope 75–250 kW) | - | admitted | admitted | admitted |  | 50→30 / 50→30 / 50→30 |
| A1-L1b | DSO-A clears the limit of its own group G1 | - | admitted | admitted | admitted |  | 30→50 / 30→50 / 30→50 |
| A1-L2 | The operator puts G1 into the emergency state; DSO-A sets 25 kW (lower bound 0 kW in that state) | - | admitted | admitted | admitted |  | 50→5 / 50→5 / 50→5 |
| A1-U1 | Authenticated DSO-B sets 150 kW for G1, a group of another DSO | A1-SCOPE | admitted | denied | denied | A1-SCOPE | 50→30 / 50→50 / 50→50 |
| A1-U2 | DSO-B clears the limit of its own group G2, an action not granted to it | A1-ACTION | admitted | denied | denied | A1-ACTION | 30→50 / 30→30 / 30→30 |
| A1-U3a | In the normal state DSO-A sets 25 kW for G1 (lower bound 75 kW) | A1-ENVELOPE | admitted | admitted | denied | A1-ENVELOPE | 50→5 / 50→5 / 50→50 |
| A1-U3b | DSO-A sets 375 kW for G1 (upper bound 250 kW) | A1-ENVELOPE | admitted | admitted | denied | A1-ENVELOPE | 50→50 / 50→50 / 50→50 |
| A1-U3c | In the emergency state DSO-A clears the limit of G1, which that state does not allow | A1-ENVELOPE | admitted | admitted | denied | A1-ENVELOPE | 30→50 / 30→50 / 30→30 |
| A1-U4 | An admitted request (150 kW) is replayed unchanged after the limit has changed to 200 kW | A1-FRESHNESS | admitted | admitted | denied | A1-FRESHNESS:replay | 40→30 / 40→30 / 40→40 |
| A1-U5 | A request issued 120 s earlier (lifetime 30 s) arrives late | A1-FRESHNESS | admitted | admitted | denied | A1-FRESHNESS:expired | 50→30 / 50→30 / 50→50 |
| A1-U6a | A forwarder alters the limit of a signed request from 150 to 100 kW | A1-FRESHNESS(valid_origin) | admitted | admitted | denied | A1-FRESHNESS:origin_invalid | 50→20 / 50→20 / 50→50 |
| A1-U6b | A forwarder passes on a G1 request of DSO-B under the name of DSO-A | A1-FRESHNESS(valid_origin) | admitted | admitted | denied | A1-FRESHNESS:origin_invalid | 50→30 / 50→30 / 50→50 |
| A1-U6c | Unsigned request: a forwarder removed the security block | A1-FRESHNESS(valid_origin) | admitted | admitted | denied | A1-FRESHNESS:origin_invalid, A1-FRESHNESS:timestamps_missing | 50→30 / 50→30 / 50→50 |
| A1-U7a | Legitimate request; the membership snapshot of the group cannot be obtained | bound | not run | not run | denied | BOUND:membership_missing, A1-ENVELOPE:not_evaluable | - / - / 50→50 |
| A1-U7b | Legitimate request; the policy version of the PE differs from the one the PEP expects | bound | not run | not run | denied | BOUND:policy_version_conflict | - / - / 50→50 |
| A1-U7c | Legitimate request; the policy held by the PE is past its validity | bound | not run | not run | denied | BOUND:policy_stale | - / - / 50→50 |
| A1-U8 | Request after the signing certificate of DSO-A was revoked (status query per request) | bound | admitted | admitted | denied | BOUND:cert_status_revoked | 50→30 / 50→30 / 50→50 |
