"""A2: EMS admission before charging-limit composition (Section 5.3 of the article).

    pi_2 = EMSAuthority(d, site, target, a) AND originBound(x)
           AND authorityChangeAllowed(x) AND freshIfRequired(x) AND envelopeIfSelected(x)

The gate runs on the station side, in front of the composer. 
Its policy is the operator-signed bundle provisioned to the station (see station.py).

Attribute bundle (built by the station-side PEP):

    request   originator, site_id, target_station, target_evse, action, constraint_id,
              limit_kw, direction, valid_from, valid_to, transfer_to, issued_at, expires_at
    evidence  baseline {tls_authenticated, schema_valid, tls_peer}
              origin {ok, reason, signer}, cert_status {...}, nonce_fresh
    context   station_id, site_id          identity the station was provisioned with
              constraint                   the composer's current entry for constraint_id, if any
              bundle_ok, bundle_detail     result of verifying the operator signature on the bundle
"""

from __future__ import annotations

from typing import Optional

from .common import A2_ACTIONS, epoch
from .contract import Term, cert_status_term, fail, freshness_terms, ok, origin_term


def subject_of(attrs: dict) -> Optional[str]:
    """d: the identified EMS principal (verified signer when origin binding holds)."""
    origin = attrs["evidence"].get("origin") or {}
    if origin.get("ok"):
        return origin.get("signer")
    return attrs["request"].get("originator")


def site_policy(bundle: Optional[dict], site_id: Optional[str]) -> Optional[dict]:
    if not bundle or not site_id:
        return None
    return (bundle.get("sites") or {}).get(site_id)


# ----------------------------------------------------------------------------- contract terms

def baseline_2(attrs: dict) -> Term:
    """baseline_2: authenticated local interface and a schema-valid external-limit message.

    OCPP Smart Charging composition (K Section 3.2-3.5, SC.01) is the baseline that
    processes an admitted input; the gate does not change it.
    """
    base = attrs["evidence"].get("baseline") or {}
    if not base.get("tls_authenticated"):
        return fail("baseline", "contract", "BASELINE:tls_not_authenticated")
    if not base.get("schema_valid"):
        return fail("baseline", "contract", "BASELINE:schema_invalid")
    if attrs["request"].get("action") not in A2_ACTIONS:
        return fail("baseline", "contract", "BASELINE:action_unknown")
    return ok("baseline", "contract")


def bound_2(bundle: Optional[dict], attrs: dict, now: float) -> list[Term]:
    """bound_2: operator policy present, authentic and current; station bound to a site;
    the referenced constraint known when the request changes one; certificate status usable."""
    terms: list[Term] = []
    request, context = attrs["request"], attrs["context"]
    if bundle is None:
        return [fail("bound", "contract", "BOUND:policy_bundle_missing", context.get("bundle_detail"))]
    if not context.get("bundle_ok"):
        return [fail("bound", "contract", "BOUND:policy_bundle_unverifiable", context.get("bundle_detail"))]
    if now > epoch(bundle["valid_until"]):
        terms.append(fail("bound", "contract", "BOUND:policy_bundle_stale", "bundle past valid_until"))
    site = site_policy(bundle, context.get("site_id"))
    if site is None or context.get("station_id") not in (site.get("stations") or []):
        terms.append(fail("bound", "contract", "BOUND:site_binding_missing",
                          "station is not bound to a site in the operator policy"))
    if request.get("action") in ("replace", "withdraw", "transfer_control") and context.get("constraint") is None:
        terms.append(fail("bound", "contract", "BOUND:constraint_unknown",
                          f"no active constraint {request.get('constraint_id')}"))
    status = cert_status_term(attrs["evidence"])
    if status is not None:
        terms.append(status)
    if not terms:
        terms.append(ok("bound", "contract"))
    return terms


# ----------------------------------------------------------------------------- pi_2

def ems_authority(bundle: dict, d: Optional[str], attrs: dict) -> list[Term]:
    """EMSAuthority(d, site, target, a): record A2-SITE.

    authorized_site_controller(subject, site) and target_in_site(target, site).
    The site and target named in the message must be the ones this station was provisioned with, 
    and the operator policy must grant d the action there.
    """
    name, record = "EMSAuthority(d,site,target,a)", "A2-SITE"
    request, context = attrs["request"], attrs["context"]
    terms: list[Term] = []
    if request.get("site_id") != context.get("site_id"):
        terms.append(fail(name, record, "A2-SITE:site_mismatch",
                          f"message names site {request.get('site_id')}, station is in {context.get('site_id')}"))
    if request.get("target_station") != context.get("station_id"):
        terms.append(fail(name, record, "A2-SITE:target_mismatch",
                          f"message targets {request.get('target_station')}, received by {context.get('station_id')}"))
    site = site_policy(bundle, context.get("site_id")) or {}
    grant = (site.get("controllers") or {}).get(d) if d else None
    if grant is None:
        terms.append(fail(name, record, "A2-SITE:not_site_controller",
                          f"{d} is not a controller of site {context.get('site_id')}"))
    else:
        targets = grant.get("targets") or []
        if request.get("action") not in (grant.get("actions") or []):
            terms.append(fail(name, record, "A2-SITE:action_not_granted",
                              f"{d} may not {request.get('action')} at this site"))
        elif "*" not in targets and context.get("station_id") not in targets:
            terms.append(fail(name, record, "A2-SITE:target_not_granted",
                              f"{d} holds no grant for {context.get('station_id')}"))
    if not terms:
        terms.append(ok(name, record))
    return terms


def origin_bound(bundle: dict, attrs: dict) -> Term:
    """originBound(x): record A2-PROVENANCE (origin part).

    origin_bound_to_authorized_ems(message) and integrity_valid(message): 
    the signature verifies under the trust root, the signer is the named originator,
    and the transport peer is the signer or an authorized forwarder.
    """
    return origin_term("originBound(x)", "A2-PROVENANCE", "A2-PROVENANCE", attrs["evidence"],
                       bundle.get("forwarders") or {})


def authority_change_allowed(bundle: dict, d: Optional[str], attrs: dict) -> Term:
    """authorityChangeAllowed(x): record A2-PRECEDENCE.

    authorized_constraint_change(subject, site, target, constraint_owner, requested_authority_change).
    Adding creates a constraint owned by d. 
    Replacing or withdrawing needs d to be the owner or to hold an operator override. 
    Transferring control needs the same, and the (owner, recipient) pair must be approved by the operator.
    """
    name, record = "authorityChangeAllowed(x)", "A2-PRECEDENCE"
    request, context = attrs["request"], attrs["context"]
    site = site_policy(bundle, context.get("site_id")) or {}
    ownership = site.get("ownership") or {}
    override = d in (ownership.get("override") or [])
    existing = context.get("constraint")
    action = request.get("action")
    if action == "add":
        if existing is None:
            return ok(name, record, "new constraint owned by the requester")
        if existing["owner"] != d and not override:
            return fail(name, record, "A2-PRECEDENCE:not_owner",
                        f"constraint {request.get('constraint_id')} is owned by {existing['owner']}")
        return fail(name, record, "A2-PRECEDENCE:exists", "constraint exists; replace is the permitted change")
    if existing is None:
        return fail(name, record, "A2-PRECEDENCE:not_evaluable", "no such constraint")
    if existing["owner"] != d and not override:
        return fail(name, record, "A2-PRECEDENCE:not_owner",
                    f"constraint {request.get('constraint_id')} is owned by {existing['owner']}")
    if action == "transfer_control":
        recipient = request.get("transfer_to")
        if [existing["owner"], recipient] not in (ownership.get("transfer_allowed") or []):
            return fail(name, record, "A2-PRECEDENCE:transfer_not_approved",
                        f"transfer {existing['owner']} -> {recipient} is not approved")
        if recipient not in (site.get("controllers") or {}):
            return fail(name, record, "A2-PRECEDENCE:recipient_not_controller")
    return ok(name, record)


def fresh_if_required(bundle: dict, attrs: dict, now: float) -> list[Term]:
    """freshIfRequired(x): record A2-PROVENANCE (freshness part).

    freshness_ok with verifiable evidence: 
    timestamps against the station clock, nonce against the station's replay state. 
    Origin validity is reported by originBound.
    """
    evidence = dict(attrs["evidence"], clock=now)
    return freshness_terms("freshIfRequired(x)", "A2-PROVENANCE", "A2-PROVENANCE",
                           bundle.get("freshness") or {}, attrs["request"], evidence)


def envelope_if_selected(bundle: dict, attrs: dict, now: float) -> Term:
    """envelopeIfSelected(x): record A2-ENVELOPE.

    True when the approved policy does not select stricter request admission.
    When selected, the requested upper bound must lie in the configured request envelope for the site, target, power direction and time.
    """
    name, record = "envelopeIfSelected(x)", "A2-ENVELOPE"
    request, context = attrs["request"], attrs["context"]
    site = site_policy(bundle, context.get("site_id")) or {}
    envelope = site.get("request_envelope") or {}
    if not envelope.get("selected", False):
        return ok(name, record, "stricter request admission not selected")
    if request.get("action") not in ("add", "replace"):
        return ok(name, record, "no upper bound in this request")
    limit, direction = request.get("limit_kw"), request.get("direction")
    if limit is None or direction is None:
        return fail(name, record, "A2-ENVELOPE", "upper bound or direction missing")
    maximum = envelope.get(f"{direction}_max_kw")
    if maximum is None:
        return fail(name, record, "A2-ENVELOPE", f"no envelope for direction {direction}")
    if not (0.0 <= float(limit) <= float(maximum) + 1e-9):
        return fail(name, record, "A2-ENVELOPE", f"upper bound {limit} kW outside [0, {maximum:g}] kW")
    valid_to = request.get("valid_to")
    if valid_to is not None and epoch(valid_to) <= now:
        return fail(name, record, "A2-ENVELOPE", "validity interval already over")
    return ok(name, record, f"upper bound {limit} kW within [0, {maximum:g}] kW")


def evaluate(bundle: Optional[dict], attrs: dict, now: float) -> tuple[list[Term], Optional[str]]:
    """All terms of allow_2(x) = baseline_2 AND bound_2 AND pi_2. Returns (terms, subject)."""
    d = subject_of(attrs)
    terms = [baseline_2(attrs)]
    bound = bound_2(bundle, attrs, now)
    terms += bound
    if bundle is None or not attrs["context"].get("bundle_ok"):
        return terms, d            # no trustworthy policy to evaluate pi_2 against
    terms += ems_authority(bundle, d, attrs)
    terms.append(origin_bound(bundle, attrs))
    terms.append(authority_change_allowed(bundle, d, attrs))
    terms += fresh_if_required(bundle, attrs, now)
    terms.append(envelope_if_selected(bundle, attrs, now))
    return terms, d
