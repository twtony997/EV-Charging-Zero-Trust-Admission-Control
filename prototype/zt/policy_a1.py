"""A1: DSO ingress before OCPP translation (Section 5.2 of the article).

    pi_1 = scope(d, g, a) AND inBound(l, g, a) AND freshIfRequired(x)

Each function below implements one term. 
The docstring names the Table S14 record(s) it realizes and the attributes it reads.

Attribute bundle (built by the ingress PEP's information adapter, see csms.py):

    request   originator, group_id, action, limit_kw, direction, valid_from, valid_to,
              issued_at, expires_at, request_hash
    evidence  baseline {tls_authenticated, schema_valid, tls_peer}
              origin {ok, reason, signer}            signature verified against the trust root
              cert_status {ok, status, source, ...}  OCSP evidence for the signer certificate
              nonce_fresh                            replay state of the enforcement point
    context   membership {group_id, version, members[{id, rated_kw}]}   CSMS group registry
              operating_state                                           operator-set, per group
"""

from __future__ import annotations

from typing import Optional

from .common import A1_ACTIONS, epoch
from .contract import Term, cert_status_term, fail, freshness_terms, ok, origin_term


def subject_of(attrs: dict) -> Optional[str]:
    """d: the authenticated DSO subject.

    The verified signer when origin binding holds. 
    A payload field alone is not identity evidence, 
    so without a valid origin the claimed name is used only to report which terms would have held.
    """
    origin = attrs["evidence"].get("origin") or {}
    if origin.get("ok"):
        return origin.get("signer")
    return attrs["request"].get("originator")


def rated_total_kw(membership: dict) -> float:
    return float(sum(m["rated_kw"] for m in membership["members"]))


def envelope_for(policy: dict, group_id: str, action: str, state: str) -> Optional[dict]:
    envelopes = policy["a1"]["envelopes"]
    by_group = envelopes.get(group_id) or envelopes.get("default") or {}
    return (by_group.get(action) or {}).get(state)


# ----------------------------------------------------------------------------- contract terms

def baseline_1(attrs: dict) -> Term:
    """baseline_1: controls the standards already require on this path.

    Mutually authenticated TLS on the ingress, a schema-valid request and an action the CSMS can translate into OCPP.
    """
    base = attrs["evidence"].get("baseline") or {}
    if not base.get("tls_authenticated"):
        return fail("baseline", "contract", "BASELINE:tls_not_authenticated")
    if not base.get("schema_valid"):
        return fail("baseline", "contract", "BASELINE:schema_invalid")
    if attrs["request"].get("action") not in A1_ACTIONS:
        return fail("baseline", "contract", "BASELINE:action_not_translatable")
    return ok("baseline", "contract")


def bound_1(policy: dict, attrs: dict, now: float) -> list[Term]:
    """bound_1: every required input is present, fresh, verifiable and consistent.

    Policy within its validity period and at the version the enforcement point expects; 
    group-membership snapshot available and for the requested group;
    operating state known; an envelope binding for (group, action, state);
    certificate-status evidence usable when the status check is selected.
    """
    terms: list[Term] = []
    request, context = attrs["request"], attrs["context"]
    if now > epoch(policy["valid_until"]):
        terms.append(fail("bound", "contract", "BOUND:policy_stale", "policy past valid_until"))
    expected = attrs.get("expected_policy_version")
    if expected is not None and expected != policy["policy_version"]:
        terms.append(fail("bound", "contract", "BOUND:policy_version_conflict",
                          f"enforcement point expects {expected}, engine holds {policy['policy_version']}"))
    membership = context.get("membership")
    if not membership or not membership.get("members"):
        terms.append(fail("bound", "contract", "BOUND:membership_missing", "no group-membership snapshot"))
    elif membership.get("group_id") != request.get("group_id") or membership.get("version") is None:
        terms.append(fail("bound", "contract", "BOUND:membership_conflict",
                          "snapshot is not for the requested group"))
    state = context.get("operating_state")
    if state is None:
        terms.append(fail("bound", "contract", "BOUND:operating_state_missing"))
    elif membership and envelope_for(policy, request.get("group_id"), request.get("action"), state) is None:
        terms.append(fail("bound", "contract", "BOUND:envelope_missing",
                          "no envelope for this group, action and operating state"))
    status = cert_status_term(attrs["evidence"])
    if status is not None:
        terms.append(status)
    if not terms:
        terms.append(ok("bound", "contract"))
    return terms


# ----------------------------------------------------------------------------- pi_1

def scope(policy: dict, d: Optional[str], g: str, a: str) -> list[Term]:
    """scope(d, g, a): records A1-SCOPE and A1-ACTION.

    A1-SCOPE   allowed_groups(authenticated_subject) contains requested_group
    A1-ACTION  requested_action in allowed_actions(subject, target_group)
    Reads the subject-to-group/action registry of the policy store.
    """
    grants = (policy["a1"]["subjects"].get(d) or {}) if d else {}
    if g not in grants:
        return [fail("scope(d,g,a)", "A1-SCOPE", "A1-SCOPE", f"{d} holds no grant for group {g}")]
    terms = [ok("scope(d,g,a)", "A1-SCOPE")]
    if a not in grants[g]:
        terms.append(fail("scope(d,g,a)", "A1-ACTION", "A1-ACTION", f"{d} may not request {a} on {g}"))
    else:
        terms.append(ok("scope(d,g,a)", "A1-ACTION"))
    return terms


def envelope_states(policy: dict, group_id: str, action: str) -> dict:
    """The operating envelope of a group and action for every operating state the policy knows."""
    out = {}
    for state in ("normal", "emergency"):
        envelope = envelope_for(policy, group_id, action, state)
        if envelope is not None:
            out[state] = envelope
    return out


def in_bound(policy: dict, request: dict, context: dict, now: float) -> Term:
    """inBound(l, g, a): record A1-ENVELOPE.

    requested_limit belongs_to configured_envelope(target_group, action, operating_state).
    The envelope comes from the separately governed operating policy; 
    the group capacity it scales with comes from the membership snapshot.
    """
    name, record = "inBound(l,g,a)", "A1-ENVELOPE"
    membership, state = context.get("membership"), context.get("operating_state")
    if not membership or state is None:
        return fail(name, record, "A1-ENVELOPE:not_evaluable", "membership or operating state missing")
    envelope = envelope_for(policy, request["group_id"], request["action"], state)
    if envelope is None:
        return fail(name, record, "A1-ENVELOPE:not_evaluable", "no envelope bound")
    if request["action"] == "clear_capacity_limit":
        if envelope.get("allowed", False):
            return ok(name, record, f"clearing permitted in state {state}")
        return fail(name, record, "A1-ENVELOPE", f"clearing not permitted in state {state}")
    limit = request.get("limit_kw")
    if limit is None:
        return fail(name, record, "A1-ENVELOPE", "no limit in the request")
    if request.get("direction") != envelope.get("direction", "import"):
        return fail(name, record, "A1-ENVELOPE", "power direction outside the envelope")
    rated = rated_total_kw(membership)
    low, high = envelope["min_frac"] * rated, envelope["max_frac"] * rated
    if not (low - 1e-9 <= float(limit) <= high + 1e-9):
        return fail(name, record, "A1-ENVELOPE",
                    f"limit {limit} kW outside [{low:g}, {high:g}] kW in state {state}")
    try:
        start, end = epoch(request["valid_from"]), epoch(request["valid_to"])
    except Exception:
        return fail(name, record, "A1-ENVELOPE", "validity interval missing")
    if end <= now or end <= start or end - start > float(envelope["max_duration_s"]):
        return fail(name, record, "A1-ENVELOPE", "validity interval outside the envelope")
    return ok(name, record, f"limit {limit} kW within [{low:g}, {high:g}] kW")


def fresh_if_required(policy: dict, attrs: dict, now: float) -> list[Term]:
    """freshIfRequired(x): record A1-FRESHNESS.

    valid_origin(message) and freshness_ok(proof, trusted_clock_or_replay_state).
    The trusted clock is the engine's own; the replay state is the enforcement point's.
    """
    name, record = "freshIfRequired(x)", "A1-FRESHNESS"
    evidence = dict(attrs["evidence"], clock=now)
    terms = [origin_term(name, record, record, evidence, policy["a1"].get("forwarders") or {})]
    terms += freshness_terms(name, record, record, policy["a1"]["freshness"], attrs["request"], evidence)
    return terms


def evaluate(policy: dict, attrs: dict, now: float) -> tuple[list[Term], Optional[str]]:
    """All terms of allow_1(x) = baseline_1 AND bound_1 AND pi_1. Returns (terms, subject)."""
    request, context = attrs["request"], attrs["context"]
    d = subject_of(attrs)
    terms = [baseline_1(attrs)]
    terms += bound_1(policy, attrs, now)
    terms += scope(policy, d, request.get("group_id"), request.get("action"))
    terms.append(in_bound(policy, request, context, now))
    terms += fresh_if_required(policy, attrs, now)
    return terms, d
