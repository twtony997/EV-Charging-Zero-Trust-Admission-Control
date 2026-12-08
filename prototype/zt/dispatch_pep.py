"""Enforcement point immediately before OCPP transmission (fan-out binding).

Translation turns one admitted request into k station commands. 
This module keeps every one of them bound to the grant:

    D1  the target station is in the membership snapshot named in the grant
    D2  the OCPP message and profile purpose are the ones the granted action maps to
    D3  the per-station limit and the running aggregate stay within the approved limit
    D4  the grant is valid now and the profile interval lies inside the approved one
    D5  the command carries the grant identifier and the hash of the admitted request
    D6  each station is addressed at most once under one grant

check_plan() tests the whole translation result first; if any command fails, nothing is transmitted. 
check_command() repeats the test for each command at the moment of transmission and records the use.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Optional

from cryptography import x509

from .common import epoch
from .sigenv import verify_blob
from .grant import preauth_floor_w

CHECKS = {
    "D1": "target in membership snapshot",
    "D2": "OCPP message matches granted action",
    "D3": "limit within approved bound",
    "D4": "grant valid and interval within approved one",
    "D5": "grant identifier and request hash match",
    "D6": "at most once per station",
}

EPS_W = 1e-3


class GrantError(Exception):
    pass


@dataclass
class Command:
    """One station command produced by translation."""

    station_id: str
    ocpp_action: str
    purpose: Optional[str]
    limit_w: Optional[float]
    valid_from: Optional[str]
    valid_to: Optional[str]
    grant_id: Optional[str] = None
    request_hash: Optional[str] = None

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class Violation:
    check: str
    station_id: str
    detail: str

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class GrantView:
    """The fields of a verified grant that the checks use."""

    grant_id: str
    kind: str                       # grant | degraded
    subject: str
    request_hash: str
    group_id: str
    members: frozenset
    station_max_w: dict
    ocpp_action: str
    purpose: str
    group_limit_w: Optional[float]
    profile_valid_from: Optional[str]
    profile_valid_to: Optional[str]
    not_before: float
    not_after: float
    uses_per_station: int


class DispatchPep:
    def __init__(self, pa_cert: x509.Certificate, skew_s: float = 1.0):
        self._pa_cert = pa_cert
        self._skew = skew_s
        self._used: dict[str, dict[str, int]] = {}
        self._sum_w: dict[str, float] = {}
        self._expiry: dict[str, float] = {}
        self._last_sweep = 0.0

    # ------------------------------------------------------------------ grant

    def open(self, grant_obj: Optional[dict], now: float) -> GrantView:
        """Verify the grant (or the pre-authorization inside a degraded grant)."""
        if now - self._last_sweep > 5.0:
            self.sweep(now)
        if not grant_obj:
            raise GrantError("no grant")
        if grant_obj.get("type") == "degraded":
            pre = verify_blob(grant_obj.get("preauth") or {}, self._pa_cert)
            if pre is None or pre.get("type") != "preauth":
                raise GrantError("pre-authorization signature invalid")
            if now > epoch(pre["not_after"]):
                raise GrantError("pre-authorization expired")
            if pre["subject"] != grant_obj["subject"] or pre["group_id"] != grant_obj["group_id"]:
                raise GrantError("pre-authorization is for another subject or group")
            if pre["action"] != grant_obj["action"]:
                raise GrantError("pre-authorization does not cover this action")
            limit = float(grant_obj["group_limit_w"])              # the step this grant releases
            target = float(grant_obj.get("target_limit_w", limit))  # the admitted limit
            applied = grant_obj.get("applied_before_w")
            applied = float(pre["rated_w"]) if applied is None else float(applied)
            # Floor of the operating envelope for the state the ingress enforcement point recorded.
            floor_w = preauth_floor_w(pre, grant_obj.get("operating_state"))
            if pre.get("rule") == "preapproved_range":
                # F2b: inside the signed range, or above it and lowering the applied limit. Never below it.
                # (A step toward an admitted limit may itself lie below the floor when the applied limit does.)
                inside = floor_w - EPS_W <= target <= pre["ceiling_w"] + EPS_W
                toward = target > pre["ceiling_w"] and target < applied - EPS_W
                if target < floor_w - EPS_W:
                    raise GrantError("limit below the floor of the pre-approved range")
                if not (inside or toward):
                    raise GrantError("limit above the pre-approved range and not lowering the applied limit")
            elif target < floor_w - EPS_W:
                raise GrantError("limit below the pre-authorized floor")
            if not min(applied, target) - EPS_W <= limit <= max(applied, target) + EPS_W:
                raise GrantError("step is not between the applied and the admitted limit")
            if pre.get("ramp_w_per_min") is not None:
                ref = grant_obj.get("ramp_ref_w")
                ref = applied if ref is None else float(ref)
                if abs(limit - ref) > float(pre["ramp_w_per_min"]) + EPS_W:
                    raise GrantError("step exceeds the pre-authorized rate")
            body, members, station_max = grant_obj, pre["members"], pre["station_max_w"]
            not_after = min(epoch(grant_obj["not_after"]), epoch(pre["not_after"]))
            kind = "degraded"
        else:
            body = verify_blob(grant_obj, self._pa_cert)
            if body is None or body.get("type") != "grant":
                raise GrantError("grant signature invalid")
            members, station_max = body["members"], body["station_max_w"]
            not_after = epoch(body["not_after"])
            kind = "grant"
        view = GrantView(
            grant_id=body["grant_id"], kind=kind, subject=body["subject"],
            request_hash=body["request_hash"], group_id=body["group_id"],
            members=frozenset(members), station_max_w=station_max,
            ocpp_action=body["ocpp_action"], purpose=body["purpose"],
            group_limit_w=body.get("group_limit_w"),
            profile_valid_from=body.get("profile_valid_from"),
            profile_valid_to=body.get("profile_valid_to"),
            not_before=epoch(body["not_before"]), not_after=not_after,
            uses_per_station=int(body.get("uses_per_station", 1)),
        )
        self._expiry[view.grant_id] = view.not_after
        return view

    # ------------------------------------------------------------------ checks

    def _check(self, view: GrantView, cmd: Command, now: float, used: dict, sum_w: float) -> list[Violation]:
        out: list[Violation] = []
        sid = cmd.station_id
        if sid not in view.members:
            out.append(Violation("D1", sid, f"{sid} is not in the snapshot of group {view.group_id}"))
        same_action = cmd.ocpp_action == view.ocpp_action and cmd.purpose == view.purpose
        if not same_action:
            out.append(Violation("D2", sid, f"{cmd.ocpp_action}/{cmd.purpose} is not {view.ocpp_action}/{view.purpose}"))
        # The value checks only make sense for a command of the granted kind.
        limited = same_action and view.ocpp_action == "SetChargingProfile"
        if limited:
            if cmd.limit_w is None:
                out.append(Violation("D3", sid, "command carries no limit"))
            else:
                cap = view.station_max_w.get(sid)
                if cap is not None and cmd.limit_w > cap + EPS_W:
                    out.append(Violation("D3", sid, f"{cmd.limit_w:g} W exceeds the station bound {cap:g} W"))
                if view.group_limit_w is not None and sum_w + cmd.limit_w > view.group_limit_w + EPS_W:
                    out.append(Violation("D3", sid, f"aggregate {sum_w + cmd.limit_w:g} W exceeds the approved "
                                                   f"{view.group_limit_w:g} W"))
        if not (view.not_before - self._skew <= now <= view.not_after):
            out.append(Violation("D4", sid, "grant not valid at transmission time"))
        elif limited:
            try:
                inside = (epoch(cmd.valid_from) >= epoch(view.profile_valid_from) - self._skew
                          and epoch(cmd.valid_to) <= epoch(view.profile_valid_to) + self._skew)
            except Exception:
                inside = False
            if not inside:
                out.append(Violation("D4", sid, "profile interval outside the approved interval"))
        if cmd.grant_id != view.grant_id or cmd.request_hash != view.request_hash:
            out.append(Violation("D5", sid, "command is bound to another grant or request"))
        if used.get(sid, 0) >= view.uses_per_station:
            out.append(Violation("D6", sid, f"{sid} already addressed under this grant"))
        return out

    def check_plan(self, view: GrantView, commands: list[Command], now: float) -> list[Violation]:
        """Test the whole translation result against the grant without recording any use."""
        used = dict(self._used.get(view.grant_id, {}))
        sum_w = self._sum_w.get(view.grant_id, 0.0)
        violations: list[Violation] = []
        for cmd in commands:
            found = self._check(view, cmd, now, used, sum_w)
            violations += found
            used[cmd.station_id] = used.get(cmd.station_id, 0) + 1
            if cmd.limit_w is not None:
                sum_w += cmd.limit_w
        return violations

    def check_command(self, view: GrantView, cmd: Command, now: float) -> list[Violation]:
        """Test one command at transmission time; record the use when it passes."""
        used = self._used.setdefault(view.grant_id, {})
        sum_w = self._sum_w.get(view.grant_id, 0.0)
        found = self._check(view, cmd, now, used, sum_w)
        if not found:
            used[cmd.station_id] = used.get(cmd.station_id, 0) + 1
            if cmd.limit_w is not None:
                self._sum_w[view.grant_id] = sum_w + cmd.limit_w
        return found

    def sweep(self, now: float) -> None:
        """Forget grants that can no longer be used (use records are kept until the grant has expired)."""
        self._last_sweep = now
        for gid in [g for g, t in self._expiry.items() if t + 5.0 < now]:
            self._expiry.pop(gid, None)
            self._used.pop(gid, None)
            self._sum_w.pop(gid, None)
