"""CSMS process: OCPP 2.0.1 server, DSO ingress API, ingress PEP, translator, dispatch PEP.

Request path (profile "zt"):

    DSO --HTTPS(mTLS)--> ingress API
        baseline          TLS peer authenticated, schema valid               (all profiles)
        ingress PEP       information adapter collects verified attributes   (zt only)
                          Policy Engine decides allow_1(x); PA issues a grant
        translator        one request -> k station commands (fan-out)        (all profiles)
        dispatch PEP      every command checked against the grant            (zt only)
    --OCPP 2.0.1 / WSS (Security Profile 3)--> stations

The profile in the URL selects the configuration under test (b0, b1 or a zt variant), 
so that configurations can be interleaved in one run. 
That selector is an experiment convenience, not part of the design.

Run with:  python -m zt.csms --work <dir>
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import time
from typing import Optional

import aiohttp
from aiohttp import web
from jsonschema import Draft202012Validator
from ocpp.routing import on
from ocpp.v201 import ChargePoint as OcppChargePoint
from ocpp.v201 import call, call_result, datatypes, enums
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from . import policy_a1
from .common import (A1_ACTIONS, HOST, VENDOR_ID, JsonlWriter, Layout, b64d, client_ssl_context, epoch,
                     now_iso, perf_ns, read_json, server_ssl_context, transport_peer_cn)
from .contract import PERMIT, Decision, cert_status_term, decide, deny_unavailable, fail, freshness_terms, ok, origin_term
from .dispatch_pep import Command, DispatchPep, GrantError, Violation
from .grant import RULE_RANGE, RULE_REDUCE_ONLY, degraded_grant, grant_id_of, preauth_floor_w
from .ocsp import StatusChecker
from .pe_service import PolicyEngine
from .pki import load_cert
from .sigenv import OriginVerifier, ReplayCache, request_hash

LOG = logging.getLogger("zt.csms")

DEFAULT_PROFILE = {
    "mode": "zt",              # b0 | b1 | zt
    "ocsp": "staple",          # online | cache | staple | none
    "pe": "remote",            # remote | embedded
    "dispatch_pep": True,      # False = ingress PEP only
    "failure_policy": "F1",    # F1 deny new action | F2 degraded, reduce-only | F2b degraded, pre-approved range
                               # | F3 admit all
    "cache_ttl_s": 10.0,
    "staple_max_age_s": None,
}

INGRESS_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["payload"],
    "additionalProperties": False,
    "properties": {
        "payload": {
            "type": "object",
            "additionalProperties": False,
            "required": ["message", "originator", "group_id", "action"],
            "properties": {
                "message": {"const": "GroupCapacityRequest"},
                "originator": {"type": "string", "minLength": 1, "maxLength": 64},
                "group_id": {"type": "string", "minLength": 1, "maxLength": 64},
                "action": {"enum": sorted(A1_ACTIONS)},
                "limit_kw": {"type": "number", "minimum": 0},
                "direction": {"enum": ["import", "export"]},
                "valid_from": {"type": "string", "maxLength": 40},
                "valid_to": {"type": "string", "maxLength": 40},
            },
            "allOf": [{
                "if": {"properties": {"action": {"const": "set_capacity_limit"}}},
                "then": {"required": ["limit_kw", "direction", "valid_from", "valid_to"]},
            }],
        },
        "security": {"type": "object"},
    },
}

EPS_W = 1e-3


class Stages:
    """Per-request stage timer (monotonic, nanoseconds)."""

    def __init__(self):
        self.t0 = perf_ns()
        self.last = self.t0
        self.d: dict[str, int] = {}

    def mark(self, name: str) -> None:
        now = perf_ns()
        self.d[name] = self.d.get(name, 0) + (now - self.last)
        self.last = now

    def add(self, name: str, ns: int) -> None:
        self.d[name] = self.d.get(name, 0) + ns

    def sync(self) -> None:
        self.last = perf_ns()

    def total(self) -> int:
        return perf_ns() - self.t0


class Registry:
    """Group registry of the CSMS: station ratings, group membership with versions, group state."""

    def __init__(self, topology: dict):
        self.stations = {s["id"]: s for s in topology["stations"]}
        self.groups = {gid: {"version": 1, "members": list(members)} for gid, members in topology["groups"].items()}
        self.operating_state = {gid: "normal" for gid in self.groups}
        self.applied_limit_kw: dict[str, Optional[float]] = {gid: None for gid in self.groups}

    def snapshot(self, group_id: str) -> Optional[dict]:
        group = self.groups.get(group_id)
        if group is None:
            return None
        return {
            "group_id": group_id,
            "version": group["version"],
            "members": [{"id": sid, "rated_kw": self.stations[sid]["rated_kw"]} for sid in group["members"]],
        }

    def set_members(self, group_id: str, members: list[str]) -> dict:
        group = self.groups.setdefault(group_id, {"version": 0, "members": []})
        group["members"] = list(members)
        group["version"] += 1
        self.operating_state.setdefault(group_id, "normal")
        self.applied_limit_kw.setdefault(group_id, None)
        return self.snapshot(group_id)

    def outsider(self, group_id: str) -> Optional[str]:
        members = set(self.groups[group_id]["members"])
        for sid in self.stations:
            if sid not in members:
                return sid
        return None


class StationLink(OcppChargePoint):
    """CSMS side of one station's OCPP connection."""

    def __init__(self, station_id: str, connection, csms: "Csms"):
        super().__init__(station_id, connection, response_timeout=10)
        self.csms = csms

    @on(enums.Action.boot_notification)
    def on_boot_notification(self, charging_station, reason, **kwargs):
        return call_result.BootNotification(current_time=now_iso(), interval=300,
                                            status=enums.RegistrationStatusEnumType.accepted)

    @on(enums.Action.heartbeat)
    def on_heartbeat(self, **kwargs):
        return call_result.Heartbeat(current_time=now_iso())

    @on(enums.Action.notify_charging_limit)
    def on_notify_charging_limit(self, charging_limit, charging_schedule=None, evse_id=None, **kwargs):
        limit = None
        if charging_schedule:
            periods = charging_schedule[0].get("charging_schedule_period") or []
            if periods:
                limit = periods[0].get("limit")
        self.csms.note(self.id, "NotifyChargingLimit",
                       {"source": charging_limit.get("charging_limit_source"), "limit_w": limit, "evse_id": evse_id})
        return call_result.NotifyChargingLimit()

    @on(enums.Action.cleared_charging_limit)
    def on_cleared_charging_limit(self, charging_limit_source, evse_id=None, **kwargs):
        self.csms.note(self.id, "ClearedChargingLimit", {"source": charging_limit_source, "evse_id": evse_id})
        return call_result.ClearedChargingLimit()


class PeUnavailable(Exception):
    pass


class PeClient:
    """mTLS client of the Policy Engine with a timeout and a circuit breaker."""

    def __init__(self, layout: Layout, url: str, timeout_s: float, breaker_s: float):
        self.url = url
        self._ssl = client_ssl_context(layout, "csms")
        self._timeout = aiohttp.ClientTimeout(total=timeout_s)
        self._session: Optional[aiohttp.ClientSession] = None
        self.breaker_s = breaker_s
        self.open_until = 0.0

    async def post(self, path: str, body: dict) -> dict:
        if time.monotonic() < self.open_until:
            raise PeUnavailable("circuit open")
        if self._session is None:
            self._session = aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(ssl=self._ssl, limit=64, keepalive_timeout=60))
        try:
            async with self._session.post(self.url + path, json=body, timeout=self._timeout) as r:
                if r.status != 200:
                    raise PeUnavailable(f"HTTP {r.status}")
                return await r.json()
        except PeUnavailable:
            self.open_until = time.monotonic() + self.breaker_s
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
            self.open_until = time.monotonic() + self.breaker_s
            raise PeUnavailable(f"{type(exc).__name__}: {exc}"[:160]) from exc

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()


class Csms:
    def __init__(self, layout: Layout, args):
        self.layout = layout
        self.ports = layout.ports()
        self.topology = layout.topology()
        self.registry = Registry(self.topology)
        self.profiles = {name: dict(DEFAULT_PROFILE, **p)
                         for name, p in read_json(layout.config / "profiles.json").items()}
        self.acl = read_json(layout.config / "b1_acl.json")
        self.expected_policy_version = read_json(layout.config / "policy.json")["policy_version"]
        self.fault_injection = args.enable_fault_injection
        self.degraded_ttl_s = args.degraded_grant_ttl_s
        self.preauth_refresh_s = args.preauth_refresh_s

        self.ca = load_cert(layout.ca)
        self.origin_verifier = OriginVerifier(self.ca)
        self.replay = ReplayCache()
        self.status = StatusChecker(self.ca, f"http://{HOST}:{self.ports['ocsp']}/", timeout_s=args.ocsp_timeout_s,
                                    breaker_s=args.breaker_s)
        pe_url = f"https://{HOST}:{self.ports['pe']}"
        self.pe = PeClient(layout, pe_url, args.pe_timeout_s, args.breaker_s)
        self.pe_background = PeClient(layout, pe_url, args.pe_timeout_s, 0.0)
        self.embedded_pe: Optional[PolicyEngine] = None
        self.dispatch_pep = DispatchPep(load_cert(layout.cert("pa")))
        self.preauth_ctx: Optional[dict] = None
        # Rate limit of degraded mode, per group: start and limit of the current interval,
        # the change still to be completed, and a log for the experiments.
        self.ramp_window: dict[str, tuple[float, float]] = {}
        self.ramp_pending: dict[str, dict] = {}
        self.ramp_log: list[dict] = []

        self.validator = Draft202012Validator(INGRESS_SCHEMA)
        self.cps: dict[str, StationLink] = {}
        self.notifications: list[dict] = []
        self.audit = JsonlWriter(layout.logs / "csms_audit.jsonl")
        self.last_grant: Optional[tuple[str, str]] = None
        self.requests = 0

    # ------------------------------------------------------------------ OCPP side

    async def on_ws(self, ws) -> None:
        station_id = ws.request.path.rsplit("/", 1)[-1]
        # Security Profile 3: the station authenticates with a TLS client certificate.
        if transport_peer_cn(ws.transport) != station_id:
            await ws.close(code=4003, reason="client certificate does not match station identity")
            return
        link = StationLink(station_id, ws, self)
        self.cps[station_id] = link
        try:
            await link.start()
        except ConnectionClosed:
            pass
        finally:
            if self.cps.get(station_id) is link:
                del self.cps[station_id]

    def note(self, station_id: str, kind: str, data: dict) -> None:
        self.notifications.append({"t_wall": time.time(), "station_id": station_id, "type": kind, **data})

    async def send_command(self, cmd: Command) -> dict:
        link = self.cps.get(cmd.station_id)
        if link is None:
            return {"station": cmd.station_id, "status": "offline"}
        custom = None
        if cmd.grant_id:
            custom = {"vendor_id": VENDOR_ID, "grant_id": cmd.grant_id, "request_hash": cmd.request_hash}
        purpose = enums.ChargingProfilePurposeEnumType(cmd.purpose)
        if cmd.ocpp_action == "SetChargingProfile":
            payload = call.SetChargingProfile(
                evse_id=0,
                charging_profile=datatypes.ChargingProfileType(
                    id=100, stack_level=0, charging_profile_purpose=purpose,
                    charging_profile_kind=enums.ChargingProfileKindEnumType.absolute,
                    charging_schedule=[datatypes.ChargingScheduleType(
                        id=1, charging_rate_unit=enums.ChargingRateUnitEnumType.watts,
                        charging_schedule_period=[datatypes.ChargingSchedulePeriodType(
                            start_period=0, limit=round(float(cmd.limit_w), 1))],
                        start_schedule=cmd.valid_from)],
                    valid_from=cmd.valid_from, valid_to=cmd.valid_to),
                custom_data=custom)
        else:
            payload = call.ClearChargingProfile(
                charging_profile_criteria=datatypes.ClearChargingProfileType(
                    charging_profile_purpose=purpose, stack_level=0),
                custom_data=custom)
        try:
            result = await link.call(payload)
        except (asyncio.TimeoutError, ConnectionClosed) as exc:
            return {"station": cmd.station_id, "status": f"error:{type(exc).__name__}"}
        return {"station": cmd.station_id, "status": str(result.status) if result is not None else "CallError"}

    # ------------------------------------------------------------------ translator

    def translate(self, payload: dict, grant_id: Optional[str], req_hash: Optional[str],
                  fault: Optional[str]) -> list[Command]:
        """One group request -> one command per current group member (equal share, capped at rating).

        The translator reads the live registry, not the grant: that is exactly the
        gap the enforcement point before transmission closes. Faults emulate
        translation errors (experiment E3).
        """
        group_id, action = payload["group_id"], payload["action"]
        if fault == "membership_change":
            outsider = self.registry.outsider(group_id)
            if outsider is not None:
                self.registry.set_members(group_id, self.registry.groups[group_id]["members"] + [outsider])
        members = (self.registry.snapshot(group_id) or {"members": []})["members"]
        mapping = A1_ACTIONS[action]
        if fault == "stale_grant" and self.last_grant is not None:
            grant_id, req_hash = self.last_grant
        commands: list[Command] = []
        if action == "set_capacity_limit":
            share_w = float(payload["limit_kw"]) * 1000.0 / max(len(members), 1)
            for m in members:
                limit_w = min(share_w, float(m["rated_kw"]) * 1000.0)
                if fault == "aggregate_exceeded":
                    limit_w = min(2.0 * share_w, float(m["rated_kw"]) * 1000.0)
                commands.append(Command(m["id"], mapping["ocpp_action"], mapping["purpose"], limit_w,
                                        payload["valid_from"], payload["valid_to"], grant_id, req_hash))
            if fault == "station_limit_exceeded" and commands:
                commands[0].limit_w = commands[0].limit_w * 1000.0      # kW/W unit confusion
            if fault == "wrong_action":
                for c in commands:
                    c.ocpp_action, c.limit_w, c.valid_from, c.valid_to = "ClearChargingProfile", None, None, None
        else:
            for m in members:
                commands.append(Command(m["id"], mapping["ocpp_action"], mapping["purpose"], None,
                                        None, None, grant_id, req_hash))
        if fault == "extra_station":
            outsider = self.registry.outsider(group_id)
            if outsider is not None and commands:
                first = commands[0]
                commands.append(Command(outsider, first.ocpp_action, first.purpose, first.limit_w,
                                        first.valid_from, first.valid_to, grant_id, req_hash))
        if fault == "duplicate" and commands:
            first = commands[0]
            commands.append(Command(first.station_id, first.ocpp_action, first.purpose, first.limit_w,
                                    first.valid_from, first.valid_to, grant_id, req_hash))
        return commands

    # ------------------------------------------------------------------ ingress PEP

    async def pe_decide(self, profile: dict, attrs: dict) -> dict:
        if profile["pe"] == "embedded":
            if self.embedded_pe is None:
                self.embedded_pe = PolicyEngine(self.layout, grant_log="pa_grants_embedded.jsonl")
            return self.embedded_pe.decide_a1(attrs)
        return await self.pe.post("/v1/decide", attrs)

    def degraded_decide(self, attrs: dict, service_down: str, now: float,
                        rule: str = RULE_REDUCE_ONLY) -> tuple[Decision, Optional[dict]]:
        """Degraded mode: local decision while a security service is unreachable.

        A limit command is admitted only within a pre-authorization that the PA signed
        while it was reachable: same subject and group, unchanged membership, validity
        not expired. Origin and freshness are still verified locally.

        F2  (rule non_increasing):    new limit not above the applied limit, not below the floor.
        F2b (rule preapproved_range): new limit inside the signed range [floor, ceiling]; a limit
                                      above the range only if it lowers the applied limit; a limit
                                      below the range never.
        """
        request, context = attrs["request"], attrs["context"]
        evidence = dict(attrs["evidence"], clock=now)
        ctx = self.preauth_ctx
        terms = [policy_a1.baseline_1(attrs)]
        subject = policy_a1.subject_of(attrs)
        if ctx is None:
            terms.append(fail("degraded", "contract", "DEGRADED:no_preauthorization", "none was obtained"))
            return decide("A1", terms, None, subject, mode="degraded"), None
        name, record = "freshIfRequired(x)", "A1-FRESHNESS"
        terms.append(origin_term(name, record, record, evidence, ctx["forwarders"]))
        terms += freshness_terms(name, record, record, ctx["freshness"], request, evidence)
        if service_down != "ocsp":
            status = cert_status_term(attrs["evidence"])
            if status is not None:
                terms.append(status)
        signed = ctx["preauths"].get((subject, request.get("group_id"), rule))
        pre = signed["body"] if signed else None
        applied = context.get("applied_limit_kw")
        membership = context.get("membership")
        if pre is None or now > epoch(pre["not_after"]):
            terms.append(fail("degraded", "contract", "DEGRADED:no_valid_preauthorization",
                              f"none for {subject} on {request.get('group_id')}"))
        elif not membership or membership.get("version") != pre["membership_version"]:
            terms.append(fail("degraded", "contract", "DEGRADED:membership_changed"))
        elif request.get("action") != "set_capacity_limit" and rule == RULE_RANGE:
            terms.append(fail("degraded", "contract", "DEGRADED:action_not_preapproved",
                              f"{request.get('action')} is not admitted in degraded mode"))
        elif rule == RULE_RANGE:
            limit_w = float(request["limit_kw"]) * 1000.0
            lo_w, hi_w = preauth_floor_w(pre, context.get("operating_state")), float(pre["ceiling_w"])
            # No limit in force means the group runs at its rating.
            current_w = float(applied) * 1000.0 if applied is not None else float(pre["rated_w"])
            duration = epoch(request["valid_to"]) - epoch(request["valid_from"])
            if duration <= 0 or duration > float(pre["max_duration_s"]):
                terms.append(fail("degraded", "contract", "DEGRADED:interval_outside_preauthorization"))
            elif lo_w - EPS_W <= limit_w <= hi_w + EPS_W:
                terms.append(ok("degraded", "contract", "limit inside the pre-approved range"))
            elif limit_w < lo_w:
                # Below the floor of the operating envelope: denied whatever the direction, so that
                # degraded mode admits no limit the policy engine would deny as too low.
                terms.append(fail("degraded", "contract", "DEGRADED:below_preapproved_range",
                                  f"{limit_w:g} W is below the floor {lo_w:g} W (applied: {current_w:g} W)"))
            elif limit_w < current_w - EPS_W:
                terms.append(ok("degraded", "contract", "above the pre-approved range, lowering the applied limit"))
            else:
                terms.append(fail("degraded", "contract", "DEGRADED:above_preapproved_range",
                                  f"{limit_w:g} W is above {hi_w:g} W and not below the applied {current_w:g} W"))
        elif request.get("action") != "set_capacity_limit":
            terms.append(fail("degraded", "contract", "DEGRADED:action_not_load_reducing",
                              f"{request.get('action')} is not admitted in degraded mode"))
        else:
            limit_w = float(request["limit_kw"]) * 1000.0
            ceiling_w = float(applied) * 1000.0 if applied is not None else float(pre["rated_w"])
            duration = epoch(request["valid_to"]) - epoch(request["valid_from"])
            if limit_w > ceiling_w + EPS_W:
                terms.append(fail("degraded", "contract", "DEGRADED:not_load_reducing",
                                  f"{limit_w:g} W is above the applied {ceiling_w:g} W"))
            elif limit_w < preauth_floor_w(pre, context.get("operating_state")) - EPS_W:
                terms.append(fail("degraded", "contract", "DEGRADED:below_preauthorized_floor",
                                  f"{limit_w:g} W is below the floor "
                                  f"{preauth_floor_w(pre, context.get('operating_state')):g} W"))
            elif duration <= 0 or duration > float(pre["max_duration_s"]):
                terms.append(fail("degraded", "contract", "DEGRADED:interval_outside_preauthorization"))
            else:
                terms.append(ok("degraded", "contract", "load-reducing command within the pre-authorization"))
        decision = decide("A1", terms, ctx["policy_version"], subject, mode="degraded")
        grant = None
        if decision.permitted:
            grant = self.step_grant(signed, subject, request, now)
        return decision, grant

    # ------------------------------------------------------------------ degraded mode: rate limit

    def step_grant(self, signed: dict, subject: str, request: dict, now: float) -> dict:
        """Degraded grant for the next step toward an admitted limit.

        If the pre-authorization carries a rate, the group limit may move by at most that much
        per interval, counted from the limit at the start of the interval. The first step of a
        change is released at once; later steps follow one per interval (ramp_follow).
        """
        pre = signed["body"]
        group_id = request["group_id"]
        applied = self.registry.applied_limit_kw.get(group_id)
        current_w = float(applied) * 1000.0 if applied is not None else float(pre["rated_w"])
        target_w = float(request["limit_kw"]) * 1000.0
        rate_w = pre.get("ramp_w_per_min")
        step_w, ref_t, ref_w = target_w, None, None
        if rate_w is not None:
            rate_w = float(rate_w)
            window = self.ramp_window.get(group_id)
            if (window is None or now - window[0] >= float(pre.get("ramp_interval_s", 60.0))
                    or abs(current_w - window[1]) > rate_w + EPS_W):
                window = (now, current_w)
            ref_t, ref_w = window
            step_w = min(max(target_w, ref_w - rate_w), ref_w + rate_w)
        return degraded_grant(signed, subject=subject, request=request, now=now, ttl_s=self.degraded_ttl_s,
                              applied_before_w=None if applied is None else current_w,
                              step_limit_w=step_w, ramp_ref_w=ref_w, ramp_ref_t=ref_t,
                              operating_state=self.registry.operating_state.get(group_id))

    def ramp_note(self, group_id: str, kind: str, **data) -> None:
        self.ramp_log.append({"t_wall": time.time(), "group_id": group_id, "event": kind, **data})

    def ramp_cancel(self, group_id: str, why: str = "superseded by a command admitted in normal operation") -> None:
        """A command admitted outside degraded mode replaces whatever degraded mode was completing."""
        self.ramp_window.pop(group_id, None)
        entry = self.ramp_pending.pop(group_id, None)
        if entry is not None:
            entry["task"].cancel()
            self.ramp_note(group_id, "stopped", reason=why, target_kw=entry["target_kw"])

    def ramp_after_step(self, grant_obj: dict, payload: dict, req_hash: Optional[str]) -> dict:
        """Book-keeping after the first step of a degraded-mode change was sent."""
        group_id = payload["group_id"]
        pre = grant_obj["preauth"]["body"]
        step_kw = float(grant_obj["group_limit_w"]) / 1000.0
        target_kw = float(grant_obj["target_limit_w"]) / 1000.0
        before_w = grant_obj.get("applied_before_w")
        before_kw = float(pre["rated_w"]) / 1000.0 if before_w is None else float(before_w) / 1000.0
        if grant_obj.get("ramp_ref_t") is not None:
            self.ramp_window[group_id] = (grant_obj["ramp_ref_t"], grant_obj["ramp_ref_w"])
        old = self.ramp_pending.pop(group_id, None)
        if old is not None:
            old["task"].cancel()
        pending = abs(step_kw - target_kw) > EPS_W / 1000.0
        info = {"target_kw": target_kw, "step_kw": step_kw, "from_kw": before_kw, "pending": pending}
        if pending or abs(target_kw - before_kw) > float(pre.get("ramp_w_per_min", float("inf"))) / 1000.0:
            self.ramp_note(group_id, "step", step=1, request_id=grant_obj.get("request_id"),
                           subject=grant_obj["subject"], **info)
        if pending:
            entry = {"subject": grant_obj["subject"], "rule": pre["rule"], "payload": payload, "req_hash": req_hash,
                     "target_kw": target_kw, "step": 1, "interval_s": float(pre.get("ramp_interval_s", 60.0)),
                     "request": {"request_id": grant_obj.get("request_id"), "request_hash": grant_obj["request_hash"],
                                 "group_id": group_id, "action": grant_obj["action"], "limit_kw": target_kw,
                                 "direction": grant_obj.get("direction"),
                                 "valid_from": grant_obj.get("profile_valid_from"),
                                 "valid_to": grant_obj.get("profile_valid_to")}}
            entry["task"] = asyncio.ensure_future(self.ramp_follow(group_id, entry))
            self.ramp_pending[group_id] = entry
        return info

    async def ramp_follow(self, group_id: str, entry: dict) -> None:
        """Later steps of a rate-limited change: one per interval, each under a new degraded grant,
        and only while a valid pre-authorization for the subject and the group is held. When the
        pre-authorization has expired the change stops at the step reached."""
        def stop(reason: str) -> None:
            if self.ramp_pending.get(group_id) is entry:
                del self.ramp_pending[group_id]
            self.ramp_note(group_id, "stopped", reason=reason, target_kw=entry["target_kw"],
                           request_id=entry["request"]["request_id"], step=entry["step"],
                           at_kw=self.registry.applied_limit_kw.get(group_id))

        try:
            while True:
                window = self.ramp_window.get(group_id)
                due = (window[0] if window else time.time()) + entry["interval_s"]
                await asyncio.sleep(max(due - time.time(), 0.0))
                if self.ramp_pending.get(group_id) is not entry:
                    return
                now = time.time()
                ctx = self.preauth_ctx
                signed = ctx["preauths"].get((entry["subject"], group_id, entry["rule"])) if ctx else None
                pre = signed["body"] if signed else None
                membership = self.registry.snapshot(group_id)
                if pre is None or now > epoch(pre["not_after"]):
                    return stop("pre-authorization no longer valid")
                if not membership or membership.get("version") != pre["membership_version"]:
                    return stop("membership changed")
                grant = self.step_grant(signed, entry["subject"], entry["request"], now)
                step_kw = float(grant["group_limit_w"]) / 1000.0
                before_kw = self.registry.applied_limit_kw.get(group_id)
                commands = self.translate(dict(entry["payload"], limit_kw=step_kw), grant["grant_id"],
                                          entry["req_hash"], None)
                try:
                    view = self.dispatch_pep.open(grant, time.time())
                    violations = self.dispatch_pep.check_plan(view, commands, time.time())
                except GrantError as exc:
                    return stop(f"blocked before transmission: {exc}")
                if violations:
                    return stop("blocked before transmission: " + ", ".join(sorted({v.check for v in violations})))

                async def one(cmd: Command) -> dict:
                    if self.dispatch_pep.check_command(view, cmd, time.time()):
                        return {"station": cmd.station_id, "status": "blocked"}
                    return await self.send_command(cmd)

                results = list(await asyncio.gather(*(one(c) for c in commands)))
                accepted = sum(1 for r in results if r["status"] == "Accepted")
                entry["step"] += 1
                if accepted:
                    self.registry.applied_limit_kw[group_id] = step_kw
                    self.ramp_window[group_id] = (grant["ramp_ref_t"], grant["ramp_ref_w"])
                done = abs(step_kw - entry["target_kw"]) <= EPS_W / 1000.0
                self.ramp_note(group_id, "step", step=entry["step"], request_id=entry["request"]["request_id"],
                               subject=entry["subject"], target_kw=entry["target_kw"], step_kw=step_kw,
                               from_kw=before_kw, pending=not done, accepted_by_stations=accepted)
                self.audit.write({"t": now_iso(), "pep": "csms-ramp", "group_id": group_id,
                                  "request_id": entry["request"]["request_id"], "subject": entry["subject"],
                                  "grant_id": grant["grant_id"], "step": entry["step"], "limit_kw": step_kw,
                                  "target_kw": entry["target_kw"], "accepted_by_station": accepted})
                if not accepted:
                    return stop("no station accepted the step")
                if done:
                    if self.ramp_pending.get(group_id) is entry:
                        del self.ramp_pending[group_id]
                    return
        except asyncio.CancelledError:
            return

    async def zt_decide(self, profile: dict, envelope: dict, tls_peer: Optional[str], fault: Optional[str],
                        st: Stages) -> tuple[dict, Optional[dict]]:
        """Ingress PEP: collect verified attributes, obtain the decision, apply the failure policy."""
        payload = envelope["payload"]
        security = envelope.get("security") if isinstance(envelope.get("security"), dict) else {}

        # Information adapter: origin binding.
        origin = self.origin_verifier.verify(envelope)
        st.mark("origin_verify")

        # Information adapter: certificate status of the signer.
        staple = None
        if security.get("ocsp_staple"):
            try:
                staple = b64d(security["ocsp_staple"])
            except Exception:
                staple = None
        status = await self.status.check(origin.cert, profile["ocsp"], staple=staple,
                                         cache_ttl_s=float(profile["cache_ttl_s"]),
                                         staple_max_age_s=profile["staple_max_age_s"])
        st.mark("cert_status")

        # Information adapter: replay state, group registry, operating state.
        now = time.time()
        nonce_fresh = None
        nonce = security.get("nonce")
        if nonce:
            if origin.ok:
                try:
                    keep_until = epoch(security["expires_at"]) + 10.0
                except Exception:
                    keep_until = now + 120.0
                nonce_fresh = self.replay.check_and_add(origin.signer, nonce, keep_until, now)
            else:
                nonce_fresh = self.replay.peek(str(payload.get("originator")), nonce)
        group_id = payload["group_id"]
        membership = None if fault == "membership_unavailable" else self.registry.snapshot(group_id)
        req_hash = request_hash(envelope)
        attrs = {
            "pattern": "A1",
            "pep": "csms-ingress",
            "expected_policy_version": self.expected_policy_version,
            "request": {
                "request_id": security.get("request_id"),
                "request_hash": req_hash,
                "originator": payload.get("originator"),
                "group_id": group_id,
                "action": payload.get("action"),
                "limit_kw": payload.get("limit_kw"),
                "direction": payload.get("direction"),
                "valid_from": payload.get("valid_from"),
                "valid_to": payload.get("valid_to"),
                "issued_at": security.get("issued_at"),
                "expires_at": security.get("expires_at"),
            },
            "evidence": {
                "baseline": {"tls_authenticated": tls_peer is not None, "schema_valid": True, "tls_peer": tls_peer},
                "origin": {"ok": origin.ok, "reason": origin.reason, "signer": origin.signer,
                           "fingerprint": origin.fingerprint},
                "cert_status": status.as_dict(),
                "nonce_fresh": nonce_fresh,
            },
            "context": {
                "membership": membership,
                "operating_state": self.registry.operating_state.get(group_id),
                "applied_limit_kw": self.registry.applied_limit_kw.get(group_id),
            },
        }
        st.mark("attributes")

        result, pe_error = None, None
        try:
            result = await self.pe_decide(profile, attrs)
        except PeUnavailable as exc:
            pe_error = str(exc)
        st.mark("pe_roundtrip")
        if result is not None:
            st.add("pe_server_eval", int(result["decision"].get("eval_ns", 0)))

        service_down = "pe" if result is None else ("ocsp" if status.status == "unavailable" else None)
        if service_down is None:
            return result["decision"], result["grant"]
        policy = profile["failure_policy"]
        subject = policy_a1.subject_of(attrs)
        # A decision without the service compares with the limit in force now. The value read before
        # waiting for the service may be old: a later request for the same group may have been applied.
        attrs["context"]["applied_limit_kw"] = self.registry.applied_limit_kw.get(group_id)
        # For the experiment records: the limit in force when the decision was taken without the service.
        seen ={"service_down": service_down, "applied_before_kw": attrs["context"]["applied_limit_kw"]}
        if policy in ("F2", "F2b"):
            rule = RULE_RANGE if policy == "F2b" else RULE_REDUCE_ONLY
            decision, grant = self.degraded_decide(attrs, service_down, now, rule)
            st.mark("degraded_decide")
            return dict(decision.as_dict(), degraded_rule=rule, **seen), grant
        if policy == "F3":
            term = ok("fail_open", "contract", f"{service_down} unavailable; admitted without a decision")
            return dict(Decision("A1", PERMIT, [term], None, subject, mode="fail_open").as_dict(), **seen), None
        # F1: fail closed. A missing required input denies the new action.
        if result is not None:
            return dict(result["decision"], **seen), None
        return dict(deny_unavailable("A1", "pe_unavailable", pe_error or "", subject).as_dict(), **seen), None

    # ------------------------------------------------------------------ request handling

    async def ingress(self, request: web.Request) -> web.Response:
        st = Stages()
        self.requests += 1
        name = request.match_info["profile"]
        profile = self.profiles.get(name)
        if profile is None:
            return web.json_response({"error": f"unknown profile {name}"}, status=404)
        tls_peer = transport_peer_cn(request.transport)
        fault = request.headers.get("X-ZT-Fault") if self.fault_injection else None
        raw = await request.read()
        try:
            envelope = json.loads(raw)
            schema_ok = self.validator.is_valid(envelope)
        except ValueError:
            envelope, schema_ok = None, False
        st.mark("parse_schema")
        rec: dict = {"t": now_iso(), "pep": "csms-ingress", "profile": name, "mode": profile["mode"],
                     "tls_peer": tls_peer, "fault": fault}
        if not schema_ok:
            return self.finish(st, rec, "rejected_schema", 400, reasons=["BASELINE:schema_invalid"])
        payload = envelope["payload"]
        security = envelope.get("security") if isinstance(envelope.get("security"), dict) else {}
        rec.update({"request_id": security.get("request_id"), "originator": payload["originator"],
                    "group_id": payload["group_id"], "action": payload["action"],
                    "limit_kw": payload.get("limit_kw")})
        if payload["group_id"] not in self.registry.groups:
            return self.finish(st, rec, "rejected_unknown_group", 404, reasons=["BASELINE:unknown_group"])

        grant_obj, decision, decision_mode = None, None, None
        if profile["mode"] == "b1":
            # Conventional access control: static (action, group) allow-list per subject.
            subject = payload["originator"] if tls_peer in self.acl["forwarders"] else tls_peer
            allowed = [payload["action"], payload["group_id"]] in (self.acl["subjects"].get(subject) or [])
            st.mark("b1_acl")
            rec["subject"] = subject
            if not allowed:
                return self.finish(st, rec, "denied", 403, reasons=["B1-ACL"])
        elif profile["mode"] == "zt":
            decision, grant_obj = await self.zt_decide(profile, envelope, tls_peer, fault, st)
            decision_mode = decision.get("mode")
            rec.update({"subject": decision.get("subject"), "decision_id": decision.get("decision_id"),
                        "policy_version": decision.get("policy_version"), "decision_mode": decision_mode,
                        "terms": decision.get("terms"), "grant_id": grant_id_of(grant_obj)})
            if decision["decision"] != PERMIT:
                return self.finish(st, rec, "denied", 403, reasons=decision["reasons"], decision=decision)

        # Translation (fan-out) and transmission.
        req_hash = request_hash(envelope) if grant_obj is not None else None
        # Degraded mode applies an admitted change at a limited rate: this request releases one step.
        send_payload = payload
        degraded_step = (grant_obj is not None and grant_obj.get("type") == "degraded"
                         and payload["action"] == "set_capacity_limit")
        if degraded_step:
            send_payload = dict(payload, limit_kw=float(grant_obj["group_limit_w"]) / 1000.0)
        commands = self.translate(send_payload, grant_id_of(grant_obj), req_hash, fault)
        st.mark("translate")
        use_pep = profile["mode"] == "zt" and profile["dispatch_pep"] and decision_mode != "fail_open"
        view = None
        if use_pep:
            try:
                view = self.dispatch_pep.open(grant_obj, time.time())
            except GrantError as exc:
                st.mark("grant_open")
                return self.finish(st, rec, "blocked_at_dispatch", 409, reasons=["DISPATCH:D0"],
                                   decision=decision, violations=[Violation("D0", "*", str(exc)).as_dict()],
                                   planned=len(commands))
            st.mark("grant_open")
            plan = self.dispatch_pep.check_plan(view, commands, time.time())
            st.mark("plan_check")
            if plan:
                return self.finish(st, rec, "blocked_at_dispatch", 409,
                                   reasons=sorted({f"DISPATCH:{v.check}" for v in plan}), decision=decision,
                                   violations=[v.as_dict() for v in plan], planned=len(commands))
        if fault == "late_dispatch":
            ttl = epoch(grant_obj["body"]["not_after"]) - time.time() if grant_obj and "body" in grant_obj else 0.0
            await asyncio.sleep(max(ttl, 0.0) + 0.5)
            st.sync()

        check_ns = 0

        async def one(cmd: Command) -> dict:
            nonlocal check_ns
            if view is not None:
                t = perf_ns()
                found = self.dispatch_pep.check_command(view, cmd, time.time())
                check_ns += perf_ns() - t
                if found:
                    return {"station": cmd.station_id, "status": "blocked",
                            "violations": [v.as_dict() for v in found]}
            return await self.send_command(cmd)

        t_send = perf_ns()
        results = list(await asyncio.gather(*(one(c) for c in commands)))
        wall = perf_ns() - t_send
        st.add("cmd_check", check_ns)
        st.add("ocpp_roundtrip", wall - check_ns)
        st.sync()

        blocked = [r for r in results if r["status"] == "blocked"]
        sent = [r for r in results if r["status"] != "blocked"]
        accepted = [r for r in sent if r["status"] == "Accepted"]
        if accepted:
            if payload["action"] == "set_capacity_limit":
                self.registry.applied_limit_kw[payload["group_id"]] = float(send_payload["limit_kw"])
            else:
                self.registry.applied_limit_kw[payload["group_id"]] = None
            if degraded_step:
                decision["ramp"] = self.ramp_after_step(grant_obj, payload, req_hash)
            else:
                self.ramp_cancel(payload["group_id"])
        if grant_obj is not None and grant_id_of(grant_obj):
            self.last_grant = (grant_id_of(grant_obj), req_hash)
        violations = [v for r in blocked for v in r["violations"]]
        if blocked and not sent:
            outcome, status = "blocked_at_dispatch", 409
        elif blocked:
            outcome, status = "partially_blocked_at_dispatch", 409
        else:
            outcome, status = "admitted", 200
        reasons = sorted({f"DISPATCH:{v['check']}" for v in violations})
        return self.finish(st, rec, outcome, status, reasons=reasons, decision=decision, violations=violations,
                           planned=len(commands), dispatched=sent)

    def finish(self, st: Stages, rec: dict, outcome: str, status: int, *, reasons: Optional[list] = None,
               decision: Optional[dict] = None, violations: Optional[list] = None, planned: int = 0,
               dispatched: Optional[list] = None) -> web.Response:
        """Finish(): record the decision, policy identity, evidence and enforcement scope, then answer."""
        dispatched = dispatched or []
        rec.update({
            "outcome": outcome,
            "reasons": reasons or [],
            "planned": planned,
            "sent": len(dispatched),
            "accepted_by_station": sum(1 for r in dispatched if r["status"] == "Accepted"),
            "targets": [r["station"] for r in dispatched],
            "violations": violations or [],
        })
        self.audit.write(rec)
        st.mark("audit")
        body = {
            "outcome": outcome,
            "profile": rec["profile"],
            "mode": rec["mode"],
            "decision_mode": rec.get("decision_mode"),
            "reasons": reasons or [],
            "decision": decision,
            "grant_id": rec.get("grant_id"),
            "planned": planned,
            "dispatched": dispatched,
            "violations": violations or [],
            "stages_ns": st.d,
            "total_ns": st.total(),
        }
        return web.json_response(body, status=status)

    # ------------------------------------------------------------------ background

    async def preauth_loop(self) -> None:
        """Keep pre-authorizations for degraded mode fresh while the PA is reachable."""
        while True:
            try:
                memberships = {gid: self.registry.snapshot(gid) for gid in self.registry.groups}
                data = await self.pe_background.post("/v1/preauth", {"memberships": memberships})
                self.preauth_ctx = {
                    "policy_version": data["policy_version"],
                    "forwarders": data["forwarders"],
                    "freshness": data["freshness"],
                    "preauths": {(p["body"]["subject"], p["body"]["group_id"], p["body"]["rule"]): p
                                 for p in data["preauths"]},
                    "fetched_at": time.time(),
                }
            except PeUnavailable:
                pass
            except Exception:
                LOG.exception("pre-authorization refresh failed")
            await asyncio.sleep(self.preauth_refresh_s)

    # ------------------------------------------------------------------ admin (experiment control)

    async def admin_health(self, request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "service": "csms", "stations": len(self.cps),
                                  "requests": self.requests, "t_wall": time.time(),
                                  "preauth_fetched_at": (self.preauth_ctx or {}).get("fetched_at")})

    async def admin_ramps(self, request: web.Request) -> web.Response:
        return web.json_response({"log": self.ramp_log})

    async def admin_composite(self, request: web.Request) -> web.Response:
        data = await request.json()
        link = self.cps.get(data["station_id"])
        if link is None:
            return web.json_response({"error": "station not connected"}, status=404)
        result = await link.call(call.GetCompositeSchedule(
            duration=int(data.get("duration", 60)), evse_id=int(data.get("evse_id", 0)),
            charging_rate_unit=enums.ChargingRateUnitEnumType.watts))
        limit = None
        if result is not None and result.schedule:
            periods = result.schedule.get("charging_schedule_period") or []
            if periods:
                limit = periods[0].get("limit")
        return web.json_response({"station_id": data["station_id"],
                                  "status": str(result.status) if result is not None else "CallError",
                                  "limit_w": limit})

    async def admin_set_profile(self, request: web.Request) -> web.Response:
        """Operator action: set or clear a ChargingStationMaxProfile on one station (no DSO involved)."""
        data = await request.json()
        purpose = "ChargingStationMaxProfile"
        if data.get("limit_w") is None:
            cmd = Command(data["station_id"], "ClearChargingProfile", purpose, None, None, None)
        else:
            cmd = Command(data["station_id"], "SetChargingProfile", purpose, float(data["limit_w"]),
                          data.get("valid_from") or now_iso(), data.get("valid_to"))
        return web.json_response(await self.send_command(cmd))

    async def admin_registry(self, request: web.Request) -> web.Response:
        if request.method == "POST":
            data = await request.json()
            if "members" in data:
                self.registry.set_members(data["group_id"], data["members"])
            if "operating_state" in data:
                self.registry.operating_state[data["group_id"]] = data["operating_state"]
            if "applied_limit_kw" in data:
                self.registry.applied_limit_kw[data["group_id"]] = data["applied_limit_kw"]
            return web.json_response(self.registry.snapshot(data["group_id"]))
        return web.json_response({gid: self.registry.snapshot(gid) for gid in self.registry.groups})

    async def admin_notifications(self, request: web.Request) -> web.Response:
        since = float(request.query.get("since", "0"))
        station = request.query.get("station")
        items = [n for n in self.notifications
                 if n["t_wall"] >= since and (station is None or n["station_id"] == station)]
        return web.json_response({"notifications": items})

    async def admin_control(self, request: web.Request) -> web.Response:
        data = await request.json()
        if data.get("clear_status_cache"):
            self.status.clear_cache()
        if "expected_policy_version" in data:
            self.expected_policy_version = data["expected_policy_version"]
        if data.get("reset_breaker"):
            self.pe.open_until = 0.0
        return web.json_response({"ok": True})


async def amain(args) -> None:
    layout = Layout(args.work)
    csms = Csms(layout, args)
    ports = csms.ports
    logging.getLogger("ocpp").setLevel(logging.WARNING)

    ocpp_server = await serve(csms.on_ws, HOST, ports["csms_ocpp"], ssl=server_ssl_context(layout, "csms"),
                              subprotocols=["ocpp2.0.1"], compression=None, max_queue=None)

    app = web.Application(client_max_size=4 * 1024 * 1024)
    app.router.add_post("/ingress/{profile}/v1/group-capacity", csms.ingress)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, HOST, ports["csms_ingress"], ssl_context=server_ssl_context(layout, "csms")).start()

    admin = web.Application(client_max_size=4 * 1024 * 1024)
    admin.router.add_get("/admin/health", csms.admin_health)
    admin.router.add_post("/admin/composite", csms.admin_composite)
    admin.router.add_get("/admin/ramps", csms.admin_ramps)
    admin.router.add_post("/admin/set_profile", csms.admin_set_profile)
    admin.router.add_route("*", "/admin/registry", csms.admin_registry)
    admin.router.add_get("/admin/notifications", csms.admin_notifications)
    admin.router.add_post("/admin/control", csms.admin_control)
    admin_runner = web.AppRunner(admin, access_log=None)
    await admin_runner.setup()
    await web.TCPSite(admin_runner, HOST, ports["csms_admin"]).start()

    if args.degraded_preauth:
        asyncio.ensure_future(csms.preauth_loop())
    LOG.info("CSMS up: OCPP %s, ingress %s, admin %s", ports["csms_ocpp"], ports["csms_ingress"], ports["csms_admin"])
    try:
        await asyncio.Event().wait()
    finally:
        ocpp_server.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="CSMS emulator with A1 admission gate")
    parser.add_argument("--work", required=True)
    parser.add_argument("--pe-timeout-s", type=float, default=0.25)
    parser.add_argument("--ocsp-timeout-s", type=float, default=0.25)
    parser.add_argument("--breaker-s", type=float, default=1.0,
                        help="after a failed PE or OCSP call, fail fast for this long before trying again")
    parser.add_argument("--degraded-preauth", action="store_true",
                        help="keep pre-authorizations for degraded mode (failure policies F2 and F2b)")
    parser.add_argument("--preauth-refresh-s", type=float, default=5.0)
    parser.add_argument("--degraded-grant-ttl-s", type=float, default=10.0)
    parser.add_argument("--enable-fault-injection", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    try:
        asyncio.run(amain(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
