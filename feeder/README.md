# Feeder study

Quasi-static time-series power flow of the IEEE 33-bus feeder with five charging hubs and three photovoltaic plants. It computes how the admission decisions (admit, deny) and the authorization delay of charging commands affect bus voltages, line and transformer loading and photovoltaic curtailment (Sections 7.2 to 7.6 of the article; Supplement S7, which also defines the scenarios and gives every result table).

## Run

Windows PowerShell, from this folder:

```powershell
.\run_all.ps1
```

- The script creates a virtual environment at `%USERPROFILE%\venvs\ev-zt-feeder` if it does not exist and installs the versions in `requirements.txt` (Python 3.13 was used).
- It runs every scenario group (9,430 runs), then writes the tables and figures. Seeds are fixed.
- It writes into `results/` and so replaces the saved files. To keep them, run the two steps below with another output folder.
- For a quick check use `.\run_all.ps1 -Seeds 2`.

The two steps, with an output folder of choice (relative to this folder, or absolute):

```powershell
python -m gridstudy.run_all --out <dir>
python -m gridstudy.report --out <dir>
```

The report writes its figures to `<dir>_figures`. Selected groups can be run with `--groups`, for example `python -m gridstudy.run_all --groups S1 S3`; the rows of the other groups in `<dir>/runs.csv` are kept, and the run record is written to `run_info_<groups>.json`.

## Saved results

`results/` holds the results reported in the article: 9,430 runs in eleven groups (`results/runs.csv`).

- Groups S0 to S4 (3,810 runs) come from one run (`results/run_info.json`: 8 worker processes, 3.8 h). The count of 4,630 runs in that record includes the 400 kVA group of that run, whose rows were replaced.
- The 400 kVA group (`ORIG`, 790 runs) comes from a separate run of that group alone (`results/run_info_ORIG.json`, 12 min).
- The 44 scenarios of S3, S4 and `ORIG` that use the degraded mode or the reductions-only rule while the security service is unavailable (760 runs) come from separate runs of those scenarios, whose rows replace those of the two runs above: `results/run_info_rerun_1.json` (all 44 scenarios, 18 min) and `results/run_info_rerun_2.json` (the 20 with an unauthorized request, 8 min). Each record lists the scenarios whose rows it supplies.
- The groups `EXEC`, `LEFT` and `CEIL` (2,130 runs; Supplement S7.9) come from one run of these three groups (`results/run_info_EXEC_LEFT_CEIL.json`, 23 min). `EXEC` applies the execution rules of the degraded mode to unconditional admission one at a time, `LEFT` varies the validity that the pre-authorization has left when the security service is lost, and `CEIL` varies the ceiling of the envelope.
- The group `SENS` (2,700 runs; Supplement S7.10) comes from a run of this group alone, made in two parts of 13 and 30 min; `results/run_info_SENS.json` records the second part. It varies the step of the rate limit and the validity period of the degraded mode.

`results/summary.csv` holds the mean, standard deviation, minimum and maximum of every metric for each scenario; the result tables of Supplement S7 name the row of each result.

## Files

| Path | Content |
|---|---|
| `config/base.toml` | Every input: feeder, charging sessions, delay cases, degraded mode, event times |
| `data/profiles_days.csv` | Load and photovoltaic profiles extracted from SimBench (two sets of three days) |
| `data/delay_samples_simpy.csv` | Delay samples of the latency model, a copy of `../model/results/C_delay_samples.csv` (see below) |
| `gridstudy/network.py` | pandapower feeder model, DSO limit computation, photovoltaic curtailment |
| `gridstudy/ev.py` | Charging-session model |
| `gridstudy/delays.py` | Authorization-delay distributions |
| `gridstudy/sim.py` | Time-series engine, gates and failure policies |
| `gridstudy/scenarios.py` | Scenarios S0 to S4, the 400 kVA group (`ORIG`) and the groups `EXEC`, `LEFT`, `CEIL` and `SENS` |
| `gridstudy/run_all.py` | Parallel runs, CSV output |
| `gridstudy/report.py` | Tables (`results/tables.md`, `results/tables_compare.md`) and, when run, the study's own figures in `figures/` |
| `gridstudy/extract_profiles.py` | Extracts the profiles from SimBench (run once; `run_all.ps1` runs it if `data/profiles_days.csv` is missing) |
| `results/runs.csv` | One row per run: group, scenario, seed and every metric |
| `results/summary.csv` | Mean, standard deviation, minimum and maximum per scenario |
| `results/tables.md`, `results/tables_compare.md` | Result tables of S0 to S4 and of the 400 kVA group; the main condition and the 400 kVA condition side by side |
| `results/ts/*.csv` | Time series of seed 0 (used for the figures) |
| `results/delay_cases.csv` | Mean and percentiles of the delays actually drawn for each delay case |
| `results/voltage_profiles.csv` | Voltage at each bus for selected scenarios |
| `results/schedule_peak.csv`, `results/schedule_pv.csv` | Per five-minute slot of the peak-load day and of the high-photovoltaic day: load and photovoltaic multipliers, the common ratio of the hub limits computed by the DSO before and after the contingency, and the power of renewable-following charging |
| `results/run_info.json`, `results/run_info_ORIG.json`, `results/run_info_rerun_1.json`, `results/run_info_rerun_2.json`, `results/run_info_EXEC_LEFT_CEIL.json`, `results/run_info_SENS.json` | Environment and duration of the runs |

## Delay inputs

The authorization delay of legitimate commands is drawn from the delay samples of the latency model calibrated with the prototype measurements. The cases `[delay.cal_*]` in `config/base.toml` read `data/delay_samples_simpy.csv`, and `sim.default_delay` names the case used by every scenario that does not name one (`cal_session`: mean 112.94 ms, 95th percentile 113.18 ms). Delays of the latency model with the assumed processing times (`nominal`, `burst1000`, `burst1000_total`, `mtls_pe`) and a 30 s message timeout serve as sensitivity cases.

`data/delay_samples_simpy.csv` is a copy of `../model/results/C_delay_samples.csv`. To use new delay samples:

1. Copy `../model/results/C_delay_samples.csv` over `data/delay_samples_simpy.csv`.
2. Run the whole study again with `.\run_all.ps1`, since scenarios of every group use these delay cases.

## Sources of the inputs

| Input | Value | Source |
|---|---|---|
| Feeder | IEEE 33-bus, 12.66 kV, 3.715 MW and 2.300 Mvar | Baran and Wu, IEEE Trans. Power Delivery 4(2), 1989; pandapower `case33bw` |
| Power flow | pandapower 3.5.6, Newton-Raphson | Thurner et al., IEEE Trans. Power Syst. 33(6), 2018 |
| Line ratings | 400 A for branches 1 to 9, 200 A elsewhere | Haider et al., Machines 9(1):20, 2021 |
| Voltage limits | 0.95 to 1.05 p.u. | ANSI C84.1, Range A |
| Load and photovoltaic profiles | `mv_semiurb` load, `PV5`, year 2016 | SimBench (Meinecke et al., Energies 13(12):3290, 2020), ODbL |
| Hub transformer | 250 kVA, 12.66/0.4 kV (400 kVA in the 400 kVA condition) | per-unit data of the pandapower standard type "0.25 MVA 10/0.4 kV"; IEC 60076-1 standard rating |
| Evening sessions | mean 9.1 kWh, median 7.5 kWh, arrivals peaking at 17:00 to 19:00, departures 7:00 to 9:00 | UK Department for Transport, Electric Chargepoint Analysis 2017: Domestics |
| Daytime sessions | mean duration 6.0 to 6.7 h, 8.5 to 9.5 kWh, arrivals 7:00 to 10:00 | Lee et al., IEEE Trans. Smart Grid 12(5), 2021, Table I |
| Delay, calibrated | session 112.94 / 113.18 ms, burst 116.89 / 120.80 ms, per command 34.63 / 64.61 ms (grant) and 138.38 / 261.75 ms (decision for every command); mean / 95th percentile | latency model: `../model/results/C_delay_cases.csv` (Supplement S6) |
| Delay, sensitivity | mean 174.90 ms and 95th percentile 225.58 ms; mean 563.04 ms and 95th percentile 1,074.99 ms; timeout 30 s | latency model with the assumed processing times: `../model/results/summary.json` (`legacy`), `L_burst_seed_summary.csv` |

The number of sessions, the photovoltaic capacity and buses, the hub buses, the transformer rating of the main condition and the values of the degraded mode were chosen by the authors (Table S46).

## Checks

- With the substation voltage at 1.00 p.u. and without charging and photovoltaic generation, the lowest voltage is 0.9131 p.u. at bus 18, the published solution of the 33-bus feeder.
- The session model conserves energy: delivered energy plus unmet energy equals requested energy.
