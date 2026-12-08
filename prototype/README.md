# A1/A2 admission-gate prototype on an emulated OCPP 2.0.1 stack

This folder implements and measures the two grid-facing admission gates of the article (Sections 5 and 6; Supplement S5):

- **A1**: authorization of a DSO request at CSMS ingress, before it is translated into OCPP commands, with the decision bound to every command produced by the fan-out.
- **A2**: authorization of an EMS input at the station, before it enters charging-limit composition.

Everything runs on one PC over the loopback interface. The CSMS and the stations are emulators built on the Python `ocpp` library (OCPP 2.0.1, WebSocket over TLS with client certificates). The saved results, the environment and the limits are in `RESULTS.md`, which is generated from the files in `results/`.

## Saved results

`results/` is the result set reported in the article. Experiments E1 to E4 and E6 come from one run (47 minutes); the latency experiment E5 comes from a separate run on the same host (87 minutes). `results/run_summary.json` records both runs, and its note says which entries come from which run. All four parts of E6 used the degraded-mode rule F2b with the values in `zt/defaults.py` (entries `degraded.*`).

`results/params.csv` lists every parameter with its value, unit, source and note, written from `zt/defaults.py`.

## Run

Windows PowerShell, from this folder:

```powershell
.\run_all.ps1
```

The script creates a virtual environment at `%USERPROFILE%\venvs\ev-zt-prototype` on first use, installs the pinned packages from `requirements.lock.txt`, runs experiments E1 to E6 and rebuilds `RESULTS.md`. On the reference host E1 to E4 take about 3 minutes, E5 about 87 minutes and E6 about 45 minutes; E6 keeps the policy engine down for 31 minutes in its last part.

If the PowerShell execution policy of the machine blocks local scripts, start it as `powershell -ExecutionPolicy Bypass -File .\run_all.ps1`.

```powershell
.\run_all.ps1 -Quick            # reduced sizes, a few minutes; checks that the setup works
.\run_all.ps1 -Only e1,e4       # selected experiments
```

On another operating system, create a Python 3.13 environment, install `requirements.lock.txt` and run `python -m experiments.run_all` from this folder. Only Windows 11 was tested.

Every run generates a new test PKI and measures again, so latency values differ slightly from run to run. The security outcomes of E1 to E4 do not depend on timing. A new run writes into `results/` and replaces the saved files; set `ZT_RESULTS_DIR` to write elsewhere.

## Requirements

- Python 3.13 (tested with 3.13.14) and the packages in `requirements.txt`: `ocpp` 2.1.0, `websockets`, `cryptography`, `aiohttp`, `numpy`, `matplotlib`. `requirements.lock.txt` pins every package.
- Free TCP ports 19000 to 19008 and 19100 upward on 127.0.0.1. If they are taken, the scripts move to the next free block of 1000; set `ZT_BASE_PORT` to choose the start.
- No network access is needed after the packages are installed. All sockets bind to 127.0.0.1.

## What is compared

| Configuration | What it checks |
|---|---|
| **B0**, standards-minimum baseline | Mutual TLS, schema validation, OCPP. Nothing else. |
| **B1**, conventional access control | B0 plus a static allow-list per subject: (action, group) for the DSO input, (action, site, target) for the EMS input. |
| **ZT**, the proposed gates | A1: origin binding, certificate status, scope, action, operating envelope, freshness, grant, enforcement before transmission. A2: site and target authority, provenance, ownership of constraint changes, freshness, optional request envelope. |

The configuration is selected by a path segment of the request URL so that all configurations can be interleaved in one run. That selector exists for the experiments only.

## Experiments

| Id | Question | Main outputs in `results/` |
|---|---|---|
| E1 | Which unauthorized DSO requests does each configuration admit? | `e1_a1_cases.csv`, `e1_a1_random_*.csv` |
| E2 | The same for EMS inputs at the station. | `e2_a2_cases.csv`, `e2_a2_random_*.csv` |
| E3 | Do the k commands of a fan-out stay bound to the grant? What happens when translation is faulty? | `e3_fanout_verify.csv`, `e3_fanout_faults.csv` |
| E4 | Which state does the composer retain, and when does it recompute the effective limit? | `e4_composer_trace.csv`, `e4_composer_events.json` |
| E5 | How much latency do the gates add per command? What do session establishment, a PE decision and an OCSP query cost on this host? | `e5_latency_raw.csv.gz`, `e5_latency_summary.csv`, `e5_components_summary.csv` |
| E6 | What happens when the policy engine or the OCSP responder is killed, under four failure policies (F1 deny, F2 degraded reduce-only, F2b degraded pre-approved range, F3 admit all)? Which request types does each degraded rule admit? How long does a revoked certificate keep working? With the policy engine down for longer than a pre-authorization is valid: how long are legitimate commands, and requests under withdrawn rights, still admitted (validity 30 s, 5 min, 30 min)? How is a large change applied under the rate limit? | `e6_availability.csv`, `e6_request_types.csv`, `e6_timeline.csv.gz`, `e6_revocation.csv`, `e6_cache_offset.csv`, `e6_validity.csv`, `e6_ramp_case.csv` |

E5 and E6 also draw figures into `results/figures/` when run; they are not kept in the repository.

`results/tables/` holds the same results as Markdown tables with the labels written by the experiment scripts, which are Korean; `results/tables_en/` holds the same tables in English. `labels_en.csv` gives the English text of every Korean label in the tables and in the label columns of the CSV and JSON files. `results/env.json` and `results/host_load.csv` record the host and the CPU utilisation during the run.

Each experiment can be run alone, for example `python -m experiments.e4_composer`. Run alone, E6 also rewrites `params.csv` and records the host load in `e6_host_load.csv`. Rebuild the report afterwards:

```powershell
python -m experiments.report      # tables in results/tables/, results/headline.json
python -m experiments.report_en   # results/tables_en/ and RESULTS.md
```

## Layout

```
zt/                     the prototype
  policy_a1.py          pi_1: scope, inBound, freshIfRequired          (Table S14, records A1-*)
  policy_a2.py          pi_2: EMSAuthority, originBound, authorityChangeAllowed,
                        freshIfRequired, envelopeIfSelected             (Table S14, records A2-*)
  contract.py           allow = baseline AND bound AND pi; denial on missing or stale inputs
  grant.py              grant issued by the Policy Administrator; pre-authorizations for degraded mode
                        (rule non_increasing = F2, rule preapproved_range = F2b)
  dispatch_pep.py       enforcement point before OCPP transmission (checks D1-D6)
  pe_service.py         Policy Engine / Policy Administrator (separate process or embedded)
  csms.py               CSMS: OCPP server, DSO ingress, ingress PEP, translator
  station.py            station emulators: OCPP client, EMS intake, A2 PEP
  composer.py           station-side charging-limit composer
  sigenv.py             signed request envelope, origin verification, replay cache
  ocsp.py               OCSP responder and the three ways of checking certificate status
  pki.py                test PKI
  relay.py              TLS-terminating relay with fault injection
  defaults.py           every parameter with its source, policies, profiles, topologies
                        (the degraded-mode values are the degraded.* entries)
  clients.py, proc.py, common.py
experiments/            E1-E6, run_all.py, report.py, report_en.py
results/                the saved results (see above)
labels_en.csv           English text of the Korean labels
RESULTS.template.en.md  text of the report, with placeholders for every number
RESULTS.md              the report (generated)
```

`RESULTS.md` is generated: every number in it is read from `results/` when it is built. To change its text, edit `RESULTS.template.en.md` and run the two report commands above.

## Run-time files and clean-up

The test PKI, logs and raw per-process outputs are written to a work directory outside this folder: `%TEMP%\zt-prototype-work` by default, or `ZT_WORK_DIR`. Each experiment removes its own sub-directory when it finishes without error; set `ZT_KEEP_WORK=1` to keep the logs. The private keys in it belong to a throw-away test CA that is generated anew for every run.

To remove everything the prototype installed, delete the virtual environment folder and the work directory.

## Limits

The measurements come from emulators on one desktop PC without network delay. They show that the gates can be enforced on an OCPP 2.0.1 stack and what they cost relative to the same stack without them. They are not measurements of a charging-station product or of a wide-area deployment. `RESULTS.md` lists the limits in full.
