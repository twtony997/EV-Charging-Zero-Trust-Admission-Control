| Scenario | Legitimate admitted in normal phase (%) | Legitimate admitted / sent in outage | Legitimate admitted in outage (%) | Legitimate admitted in recovery (%) | Unauthorized admitted / sent in outage | Below-floor requests admitted / sent in outage: reduction, raise | Time to first denial (s) | Denial response median / p95 / max (ms) | First normal admission after restart (s) | Station limit during outage (kW) |
|---|---|---|---|---|---|---|---|---|---|---|
| PE stopped, F1 | 100.0 | 0 / 240 | 0.0 | 96.0 | 0 / 120 | 0 / 80, 0 / 80 | 0.001 | 1.6 / 259.6 / 271.9 | 0.785 | 29 |
| PE stopped, F2 | 100.0 | 118 / 240 | 49.2 | 97.8 | 10 / 120 | 0 / 80, 0 / 80 | 0.044 | 1.6 / 260.8 / 359.8 | 0.737 | 20 values, 24.5376~25.9624 |
| PE stopped, F2b | 100.0 | 157 / 240 | 65.4 | 98.0 | 20 / 120 | 0 / 80, 0 / 80 | 0.043 | 1.6 / 258.6 / 260.2 | 0.689 | 20 values, 24.5376~30.3876 |
| PE stopped, F3 | 100.0 | 240 / 240 | 100.0 | 100.0 | 120 / 120 | 80 / 80, 80 / 80 |  |  | 0.693 | 20 values, 24.5376~30.3876 |
| OCSP stopped, query per request, F1 | 100.0 | 0 / 240 | 0.0 | 95.8 | 0 / 120 | 0 / 80, 0 / 80 | 0.001 | 2.1 / 260.4 / 262.6 | 0.843 | 29 |
| OCSP stopped, cache TTL 10 s, F1 | 100.0 | 1 / 240 | 0.4 | 93.5 | 0 / 120 | 0 / 80, 0 / 80 | 0.058 | 2.1 / 263.0 / 265.3 | 1.296 | 25.9624 |
| OCSP stopped, stapled valid 30 s, F1 | 100.0 | 240 / 240 | 100.0 | 73.8 | 0 / 120 | 0 / 80, 0 / 80 |  |  | 0.0 | 20 values, 24.5376~25.9624 |
| OCSP stopped, query per request, F2 | 100.0 | 120 / 240 | 50.0 | 97.5 | 1 / 120 | 0 / 80, 0 / 80 | 0.059 | 2.2 / 263.5 / 264.9 | 0.788 | 20 values, 24.5376~25.9624 |
| OCSP stopped, query per request, F2b | 100.0 | 159 / 240 | 66.3 | 98.8 | 1 / 120 | 0 / 80, 0 / 80 | 0.043 | 2.2 / 262.4 / 264.1 | 0.742 | 20 values, 24.5376~29.9 |
