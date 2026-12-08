"""Common policy and failure contract (Sections 5.1 and 5.4 of the article).

    allow_i(x) = baseline_i(x) AND bound_i(x) AND pi_i(x)

Every term is evaluated and recorded, so a decision record shows which terms held and which did not. 
A missing, stale, unverifiable or conflicting required input makes bound_i false, 
which denies the new requested action.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field
from typing import Optional

from .common import epoch, now_iso

PERMIT = "permit"
DENY = "deny"


@dataclass
class Term:
    """One evaluated term of the admission rule."""

    term: str                      # term as written in the manuscript, e.g. "scope(d,g,a)"
    record: str                    # Table S14 record, or "contract" for baseline/bound
    ok: bool
    reason: Optional[str] = None   # reason code when the term does not hold
    detail: Optional[str] = None

    def as_dict(self) -> dict:
        return asdict(self)


def ok(term: str, record: str, detail: Optional[str] = None) -> Term:
    return Term(term, record, True, None, detail)


def fail(term: str, record: str, reason: str, detail: Optional[str] = None) -> Term:
    return Term(term, record, False, reason, detail)


@dataclass
class Decision:
    pattern: str                   # "A1" or "A2"
    decision: str                  # permit | deny
    terms: list[Term]
    policy_version: Optional[str]
    subject: Optional[str]
    decision_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    decided_at: str = field(default_factory=now_iso)
    mode: str = "normal"           # normal | degraded | fail_open | pe_unavailable
    eval_ns: int = 0

    @property
    def permitted(self) -> bool:
        return self.decision == PERMIT

    @property
    def reasons(self) -> list[str]:
        return [t.reason for t in self.terms if not t.ok and t.reason]

    def as_dict(self) -> dict:
        return {
            "pattern": self.pattern,
            "decision": self.decision,
            "decision_id": self.decision_id,
            "decided_at": self.decided_at,
            "policy_version": self.policy_version,
            "subject": self.subject,
            "mode": self.mode,
            "reasons": self.reasons,
            "terms": [t.as_dict() for t in self.terms],
            "eval_ns": self.eval_ns,
        }


def decide(pattern: str, terms: list[Term], policy_version: Optional[str], subject: Optional[str],
           mode: str = "normal") -> Decision:
    """Conjunction of all evaluated terms (Eq. 2)."""
    permitted = bool(terms) and all(t.ok for t in terms)
    return Decision(pattern, PERMIT if permitted else DENY, terms, policy_version, subject, mode=mode)


def deny_unavailable(pattern: str, what: str, detail: str, subject: Optional[str] = None) -> Decision:
    """Denial of the new action when a required service or input cannot be obtained."""
    term = fail("bound", "contract", f"BOUND:{what}", detail)
    return Decision(pattern, DENY, [term], None, subject, mode="pe_unavailable")


def origin_term(term_name: str, record: str, prefix: str, evidence: dict, forwarders: dict) -> Term:
    """valid_origin(message): the signature binds the request to its originator, and the
    transport peer is the originator or a forwarder the policy authorizes for it."""
    origin = evidence.get("origin") or {}
    tls_peer = (evidence.get("baseline") or {}).get("tls_peer")
    signer = origin.get("signer")
    if not origin.get("ok"):
        return fail(term_name, record, f"{prefix}:origin_invalid", origin.get("reason"))
    if tls_peer != signer and signer not in (forwarders.get(tls_peer) or []):
        return fail(term_name, record, f"{prefix}:forwarder_not_authorized",
                    f"transport peer {tls_peer} may not forward for {signer}")
    return ok(term_name, record, "origin bound to the signer")


def freshness_terms(term_name: str, record: str, prefix: str, freshness: dict, request: dict,
                    evidence: dict) -> list[Term]:
    """freshness_ok(proof, trusted_clock_or_replay_state), shared by A1 and A2.

    Timestamps are checked against the trusted clock and the nonce against the
    replay state of the enforcement point.
    """
    if not freshness.get("required", True):
        return [ok(term_name, record, "freshness not required by the approved policy")]
    terms: list[Term] = []
    now = float(evidence["clock"])
    skew = float(freshness.get("clock_skew_s", 5))
    try:
        issued = epoch(request["issued_at"])
        expires = epoch(request["expires_at"])
    except Exception:
        terms.append(fail(term_name, record, f"{prefix}:timestamps_missing", "issued_at/expires_at not usable"))
        return terms
    if issued > now + skew:
        terms.append(fail(term_name, record, f"{prefix}:issued_in_future"))
    elif now > expires:
        terms.append(fail(term_name, record, f"{prefix}:expired", f"expired {now - expires:.3f} s ago"))
    elif expires - issued > float(freshness.get("max_lifetime_s", 60)):
        terms.append(fail(term_name, record, f"{prefix}:lifetime_too_long"))
    elif now - issued > float(freshness.get("max_age_s", 30)):
        terms.append(fail(term_name, record, f"{prefix}:too_old", f"age {now - issued:.3f} s"))
    else:
        terms.append(ok(term_name, record, "timestamps within the freshness window"))

    nonce_fresh = evidence.get("nonce_fresh")
    if nonce_fresh is True:
        terms.append(ok(term_name, record, "nonce not seen before"))
    elif nonce_fresh is False:
        terms.append(fail(term_name, record, f"{prefix}:replay", "nonce already used"))
    else:
        terms.append(fail(term_name, record, f"{prefix}:replay_state_missing", "no replay evidence"))
    return terms


def cert_status_term(evidence: dict) -> Optional[Term]:
    """bound: certificate-status evidence must be verifiable, fresh and good when the check is selected."""
    status = evidence.get("cert_status")
    if status is None:
        return fail("bound", "contract", "BOUND:cert_status_missing", "no certificate-status evidence")
    if status.get("status") in ("not_checked", "not_applicable"):
        return None                 # check not selected, or no signer certificate (origin term denies)
    if status.get("ok"):
        return None
    return fail("bound", "contract", f"BOUND:cert_status_{status.get('status')}", status.get("detail"))
