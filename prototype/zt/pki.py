"""Test PKI: one root CA and ECDSA P-256 leaf certificates.

The trust root of the prototype is this locally generated CA. 
Every principal (CSMS, stations, DSOs, EMSs, relays, PE/PA, operator, OCSP responder) 
holds a leaf certificate whose common name is the principal identifier.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
from pathlib import Path
from typing import Iterable, Optional

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import AuthorityInformationAccessOID, ExtendedKeyUsageOID, NameOID

from .common import HOST, Layout, sha256_hex, write_json

ORG = "ZT prototype test PKI"


class PkiError(Exception):
    pass


def _name(cn: str) -> x509.Name:
    return x509.Name([
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, ORG),
        x509.NameAttribute(NameOID.COMMON_NAME, cn),
    ])


def _write_key(path: Path, key) -> None:
    path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))


def _write_cert(path: Path, cert: x509.Certificate) -> None:
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def generate_pki(layout: Layout, principals: dict[str, Iterable[str]], ocsp_url: str,
                 validity_days: int = 30) -> dict:
    """Create the CA and one leaf certificate per principal.

    principals maps a principal name to its roles: "server", "client", "ocsp".
    Returns the index written to pki/index.json.
    """
    layout.pki.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc)
    not_before = now - dt.timedelta(minutes=5)
    not_after = now + dt.timedelta(days=validity_days)

    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = _name("zt-test-root-ca")
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_before)
        .not_valid_after(not_after)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.KeyUsage(
            digital_signature=True, content_commitment=False, key_encipherment=False,
            data_encipherment=False, key_agreement=False, key_cert_sign=True, crl_sign=True,
            encipher_only=False, decipher_only=False), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    _write_key(layout.pki / "ca.key.pem", ca_key)
    _write_cert(layout.ca, ca_cert)

    index: dict[str, dict] = {}
    for name, roles in principals.items():
        roles = set(roles)
        key = ec.generate_private_key(ec.SECP256R1())
        builder = (
            x509.CertificateBuilder()
            .subject_name(_name(name))
            .issuer_name(ca_name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(not_before)
            .not_valid_after(not_after)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(
                digital_signature=True, content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=False, crl_sign=False,
                encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
                           critical=False)
        )
        eku = []
        if "server" in roles:
            eku.append(ExtendedKeyUsageOID.SERVER_AUTH)
            builder = builder.add_extension(x509.SubjectAlternativeName([
                x509.DNSName("localhost"),
                x509.IPAddress(ipaddress.ip_address(HOST)),
            ]), critical=False)
        if "client" in roles:
            eku.append(ExtendedKeyUsageOID.CLIENT_AUTH)
        if "ocsp" in roles:
            eku.append(ExtendedKeyUsageOID.OCSP_SIGNING)
            builder = builder.add_extension(x509.OCSPNoCheck(), critical=False)
        else:
            builder = builder.add_extension(x509.AuthorityInformationAccess([
                x509.AccessDescription(AuthorityInformationAccessOID.OCSP,
                                       x509.UniformResourceIdentifier(ocsp_url)),
            ]), critical=False)
        if eku:
            builder = builder.add_extension(x509.ExtendedKeyUsage(eku), critical=False)
        cert = builder.sign(ca_key, hashes.SHA256())
        _write_key(layout.key(name), key)
        _write_cert(layout.cert(name), cert)
        index[name] = {
            "serial": str(cert.serial_number),
            "fingerprint_sha256": cert_fingerprint(cert),
            "roles": sorted(roles),
        }
    write_json(layout.pki / "index.json", {
        "ca_fingerprint_sha256": cert_fingerprint(ca_cert),
        "key_type": "ECDSA P-256",
        "signature_hash": "SHA-256",
        "not_before": not_before.isoformat(),
        "not_after": not_after.isoformat(),
        "principals": index,
    })
    return index


# --------------------------------------------------------------------------- loading / validation

def load_cert(path: Path) -> x509.Certificate:
    return x509.load_pem_x509_certificate(Path(path).read_bytes())


def load_key(path: Path):
    return serialization.load_pem_private_key(Path(path).read_bytes(), password=None)


def cert_der(cert: x509.Certificate) -> bytes:
    return cert.public_bytes(serialization.Encoding.DER)


def cert_fingerprint(cert: x509.Certificate) -> str:
    return sha256_hex(cert_der(cert))


def cert_cn(cert: x509.Certificate) -> Optional[str]:
    attrs = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    return attrs[0].value if attrs else None


def validate_leaf(cert: x509.Certificate, ca_cert: x509.Certificate,
                  now: Optional[dt.datetime] = None, require_eku=None) -> None:
    """Check that a leaf certificate chains to the test CA and is within its validity period.

    Raises PkiError. Revocation status is checked separately (see ocsp.py).
    """
    if cert.issuer != ca_cert.subject:
        raise PkiError("issuer does not match the trust root")
    try:
        ca_cert.public_key().verify(cert.signature, cert.tbs_certificate_bytes,
                                    ec.ECDSA(cert.signature_hash_algorithm))
    except InvalidSignature as exc:
        raise PkiError("certificate signature does not verify under the trust root") from exc
    now = now or dt.datetime.now(dt.timezone.utc)
    if not (cert.not_valid_before_utc <= now <= cert.not_valid_after_utc):
        raise PkiError("certificate outside its validity period")
    if require_eku is not None:
        try:
            eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        except x509.ExtensionNotFound as exc:
            raise PkiError("certificate has no extended key usage") from exc
        if require_eku not in eku:
            raise PkiError("certificate lacks the required extended key usage")
