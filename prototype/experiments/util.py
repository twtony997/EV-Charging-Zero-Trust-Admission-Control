"""Shared helpers for the experiment scripts: output files, statistics, log tails, environment."""

from __future__ import annotations

import csv
import gzip
import importlib.metadata
import io
import json
import os
import platform
import ssl
import subprocess
import sys
import time
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Iterable, Optional

import numpy as np

PROTOTYPE_DIR = Path(__file__).resolve().parent.parent


def results_dir() -> Path:
    path = Path(os.environ.get("ZT_RESULTS_DIR") or (PROTOTYPE_DIR / "results"))
    path.mkdir(parents=True, exist_ok=True)
    return path


# ----------------------------------------------------------------------------- files

def write_csv(path: Path, rows: list[dict], fields: Optional[list[str]] = None, gz: bool = False) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if fields is None:
        fields = []
        for row in rows:
            for key in row:
                if key not in fields:
                    fields.append(key)
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: _cell(row.get(k)) for k in fields})
    data = buffer.getvalue().encode("utf-8-sig" if not gz else "utf-8")
    if gz:
        with gzip.open(path, "wb", compresslevel=6) as f:
            f.write(data)
    else:
        path.write_bytes(data)


def _cell(value):
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if value is None:
        return ""
    return value


def write_params(out: Path) -> None:
    """Every tunable value of the prototype with its source (RESULTS.md 6.2)."""
    from zt.defaults import PARAMS
    write_csv(Path(out) / "params.csv",
              [{"parameter": name, "value": value, "unit": unit, "source": source, "note": note}
               for name, (value, unit, source, note) in PARAMS.items()])


def write_json(path: Path, obj) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def write_text(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def md_table(headers: list[str], rows: Iterable[Iterable]) -> str:
    def cell(v) -> str:
        return str(v).replace("|", "\\|").replace("\n", " ")
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(cell(v) for v in row) + " |")
    return "\n".join(lines) + "\n"


class LogTail:
    """Reads the records appended to a JSON-lines file since the last call."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.offset = self.path.stat().st_size if self.path.exists() else 0

    def read_new(self) -> list[dict]:
        if not self.path.exists():
            return []
        with open(self.path, "rb") as f:
            f.seek(self.offset)
            data = f.read()
        end = data.rfind(b"\n")
        if end < 0:
            return []
        self.offset += end + 1
        return [json.loads(line) for line in data[:end].decode("utf-8").splitlines() if line.strip()]


# ----------------------------------------------------------------------------- statistics

def summarize_ns(values, unit: float = 1e6) -> dict:
    """Median, p95, p99, mean and maximum of nanosecond samples, in milliseconds by default."""
    a = np.asarray(list(values), dtype=float) / unit
    if a.size == 0:
        return {"n": 0, "median": None, "p95": None, "p99": None, "mean": None, "max": None}
    return {"n": int(a.size), "median": float(np.percentile(a, 50)), "p95": float(np.percentile(a, 95)),
            "p99": float(np.percentile(a, 99)), "mean": float(a.mean()), "max": float(a.max())}


def bootstrap_ci(values, q: float, n_boot: int = 1000, seed: int = 1, unit: float = 1e6) -> tuple[float, float]:
    """95 % bootstrap interval of the q-th percentile."""
    a = np.asarray(list(values), dtype=float) / unit
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, a.size, size=(n_boot, a.size))
    stats = np.percentile(a[idx], q, axis=1)
    return float(np.percentile(stats, 2.5)), float(np.percentile(stats, 97.5))


def fmt(x: Optional[float], digits: int = 3) -> str:
    return "" if x is None else f"{x:.{digits}f}"


def half_up(x: Optional[float], digits: int = 1) -> str:
    """Fixed-point text rounded half up (66.25 -> 66.3), the rounding of the manuscript.

    format() rounds a value that lies exactly half-way to the even digit (66.25 -> 66.2)."""
    if x is None:
        return ""
    return str(Decimal(repr(float(x))).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP))


# ----------------------------------------------------------------------------- environment

def _powershell(command: str) -> str:
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", command], capture_output=True, timeout=60)
    except Exception:
        return ""
    # The console code page of the child differs between hosts (UTF-8 or the ANSI code page).
    for encoding in ("utf-8", "mbcs", "cp949"):
        try:
            return out.stdout.decode(encoding).strip()
        except (UnicodeDecodeError, LookupError):
            continue
    return out.stdout.decode("utf-8", "replace").strip()


def capture_environment() -> dict:
    """Hardware, operating system and software versions of the host that ran the experiments.

    The host name, user name and file paths are deliberately not recorded.
    """
    env: dict = {
        "captured_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "os": {"system": platform.system(), "release": platform.release(), "version": platform.version(),
               "machine": platform.machine()},
        "python": {"version": platform.python_version(), "implementation": platform.python_implementation(),
                   "build": " ".join(platform.python_build())},
        "openssl": ssl.OPENSSL_VERSION,
        "logical_cpus": os.cpu_count(),
        "packages": {},
        "clock": {"perf_counter_resolution_s": time.get_clock_info("perf_counter").resolution,
                  "monotonic_resolution_s": time.get_clock_info("monotonic").resolution},
    }
    for name in ("ocpp", "websockets", "cryptography", "aiohttp", "jsonschema", "numpy", "matplotlib"):
        try:
            env["packages"][name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            env["packages"][name] = None
    if sys.platform == "win32":
        cpu = _powershell("Get-CimInstance Win32_Processor | Select-Object -First 1 "
                          "Name,NumberOfCores,NumberOfLogicalProcessors,MaxClockSpeed | ConvertTo-Json -Compress")
        osinfo = _powershell("Get-CimInstance Win32_OperatingSystem | Select-Object Caption,Version,BuildNumber "
                             "| ConvertTo-Json -Compress")
        memory = _powershell("(Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory")
        power = _powershell("powercfg /getactivescheme")
        try:
            env["cpu"] = json.loads(cpu)
        except ValueError:
            env["cpu"] = {"Name": platform.processor()}
        try:
            env["os"]["edition"] = json.loads(osinfo)
        except ValueError:
            pass
        try:
            env["memory_gb"] = round(int(memory) / 2 ** 30, 1)
        except ValueError:
            env["memory_gb"] = None
        env["power_plan"] = power.split("(")[-1].rstrip(")") if "(" in power else power
    else:
        env["cpu"] = {"Name": platform.processor()}
    return env
