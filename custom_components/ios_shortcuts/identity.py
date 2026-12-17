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

# A server certificate is held to a stricter rule than a signing one:
# iOS refuses any that is valid for more than 398 days. This one is
# issued once, by a root whose key is thrown away immediately after,
# so it cannot be renewed — when it lapses the trust check stops
# answering and the panel goes back to asking. That is the price of
# not leaving an authority's key lying around on a server, and it is
# worth paying.
#
# 396 and not 398: every certificate here is backdated a day against
# badly set clocks, and iOS counts the whole span. 397 would land
# exactly on the limit, and a rule read as "fewer than" rather than
# "at most" would throw the certificate out for one second.
CHECK_VALIDITY_DAYS = 396

KEY_FILE = "key.dat"
AUTH_FILE = "auth.plist"
ROOT_FILE = "root.cer"
CHECK_FILE = "check.pem"

CHECK_NAME = "Home Assistant Shortcut Check"
# Resolved over mDNS, which every iPhone speaks, so no address has to
# be configured anywhere. localhost is there for checking from the
# server itself.
CHECK_HOSTS = ("ios-shortcuts.local", "localhost")


@dataclass(frozen=True)
class Identity:
    """The files that make signing — and checking trust — possible."""

    key: Path
    auth: Path
    root: Path
    check: Path

    def exists(self) -> bool:
        """Whether this installation can sign.

        The check certificate is deliberately not part of this: an
        installation that predates it signs perfectly well, and a
        phone that already trusts its root must not be made to start
        over for a convenience.
        """
        return all(path.exists() for path in (self.key, self.auth, self.root))

    def can_check(self) -> bool:
        return self.check.exists()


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
    hosts: tuple[str, ...] = (),
    days: int = VALIDITY_DAYS,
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
        .not_valid_after(now + dt.timedelta(days=days))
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
    if hosts:
        # iOS refuses a server certificate that names its host only in
        # the common name, so the names live where the rules say.
        builder = builder.add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName(host) for host in hosts]),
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


def create(directory: Path, renew_unused: bool = False) -> Identity:
    """Mint the identity and write it.

    An identity already in place is kept, always: the phone that
    trusts its root would have to be taken through the whole dance
    again otherwise. The one exception is an installation no phone has
    accepted yet and that predates the trust check — there, starting
    over costs nobody anything, and the caller says so by passing
    renew_unused.
    """
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    identity = Identity(
        key=directory / KEY_FILE,
        auth=directory / AUTH_FILE,
        root=directory / ROOT_FILE,
        check=directory / CHECK_FILE,
    )
    if identity.exists() and (identity.can_check() or not renew_unused):
        return identity

    root_key = ec.generate_private_key(ec.SECP256R1())
    leaf_key = ec.generate_private_key(ec.SECP256R1())
    check_key = ec.generate_private_key(ec.SECP256R1())

    root_name = _name(ROOT_NAME)
    root = _certificate(root_name, root_name, root_key.public_key(),
                        root_key, authority=True)
    # The leaf is signed by the root: that is the chain the phone walks
    # back to the certificate it was told to trust.
    leaf = _certificate(_name(LEAF_NAME), root_name, leaf_key.public_key(),
                        root_key, authority=False)
    # And so is the one the trust check presents. A phone that
    # completes a handshake with it has trusted the root; a phone that
    # has not, cannot.
    check = _certificate(_name(CHECK_NAME), root_name,
                         check_key.public_key(), root_key, authority=False,
                         hosts=CHECK_HOSTS, days=CHECK_VALIDITY_DAYS)

    leaf_der = leaf.public_bytes(serialization.Encoding.DER)
    root_der = root.public_bytes(serialization.Encoding.DER)

    # The private key is nobody's business but the server's.
    _write_private(identity.key, _key_in_expected_format(leaf_key))
    _write_private(identity.check, b"".join((
        check_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
        check.public_bytes(serialization.Encoding.PEM),
        root.public_bytes(serialization.Encoding.PEM),
    )))
    identity.auth.write_bytes(plistlib.dumps(
        {"SigningCertificateChain": [leaf_der, root_der]},
        fmt=plistlib.FMT_BINARY,
    ))
    identity.root.write_bytes(root_der)
    # And the root's own key is never written anywhere. Whoever takes
    # this server cannot mint a certificate for somebody else's name
    # and have the phone believe it.
    return identity
