# Fleet-scale latency model

Discrete-event model of session establishment, certificate-status checking and command authorization for a fleet of charging stations (Section 7.1 of the article; Supplement S6). Processing times are those measured on the prototype; network round-trip times are assumed and varied.

The model covers session-processing delay, synchronized session starts, certificate-status handling (online lookup, cache, stapling), responder outage with retry, per-command authorization and failure policies. Every input is in `model_inputs.json`; `model_result_map.json` maps each result to its file and field.

## Files

| File | Use |
|---|---|
| `model_inputs.json` | Every runtime input: seeds, fleet sizes, the assumed processing times of the sensitivity case, the measured processing times, the assumed network round-trip times and all scenario settings. Each value states whether it is measured, derived from measurements or assumed. |
| `simulation_code.py` | Entry point. Runs the blocks listed by `--list` and writes the result files. |
| `zta_assumed.py` | Model with the assumed processing times (the sensitivity case), with the timestamps of every request. |
| `zta_model.py` | Fleet simulator (network round trips, cache, stapling, outage, timeout, retry), command simulator (fan-out, priority) and failure-policy runs. |
| `zta_stats.py` | Summary statistics, bootstrap intervals and the closed-form expressions. |
| `calibrate_from_prototype.py` | Copies measured processing times from the prototype result files into `model_inputs.json`. |
| `selfcheck.py` | Consistency checks that run in a few seconds. |
| `requirements.txt` | Runtime dependency versions. |
| `model_result_map.json` | Result to file and field mapping. |
| `results/` | Outputs of the model as reported in the article: `L_*` files use the assumed processing times, `C_*` files the processing times measured on the prototype; `summary.json` collects the values of every block and `run_metadata.json` records the run. |

In the code, `legacy` (the `legacy` block, `legacy_baseline` in `model_inputs.json` and the `legacy` key of `results/summary.json`) and the `L_` prefix of the result files denote the case with the assumed processing times.

## Run the model

Python 3.11 or later is required by the pinned NumPy version. From the repository root in Windows PowerShell:

```powershell
python -m venv $env:USERPROFILE\venvs\ev-zt-model
& $env:USERPROFILE\venvs\ev-zt-model\Scripts\python.exe -m pip install -r model/requirements.txt
& $env:USERPROFILE\venvs\ev-zt-model\Scripts\python.exe model/selfcheck.py
& $env:USERPROFILE\venvs\ev-zt-model\Scripts\python.exe model/simulation_code.py --results model/rerun_outputs
```

or in a POSIX shell:

```sh
python3 -m venv /tmp/ev-zt-model
. /tmp/ev-zt-model/bin/activate
python3 -m pip install -r model/requirements.txt
python3 model/selfcheck.py
python3 model/simulation_code.py --results /tmp/ev-zt-model-results
```

Without `--results` the model writes into `model/results/` and replaces the saved files.

| Option or environment variable | Behavior |
|---|---|
| `--only legacy,burst` | Run the named blocks only (`--list` prints the names) |
| `--workers N` | Worker processes; default is the number of logical processors minus two. Results do not depend on this number |
| `--inputs FILE` or `ZTA_INPUTS` | Use another input file |
| `--results DIR` or `ZTA_RESULTS_DIR` | Output directory; defaults to `model/results/` |
| `--quick` or `ZTA_QUICK=1` | 3 seeds and small fleets, for a functional test |

The saved run took 29 minutes with 14 worker processes (`results/run_metadata.json`). Numerical equality across different Python or library versions is not guaranteed.

To recalibrate after new prototype measurements:

```sh
python model/calibrate_from_prototype.py <prototype results folder>
python model/simulation_code.py --results <dir>
```

## Interpretation and limits

The assumed processing times (mTLS 150 ms, PE 5 ms, OCSP 20 ms) form a sensitivity case without network round trips, set in `legacy_baseline` (Supplement S6.2). The other results use processing times measured on the prototype, on one host over loopback, and network round-trip times that are assumed and varied; `model_inputs.json` gives the grid and the sources behind it. Responder capacity, cache and stapling validity, retry settings, command workloads and the failure-policy parameters are assumptions as well.

Waiting and service times are measured per request from its arrival, service-start and completion timestamps. Burst percentiles are reported both pooled over requests and as the mean, standard deviation and bootstrap interval of the per-seed percentile; the two are different statistics. Request-level timestamps of the burst with the assumed processing times are in `results/L_burst_request_log.csv.gz`. Per-session samples of the long runs are not archived; rerun the model to regenerate them.

Fleets of 10,000 and 100,000 stations use fewer seeds than the smaller fleets (see `run.scaleup_seeds`). The 30-second message timeout is used for comparison only.
