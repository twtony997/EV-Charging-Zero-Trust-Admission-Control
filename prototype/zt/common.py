"""Shared helpers: canonical JSON, time, JSONL logging, TLS contexts, work-directory layout."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import os
import ssl
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

# vendorId used in OCPP customData to carry the grant reference.
VENDOR_ID = "org.zt-prototype"

# Request actions understood by the DSO ingress and their OCPP translation.
A1_ACTIONS = {
    "set_capacity_limit": {"ocpp_action": "SetChargingProfile", "purpose": "ChargingStationMaxProfile"},
    "clear_capacity_limit": {"ocpp_action": "ClearChargingProfile", "purpose": "ChargingStationMaxProfile"},
}

# Actions understood by the station-side EMS intake.
A2_ACTIONS = ("add", "replace", "withdraw", "transfer_control")


# --------------------------------------------------------------------------- JSON / hashing

def canonical_json(obj: Any) -> bytes:
    """Deterministic JSON encoding used for signatures and hashes.

    Sorted keys, no insignificant whitespace, UTF-8. Signer and verifier both re-encode the parsed object with this function,
      so the byte string does not depend on how the message was formatted in transit.
    """
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def b64e(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def b64d(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"), validate=True)


# --------------------------------------------------------------------------- time

def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def iso(t: dt.datetime) -> str:
    """RFC 3339 timestamp in UTC with millisecond precision."""
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


def now_iso() -> str:
    return iso(utcnow())


def parse_iso(text: str) -> dt.datetime:
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    t = dt.datetime.fromisoformat(text)
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    return t


def epoch(text: str) -> float:
    return parse_iso(text).timestamp()


def perf_ns() -> int:
    return time.perf_counter_ns()


# --------------------------------------------------------------------------- logging

class JsonlWriter:
    """Append-only JSON-lines writer, flushed after every record."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._f = open(self.path, "a", encoding="utf-8")

    def write(self, record: dict) -> None:
        self._f.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        self._f.flush()

    def close(self) -> None:
        try:
            self._f.close()
        except Exception:
            pass


def read_jsonl(path: Path) -> list[dict]:
    path = Path(path)
    if not path.exists():
        return []
    out = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def read_json(path: Path) -> Any:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def write_json(path: Path, obj: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


# --------------------------------------------------------------------------- work directory

def default_work_root() -> Path:
    """Directory for run-time material (test PKI, logs, raw outputs).

    Kept outside the source tree so that a synchronised folder is not touched while the experiments run. 
    Override with ZT_WORK_DIR.
    """
    env = os.environ.get("ZT_WORK_DIR")
    if env:
        return Path(env)
    return Path(tempfile.gettempdir()) / "zt-prototype-work"


class Layout:
    """Paths inside one work directory."""

    def __init__(self, work: Path):
        self.work = Path(work)
        self.pki = self.work / "pki"
        self.config = self.work / "config"
        self.logs = self.work / "logs"
        self.out = self.work / "out"

    def ensure(self) -> "Layout":
        for p in (self.pki, self.config, self.logs, self.out):
            p.mkdir(parents=True, exist_ok=True)
        return self

    def cert(self, name: str) -> Path:
        return self.pki / f"{name}.cert.pem"

    def key(self, name: str) -> Path:
        return self.pki / f"{name}.key.pem"

    @property
    def ca(self) -> Path:
        return self.pki / "ca.cert.pem"

    def ports(self) -> dict:
        return read_json(self.config / "ports.json")

    def topology(self) -> dict:
        return read_json(self.config / "topology.json")


def make_ports(base: int, intake_stations: list[str]) -> dict:
    ports = {
        "csms_ocpp": base + 0,
        "csms_ingress": base + 1,
        "csms_admin": base + 2,
        "pe": base + 3,
        "pe_admin": base + 4,
        "ocsp": base + 5,
        "relay_dso": base + 6,
        "relay_ems": base + 7,
        "station_admin": base + 8,
        "ems_intake": {sid: base + 100 + i for i, sid in enumerate(intake_stations)},
    }
    return ports


HOST = "127.0.0.1"


# --------------------------------------------------------------------------- TLS

def server_ssl_context(layout: Layout, name: str, require_client_cert: bool = True,
                       max_version: Optional[ssl.TLSVersion] = None) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if max_version is not None:
        ctx.maximum_version = max_version
    ctx.load_cert_chain(str(layout.cert(name)), str(layout.key(name)))
    ctx.load_verify_locations(str(layout.ca))
    ctx.verify_mode = ssl.CERT_REQUIRED if require_client_cert else ssl.CERT_NONE
    return ctx


def client_ssl_context(layout: Layout, name: Optional[str],
                       max_version: Optional[ssl.TLSVersion] = None) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if max_version is not None:
        ctx.maximum_version = max_version
    ctx.load_verify_locations(str(layout.ca))
    ctx.check_hostname = True
    if name is not None:
        ctx.load_cert_chain(str(layout.cert(name)), str(layout.key(name)))
    return ctx


def peer_common_name(peercert: Optional[dict]) -> Optional[str]:
    """Common name of the TLS peer from ssl.getpeercert() output."""
    if not peercert:
        return None
    for rdn in peercert.get("subject", ()):
        for key, value in rdn:
            if key == "commonName":
                return value
    return None


def transport_peer_cn(transport) -> Optional[str]:
    if transport is None:
        return None
    return peer_common_name(transport.get_extra_info("peercert"))
