"""The signing identity belonging to this installation.

Apple only accepts a signed shortcut. Signing needs two things: a
private key, and "auth data" carrying the certificate chain. None of
it comes from Apple here — we mint a small authority of our own, a
root and a leaf, the first time the integration starts. The phone then
accepts shortcuts signed by that root, once it has been shown the
certificate and told to trust it.

The exact shape of the certificates and of the key is not ours to
choose: it is what the ShortSign app produces and what the signing
tool expects. Deviations do not forgive — the key in particular is not
in any of the usual formats.

Curve and digest are fixed by that format too: ECDSA P-256 with
SHA-256. A stronger curve would produce a file iOS refuses, so this is
not the place to reach for P-384.
"""

from __future__ import annotations

import datetime as dt
import os
import plistlib
import secrets
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

# The OID Apple reserves for shortcut signing. What it carries is
# informational, but it files the certificate under the right heading
# for anyone inspecting it.
SHORTCUT_SIGNING_OID = x509.ObjectIdentifier("1.2.840.113635.100.18.1")

ORGANISATION = "Home Assistant"
ROOT_NAME = "Home Assistant Shortcut Root"
LEAF_NAME = "Home Assistant Shortcut Signing"
MARK = "Signed by Home Assistant"

VALIDITY_DAYS = 3650

KEY_FILE = "key.dat"
AUTH_FILE = "auth.plist"
ROOT_FILE = "root.cer"


@dataclass(frozen=True)
class Identity:
    """The three files that make signing possible."""

    key: Path
    auth: Path
    root: Path

    def exists(self) -> bool:
        return all(path.exists() for path in (self.key, self.auth, self.root))


def _name(common: str) -> x509.Name:
    return x509.Name([
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, ORGANISATION),
        x509.NameAttribute(NameOID.COMMON_NAME, common),
    ])


def _mark() -> x509.UnrecognizedExtension:
    # An ASN.1 UTF8String: tag 0x0C, then the length, then the text.
    # Short enough that the length fits in one byte.
    body = MARK.encode("utf-8")
    return x509.UnrecognizedExtension(
        SHORTCUT_SIGNING_OID,
        bytes([0x0C, len(body)]) + body,
    )


def _key_in_expected_format(key: ec.EllipticCurvePrivateKey) -> bytes:
    """The private key the way the signing tool wants it.

    Neither PEM nor DER: the uncompressed public point, 65 bytes,
    followed by the 32-byte private scalar. Ninety-seven bytes in all,
    with no header.
    """
    public = key.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    private = key.private_numbers().private_value.to_bytes(32, "big")
    return public + private


def _certificate(
    subject: x509.Name,
    issuer: x509.Name,
    public_key: ec.EllipticCurvePublicKey,
    signing_key: ec.EllipticCurvePrivateKey,
    authority: bool,
) -> x509.Certificate:
    now = dt.datetime.now(dt.timezone.utc)
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(public_key)
        .serial_number(int.from_bytes(secrets.token_bytes(16), "big") >> 1)
        # A day of slack keeps a badly set clock from seeing a
        # certificate born in the future, and rejecting it.
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=VALIDITY_DAYS))
        .add_extension(
            x509.BasicConstraints(ca=authority, path_length=None),
            critical=True,
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=not authority,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=authority,
                crl_sign=authority,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(public_key),
            critical=False,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(
                signing_key.public_key()),
            critical=False,
        )
        .add_extension(_mark(), critical=False)
    )
    if not authority:
        builder = builder.add_extension(
            x509.ExtendedKeyUsage([
                ExtendedKeyUsageOID.SERVER_AUTH,
                ExtendedKeyUsageOID.CLIENT_AUTH,
            ]),
            critical=False,
        )
    return builder.sign(signing_key, hashes.SHA256())


def _write_private(path: Path, content: bytes) -> None:
    """Write a file that was never readable by anyone else.

    Writing first and tightening afterwards leaves the key world
    readable for as long as the two calls take. Short is not the same
    as safe, so the mode is set as the file is created.
    """
    descriptor = os.open(
        path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(content)


def create(directory: Path) -> Identity:
    """Mint the identity and write it. Never overwrites an existing one."""
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    identity = Identity(
        key=directory / KEY_FILE,
        auth=directory / AUTH_FILE,
        root=directory / ROOT_FILE,
    )
    if identity.exists():
        return identity

    root_key = ec.generate_private_key(ec.SECP256R1())
    leaf_key = ec.generate_private_key(ec.SECP256R1())

    root_name = _name(ROOT_NAME)
    root = _certificate(root_name, root_name, root_key.public_key(),
                        root_key, authority=True)
    # The leaf is signed by the root: that is the chain the phone walks
    # back to the certificate it was told to trust.
    leaf = _certificate(_name(LEAF_NAME), root_name, leaf_key.public_key(),
                        root_key, authority=False)

    leaf_der = leaf.public_bytes(serialization.Encoding.DER)
    root_der = root.public_bytes(serialization.Encoding.DER)

    # The private key is nobody's business but the server's.
    _write_private(identity.key, _key_in_expected_format(leaf_key))
    identity.auth.write_bytes(plistlib.dumps(
        {"SigningCertificateChain": [leaf_der, root_der]},
        fmt=plistlib.FMT_BINARY,
    ))
    identity.root.write_bytes(root_der)
    return identity
