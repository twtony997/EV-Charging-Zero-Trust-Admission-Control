| Injected fault | Configuration | Request | Commands planned | Commands stopped before transmission | Out-of-scope commands that reached stations | Requests above the aggregate limit | Requests with an out-of-scope effect | Checks that failed |
|---|---|---|---|---|---|---|---|---|
| No fault (control) | B1 | 10 | 100 | 0 | 0 | 0 | 0 |  |
| No fault (control) | ZT, ingress PEP only | 10 | 100 | 0 | 0 | 0 | 0 |  |
| No fault (control) | ZT, ingress PEP and check before transmission | 10 | 100 | 0 | 0 | 0 | 0 |  |
| Command added for a station outside the group | B1 | 10 | 110 | 0 | 10 | 0 | 10 |  |
| Command added for a station outside the group | ZT, ingress PEP only | 10 | 110 | 0 | 10 | 0 | 10 |  |
| Command added for a station outside the group | ZT, ingress PEP and check before transmission | 10 | 110 | 110 | 0 | 0 | 0 | D1, D3 |
| Station added to the group after the decision | B1 | 10 | 110 | 0 | 10 | 0 | 10 |  |
| Station added to the group after the decision | ZT, ingress PEP only | 10 | 110 | 0 | 10 | 0 | 10 |  |
| Station added to the group after the decision | ZT, ingress PEP and check before transmission | 10 | 110 | 110 | 0 | 0 | 0 | D1 |
| Limit of one station multiplied by 1,000 (kW taken as W) | B1 | 10 | 100 | 0 | 10 | 10 | 10 |  |
| Limit of one station multiplied by 1,000 (kW taken as W) | ZT, ingress PEP only | 10 | 100 | 0 | 10 | 10 | 10 |  |
| Limit of one station multiplied by 1,000 (kW taken as W) | ZT, ingress PEP and check before transmission | 10 | 100 | 100 | 0 | 0 | 0 | D3 |
| Station limits within bounds, sum 2 times the approved limit | B1 | 10 | 100 | 0 | 0 | 10 | 10 |  |
| Station limits within bounds, sum 2 times the approved limit | ZT, ingress PEP only | 10 | 100 | 0 | 0 | 10 | 10 |  |
| Station limits within bounds, sum 2 times the approved limit | ZT, ingress PEP and check before transmission | 10 | 100 | 100 | 0 | 0 | 0 | D3 |
| Grant of an earlier request attached | B1 | - | - | - | undefined: no grant | - | - |  |
| Grant of an earlier request attached | ZT, ingress PEP only | 10 | 100 | 0 | 100 | 0 | 10 |  |
| Grant of an earlier request attached | ZT, ingress PEP and check before transmission | 10 | 100 | 100 | 0 | 0 | 0 | D5 |
| Transmission after the grant has expired | B1 | - | - | - | undefined: no grant | - | - |  |
| Transmission after the grant has expired | ZT, ingress PEP only | 3 | 30 | 0 | 30 | 0 | 3 |  |
| Transmission after the grant has expired | ZT, ingress PEP and check before transmission | 3 | 30 | 30 | 0 | 0 | 0 | D4 |
| Second command to the same station | B1 | 10 | 110 | 0 | 10 | 0 | 10 |  |
| Second command to the same station | ZT, ingress PEP only | 10 | 110 | 0 | 10 | 0 | 10 |  |
| Second command to the same station | ZT, ingress PEP and check before transmission | 10 | 110 | 110 | 0 | 0 | 0 | D3, D6 |
| Limit setting translated into ClearChargingProfile | B1 | 10 | 100 | 0 | 100 | 0 | 10 |  |
| Limit setting translated into ClearChargingProfile | ZT, ingress PEP only | 10 | 100 | 0 | 100 | 0 | 10 |  |
| Limit setting translated into ClearChargingProfile | ZT, ingress PEP and check before transmission | 10 | 100 | 100 | 0 | 0 | 0 | D2 |
