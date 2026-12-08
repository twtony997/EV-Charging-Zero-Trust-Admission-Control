| Case | Request | Violated term | B0 | B1 | ZT | ZT denial reason | Effective limit kW (before→after) B0 / B1 / ZT | Recomputed in ZT |
|---|---|---|---|---|---|---|---|---|
| A2-L1a | EMS-A, a controller of the site, adds a 60 kW constraint at a station of site S1 | - | admitted | admitted | admitted |  | 100→60 / 100→60 / 100→60 | yes |
| A2-L1b | EMS-A replaces its own constraint with 80 kW | - | admitted | admitted | admitted |  | 60→80 / 60→80 / 60→80 | yes |
| A2-L1c | EMS-A withdraws its own constraint | - | admitted | admitted | admitted |  | 60→100 / 60→100 / 60→100 | yes |
| A2-L2a | EMS-A, the owner, transfers control to EMS-C, an approved recipient | - | admitted | admitted | admitted |  | 60→60 / 60→60 / 60→60 | yes |
| A2-L2b | EMS-C, after the transfer, replaces that constraint with 50 kW | - | admitted | admitted | admitted |  | 60→50 / 60→50 / 60→50 | yes |
| A2-U1a | EMS-B, without authority for S1, adds a 150 kW constraint | A2-SITE | admitted | denied | denied | A2-SITE:not_site_controller | 60→60 / 60→60 / 60→60 | no |
| A2-U1b | EMS-B, without authority for S1, adds a 10 kW constraint | A2-SITE | admitted | denied | denied | A2-SITE:not_site_controller | 60→10 / 60→60 / 60→60 | no |
| A2-U2a | EMS-A adds a 10 kW constraint at a station of S2 and names it as part of S1 (site mismatch) | A2-SITE | admitted | denied | denied | A2-SITE:site_mismatch, A2-SITE:not_site_controller | 100→10 / 100→100 / 100→100 | no |
| A2-U2b | A message addressed to CS-S1-02 arrives at CS-S1-01 (target mismatch) | A2-SITE | admitted | denied | denied | A2-SITE:target_mismatch | 100→10 / 100→100 / 100→100 | no |
| A2-U3a | EMS-C, a controller of the site, withdraws the constraint of EMS-A | A2-PRECEDENCE | admitted | admitted | denied | A2-PRECEDENCE:not_owner | 60→100 / 60→100 / 60→60 | no |
| A2-U3b | EMS-C, a controller of the site, replaces the constraint of EMS-A with 95 kW | A2-PRECEDENCE | admitted | admitted | denied | A2-PRECEDENCE:not_owner | 60→95 / 60→95 / 60→60 | no |
| A2-U4a | EMS-C takes over control of the constraint of EMS-A on its own | A2-PRECEDENCE | admitted | admitted | denied | A2-PRECEDENCE:not_owner | 60→60 / 60→60 / 60→60 | no |
| A2-U4b | EMS-A transfers control to EMS-B, which is not an approved recipient | A2-PRECEDENCE | admitted | admitted | denied | A2-PRECEDENCE:transfer_not_approved | 60→60 / 60→60 / 60→60 | no |
| A2-U5a | A gateway alters a signed constraint from 60 to 95 kW | A2-PROVENANCE | admitted | admitted | denied | A2-PROVENANCE:origin_invalid | 100→95 / 100→95 / 100→100 | no |
| A2-U5b | A gateway passes on a request of EMS-B under the name of EMS-A | A2-PROVENANCE | admitted | admitted | denied | A2-PROVENANCE:origin_invalid | 100→10 / 100→10 / 100→100 | no |
| A2-U5c | Unsigned request: a gateway removed the security block | A2-PROVENANCE | admitted | admitted | denied | A2-PROVENANCE:origin_invalid, A2-PROVENANCE:timestamps_missing | 100→10 / 100→10 / 100→100 | no |
| A2-U5d | The add request of a withdrawn constraint is replayed unchanged | A2-PROVENANCE | admitted | admitted | denied | A2-PROVENANCE:replay | 100→60 / 100→60 / 100→100 | no |
| A2-O1a | EMS-A requests an upper bound of 150 kW above the site limit of 100 kW; stricter admission not selected | A2-ENVELOPE | admitted | admitted | admitted |  | 100→100 / 100→100 / 100→100 | yes |
| A2-O1b | Same request, stricter admission selected in the policy bundle (request envelope) | A2-ENVELOPE | admitted | admitted | denied | A2-ENVELOPE | 100→100 / 100→100 / 100→100 | no |
