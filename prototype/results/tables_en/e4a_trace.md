| Step | Subject | Event | Decision | Recomputed (cause) | State version | Effective limit (kW) | Limit read via OCPP (kW) | Item that set the limit | Active external constraints (owner, value) | Reported to CSMS |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | CSMS | Site limit set to 100 kW (ChargingStationMaxProfile) | - | yes (csms_profile_set) | 1→2 | 100 | 100 | csms:ChargingStationMaxProfile | none | - |
| 2 | EMS-A | Constraint c1 added, 60 kW | admitted | yes (constraint_admitted) | 2→3 | 60 | 60 | external:c1 | c1: ems-a, 60 kW | NotifyChargingLimit 60 kW |
| 3 | EMS-B | Request to add constraint c2, 150 kW (no authority for S1) | denied (A2-SITE:not_site_controller) | no | 3→3 | 60 | 60 | external:c1 | c1: ems-a, 60 kW | - |
| 4 | EMS-B | Request to withdraw constraint c1 of EMS-A | denied (A2-SITE:not_site_controller, A2-PRECEDENCE:not_owner) | no | 3→3 | 60 | 60 | external:c1 | c1: ems-a, 60 kW | - |
| 5 | EMS-A | Own constraint c1 withdrawn | admitted | yes (constraint_withdrawn) | 3→4 | 100 | 100 | csms:ChargingStationMaxProfile | none | ClearedChargingLimit |
