"""Process orchestration: prepare a work directory, start, kill and restart the services."""

from __future__ import annotations

import asyncio
import datetime as dt
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

import aiohttp

from .clients import Admin
from .common import HOST, Layout, default_work_root, iso, make_ports, utcnow, write_json
from .defaults import (CSMS_PROFILES, EMS_PROFILES, P, b1_acl_a2_from_bundle, b1_acl_from_policy,
                       make_a2_bundle)
from .pki import generate_pki, load_key
from .sigenv import sign_blob

PROTOTYPE_DIR = Path(__file__).resolve().parent.parent

SERVICES = {
    # name: (module, admin port key)
    "ocsp": ("zt.ocsp", "ocsp"),
    "pe": ("zt.pe_service", "pe_admin"),
    "csms": ("zt.csms", "csms_admin"),
    "stations": ("zt.station", "station_admin"),
    "relay": ("zt.relay", None),
}
START_ORDER = ("ocsp", "pe", "csms", "stations", "relay")


def _ports_free(ports: list[int]) -> bool:
    for port in ports:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((HOST, port))
            except OSError:
                return False
    return True


def find_base_port(n_intake: int) -> int:
    start = int(os.environ.get("ZT_BASE_PORT", "19000"))
    for base in range(start, start + 20000, 1000):
        needed = list(range(base, base + 9)) + list(range(base + 100, base + 100 + n_intake))
        if _ports_free(needed):
            return base
    raise RuntimeError("no free port range found")


class Cluster:
    """One set of emulated services with its own work directory, PKI and configuration."""

    def __init__(self, name: str, topology: dict, policy: dict, *,
                 csms_profiles: Optional[dict] = None, ems_profiles: Optional[dict] = None,
                 csms_args: Optional[list[str]] = None, station_args: Optional[list[str]] = None,
                 ocsp_validity_s: Optional[float] = None,
                 extra_principals: Optional[dict] = None, work_root: Optional[Path] = None,
                 services: tuple = START_ORDER):
        self.name = name
        self.topology = topology
        self.policy = policy
        self.csms_profiles = csms_profiles or CSMS_PROFILES
        self.ems_profiles = ems_profiles or EMS_PROFILES
        self.csms_args = list(csms_args or [])
        self.station_args = list(station_args or [])
        self.ocsp_validity_s = ocsp_validity_s if ocsp_validity_s is not None else P("ocsp.response_validity_s")
        self.extra_principals = extra_principals or {}
        self.layout = Layout((work_root or default_work_root()) / name)
        self.services = services
        self.procs: dict[str, subprocess.Popen] = {}
        self._logs: dict[str, object] = {}
        self.ports: dict = {}
        self.admin: Optional[Admin] = None

    # ------------------------------------------------------------------ preparation

    def prepare(self) -> "Cluster":
        layout = self.layout
        if layout.work.exists():
            shutil.rmtree(layout.work, ignore_errors=True)
        layout.ensure()
        stations = self.topology["stations"]
        intake = [s["id"] for s in stations if s.get("ems_intake")]
        self.ports = make_ports(find_base_port(len(intake)), intake)
        write_json(layout.config / "ports.json", self.ports)
        write_json(layout.config / "topology.json", self.topology)

        principals = {
            "csms": ["server", "client"], "pe": ["server"], "pa": [], "operator": [], "ocsp": ["ocsp"],
            "gw-1": ["server", "client"], "fgw-1": ["server", "client"],
            "dso-a": ["client"], "dso-b": ["client"], "dso-c": ["client"],
            "ems-a": ["client"], "ems-b": ["client"], "ems-c": ["client"],
            "CS-PROBE": ["client"],
        }
        principals.update({s["id"]: ["server", "client"] for s in stations})
        principals.update(self.extra_principals)
        generate_pki(layout, principals, f"http://{HOST}:{self.ports['ocsp']}/")

        write_json(layout.config / "policy.json", self.policy)
        write_json(layout.config / "b1_acl.json", b1_acl_from_policy(self.policy))
        write_json(layout.config / "profiles.json", self.csms_profiles)
        write_json(layout.config / "ems_profiles.json", self.ems_profiles)

        operator_key = load_key(layout.key("operator"))
        sites = self.topology.get("sites") or {}
        default_bundle = make_a2_bundle(sites, selected=False)
        write_json(layout.config / "a2_bundle.json", sign_blob(default_bundle, operator_key))
        write_json(layout.config / "a2_bundle_envelope.json",
                   sign_blob(make_a2_bundle(sites, selected=True), operator_key))
        expired = make_a2_bundle(sites, selected=False, version="A2-bundle-0")
        expired["issued_at"] = iso(utcnow() - dt.timedelta(days=2))
        expired["valid_until"] = iso(utcnow() - dt.timedelta(days=1))
        write_json(layout.config / "a2_bundle_expired.json", sign_blob(expired, operator_key))
        write_json(layout.config / "b1_acl_a2.json", b1_acl_a2_from_bundle(default_bundle))
        return self

    # ------------------------------------------------------------------ processes

    def _spawn(self, service: str) -> None:
        module, _ = SERVICES[service]
        args = [sys.executable, "-m", module, "--work", str(self.layout.work)]
        if service == "csms":
            args += self.csms_args
        if service == "stations":
            args += self.station_args
        if service == "ocsp":
            args += ["--validity-s", str(self.ocsp_validity_s)]
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1")
        log = open(self.layout.logs / f"{service}.log", "a", encoding="utf-8")
        self._logs[service] = log
        self.procs[service] = subprocess.Popen(args, cwd=str(PROTOTYPE_DIR), stdout=log,
                                               stderr=subprocess.STDOUT, env=env)

    async def _wait_ready(self, service: str, timeout_s: float = 60.0) -> None:
        _, admin_key = SERVICES[service]
        deadline = time.monotonic() + timeout_s
        n_stations = len(self.topology["stations"])
        while time.monotonic() < deadline:
            if self.procs[service].poll() is not None:
                raise RuntimeError(f"{service} exited during start; see {self.layout.logs / (service + '.log')}")
            try:
                if admin_key is None:
                    with socket.create_connection((HOST, self.ports["relay_dso"]), timeout=0.5):
                        return
                data = await self.admin.get(admin_key, "/admin/health", timeout_s=2.0)
                if service == "stations":
                    if data.get("connected") == n_stations:
                        return
                elif data.get("ok"):
                    return
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
                pass
            await asyncio.sleep(0.1)
        raise RuntimeError(f"{service} not ready after {timeout_s} s; see {self.layout.logs / (service + '.log')}")

    async def start_service(self, service: str, wait: bool = True) -> float:
        """Start one service. Returns the wall-clock time at which it was spawned."""
        t = time.time()
        self._spawn(service)
        if wait:
            await self._wait_ready(service)
        return t

    def kill(self, service: str) -> float:
        """Terminate one service abruptly. Returns the wall-clock time of the kill."""
        proc = self.procs.get(service)
        t = time.time()
        if proc is not None and proc.poll() is None:
            proc.kill()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
        log = self._logs.pop(service, None)
        if log is not None:
            log.close()
        return t

    async def start(self) -> "Cluster":
        self.admin = Admin(self.ports)
        for service in START_ORDER:
            if service in self.services:
                await self.start_service(service)
        return self

    async def stop(self) -> None:
        for service in reversed(START_ORDER):
            if service in self.procs:
                self.kill(service)
        self.procs.clear()
        if self.admin is not None:
            await self.admin.close()
            self.admin = None

    async def __aenter__(self) -> "Cluster":
        self.prepare()
        try:
            await self.start()
        except BaseException:
            await self.stop()
            raise
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.stop()
        # The work directory (test PKI, logs) is removed after a clean run. It is kept when the
        # run failed, for diagnosis, or when ZT_KEEP_WORK=1.
        if exc_type is None and os.environ.get("ZT_KEEP_WORK") != "1":
            for _ in range(5):
                shutil.rmtree(self.layout.work, ignore_errors=True)
                if not self.layout.work.exists():
                    break
                await asyncio.sleep(0.3)        # a log file of a just-killed process may still be held
