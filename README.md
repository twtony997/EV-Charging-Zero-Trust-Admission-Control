# Zero Trust admission control for grid-facing EV charging commands

Code, data and saved results of the article

> Tae-Woo Kim, Deuk-Hun Kim and Jin Kwak. *Zero Trust Admission Control for Grid-facing EV Charging Commands: Standards-informed Derivation, OCPP Prototype and Distribution-feeder Impact.*

The article derives two admission gates for grid-facing charging commands from standards provisions, implements them on an emulated OCPP 2.0.1 stack, and estimates their latency at fleet scale and their effect on a distribution feeder.

- **A1** authorizes a request of the distribution system operator (DSO) at the ingress of the charging station management system (CSMS), before it is translated into OCPP commands, and binds the decision to every command of the fan-out.
- **A2** authorizes an input of the energy management system (EMS) at the charging station, before it enters the composition of charging limits.

Section, table and figure numbers below are those of the article and its Supplementary Material.


## Contents

| Path | Content | Article |
|---|---|---|
| `corpus/` | The corpus: 1,562 mapped instances of 1,303 unique items (`requirement_master_1562.csv`), the 16 changes made to it after the coding exercise, the reference model of ten entities and the 39 screened pairings. Field definitions are in `corpus/README.md`. | Section 4, S2 |
| `corpus/verification/` | For each OCPP 2.0.1 and ISO 15118-20 item: identifier, page and result of the comparison with the identified edition, for the stored wording as extracted and after its correction; the clause of each ISO 15118-20 requirement. No wording of the standards. | Section 4.1, S2 |
| `coding/` | Codebook, coding sheets of both coders, sample list, agreement and confusion tables, consensus codes and the record of the reconciliation (`coding/README.md`). | Section 4.6, S3 |
| `policy/`, `Policy_Design_Trace.xlsx` | The 16 predicate records of the four patterns: conditions, baseline, predicate, attributes, enforcement point and failure behaviour. The records of A1 and A2 are implemented in `prototype/zt/`. | Section 5, S4 |
| `evidence/` | Records of the OCPP clauses on certificate recovery and external limits. | Section 5, S4 |
| `prototype/` | Emulated OCPP 2.0.1 stack with both gates (`zt/`), experiments E1 to E6 (`experiments/`), the saved measurements (`results/`) and the report generated from them (`RESULTS.md`). | Section 6, S5 |
| `model/` | Fleet-scale latency model, its inputs and saved results. | Section 7.1, S6 |
| `feeder/` | Feeder study on the IEEE 33-bus feeder: code, all parameters, load and photovoltaic profiles, delay samples and saved results. | Sections 7.2 to 7.6, S7 |
| `figures/` | Figures 1 to 5 and S1 as printed (PDF). | Figures 1 to 5, S1 |
| `LICENSE` | MIT license for the author-owned code and data. | |

`prototype/`, `model/` and `feeder/` each have a README with the commands and the files of that part.

## Where the numbers of the article are

| In the article | Saved files |
|---|---|
| Corpus counts (Section 4.1, S1) | `corpus/requirement_master_1562.csv`: a row is a mapped instance; a distinct pair (Standard, Requirement ID) is a unique item |
| Table 3 | `coding/agreement/agreement_summary.csv` |
| Tables 4 to 6, Section 6.5 | `prototype/RESULTS.md`, generated from `prototype/results/` |
| Table 7 | `model/results/C_burst.csv` |
| Table 8 | `feeder/results/summary.csv`; each result table of S7 names its rows in its last column or in its note |
| Figure 3 | `model/results/C_burst.csv`, `C_inputs_fit.csv`, `C_status_burst.csv` |
| Figures 4 and 5 | `feeder/results/summary.csv` and the time series of seed 0 in `feeder/results/ts/` |
| Figure S1 | `prototype/results/e5_latency_raw.csv.gz`, `e5_latency_summary.csv` |

## Running each part

Each part has its own requirements file. No part needs network access once its packages are installed.

| Part | Command | Python | Duration of the saved run |
|---|---|---|---|
| `prototype/` | `.\run_all.ps1` (Windows PowerShell, from `prototype/`) | 3.13 | E1 to E4 3 min, E5 87 min, E6 45 min |
| `model/` | `python model/selfcheck.py`, then `python model/simulation_code.py --results <dir>` | 3.11 or later | 29 min with 14 worker processes |
| `feeder/` | `.\run_all.ps1` (Windows PowerShell, from `feeder/`) | 3.13 | about 4 h with 8 worker processes |

The saved results were produced on one desktop PC (Intel Core i5-13400F, 16 logical processors, Windows 11). The model and the feeder study use fixed seeds. The prototype generates a new test PKI and measures again on every run, so its latency values differ slightly from run to run; the security outcomes of E1 to E4 do not depend on timing.

The parts are connected through files only: `model/calibrate_from_prototype.py` reads the processing times measured by the prototype, and `feeder/data/delay_samples_simpy.csv` is a copy of `model/results/C_delay_samples.csv`.
