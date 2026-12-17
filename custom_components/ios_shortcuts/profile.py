"""Wraps the root certificate in a configuration profile for iOS.

A bare .cer file makes the phone ask awkward questions. A configuration
profile is the form iOS expects: tapping the link downloads it, and
Settings offers to install it.

One limit here is Apple's, not ours. A root certificate installed by
hand — as opposed to pushed by a device management server — is
installed but not trusted. Trust has to be granted in Settings,
General, About, Certificate Trust Settings. No profile can grant it on
the user's behalf, which is the entire point of that screen.
"""

from __future__ import annotations

import plistlib
import uuid
from pathlib import Path

PROFILE_IDENTIFIER = "io.homeassistant.ios-shortcuts"
DISPLAY_NAME = "Home Assistant Shortcut Signing"
DESCRIPTION = (
    "Lets this iPhone accept shortcuts built by your Home Assistant. "
    "After installing, switch it on in Settings > General > About > "
    "Certificate Trust Settings."
)
ORGANISATION = "Home Assistant"

# Namespace for the derived UUIDs. Any fixed UUID does; this is the
# standard DNS namespace, used here only as a constant seed.
_NAMESPACE = uuid.UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8")


def build(root_certificate: Path, server_name: str = "") -> bytes:
    """A .mobileconfig carrying the root certificate."""
    der = root_certificate.read_bytes()

    # The UUIDs identify the profile on the phone. Deriving them from
    # the certificate rather than drawing them at random means that
    # reinstalling replaces the profile instead of stacking a second
    # copy beside the first.
    profile_uuid = str(uuid.uuid5(_NAMESPACE, PROFILE_IDENTIFIER + der.hex()))
    payload_uuid = str(uuid.uuid5(_NAMESPACE, "root:" + der.hex()))

    name = DISPLAY_NAME
    if server_name:
        name = f"{DISPLAY_NAME} ({server_name})"

    return plistlib.dumps({
        "PayloadContent": [{
            "PayloadType": "com.apple.security.root",
            "PayloadVersion": 1,
            "PayloadIdentifier": f"{PROFILE_IDENTIFIER}.root",
            "PayloadUUID": payload_uuid,
            "PayloadDisplayName": "Home Assistant Shortcut Root",
            "PayloadDescription":
                "Certificate authority that signs your shortcuts.",
            "PayloadOrganization": ORGANISATION,
            "PayloadCertificateFileName": "root.cer",
            "PayloadContent": der,
        }],
        "PayloadType": "Configuration",
        "PayloadVersion": 1,
        "PayloadIdentifier": PROFILE_IDENTIFIER,
        "PayloadUUID": profile_uuid,
        "PayloadDisplayName": name,
        "PayloadDescription": DESCRIPTION,
        "PayloadOrganization": ORGANISATION,
        # Leaving removal allowed matters: whoever installs this has to
        # be able to take it back off without help.
        "PayloadRemovalDisallowed": False,
    }, fmt=plistlib.FMT_XML, sort_keys=False)
