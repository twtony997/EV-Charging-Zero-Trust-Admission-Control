"""Certificate status: OCSP helpers, responder process and the status checker used by the gates.

Requests and responses are real RFC 6960 structures built and verified with the `cryptography` package; 
responses are signed by a delegated responder
certificate issued by the test CA.

Run the responder with:  python -m zt.ocsp --work <dir>
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import logging
import secrets
import time
from collections import deque
from dataclasses import asdict, dataclass
from typing import Optional

import aiohttp
from aiohttp import web
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509 import ocsp
from cryptography.x509.oid import ExtendedKeyUsageOID

from .common import HOST, Layout, perf_ns, read_json
from .pki import PkiError, cert_fingerprint, load_cert, load_key, validate_leaf

LOG = logging.getLogger("zt.ocsp")

MODES = ("online", "cache", "staple", "none")


def build_request(cert: x509.Certificate, issuer: x509.Certificate,
                  nonce: Optional[bytes] = None) -> ocsp.OCSPRequest:
    builder = ocsp.OCSPRequestBuilder().add_certificate(cert, issuer, hashes.SHA256())
    if nonce is not None:
        builder = builder.add_extension(x509.OCSPNonce(nonce), critical=False)
    return builder.build()


@dataclass
class StatusEvidence:
    """Certificate-status evidence handed to the policy decision."""

    ok: bool                       # verifiable, fresh and status good (or check not selected)
    status: str                    # good | revoked | unknown | unavailable | unverifiable | stale | missing | not_checked
    source: str                    # online | cache | staple | none
    this_update: Optional[float] = None
    next_update: Optional[float] = None
    age_s: Optional[float] = None
    detail: Optional[str] = None
    lookup_ns: int = 0             # time spent on the network round trip, if any
    verify_ns: int = 0             # time spent verifying the response

    def as_dict(self) -> dict:
        return asdict(self)


class ResponseVerifier:
    """Verifies a DER OCSP response for a given certificate."""

    def __init__(self, ca_cert: x509.Certificate, skew_s: float = 5.0):
        self._ca = ca_cert
        self._skew = skew_s
        self._responders: dict[str, x509.Certificate] = {}
        self._cert_ids: dict[str, ocsp.OCSPRequest] = {}

    def _cert_id(self, cert: x509.Certificate) -> ocsp.OCSPRequest:
        fp = cert_fingerprint(cert)
        req = self._cert_ids.get(fp)
        if req is None:
            req = build_request(cert, self._ca)
            self._cert_ids[fp] = req
        return req

    def verify(self, der: bytes, cert: x509.Certificate, source: str, *,
               expected_nonce: Optional[bytes] = None, max_age_s: Optional[float] = None,
               now: Optional[float] = None) -> StatusEvidence:
        t0 = perf_ns()
        ev = self._verify(der, cert, source, expected_nonce, max_age_s, now or time.time())
        ev.verify_ns = perf_ns() - t0
        return ev

    def _verify(self, der, cert, source, expected_nonce, max_age_s, now) -> StatusEvidence:
        try:
            resp = ocsp.load_der_ocsp_response(der)
        except Exception as exc:
            return StatusEvidence(False, "unverifiable", source, detail=f"cannot parse response: {exc}")
        if resp.response_status != ocsp.OCSPResponseStatus.SUCCESSFUL:
            return StatusEvidence(False, "unverifiable", source, detail=f"responder status {resp.response_status.name}")
        certs = resp.certificates
        if not certs:
            return StatusEvidence(False, "unverifiable", source, detail="no responder certificate")
        responder = certs[0]
        fp = cert_fingerprint(responder)
        if fp not in self._responders:
            try:
                validate_leaf(responder, self._ca, require_eku=ExtendedKeyUsageOID.OCSP_SIGNING)
            except PkiError as exc:
                return StatusEvidence(False, "unverifiable", source, detail=f"responder certificate: {exc}")
            self._responders[fp] = responder
        try:
            responder.public_key().verify(resp.signature, resp.tbs_response_bytes,
                                          ec.ECDSA(resp.signature_hash_algorithm))
        except InvalidSignature:
            return StatusEvidence(False, "unverifiable", source, detail="response signature invalid")
        cert_id = self._cert_id(cert)
        if (resp.serial_number != cert_id.serial_number
                or resp.issuer_key_hash != cert_id.issuer_key_hash
                or resp.issuer_name_hash != cert_id.issuer_name_hash):
            return StatusEvidence(False, "unverifiable", source, detail="response is for another certificate")
        if expected_nonce is not None:
            try:
                nonce = resp.extensions.get_extension_for_class(x509.OCSPNonce).value.nonce
            except x509.ExtensionNotFound:
                nonce = None
            if nonce != expected_nonce:
                return StatusEvidence(False, "unverifiable", source, detail="nonce mismatch")
        this_update = resp.this_update_utc.timestamp()
        next_update = resp.next_update_utc.timestamp() if resp.next_update_utc else None
        age = now - this_update
        base = dict(this_update=this_update, next_update=next_update, age_s=age)
        if this_update > now + self._skew:
            return StatusEvidence(False, "unverifiable", source, detail="thisUpdate in the future", **base)
        if next_update is not None and now > next_update + self._skew:
            return StatusEvidence(False, "stale", source, detail="past nextUpdate", **base)
        if max_age_s is not None and age > max_age_s:
            return StatusEvidence(False, "stale", source, detail="older than the configured maximum age", **base)
        status = resp.certificate_status
        if status == ocsp.OCSPCertStatus.GOOD:
            return StatusEvidence(True, "good", source, **base)
        if status == ocsp.OCSPCertStatus.REVOKED:
            return StatusEvidence(False, "revoked", source, **base)
        return StatusEvidence(False, "unknown", source, **base)


class StatusChecker:
    """Obtains certificate-status evidence in one of four ways.

    online   one OCSP query per request, with a nonce
    cache    reuse a verified response for at most cache_ttl_s (and never past nextUpdate)
    staple   verify the response attached to the request; no network access
    none     the status check is not selected
    """

    def __init__(self, ca_cert: x509.Certificate, ocsp_url: str, timeout_s: float = 0.25,
                 breaker_s: float = 0.0):
        self._ca = ca_cert
        self._url = ocsp_url
        self._timeout = aiohttp.ClientTimeout(total=timeout_s)
        self._verifier = ResponseVerifier(ca_cert)
        self._session: Optional[aiohttp.ClientSession] = None
        self._cache: dict[str, tuple[StatusEvidence, float]] = {}
        # After a failed query, report "unavailable" at once for breaker_s before trying again.
        self._breaker_s = breaker_s
        self._open_until = 0.0

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    def clear_cache(self) -> None:
        self._cache.clear()

    async def fetch(self, cert: x509.Certificate, nonce: Optional[bytes] = None) -> bytes:
        if self._session is None:
            self._session = aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(limit=64, keepalive_timeout=60))
        body = build_request(cert, self._ca, nonce).public_bytes(serialization.Encoding.DER)
        async with self._session.post(self._url, data=body, timeout=self._timeout,
                                      headers={"Content-Type": "application/ocsp-request"}) as r:
            if r.status != 200:
                raise RuntimeError(f"responder returned HTTP {r.status}")
            return await r.read()

    async def _online(self, cert: x509.Certificate, source: str) -> StatusEvidence:
        if time.monotonic() < self._open_until:
            return StatusEvidence(False, "unavailable", source, detail="responder unreachable (circuit open)")
        nonce = secrets.token_bytes(16)
        t0 = perf_ns()
        try:
            der = await self.fetch(cert, nonce)
        except Exception as exc:
            self._open_until = time.monotonic() + self._breaker_s
            return StatusEvidence(False, "unavailable", source,
                                  detail=f"{type(exc).__name__}: {exc}"[:200], lookup_ns=perf_ns() - t0)
        lookup = perf_ns() - t0
        ev = self._verifier.verify(der, cert, source, expected_nonce=nonce)
        ev.lookup_ns = lookup
        return ev

    async def check(self, cert: Optional[x509.Certificate], mode: str, *, staple: Optional[bytes] = None,
                    cache_ttl_s: float = 10.0, staple_max_age_s: Optional[float] = None) -> StatusEvidence:
        if mode == "none":
            return StatusEvidence(True, "not_checked", "none")
        if cert is None:
            # No signer certificate was presented, so there is nothing whose status could be
            # checked. Origin binding has already failed; that term reports the denial.
            return StatusEvidence(False, "not_applicable", mode, detail="no signer certificate presented")
        if mode == "online":
            return await self._online(cert, "online")
        if mode == "cache":
            fp = cert_fingerprint(cert)
            now = time.time()
            hit = self._cache.get(fp)
            if hit is not None and now < hit[1]:
                ev = hit[0]
                return StatusEvidence(ev.ok, ev.status, "cache", ev.this_update, ev.next_update,
                                      now - ev.this_update if ev.this_update else None, ev.detail)
            ev = await self._online(cert, "cache")
            if ev.status in ("good", "revoked"):
                expire = now + cache_ttl_s
                if ev.next_update is not None:
                    expire = min(expire, ev.next_update)
                self._cache[fp] = (ev, expire)
            return ev
        if mode == "staple":
            if staple is None:
                return StatusEvidence(False, "missing", "staple", detail="no stapled response")
            return self._verifier.verify(staple, cert, "staple", max_age_s=staple_max_age_s)
        raise ValueError(f"unknown status mode {mode}")


# --------------------------------------------------------------------------- responder process

class Responder:
    def __init__(self, layout: Layout, validity_s: float):
        self.ca = load_cert(layout.ca)
        self.cert = load_cert(layout.cert("ocsp"))
        self.key = load_key(layout.key("ocsp"))
        index = read_json(layout.pki / "index.json")["principals"]
        self.known = {int(v["serial"]): name for name, v in index.items()}
        self.revoked: dict[int, dt.datetime] = {}
        self.validity_s = validity_s
        self.count = 0
        self.timings = deque(maxlen=200_000)

    async def handle(self, request: web.Request) -> web.Response:
        body = await request.read()
        t0 = perf_ns()
        try:
            req = ocsp.load_der_ocsp_request(body)
        except Exception:
            resp = ocsp.OCSPResponseBuilder.build_unsuccessful(ocsp.OCSPResponseStatus.MALFORMED_REQUEST)
            return web.Response(body=resp.public_bytes(serialization.Encoding.DER),
                                content_type="application/ocsp-response")
        now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        serial = req.serial_number
        if serial in self.revoked:
            status, rev_time, rev_reason = ocsp.OCSPCertStatus.REVOKED, self.revoked[serial], x509.ReasonFlags.unspecified
        elif serial in self.known:
            status, rev_time, rev_reason = ocsp.OCSPCertStatus.GOOD, None, None
        else:
            status, rev_time, rev_reason = ocsp.OCSPCertStatus.UNKNOWN, None, None
        builder = ocsp.OCSPResponseBuilder().add_response_by_hash(
            issuer_name_hash=req.issuer_name_hash,
            issuer_key_hash=req.issuer_key_hash,
            serial_number=serial,
            algorithm=req.hash_algorithm,
            cert_status=status,
            this_update=now,
            next_update=now + dt.timedelta(seconds=self.validity_s),
            revocation_time=rev_time,
            revocation_reason=rev_reason,
        ).responder_id(ocsp.OCSPResponderEncoding.HASH, self.cert).certificates([self.cert])
        try:
            nonce = req.extensions.get_extension_for_class(x509.OCSPNonce).value
            builder = builder.add_extension(nonce, critical=False)
        except x509.ExtensionNotFound:
            pass
        der = builder.sign(self.key, hashes.SHA256()).public_bytes(serialization.Encoding.DER)
        self.count += 1
        self.timings.append(perf_ns() - t0)
        return web.Response(body=der, content_type="application/ocsp-response")

    async def admin_revoke(self, request: web.Request) -> web.Response:
        data = await request.json()
        serial = int(data["serial"])
        if data.get("revoked", True):
            self.revoked[serial] = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        else:
            self.revoked.pop(serial, None)
        return web.json_response({"revoked": sorted(str(s) for s in self.revoked), "t_wall": time.time()})

    async def admin_config(self, request: web.Request) -> web.Response:
        data = await request.json()
        if "validity_s" in data:
            self.validity_s = float(data["validity_s"])
        return web.json_response({"validity_s": self.validity_s})

    async def admin_health(self, request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "service": "ocsp", "count": self.count,
                                  "validity_s": self.validity_s})

    async def admin_timings(self, request: web.Request) -> web.Response:
        data = list(self.timings)
        if request.query.get("reset") == "1":
            self.timings.clear()
        return web.json_response({"service_ns": data})


async def amain(args) -> None:
    layout = Layout(args.work)
    ports = layout.ports()
    responder = Responder(layout, args.validity_s)
    app = web.Application()
    app.router.add_post("/", responder.handle)
    app.router.add_post("/admin/revoke", responder.admin_revoke)
    app.router.add_post("/admin/config", responder.admin_config)
    app.router.add_get("/admin/health", responder.admin_health)
    app.router.add_get("/admin/timings", responder.admin_timings)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, HOST, ports["ocsp"]).start()
    LOG.info("OCSP responder listening on %s:%s", HOST, ports["ocsp"])
    await asyncio.Event().wait()


def main() -> None:
    parser = argparse.ArgumentParser(description="OCSP responder for the test PKI")
    parser.add_argument("--work", required=True)
    parser.add_argument("--validity-s", type=float, default=3600.0,
                        help="nextUpdate - thisUpdate of issued responses")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    try:
        asyncio.run(amain(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
