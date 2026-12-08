"""DSO and EMS clients, and a small client for the experiment-control (admin) endpoints."""

from __future__ import annotations

import datetime as dt
import json
from typing import Optional

import aiohttp

from .common import HOST, Layout, client_ssl_context, iso, perf_ns, utcnow
from .ocsp import StatusChecker
from .pki import load_cert, load_key
from .sigenv import build_envelope


class Principal:
    """A DSO or EMS: signing key, certificate and a persistent mTLS session."""

    def __init__(self, layout: Layout, name: str, request_ttl_s: float = 30.0):
        self.layout = layout
        self.name = name
        self.ports = layout.ports()
        self.key = load_key(layout.key(name))
        self.cert = load_cert(layout.cert(name))
        self.request_ttl_s = request_ttl_s
        self.staple: Optional[bytes] = None
        self._ssl = client_ssl_context(layout, name)
        self._session: Optional[aiohttp.ClientSession] = None
        self._status = StatusChecker(load_cert(layout.ca), f"http://{HOST}:{self.ports['ocsp']}/", timeout_s=2.0)

    async def session(self) -> aiohttp.ClientSession:
        if self._session is None:
            self._session = aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(ssl=self._ssl, limit=256, keepalive_timeout=120))
        return self._session

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None
        await self._status.close()

    async def refresh_staple(self) -> bool:
        """Fetch a certificate-status response for this principal's own certificate."""
        try:
            self.staple = await self._status.fetch(self.cert)
            return True
        except Exception:
            return False

    def envelope(self, payload: dict, *, staple: bool = True, sign: bool = True, **kwargs) -> dict:
        kwargs.setdefault("ttl_s", self.request_ttl_s)
        return build_envelope(payload, self.name, self.key, self.cert,
                              staple=self.staple if staple else None, sign=sign, **kwargs)

    async def post(self, url: str, envelope: dict, headers: Optional[dict] = None,
                   timeout_s: float = 30.0) -> tuple[int, dict, int]:
        """POST a request; returns (HTTP status, response body, elapsed nanoseconds)."""
        session = await self.session()
        body = json.dumps(envelope).encode("utf-8")
        hdrs = {"Content-Type": "application/json"}
        if headers:
            hdrs.update(headers)
        t0 = perf_ns()
        try:
            async with session.post(url, data=body, headers=hdrs,
                                    timeout=aiohttp.ClientTimeout(total=timeout_s)) as r:
                raw = await r.read()
                elapsed = perf_ns() - t0
                try:
                    data = json.loads(raw)
                except ValueError:
                    data = {"outcome": "error", "raw": raw[:200].decode("utf-8", "replace")}
                return r.status, data, elapsed
        except Exception as exc:
            return 0, {"outcome": "error", "error": f"{type(exc).__name__}: {exc}"[:200]}, perf_ns() - t0


# ----------------------------------------------------------------------------- A1 helpers

def capacity_payload(originator: str, group_id: str, action: str = "set_capacity_limit",
                     limit_kw: Optional[float] = None, duration_s: float = 900.0,
                     valid_from: Optional[dt.datetime] = None) -> dict:
    payload = {"message": "GroupCapacityRequest", "originator": originator, "group_id": group_id,
               "action": action}
    if action == "set_capacity_limit":
        start = valid_from or utcnow()
        payload.update({"limit_kw": float(limit_kw), "direction": "import", "valid_from": iso(start),
                        "valid_to": iso(start + dt.timedelta(seconds=duration_s))})
    return payload


def ingress_url(ports: dict, profile: str, via_relay: bool = False) -> str:
    port = ports["relay_dso"] if via_relay else ports["csms_ingress"]
    return f"https://{HOST}:{port}/ingress/{profile}/v1/group-capacity"


# ----------------------------------------------------------------------------- A2 helpers

def constraint_payload(originator: str, site_id: str, station_id: str, action: str, constraint_id: str,
                       limit_kw: Optional[float] = None, direction: str = "import",
                       valid_for_s: Optional[float] = None, transfer_to: Optional[str] = None) -> dict:
    payload = {"message": "ExternalConstraintRequest", "originator": originator, "site_id": site_id,
               "target": {"station_id": station_id, "evse_id": 0}, "action": action,
               "constraint_id": constraint_id}
    if action in ("add", "replace"):
        payload.update({"limit_kw": float(limit_kw), "direction": direction})
        if valid_for_s is not None:
            start = utcnow()
            payload.update({"valid_from": iso(start), "valid_to": iso(start + dt.timedelta(seconds=valid_for_s))})
    if action == "transfer_control":
        payload["transfer_to"] = transfer_to
    return payload


def intake_url(ports: dict, station_id: str, profile: str, via_relay: bool = False) -> str:
    port = ports["ems_intake"][station_id]
    if via_relay:
        return f"https://{HOST}:{ports['relay_ems']}/station/{port}/ems/{profile}/v1/constraint"
    return f"https://{HOST}:{port}/ems/{profile}/v1/constraint"


# ----------------------------------------------------------------------------- admin client

class Admin:
    """Plain-HTTP client for the experiment-control endpoints (loopback only)."""

    def __init__(self, ports: dict):
        self.ports = ports
        self._session: Optional[aiohttp.ClientSession] = None

    async def session(self) -> aiohttp.ClientSession:
        if self._session is None:
            self._session = aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=64))
        return self._session

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def get(self, service: str, path: str, timeout_s: float = 10.0, **params) -> dict:
        session = await self.session()
        async with session.get(f"http://{HOST}:{self.ports[service]}{path}", params=params,
                               timeout=aiohttp.ClientTimeout(total=timeout_s)) as r:
            return await r.json()

    async def post(self, service: str, path: str, body: dict, timeout_s: float = 30.0) -> dict:
        session = await self.session()
        async with session.post(f"http://{HOST}:{self.ports[service]}{path}", json=body,
                                timeout=aiohttp.ClientTimeout(total=timeout_s)) as r:
            return await r.json()

    # convenience wrappers ---------------------------------------------------

    async def composite_w(self, station_id: str) -> Optional[float]:
        """Effective limit of a station as reported by OCPP GetCompositeSchedule."""
        data = await self.post("csms_admin", "/admin/composite", {"station_id": station_id})
        return data.get("limit_w")

    async def station_state(self, station_id: str) -> dict:
        return await self.get("station_admin", "/admin/state", station=station_id)

    async def notifications(self, since: float = 0.0, station: Optional[str] = None) -> list[dict]:
        params = {"since": str(since)}
        if station:
            params["station"] = station
        return (await self.get("csms_admin", "/admin/notifications", **params))["notifications"]
