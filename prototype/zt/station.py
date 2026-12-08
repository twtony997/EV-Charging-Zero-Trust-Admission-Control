"""Charging-station emulator process: OCPP 2.0.1 client, EMS intake, A2 gate, composer.

One process hosts every station of the topology. Each station
- keeps an OCPP 2.0.1 connection to the CSMS (WSS, TLS client certificate: Security Profile 3),
- applies SetChargingProfile / ClearChargingProfile from the CSMS and answers GetCompositeSchedule,
- optionally exposes an EMS intake (HTTPS, mTLS) through which an EMS adds, replaces or withdraws
  an external constraint or transfers control of one,
- reports the external limit to the CSMS with NotifyChargingLimit / ClearedChargingLimit.

EMS input path (profile "zt"):

    EMS --HTTPS(mTLS)--> intake
        baseline       TLS peer authenticated, schema valid                        (all profiles)
        A2 PEP         verified attributes -> allow_2(x), policy = operator-signed bundle  (zt only)
        composer       admitted change recorded, effective limit recomputed

Run with:  python -m zt.station --work <dir>
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import logging
import time
import uuid
from typing import Optional

from aiohttp import web
from jsonschema import Draft202012Validator
from ocpp.routing import on
from ocpp.v201 import ChargePoint as OcppChargePoint
from ocpp.v201 import call, call_result, datatypes, enums
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from . import policy_a2
from .common import (A2_ACTIONS, HOST, JsonlWriter, Layout, b64d, client_ssl_context, epoch, now_iso, perf_ns,
                     read_json, server_ssl_context, transport_peer_cn)
from .composer import EXTERNAL, MAX_PROFILE, Composer
from .contract import PERMIT, decide
from .csms import Stages
from .ocsp import StatusChecker
from .pki import load_cert
from .sigenv import OriginVerifier, ReplayCache, request_hash, verify_blob

LOG = logging.getLogger("zt.station")

DEFAULT_EMS_PROFILE = {"mode": "zt", "ocsp": "staple", "bundle": "default", "staple_max_age_s": None,
                       "cache_ttl_s": 10.0}

EMS_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["payload"],
    "additionalProperties": False,
    "properties": {
        "payload": {
            "type": "object",
            "additionalProperties": False,
            "required": ["message", "originator", "site_id", "target", "action", "constraint_id"],
            "properties": {
                "message": {"const": "ExternalConstraintRequest"},
                "originator": {"type": "string", "minLength": 1, "maxLength": 64},
                "site_id": {"type": "string", "minLength": 1, "maxLength": 64},
                "target": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["station_id"],
                    "properties": {"station_id": {"type": "string", "maxLength": 64}, "evse_id": {"const": 0}},
                },
                "action": {"enum": list(A2_ACTIONS)},
                "constraint_id": {"type": "string", "minLength": 1, "maxLength": 64},
                "limit_kw": {"type": "number", "minimum": 0},
                "direction": {"enum": ["import", "export"]},
                "valid_from": {"type": ["string", "null"], "maxLength": 40},
                "valid_to": {"type": ["string", "null"], "maxLength": 40},
                "transfer_to": {"type": "string", "maxLength": 64},
            },
            "allOf": [
                {"if": {"properties": {"action": {"enum": ["add", "replace"]}}},
                 "then": {"required": ["limit_kw", "direction"]}},
                {"if": {"properties": {"action": {"const": "transfer_control"}}},
                 "then": {"required": ["transfer_to"]}},
            ],
        },
        "security": {"type": "object"},
    },
}


class NullWriter:
    """Stands in for the per-command log when it is switched off (latency runs)."""

    def write(self, record: dict) -> None:
        pass


class StationCP(OcppChargePoint):
    """Station side of the OCPP connection."""

    def __init__(self, station: "Station", connection):
        super().__init__(station.id, connection, response_timeout=10)
        self.station = station

    @on(enums.Action.set_charging_profile)
    def on_set_charging_profile(self, evse_id, charging_profile, custom_data=None, **kwargs):
        schedule = charging_profile["charging_schedule"][0]
        purpose = charging_profile["charging_profile_purpose"]
        limit = float(schedule["charging_schedule_period"][0]["limit"])
        unit = schedule["charging_rate_unit"]
        custom = custom_data or {}
        accepted = purpose == MAX_PROFILE and evse_id == 0 and unit == "W"
        self.station.proc.received.write({
            "t": now_iso(), "t_wall": time.time(), "station_id": self.station.id,
            "action": "SetChargingProfile", "purpose": purpose, "evse_id": evse_id, "limit_w": limit,
            "unit": unit, "valid_from": charging_profile.get("valid_from"),
            "valid_to": charging_profile.get("valid_to"), "stack_level": charging_profile["stack_level"],
            "grant_id": custom.get("grant_id"), "request_hash": custom.get("request_hash"),
            "result": "Accepted" if accepted else "Rejected",
        })
        if not accepted:
            # Only station-level ChargingStationMaxProfile in W is emulated. A CSMS may not use
            # ChargingStationExternalConstraints in SetChargingProfileRequest (K01.FR.22).
            return call_result.SetChargingProfile(
                status=enums.ChargingProfileStatusEnumType.rejected,
                status_info=datatypes.StatusInfoType(reason_code="UnsupportedProfile"))
        self.station.composer.set_csms_profile(charging_profile["stack_level"], limit,
                                               charging_profile.get("valid_from"),
                                               charging_profile.get("valid_to"), custom.get("grant_id"))
        return call_result.SetChargingProfile(status=enums.ChargingProfileStatusEnumType.accepted)

    @on(enums.Action.clear_charging_profile)
    def on_clear_charging_profile(self, charging_profile_id=None, charging_profile_criteria=None,
                                  custom_data=None, **kwargs):
        criteria = charging_profile_criteria or {}
        custom = custom_data or {}
        purpose = criteria.get("charging_profile_purpose")
        removed = 0
        if purpose in (None, MAX_PROFILE):
            removed = self.station.composer.clear_csms_profile(criteria.get("stack_level"))
        self.station.proc.received.write({
            "t": now_iso(), "t_wall": time.time(), "station_id": self.station.id,
            "action": "ClearChargingProfile", "purpose": purpose, "evse_id": criteria.get("evse_id"),
            "limit_w": None, "grant_id": custom.get("grant_id"), "request_hash": custom.get("request_hash"),
            "result": "Accepted" if removed else "Unknown",
        })
        status = (enums.ClearChargingProfileStatusEnumType.accepted if removed
                  else enums.ClearChargingProfileStatusEnumType.unknown)
        return call_result.ClearChargingProfile(status=status)

    @on(enums.Action.get_composite_schedule)
    def on_get_composite_schedule(self, duration, evse_id, charging_rate_unit=None, **kwargs):
        composer = self.station.composer
        return call_result.GetCompositeSchedule(
            status=enums.GenericStatusEnumType.accepted,
            schedule=datatypes.CompositeScheduleType(
                evse_id=evse_id, duration=duration, schedule_start=now_iso(),
                charging_rate_unit=enums.ChargingRateUnitEnumType.watts,
                charging_schedule_period=[datatypes.ChargingSchedulePeriodType(
                    start_period=0, limit=round(composer.effective_w, 1))]))


class Station:
    def __init__(self, proc: "StationProcess", spec: dict):
        self.proc = proc
        self.id: str = spec["id"]
        self.site_id: Optional[str] = spec.get("site")          # provisioned site binding
        self.rated_w = float(spec["rated_kw"]) * 1000.0
        self.intake_port: Optional[int] = proc.ports["ems_intake"].get(self.id)
        self.composer = Composer(self.id, self.rated_w, on_event=proc.events.write,
                                 on_external_change=self._external_changed)
        self.cp: Optional[StationCP] = None
        self.connected = False
        self.replay = ReplayCache()

    # ------------------------------------------------------------------ OCPP

    async def run(self) -> None:
        uri = f"wss://{HOST}:{self.proc.ports['csms_ocpp']}/ocpp/{self.id}"
        ctx = client_ssl_context(self.proc.layout, self.id)
        while True:
            try:
                async with self.proc.connect_slots:
                    ws = await connect(uri, ssl=ctx, subprotocols=["ocpp2.0.1"], compression=None,
                                       max_queue=None, open_timeout=20)
                self.cp = StationCP(self, ws)
                reader = asyncio.ensure_future(self.cp.start())
                await self.cp.call(call.BootNotification(
                    charging_station=datatypes.ChargingStationType(vendor_name="zt-prototype", model="emulated"),
                    reason=enums.BootReasonEnumType.power_up))
                self.connected = True
                await reader
            except (ConnectionClosed, OSError, asyncio.TimeoutError) as exc:
                LOG.debug("%s: connection lost (%s)", self.id, type(exc).__name__)
            except Exception:
                LOG.exception("%s: OCPP client error", self.id)
            self.connected = False
            self.cp = None
            await asyncio.sleep(1.0)

    def _external_changed(self, old: Optional[float], new: Optional[float]) -> None:
        asyncio.ensure_future(self._report_external(new))

    async def _report_external(self, new: Optional[float]) -> None:
        """Report the external limit to the CSMS (the station reports that limit to its CSMS, Part 1 8.6)."""
        cp = self.cp
        if cp is None:
            return
        try:
            if new is None:
                await cp.call(call.ClearedChargingLimit(charging_limit_source=enums.ChargingLimitSourceEnumType.ems))
            else:
                await cp.call(call.NotifyChargingLimit(
                    charging_limit=datatypes.ChargingLimitType(
                        charging_limit_source=enums.ChargingLimitSourceEnumType.ems),
                    charging_schedule=[datatypes.ChargingScheduleType(
                        id=1, charging_rate_unit=enums.ChargingRateUnitEnumType.watts,
                        charging_schedule_period=[datatypes.ChargingSchedulePeriodType(
                            start_period=0, limit=round(new, 1))])]))
        except Exception as exc:
            LOG.debug("%s: could not report external limit (%s)", self.id, exc)

    # ------------------------------------------------------------------ EMS intake

    async def ems_intake(self, request: web.Request) -> web.Response:
        st = Stages()
        proc = self.proc
        name = request.match_info["profile"]
        profile = proc.ems_profiles.get(name)
        if profile is None:
            return web.json_response({"error": f"unknown profile {name}"}, status=404)
        tls_peer = transport_peer_cn(request.transport)
        raw = await request.read()
        try:
            envelope = json.loads(raw)
            schema_ok = proc.validator.is_valid(envelope)
        except ValueError:
            envelope, schema_ok = None, False
        st.mark("parse_schema")
        rec: dict = {"t": now_iso(), "pep": f"station-ems-intake:{self.id}", "station_id": self.id,
                     "profile": name, "mode": profile["mode"], "tls_peer": tls_peer}
        if not schema_ok:
            return self.finish(st, rec, "rejected_schema", 400, ["BASELINE:schema_invalid"])
        payload = envelope["payload"]
        security = envelope.get("security") if isinstance(envelope.get("security"), dict) else {}
        action, cid = payload["action"], payload["constraint_id"]
        rec.update({"request_id": security.get("request_id"), "originator": payload["originator"],
                    "site_id": payload["site_id"], "target": payload["target"], "action": action,
                    "constraint_id": cid, "limit_kw": payload.get("limit_kw")})
        existing = self.composer.external.get(cid)
        decision = None
        grant_id = None

        if profile["mode"] == "b0":
            subject = payload["originator"]
        elif profile["mode"] == "b1":
            # Conventional access control: static (action, site, target) allow-list per subject.
            acl = proc.acl
            subject = payload["originator"] if tls_peer in acl["forwarders"] else tls_peer
            controller = ((acl["sites"].get(self.site_id) or {}).get("controllers") or {}).get(subject)
            allowed = (controller is not None
                       and action in controller["actions"]
                       and payload["site_id"] == self.site_id
                       and payload["target"]["station_id"] == self.id
                       and ("*" in controller["targets"] or self.id in controller["targets"]))
            st.mark("b1_acl")
            rec["subject"] = subject
            if not allowed:
                return self.finish(st, rec, "denied", 403, ["B1-ACL"])
        else:
            origin = proc.origin_verifier.verify(envelope)
            st.mark("origin_verify")
            staple = None
            if security.get("ocsp_staple"):
                try:
                    staple = b64d(security["ocsp_staple"])
                except Exception:
                    staple = None
            status = await proc.status.check(origin.cert, profile["ocsp"], staple=staple,
                                             cache_ttl_s=float(profile["cache_ttl_s"]),
                                             staple_max_age_s=profile["staple_max_age_s"])
            st.mark("cert_status")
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
            bundle, bundle_ok, bundle_detail = proc.bundle(profile["bundle"])
            attrs = {
                "pattern": "A2",
                "pep": f"station-ems-intake:{self.id}",
                "request": {
                    "request_id": security.get("request_id"),
                    "request_hash": request_hash(envelope),
                    "originator": payload["originator"],
                    "site_id": payload["site_id"],
                    "target_station": payload["target"]["station_id"],
                    "target_evse": payload["target"].get("evse_id", 0),
                    "action": action,
                    "constraint_id": cid,
                    "limit_kw": payload.get("limit_kw"),
                    "direction": payload.get("direction"),
                    "valid_from": payload.get("valid_from"),
                    "valid_to": payload.get("valid_to"),
                    "transfer_to": payload.get("transfer_to"),
                    "issued_at": security.get("issued_at"),
                    "expires_at": security.get("expires_at"),
                },
                "evidence": {
                    "baseline": {"tls_authenticated": tls_peer is not None, "schema_valid": True,
                                 "tls_peer": tls_peer},
                    "origin": {"ok": origin.ok, "reason": origin.reason, "signer": origin.signer,
                               "fingerprint": origin.fingerprint},
                    "cert_status": status.as_dict(),
                    "nonce_fresh": nonce_fresh,
                },
                "context": {
                    "station_id": self.id,
                    "site_id": self.site_id,
                    "constraint": None if existing is None else {"owner": existing["owner"],
                                                                 "limit_w": existing["limit_w"]},
                    "bundle_ok": bundle_ok,
                    "bundle_detail": bundle_detail,
                },
            }
            st.mark("attributes")
            t_eval = perf_ns()
            terms, subject = policy_a2.evaluate(bundle, attrs, now)
            result = decide("A2", terms, (bundle or {}).get("bundle_version"), subject)
            result.eval_ns = perf_ns() - t_eval
            decision = result.as_dict()
            st.mark("pe_evaluate")
            rec.update({"subject": subject, "decision_id": result.decision_id, "terms": decision["terms"],
                        "policy_version": decision["policy_version"]})
            if result.decision != PERMIT:
                return self.finish(st, rec, "denied", 403, decision["reasons"], decision)
            # Local grant: the admitted change bound to subject, site, target, action, value and interval.
            grant_id = str(uuid.uuid4())
            rec["grant"] = {"grant_id": grant_id, "decision_id": result.decision_id, "subject": subject,
                            "site_id": self.site_id, "target": self.id, "action": action,
                            "constraint_id": cid, "limit_kw": payload.get("limit_kw"),
                            "valid_from": payload.get("valid_from"), "valid_to": payload.get("valid_to"),
                            "bundle_version": decision["policy_version"]}

        # Admitted: hand the unchanged input to the composer.
        composer = self.composer
        if action in ("add", "replace"):
            if profile["mode"] == "zt" and action == "replace":
                owner = existing["owner"]              # replacing keeps the owner
            else:
                owner = subject                        # baselines keep no ownership: label = last writer
            composer.put_external(cid, owner, float(payload["limit_kw"]) * 1000.0, payload["direction"],
                                  payload.get("valid_from"), payload.get("valid_to"), grant_id,
                                  "constraint_admitted" if action == "add" else "constraint_replaced")
        elif action == "withdraw":
            if not composer.withdraw_external(cid, subject):
                return self.finish(st, rec, "rejected_unknown_constraint", 404, ["BASELINE:unknown_constraint"],
                                   decision)
        elif action == "transfer_control":
            if not composer.transfer_external(cid, payload["transfer_to"], grant_id):
                return self.finish(st, rec, "rejected_unknown_constraint", 404, ["BASELINE:unknown_constraint"],
                                   decision)
        st.mark("compose")
        return self.finish(st, rec, "admitted", 200, [], decision)

    def finish(self, st: Stages, rec: dict, outcome: str, status: int, reasons: list,
               decision: Optional[dict] = None) -> web.Response:
        """Finish(): record the decision, policy identity, evidence and enforcement scope, then answer."""
        composer = self.composer
        rec.update({"outcome": outcome, "reasons": reasons, "state_version": composer.version,
                    "effective_w": composer.effective_w, "binding": composer.binding})
        self.proc.audit.write(rec)
        st.mark("audit")
        return web.json_response({
            "outcome": outcome, "profile": rec["profile"], "mode": rec["mode"], "reasons": reasons,
            "decision": decision, "grant": rec.get("grant"),
            "state": {"version": composer.version, "effective_w": composer.effective_w,
                      "binding": composer.binding, "external_w": composer.external_w},
            "stages_ns": st.d, "total_ns": st.total(),
        }, status=status)


class StationProcess:
    def __init__(self, layout: Layout, args):
        self.layout = layout
        self.ports = layout.ports()
        topology = layout.topology()
        self.ems_profiles = {name: dict(DEFAULT_EMS_PROFILE, **p)
                             for name, p in read_json(layout.config / "ems_profiles.json").items()}
        self.acl = read_json(layout.config / "b1_acl_a2.json")
        self.received = NullWriter() if args.no_received_log else JsonlWriter(layout.logs / "station_received.jsonl")
        self.events = JsonlWriter(layout.logs / "composer_events.jsonl")
        self.audit = JsonlWriter(layout.logs / "station_audit.jsonl")
        self.validator = Draft202012Validator(EMS_SCHEMA)
        self.ca = load_cert(layout.ca)
        self.operator_cert = load_cert(layout.cert("operator"))
        self.origin_verifier = OriginVerifier(self.ca)
        self.status = StatusChecker(self.ca, f"http://{HOST}:{self.ports['ocsp']}/", timeout_s=args.ocsp_timeout_s)
        self.connect_slots = asyncio.Semaphore(16)
        self._bundles: dict[str, tuple[Optional[dict], bool, Optional[str]]] = {}
        for slot, filename in (("default", "a2_bundle.json"), ("envelope", "a2_bundle_envelope.json")):
            self.load_bundle(slot, layout.config / filename)
        self.stations = {spec["id"]: Station(self, spec) for spec in topology["stations"]}

    # ------------------------------------------------------------------ operator policy bundle

    def load_bundle(self, slot: str, path, signed: Optional[dict] = None) -> None:
        """Verify the operator signature on a policy bundle and install it in a slot."""
        try:
            signed = signed if signed is not None else read_json(path)
        except Exception as exc:
            self._bundles[slot] = (None, False, f"bundle not readable: {type(exc).__name__}")
            return
        body = verify_blob(signed, self.operator_cert)
        if body is None:
            self._bundles[slot] = (signed.get("body"), False, "operator signature does not verify")
        else:
            self._bundles[slot] = (body, True, None)

    def bundle(self, slot: str) -> tuple[Optional[dict], bool, Optional[str]]:
        return self._bundles.get(slot, (None, False, "no bundle provisioned"))

    # ------------------------------------------------------------------ admin (experiment control)

    async def admin_health(self, request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "service": "stations", "stations": len(self.stations),
                                  "connected": sum(1 for s in self.stations.values() if s.connected)})

    async def admin_state(self, request: web.Request) -> web.Response:
        station = self.stations.get(request.query.get("station", ""))
        if station is None:
            return web.json_response({"error": "unknown station"}, status=404)
        return web.json_response(station.composer.state())

    async def admin_reset(self, request: web.Request) -> web.Response:
        data = await request.json()
        ids = data.get("stations") or list(self.stations)
        for sid in ids:
            self.stations[sid].composer.reset()
        return web.json_response({"reset": len(ids)})

    async def admin_bundle(self, request: web.Request) -> web.Response:
        """Fault injection for the station-side policy: remove, corrupt, expire or restore the bundle."""
        data = await request.json()
        op, slot = data["op"], data.get("slot", "default")
        config = self.layout.config
        if op == "remove":
            self._bundles[slot] = (None, False, "no bundle provisioned")
        elif op == "corrupt":
            signed = copy.deepcopy(read_json(config / "a2_bundle.json"))
            first_site = next(iter(signed["body"]["sites"].values()))
            first_site["controllers"]["ems-b"] = {"actions": list(A2_ACTIONS), "targets": ["*"]}
            self.load_bundle(slot, None, signed)          # body altered after signing
        elif op == "expire":
            self.load_bundle(slot, config / "a2_bundle_expired.json")
        elif op == "restore":
            self.load_bundle(slot, config / ("a2_bundle.json" if slot == "default" else "a2_bundle_envelope.json"))
        else:
            return web.json_response({"error": "unknown op"}, status=400)
        body, valid, detail = self.bundle(slot)
        return web.json_response({"slot": slot, "bundle_ok": valid, "detail": detail,
                                  "bundle_version": (body or {}).get("bundle_version")})


async def amain(args) -> None:
    layout = Layout(args.work)
    logging.getLogger("ocpp").setLevel(logging.WARNING)
    proc = StationProcess(layout, args)

    for station in proc.stations.values():
        if station.intake_port is not None:
            app = web.Application(client_max_size=1024 * 1024)
            app.router.add_post("/ems/{profile}/v1/constraint", station.ems_intake)
            runner = web.AppRunner(app, access_log=None)
            await runner.setup()
            await web.TCPSite(runner, HOST, station.intake_port,
                              ssl_context=server_ssl_context(layout, station.id)).start()

    admin = web.Application()
    admin.router.add_get("/admin/health", proc.admin_health)
    admin.router.add_get("/admin/state", proc.admin_state)
    admin.router.add_post("/admin/reset", proc.admin_reset)
    admin.router.add_post("/admin/bundle", proc.admin_bundle)
    admin_runner = web.AppRunner(admin, access_log=None)
    await admin_runner.setup()
    await web.TCPSite(admin_runner, HOST, proc.ports["station_admin"]).start()

    for station in proc.stations.values():
        asyncio.ensure_future(station.run())
    LOG.info("%d stations started (admin %s)", len(proc.stations), proc.ports["station_admin"])
    await asyncio.Event().wait()


def main() -> None:
    parser = argparse.ArgumentParser(description="Charging-station emulators with A2 admission gate")
    parser.add_argument("--work", required=True)
    parser.add_argument("--ocsp-timeout-s", type=float, default=0.25)
    parser.add_argument("--no-received-log", action="store_true",
                        help="do not write the per-command log (used by the latency runs)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    try:
        asyncio.run(amain(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
