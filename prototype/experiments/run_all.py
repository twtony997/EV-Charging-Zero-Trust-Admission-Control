"""Run every experiment and rebuild the report.

    python -m experiments.run_all            full run (about two hours on the reference host)
    python -m experiments.run_all --quick    reduced sizes, a few minutes, for checking the setup
    python -m experiments.run_all --only e1,e4

Outputs go to results/ (override with ZT_RESULTS_DIR). Run-time material (test
PKI, logs) goes to a work directory outside the source tree (ZT_WORK_DIR).
"""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import os
import sys
import threading
import time
import traceback

from . import e1_a1_cases, e2_a2_cases, e3_fanout, e4_composer, e5_latency, e6_failure
from .util import PROTOTYPE_DIR, capture_environment, results_dir, write_csv, write_json, write_params

# The latency experiment takes most of the time, so it runs last.
EXPERIMENTS = [
    ("e1", "A1 security cases", e1_a1_cases),
    ("e2", "A2 security cases", e2_a2_cases),
    ("e3", "fan-out binding", e3_fanout),
    ("e4", "composer state trace", e4_composer),
    ("e6", "failure and availability", e6_failure),
    ("e5", "latency and components", e5_latency),
]


class HostLoad:
    """Samples system-wide CPU utilisation while the experiments run (Windows: GetSystemTimes)."""

    def __init__(self, period_s: float = 5.0):
        self.period_s = period_s
        self.samples: list[dict] = []
        self.label = ""
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    @staticmethod
    def _times():
        if sys.platform != "win32":
            return None
        idle, kernel, user = ctypes.c_ulonglong(), ctypes.c_ulonglong(), ctypes.c_ulonglong()
        ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user))
        return idle.value, kernel.value + user.value      # kernel time includes idle time

    def _loop(self) -> None:
        previous = self._times()
        while not self._stop.wait(self.period_s):
            current = self._times()
            if previous is None or current is None:
                load = os.getloadavg()[0] / (os.cpu_count() or 1) * 100.0 if hasattr(os, "getloadavg") else None
            else:
                idle, total = current[0] - previous[0], current[1] - previous[1]
                load = 100.0 * (1.0 - idle / total) if total else None
            previous = current
            self.samples.append({"t_wall": round(time.time(), 1), "experiment": self.label,
                                 "cpu_percent": None if load is None else round(load, 1)})

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def summary(self) -> list[dict]:
        out = []
        for label in dict.fromkeys(s["experiment"] for s in self.samples):
            values = [s["cpu_percent"] for s in self.samples if s["experiment"] == label and s["cpu_percent"] is not None]
            if values:
                out.append({"experiment": label, "samples": len(values),
                            "cpu_mean_percent": round(sum(values) / len(values), 1),
                            "cpu_max_percent": round(max(values), 1)})
        return out


def keep_awake(on: bool) -> None:
    """Ask Windows not to idle-sleep while the measurements run. Released when the process ends."""
    if sys.platform != "win32":
        return
    es_continuous, es_system_required = 0x80000000, 0x00000001
    try:
        ctypes.windll.kernel32.SetThreadExecutionState(es_continuous | (es_system_required if on else 0))
    except Exception:
        pass


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--quick", action="store_true", help="reduced sizes for a fast check")
    parser.add_argument("--only", default="", help="comma-separated experiment ids, e.g. e1,e4")
    parser.add_argument("--skip", default="", help="comma-separated experiment ids to leave out")
    parser.add_argument("--no-report", action="store_true", help="do not rebuild RESULTS.md")
    args = parser.parse_args()
    only = {x.strip() for x in args.only.split(",") if x.strip()}
    skip = {x.strip() for x in args.skip.split(",") if x.strip()}

    out = results_dir()
    keep_awake(True)
    load = HostLoad()
    load.start()
    started = time.time()
    environment = capture_environment()
    environment["work_directory"] = "outside the source tree (ZT_WORK_DIR or the system temp directory)"
    write_json(out / "env.json", environment)
    write_params(out)
    runs = []
    for exp_id, title, module in EXPERIMENTS:
        if (only and exp_id not in only) or exp_id in skip:
            continue
        load.label = exp_id
        t0 = time.time()
        print(f"[{time.strftime('%H:%M:%S')}] {exp_id}: {title} ...", flush=True)
        try:
            result = asyncio.run(module.run(args.quick))
            status = "ok"
        except Exception:
            result = {"error": traceback.format_exc()}
            status = "failed"
            print(result["error"], flush=True)
        duration = round(time.time() - t0, 1)
        runs.append({"experiment": exp_id, "title": title, "status": status, "duration_s": duration,
                     "started": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(t0))})
        print(f"[{time.strftime('%H:%M:%S')}] {exp_id}: {status} in {duration} s", flush=True)
    load.stop()
    keep_awake(False)
    write_csv(out / "host_load.csv", load.samples)
    summary = {
        "mode": "quick" if args.quick else "full",
        "started": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(started)),
        "finished": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "duration_s": round(time.time() - started, 1),
        "experiments": runs,
        "host_cpu": load.summary(),
    }
    write_json(out / "run_summary.json", summary)
    if not args.no_report:
        try:
            from . import report
            report.build()
            # without the Korean template, RESULTS.md is the English report (experiments.report_en)
            if (PROTOTYPE_DIR / "RESULTS.template.en.md").exists() and not (PROTOTYPE_DIR / "RESULTS.template.md").exists():
                from . import report_en
                if report_en.main([]) != 0:
                    print("report_en: see the problems listed above", flush=True)
        except (Exception, SystemExit):
            traceback.print_exc()
    failed = [r["experiment"] for r in runs if r["status"] != "ok"]
    print(f"done in {summary['duration_s']} s; results in {out}" + (f"; FAILED: {failed}" if failed else ""), flush=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
