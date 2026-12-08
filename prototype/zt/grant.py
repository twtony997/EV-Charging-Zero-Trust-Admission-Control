"""Grants issued by the Policy Administrator, and pre-authorizations for degraded mode.

A grant binds an ingress decision to the subject, the target group with its membership snapshot, 
the action with its OCPP translation, the approved limit, a validity interval and the hash of the request. 
The enforcement point before transmission (dispatch_pep.py) admits only commands covered by it.
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Optional

from .common import A1_ACTIONS, canonical_json, iso, sha256_hex
from .sigenv import sign_blob


def members_hash(member_ids: list[str]) -> str:
    return sha256_hex(canonical_json(sorted(member_ids)))


def _ts(t: float) -> str:
    return iso(dt.datetime.fromtimestamp(t, dt.timezone.utc))


def issue_grant(pa_key, *, decision_id: str, policy_version: str, subject: str, request: dict,
                membership: dict, now: float, ttl_s: float) -> dict:
    """Signed grant for an admitted A1 request."""
    action = request["action"]
    member_ids = sorted(m["id"] for m in membership["members"])
    limit_kw = request.get("limit_kw")
    body = {
        "type": "grant",
        "grant_id": str(uuid.uuid4()),
        "decision_id": decision_id,
        "policy_version": policy_version,
        "subject": subject,
        "request_id": request.get("request_id"),
        "request_hash": request["request_hash"],
        "group_id": membership["group_id"],
        "membership_version": membership["version"],
        "members": member_ids,
        "members_hash": members_hash(member_ids),
        "action": action,
        "ocpp_action": A1_ACTIONS[action]["ocpp_action"],
        "purpose": A1_ACTIONS[action]["purpose"],
        "group_limit_w": None if limit_kw is None or action != "set_capacity_limit" else float(limit_kw) * 1000.0,
        "station_max_w": {m["id"]: float(m["rated_kw"]) * 1000.0 for m in membership["members"]},
        "direction": request.get("direction"),
        "profile_valid_from": request.get("valid_from"),
        "profile_valid_to": request.get("valid_to"),
        "not_before": _ts(now),
        "not_after": _ts(now + ttl_s),
        "uses_per_station": 1,
    }
    return sign_blob(body, pa_key)


RULE_REDUCE_ONLY = "non_increasing"       # failure policy F2
RULE_RANGE = "preapproved_range"          # failure policy F2b


def issue_preauth(pa_key, *, policy_version: str, subject: str, membership: dict, floor_frac: float,
                  max_duration_s: float, now: float, ttl_s: float, rule: str = RULE_REDUCE_ONLY,
                  ceiling_frac: Optional[float] = None, ramp_frac_per_min: Optional[float] = None,
                  ramp_interval_s: float = 60.0, floor_frac_by_state: Optional[dict] = None) -> dict:
    """Signed pre-authorization used only while a security service is unreachable.

    It covers limit commands by one subject for one group, under one of two rules.

    non_increasing (F2):     the new limit may not exceed the limit currently applied
                             and may not go below floor_w.
    preapproved_range (F2b): the new limit must lie in [floor_w, ceiling_w]; 
                             a limit above that range is covered only if it lowers the applied limit, a limit below it never. 
                             ceiling_w stands for the limit the operator has scheduled for the group, capped at its rating.

    With ramp_frac_per_min, an admitted change is applied at a limited rate: 
    the group limit moves by at most ramp_w_per_min per ramp_interval_s (first step at once).

    The floor is the floor of the group's operating envelope. 
    floor_w is the value for normal operation; floor_w_by_state lists it for every operating state the policy knows, 
    and the enforcement point takes the one of the state the group is in (preauth_floor_w).
    """
    member_ids = sorted(m["id"] for m in membership["members"])
    rated_w = sum(float(m["rated_kw"]) for m in membership["members"]) * 1000.0
    rate = {}
    if ramp_frac_per_min is not None:
        rate = {"ramp_w_per_min": float(ramp_frac_per_min) * rated_w, "ramp_interval_s": float(ramp_interval_s)}
    if floor_frac_by_state:
        rate["floor_w_by_state"] = {state: float(frac) * rated_w for state, frac in floor_frac_by_state.items()}
    if rule == RULE_RANGE:
        body = {
            "type": "preauth",
            "preauth_id": str(uuid.uuid4()),
            "policy_version": policy_version,
            "subject": subject,
            "group_id": membership["group_id"],
            "membership_version": membership["version"],
            "members": member_ids,
            "members_hash": members_hash(member_ids),
            "station_max_w": {m["id"]: float(m["rated_kw"]) * 1000.0 for m in membership["members"]},
            "action": "set_capacity_limit",
            "rule": RULE_RANGE,
            "floor_w": floor_frac * rated_w,
            "ceiling_w": min(float(1.0 if ceiling_frac is None else ceiling_frac), 1.0) * rated_w,
            "rated_w": rated_w,
            **rate,
            "max_duration_s": max_duration_s,
            "issued_at": _ts(now),
            "not_after": _ts(now + ttl_s),
        }
        return sign_blob(body, pa_key)
    body = {
        "type": "preauth",
        "preauth_id": str(uuid.uuid4()),
        "policy_version": policy_version,
        "subject": subject,
        "group_id": membership["group_id"],
        "membership_version": membership["version"],
        "members": member_ids,
        "members_hash": members_hash(member_ids),
        "station_max_w": {m["id"]: float(m["rated_kw"]) * 1000.0 for m in membership["members"]},
        "action": "set_capacity_limit",
        "rule": "non_increasing",
        "floor_w": floor_frac * rated_w,
        "rated_w": rated_w,
        **rate,
        "max_duration_s": max_duration_s,
        "issued_at": _ts(now),
        "not_after": _ts(now + ttl_s),
    }
    return sign_blob(body, pa_key)


def preauth_floor_w(pre: dict, operating_state: Optional[str]) -> float:
    """Floor of a pre-authorization for the operating state the group is in: 
    the floor of the operating envelope that the policy engine applies in that state. 
    A state the pre-authorization does not list gets the floor of normal operation."""
    by_state = pre.get("floor_w_by_state") or {}
    return float(by_state.get(operating_state or "normal", pre["floor_w"]))


def degraded_grant(preauth_signed: dict, *, subject: str, request: dict, now: float, ttl_s: float,
                   applied_before_w: Optional[float] = None, step_limit_w: Optional[float] = None,
                   ramp_ref_w: Optional[float] = None, ramp_ref_t: Optional[float] = None,
                   operating_state: Optional[str] = None) -> dict:
    """Grant built by the ingress enforcement point in degraded mode.

    It is not signed by the Policy Administrator; 
    it carries the signed pre-authorization, which the enforcement point before transmission verifies.
    applied_before_w is the limit in force when the ingress enforcement point decided;
    the range rule needs it for limits outside the pre-approved range.

    One grant releases one rate-limited step: 
    group_limit_w is the value of this step, target_limit_w the admitted limit, 
    ramp_ref_w the limit at the start of the current rate interval 
    (the step may differ from it by at most the pre-authorized rate).
    """
    action = request["action"]
    target_w = float(request["limit_kw"]) * 1000.0
    return {
        "type": "degraded",
        "grant_id": str(uuid.uuid4()),
        "preauth": preauth_signed,
        "applied_before_w": applied_before_w,
        "operating_state": operating_state,
        "target_limit_w": target_w,
        "ramp_ref_w": ramp_ref_w,
        "ramp_ref_t": ramp_ref_t,
        "subject": subject,
        "request_id": request.get("request_id"),
        "request_hash": request["request_hash"],
        "group_id": request["group_id"],
        "action": action,
        "ocpp_action": A1_ACTIONS[action]["ocpp_action"],
        "purpose": A1_ACTIONS[action]["purpose"],
        "group_limit_w": target_w if step_limit_w is None else float(step_limit_w),
        "direction": request.get("direction"),
        "profile_valid_from": request.get("valid_from"),
        "profile_valid_to": request.get("valid_to"),
        "not_before": _ts(now),
        "not_after": _ts(now + ttl_s),
        "uses_per_station": 1,
    }


def grant_id_of(grant_obj: Optional[dict]) -> Optional[str]:
    if not grant_obj:
        return None
    if grant_obj.get("type") == "degraded":
        return grant_obj.get("grant_id")
    return (grant_obj.get("body") or {}).get("grant_id")
