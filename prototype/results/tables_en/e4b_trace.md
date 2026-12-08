| Step | Subject | Event | Decision | Recomputed (cause) | State version | Effective limit (kW) | Limit read via OCPP (kW) | Item that set the limit | Active external constraints (owner, value) | Reported to CSMS |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | CSMS | Site limit set to 100 kW (ChargingStationMaxProfile) | - | yes (csms_profile_set) | 5→6 | 100 | 100 | csms:ChargingStationMaxProfile | none | - |
| 2 | EMS-A | Constraint c1 added, 60 kW | admitted | yes (constraint_admitted) | 6→7 | 60 | 60 | external:c1 | c1: ems-a, 60 kW | NotifyChargingLimit 60 kW |
| 3 | EMS-C | Constraint c2 added, 40 kW (valid for 3 s) | admitted | yes (constraint_admitted) | 7→8 | 40 | 40 | external:c2 | c1: ems-a, 60 kW; c2: ems-c, 40 kW, expires | NotifyChargingLimit 40 kW |
| 4 | EMS-C | Request to replace constraint c1 of EMS-A with 95 kW | denied (A2-PRECEDENCE:not_owner) | no | 8→8 | 40 | 40 | external:c2 | c1: ems-a, 60 kW; c2: ems-c, 40 kW, expires | - |
| 5 | Timer | Validity of c2 ends | - | yes (validity_boundary) | 8→9 | 60 | 60 | external:c1 | c1: ems-a, 60 kW | NotifyChargingLimit 60 kW |
| 6 | EMS-A | Own constraint c1 replaced with 80 kW | admitted | yes (constraint_replaced) | 9→10 | 80 | 80 | external:c1 | c1: ems-a, 80 kW | NotifyChargingLimit 80 kW |
| 7 | CSMS | Site limit set to 70 kW (ChargingStationMaxProfile) | - | yes (csms_profile_set) | 10→11 | 70 | 70 | csms:ChargingStationMaxProfile | c1: ems-a, 80 kW | - |
| 8 | EMS-A | Own constraint c1 withdrawn | admitted | yes (constraint_withdrawn) | 11→12 | 70 | 70 | csms:ChargingStationMaxProfile | none | ClearedChargingLimit |
| 9 | CSMS | Site limit set to 100 kW (ChargingStationMaxProfile) | - | yes (csms_profile_set) | 12→13 | 100 | 100 | csms:ChargingStationMaxProfile | none | - |
