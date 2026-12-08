| Parameter | Value | Unit | Source | Description |
|---|---|---|---|---|
| `crypto.signature` | ECDSA P-256 with SHA-256 |  | prototype choice | certificates, request signatures, grants, policy bundle, OCSP responses |
| `tls.minimum_version` | TLS 1.2 |  | OCPP 2.0.1 Part 2 | OCPP 2.0.1 Part 2 A00.FR.313/.416 (TLS 1.2 or above); the stack negotiates TLS 1.3 |
| `ocpp.security_profile` | 3 |  | OCPP 2.0.1 Part 2 | TLS with client-side certificates, Part 2 Section 1.3 |
| `ocpp.response_timeout_s` | 10 | s | prototype choice | time a CALL waits for its CALLRESULT |
| `ocpp.schema_validation` | thread pool |  | library default | ocpp.messages.ASYNC_VALIDATION = True |
| `websocket.compression` | off |  | prototype choice | permessage-deflate disabled in every configuration |
| `request.ttl_s` | 30 | s | prototype choice | expires_at - issued_at set by the DSO and EMS clients |
| `freshness.max_age_s` | 30 | s | prototype choice | largest accepted age of a request |
| `freshness.max_lifetime_s` | 60 | s | prototype choice | largest accepted expires_at - issued_at |
| `freshness.clock_skew_s` | 5 | s | prototype choice | tolerance for issued_at ahead of the local clock |
| `grant.ttl_s` | 10 | s | prototype choice | validity of a grant; translation and transmission must finish within it |
| `envelope.normal.min_frac` | 0.3 | of group rating | prototype choice | lowest group limit a DSO may set in normal state; also the floor of the pre-approved range of degraded mode |
| `envelope.normal.max_frac` | 1.0 | of group rating | prototype choice | highest group limit a DSO may set |
| `envelope.normal.max_duration_s` | 14400 | s | prototype choice | longest validity interval of a limit; degraded mode uses the same value |
| `envelope.emergency.min_frac` | 0.0 | of group rating | prototype choice | floor when the operator declares an emergency; degraded mode uses it for a group that is in the emergency state |
| `envelope.emergency.max_duration_s` | 3600 | s | prototype choice |  |
| `pep.pe_timeout_s` | 0.25 | s | prototype choice | the ingress PEP waits this long for the policy engine |
| `pep.ocsp_timeout_s` | 0.25 | s | prototype choice | the PEP waits this long for the OCSP responder |
| `pep.breaker_s` | 1.0 | s | prototype choice | after a failed PE call the PEP fails fast for this long |
| `degraded.preauth_ttl_s` | 1800 | s | same value as the feeder study | validity of a pre-authorization (F2 and F2b); E6 also runs 30 s and 300 s |
| `degraded.preauth_refresh_s` | 5 | s | prototype choice | how often the PEP renews pre-authorizations |
| `degraded.ceiling_frac` | 0.8 | of group rating | prototype choice | F2b: upper bound of the pre-approved range. Stands for the limit the operator has scheduled for the group; the prototype has no schedule, so it is a constant |
| `degraded.ramp_frac_per_min` | 0.2 | of group rating per interval | same value as the feeder study | largest change of a group limit per interval in degraded mode. The grid study takes 20 % of the site limit; here the reference is the group rating |
| `degraded.ramp_interval_s` | 60 | s | same value as the feeder study | interval of the rate limit: first step at once, then one per interval |
| `degraded.grant_ttl_s` | 10 | s | prototype choice | validity of a grant built in degraded mode |
| `ocsp.response_validity_s` | 3600 | s | prototype choice | nextUpdate - thisUpdate; 30 s in experiment E6 |
| `ocsp.cache_ttl_s` | 10 | s | experiment design | freshness bound of the PEP-side status cache |
| `ocsp.e6_staple_validity_s` | 30 | s | experiment design | responder validity used for the stapling runs of E6 |
| `ocsp.staple_refresh_s` | 10 | s | experiment design | clients renew their stapled response this often in E6 |
| `station.rated_kw` | 50 | kW | prototype choice | rating of each station in a DSO group |
| `site_station.rated_kw` | 150 | kW | prototype choice | rating of the stations used for the A2 experiments |
| `a2.site_limit_kw` | 100 | kW | worked example (Table 4 of the article) | site limit of the worked example |
| `a2.ems_a_kw` | 60 | kW | worked example (Table 4 of the article) | EMS-A constraint of the worked example |
| `a2.ems_b_kw` | 150 | kW | worked example (Table 4 of the article) | request of the unauthorized EMS-B in the worked example |
| `a2.ems_c_kw` | 40 | kW | experiment design | competing constraint of the authorized EMS-C (E4b) |
| `a2.ems_c_valid_s` | 3 | s | experiment design | validity of the EMS-C constraint, so that it expires during E4b |
| `a2.replace_kw` | 80 | kW | experiment design | value to which EMS-A replaces its constraint (E4b) |
| `a2.csms_limit_2_kw` | 70 | kW | experiment design | second CSMS site limit (E4b) |
| `a2.request_envelope.import_max_kw` | 100 | kW | prototype choice | request envelope when stricter admission is selected |
| `e1.random_per_class` | 100 | requests | experiment design | seeded random requests per case class |
| `e1.seed` | 20261126 |  | experiment design | seed of the random request generator |
| `e3.k_values` | [1, 5, 10, 20, 50, 100] | stations | experiment design | fan-out sizes |
| `e5.k_values` | [1, 10, 50] | stations | experiment design | fan-out sizes of the latency runs |
| `e5.warmup` | 200 | requests | experiment design | discarded requests per configuration and run |
| `e5.requests` | 2000 | requests | experiment design | measured requests per configuration and run |
| `e5.runs` | 5 | runs | experiment design | independent runs, each with freshly started processes |
| `e6.legit_rate` | 20 | requests/s | experiment design | DSO-A, spread over five groups, one request type per group |
| `e6.unauthorized_rate` | 5 | requests/s | experiment design | six kinds in turn; they target a sixth group |
| `e6.stale_rate` | 1 | requests/s | experiment design | DSO-C, whose rights are withdrawn just before the outage |
| `e6.withdraw_lead_s` | 0.3 | s | experiment design | DSO-C's rights are withdrawn this long before the service is killed |
| `e6.phase_s` | 20 | s | experiment design | normal, outage and recovery phases |
| `e6.validity_ttl_s` | [30, 300, 1800] | s | experiment design | pre-authorization validities compared in E6 part 4 |
| `e6.validity_outage_s` | 1860 | s | experiment design | PE outage of the validity runs: the longest validity plus 60 s, the same for all three |
| `e6.validity_legit_rate` | 5 | requests/s | experiment design | DSO-A in the validity runs (one per group per second) |
| `e6.validity_unauthorized_rate` | 1 | requests/s | experiment design | unauthorized requests in the validity runs |
| `e6.ramp_case_delay_s` | 10 | s | experiment design | the large change of the rate-limit case is requested this long after the kill |
