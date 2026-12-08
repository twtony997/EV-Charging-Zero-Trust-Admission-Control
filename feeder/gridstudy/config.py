"""Configuration loading."""
from __future__ import annotations

import copy
import pathlib
import tomllib

ROOT = pathlib.Path(__file__).resolve().parents[1]


def load_config(path: str | pathlib.Path | None = None) -> dict:
    p = pathlib.Path(path) if path else ROOT / "config" / "base.toml"
    with open(p, "rb") as f:
        cfg = tomllib.load(f)
    cfg["_root"] = str(ROOT)
    return cfg


def with_overrides(cfg: dict, overrides: dict | None) -> dict:
    """Return a deep copy of cfg with dotted-key overrides applied,
    e.g. {"ev.energy_scale": 2.0}."""
    out = copy.deepcopy(cfg)
    for key, val in (overrides or {}).items():
        node = out
        parts = key.split(".")
        for k in parts[:-1]:
            node = node[k]
        node[parts[-1]] = val
    return out
