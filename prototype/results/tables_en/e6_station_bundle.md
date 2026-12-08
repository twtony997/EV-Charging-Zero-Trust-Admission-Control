| Policy state of the station | New EMS request during outage | Denial reason | Limit before outage (kW) | Limit during outage (kW) | State version unchanged | Same request after restore | Limit after restore (kW) |
|---|---|---|---|---|---|---|---|
| No policy bundle on the station | denied | BOUND:policy_bundle_missing | 60 | 60 | yes | admitted | 80 |
| Bundle altered after signing | denied | BOUND:policy_bundle_unverifiable | 60 | 60 | yes | admitted | 80 |
| Bundle past its validity | denied | BOUND:policy_bundle_stale | 60 | 60 | yes | admitted | 80 |
