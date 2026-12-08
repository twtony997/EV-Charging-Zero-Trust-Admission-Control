"""Authorization-delay models.

A delay case is a table in the configuration ([delay.<name>]). Supported types:
  const      fixed delay in seconds
  lognormal  two-parameter lognormal matched to a mean and a 95th percentile (ms)
  sum        sum of other named cases (independent draws)
  empirical  bootstrap from measured samples in a CSV file
"""
from __future__ import annotations

import csv
import math
import pathlib

import numpy as np

Z95 = 1.6448536269514722


def lognormal_params(mean: float, p95: float) -> tuple[float, float]:
    """mu, sigma of a lognormal with the given mean and 95th percentile."""
    c = math.log(p95 / mean)
    disc = Z95 * Z95 - 2.0 * c
    if c <= 0 or disc < 0:
        raise ValueError("p95 must exceed the mean and be attainable by a lognormal")
    sigma = Z95 - math.sqrt(disc)
    mu = math.log(mean) - 0.5 * sigma * sigma
    return mu, sigma


class DelayModel:
    def __init__(self, name: str, cfg: dict):
        self.name = name
        spec = cfg["delay"][name]
        self.kind = spec["type"]
        if self.kind == "const":
            self.s = float(spec["s"])
        elif self.kind == "lognormal":
            self.mu, self.sigma = lognormal_params(spec["mean_ms"] / 1000.0, spec["p95_ms"] / 1000.0)
        elif self.kind == "sum":
            self.parts = [DelayModel(p, cfg) for p in spec["parts"]]
        elif self.kind == "empirical":
            path = pathlib.Path(cfg["_root"]) / spec["csv"]
            scale = {"ms": 1e-3, "s": 1.0, "us": 1e-6}[spec.get("unit", "ms")]
            where = spec.get("where", {})
            vals = []
            with open(path, newline="", encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    if all(str(row.get(k)) == str(v) for k, v in where.items()):
                        vals.append(float(row[spec["column"]]) * scale)
            if not vals:
                raise ValueError(f"no samples selected for delay case {name}")
            self.samples = np.asarray(vals)
        else:
            raise ValueError(f"unknown delay type {self.kind}")

    def sample(self, rng: np.random.Generator) -> float:
        if self.kind == "const":
            return self.s
        if self.kind == "lognormal":
            return float(rng.lognormal(self.mu, self.sigma))
        if self.kind == "sum":
            return float(sum(p.sample(rng) for p in self.parts))
        return float(rng.choice(self.samples))

    def describe(self, n: int = 200_000, seed: int = 12345) -> dict:
        rng = np.random.default_rng(seed)
        x = np.array([self.sample(rng) for _ in range(n)]) if self.kind != "const" else np.array([self.s])
        return {"case": self.name, "type": self.kind, "mean_s": float(x.mean()),
                "p50_s": float(np.percentile(x, 50)), "p95_s": float(np.percentile(x, 95)),
                "p99_s": float(np.percentile(x, 99))}


class ConstDelay:
    """Fixed delay used by the sweeps."""

    def __init__(self, s: float):
        self.s = float(s)
        self.name = f"const_{s:g}s"

    def sample(self, rng) -> float:
        return self.s


def make_delay(spec, cfg: dict):
    """spec is a case name (str) or a number of seconds."""
    if isinstance(spec, (int, float)):
        return ConstDelay(spec)
    return DelayModel(spec, cfg)
