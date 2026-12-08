"""Signed request envelope used on both grid-facing inputs (DSO ingress, EMS intake).

A request is {"payload": {...}, "security": {...}}. 
The payload is the business message. 
The security block carries the evidence the gates need:

    request_id, nonce, issued_at, expires_at   freshness evidence
    signer, signer_cert, alg, signature        origin binding (ECDSA P-256 / SHA-256)
    ocsp_staple                                optional certificate-status response

The signature covers the payload and the freshness fields, 
so a relay that terminates TLS cannot change either without invalidating it. 
The baseline configurations ignore the security block.
"""

from __future__ import annotations

import datetime as dt
import secrets
import uuid
from dataclasses import dataclass
from typing import Optional

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from .common import b64d, b64e, canonical_json, iso, sha256_hex, utcnow
from .pki import PkiError, cert_cn, cert_der, cert_fingerprint, validate_leaf

ALG = "ES256"
SIGNED_SECURITY_FIELDS = ("request_id", "nonce", "issued_at", "expires_at", "signer", "alg")


def signing_input(envelope: dict) -> bytes:
    security = envelope.get("security") or {}
    return canonical_json({
        "payload": envelope.get("payload"),
        "security": {k: security.get(k) for k in SIGNED_SECURITY_FIELDS},
    })


def request_hash(envelope: dict) -> str:
    """Hash that binds a grant to the request it was issued for."""
    return sha256_hex(signing_input(envelope))


def build_envelope(payload: dict, signer: str, key, cert: x509.Certificate, *, ttl_s: float = 30.0,
                   issued_at: Optional[dt.datetime] = None, nonce: Optional[str] = None,
                   request_id: Optional[str] = None, staple: Optional[bytes] = None,
                   sign: bool = True) -> dict:
    issued = issued_at or utcnow()
    security = {
        "request_id": request_id or str(uuid.uuid4()),
        "nonce": nonce or secrets.token_hex(16),
        "issued_at": iso(issued),
        "expires_at": iso(issued + dt.timedelta(seconds=ttl_s)),
        "signer": signer,
        "alg": ALG,
    }
    envelope = {"payload": payload, "security": security}
    if sign:
        signature = key.sign(signing_input(envelope), ec.ECDSA(hashes.SHA256()))
        security["signer_cert"] = b64e(cert_der(cert))
        security["signature"] = b64e(signature)
    if staple is not None:
        security["ocsp_staple"] = b64e(staple)
    return envelope


@dataclass
class Origin:
    """Result of origin verification for one request."""

    ok: bool
    reason: Optional[str] = None            # why origin binding failed
    signer: Optional[str] = None            # common name of the verified signer certificate
    claimed: Optional[str] = None           # originator named in the payload
    cert: Optional[x509.Certificate] = None
    fingerprint: Optional[str] = None
    chain_checked: bool = False             # True when the certificate chain was verified now (cache miss)


class OriginVerifier:
    """Verifies the envelope signature and binds it to the claimed originator.

    Validated signer certificates are cached by fingerprint, so a request from
    a known signer costs one signature verification.
    """

    def __init__(self, ca_cert: x509.Certificate):
        self._ca = ca_cert
        self._known: dict[str, x509.Certificate] = {}

    def verify(self, envelope: dict) -> Origin:
        payload = envelope.get("payload") or {}
        security = envelope.get("security")
        claimed = payload.get("originator")
        if not isinstance(security, dict):
            return Origin(False, "security_block_missing", claimed=claimed)
        for field in SIGNED_SECURITY_FIELDS:
            if not security.get(field):
                return Origin(False, f"{field}_missing", claimed=claimed)
        if not security.get("signature") or not security.get("signer_cert"):
            return Origin(False, "signature_missing", claimed=claimed)
        if security["alg"] != ALG:
            return Origin(False, "algorithm_not_accepted", claimed=claimed)
        try:
            der = b64d(security["signer_cert"])
            signature = b64d(security["signature"])
        except Exception:
            return Origin(False, "encoding_invalid", claimed=claimed)
        fingerprint = sha256_hex(der)
        chain_checked = False
        cert = self._known.get(fingerprint)
        now = utcnow()
        if cert is None:
            try:
                cert = x509.load_der_x509_certificate(der)
                validate_leaf(cert, self._ca, now)
            except (PkiError, ValueError) as exc:
                return Origin(False, f"signer_certificate_invalid:{exc}", claimed=claimed)
            self._known[fingerprint] = cert
            chain_checked = True
        elif not (cert.not_valid_before_utc <= now <= cert.not_valid_after_utc):
            return Origin(False, "signer_certificate_invalid:outside validity period", claimed=claimed)
        try:
            cert.public_key().verify(signature, signing_input(envelope), ec.ECDSA(hashes.SHA256()))
        except InvalidSignature:
            return Origin(False, "signature_invalid", claimed=claimed, cert=cert, fingerprint=fingerprint,
                          chain_checked=chain_checked)
        signer = cert_cn(cert)
        if signer != security["signer"]:
            return Origin(False, "signer_field_mismatch", signer=signer, claimed=claimed,
                          cert=cert, fingerprint=fingerprint, chain_checked=chain_checked)
        if signer != claimed:
            return Origin(False, "originator_not_signer", signer=signer, claimed=claimed,
                          cert=cert, fingerprint=fingerprint, chain_checked=chain_checked)
        return Origin(True, None, signer=signer, claimed=claimed, cert=cert,
                      fingerprint=fingerprint, chain_checked=chain_checked)


def sign_blob(obj: dict, key) -> dict:
    """Detached-signature wrapper used for grants, pre-authorizations and policy bundles."""
    return {"body": obj, "alg": ALG, "sig": b64e(key.sign(canonical_json(obj), ec.ECDSA(hashes.SHA256())))}


def verify_blob(signed: dict, cert: x509.Certificate) -> Optional[dict]:
    """Return the signed body when the signature verifies under cert, else None."""
    try:
        if signed.get("alg") != ALG:
            return None
        cert.public_key().verify(b64d(signed["sig"]), canonical_json(signed["body"]),
                                 ec.ECDSA(hashes.SHA256()))
        return signed["body"]
    except (InvalidSignature, KeyError, ValueError, TypeError, AttributeError):
        return None


class ReplayCache:
    """Nonces seen by an enforcement point, kept until the request can no longer be fresh."""

    def __init__(self):
        self._seen: dict[tuple[str, str], float] = {}
        self._last_sweep = 0.0

    def check_and_add(self, signer: str, nonce: str, keep_until: float, now: float) -> bool:
        """True when the nonce is new. The nonce is recorded either way."""
        if now - self._last_sweep > 5.0:
            self._seen = {k: v for k, v in self._seen.items() if v >= now}
            self._last_sweep = now
        key = (signer, nonce)
        fresh = key not in self._seen
        if fresh:
            self._seen[key] = keep_until
        return fresh

    def peek(self, signer: str, nonce: str) -> bool:
        """True when the nonce is new, without recording it.

        Used for requests whose origin did not verify, 
        so that a forged copy cannot consume the nonce of a genuine request.
        """
        return (signer, nonce) not in self._seen

    def __len__(self) -> int:
        return len(self._seen)
