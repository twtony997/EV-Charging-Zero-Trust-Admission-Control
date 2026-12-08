"""Copy measured processing times from the prototype into model_inputs.json.

Usage:
    python model/calibrate_from_prototype.py <prototype results dir> [model_inputs.json]

Reads e5_components_summary.csv (component timings) and e5_latency_summary.csv (per-command gate increment) 
written by the prototype, and rewrites the "calibrated" block of model_inputs.json. 
Network delay and every scenario setting are left untouched. 
Nothing else in the model reads the prototype directory, so the simulation stays reproducible from model_inputs.json alone.
"""
from __future__ import annotations

import csv
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

# component id in e5_components_summary.csv -> key in model_inputs.json
COMPONENTS = {
    "mtls_tls13": "mtls_compute_ms",
    "pe_decision": "pe_decision_ms",
    "ocsp_service": "ocsp_service_ms",
    "ocsp_verify_online": "ocsp_verify_online_ms",
    "ocsp_verify_staple": "ocsp_verify_staple_ms",
}


def read_rows(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    proto = argv[1]
    target = argv[2] if len(argv) > 2 else os.path.join(HERE, "model_inputs.json")
    comp_path = os.path.join(proto, "e5_components_summary.csv")
    lat_path = os.path.join(proto, "e5_latency_summary.csv")

    comp = {r["id"]: r for r in read_rows(comp_path)}
    with open(target, encoding="utf-8") as f:
        cfg = json.load(f)
    cal = cfg["calibrated"]

    for cid, key in COMPONENTS.items():
        r = comp[cid]
        cal[key] = {
            "distribution": "lognormal_mean_p95",
            "mean": round(float(r["mean_ms"]), 6),
            "p95": round(float(r["p95_ms"]), 6),
            "basis": "measured",
            "measured": {
                "component": r["component"],
                "n": int(r["n"]),
                "runs": int(r["runs"]),
                "median": round(float(r["median_ms"]), 6),
                "p99": round(float(r["p99_ms"]), 6),
                "max": round(float(r["max_ms"]), 6),
            },
        }
    # HTTP handling around the responder's own service time, on loopback.
    rt = float(comp["ocsp_roundtrip"]["mean_ms"])
    sv = float(comp["ocsp_service"]["mean_ms"])
    cal["ocsp_client_overhead_ms"] = {
        "distribution": "const",
        "value": round(rt - sv, 6),
        "basis": "derived from measurements",
        "derivation": "mean OCSP query round trip (%.6f ms) minus mean responder service time (%.6f ms)" % (rt, sv),
    }

    # Per-command gate increment (A1, ZT without certificate status check, versus B0).
    lat = {(int(r["k"]), r["profile"]): r for r in read_rows(lat_path)}
    ks = sorted({k for (k, p) in lat if p == "zt_none"})
    inc = {k: float(lat[(k, "zt_none")]["e2e_minus_b0_median_ms"]) for k in ks}
    k_lo, k_hi = ks[0], ks[-1]
    per_cmd = (inc[k_hi] - inc[k_lo]) / (k_hi - k_lo)
    pe_med = float(comp["pe_decision"]["median_ms"])
    fixed = inc[k_lo] - per_cmd * k_lo - pe_med
    cal["gate"] = {
        "pep_fixed_ms": round(fixed, 6),
        "pep_per_command_ms": round(per_cmd, 6),
        "status_stapled_ms": round(float(lat[(k_lo, "zt")]["e2e_minus_b0_median_ms"]) - inc[k_lo], 6),
        "status_cache_hit_ms": round(float(lat[(k_lo, "zt_cache")]["e2e_minus_b0_median_ms"]) - inc[k_lo], 6),
        "status_online_ms": round(float(lat[(k_lo, "zt_online")]["e2e_minus_b0_median_ms"]) - inc[k_lo], 6),
        "basis": "derived from measurements",
        "derivation": (
            "A1 end-to-end median increment over B0 without certificate status check: "
            + ", ".join("k=%d: %.4f ms" % (k, inc[k]) for k in ks)
            + ". pep_per_command = (increment at k=%d - increment at k=%d)/%d; "
              "pep_fixed = increment at k=%d - pep_per_command*%d - median PE decision (%.4f ms). "
              "status_* = increment of the stapled/cache/online profile minus the no-status profile at k=%d."
              % (k_hi, k_lo, k_hi - k_lo, k_lo, k_lo, pe_med, k_lo)
        ),
        "measured_increment_ms": {str(k): round(inc[k], 6) for k in ks},
    }
    cal["source"] = {
        "description": "Prototype E5 measurements on one host over loopback (no network delay).",
        "files": [os.path.basename(comp_path), os.path.basename(lat_path)],
    }
    with open(target, "w", encoding="utf-8", newline="\n") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
        f.write("\n")
    print("updated", target)
    for key in list(COMPONENTS.values()) + ["ocsp_client_overhead_ms", "gate"]:
        print(" ", key, json.dumps(cal[key], ensure_ascii=False)[:160])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
