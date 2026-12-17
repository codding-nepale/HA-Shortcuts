"""Names shared across the integration's modules."""

DOMAIN = "ios_shortcuts"

# Where the shortcut recipes live. The version drives migrations: it
# goes up whenever the stored shape changes.
STORAGE_KEY = f"{DOMAIN}.definitions"
STORAGE_VERSION = 1

# HTTP routes. The first serves the panel and any tooling, the second
# hands the file to the phone through a short-lived signed link —
# Safari has no token to present.
URL_API = f"/api/{DOMAIN}"
URL_FILE = f"{URL_API}/file"
URL_PROFILE = f"{URL_API}/profile"
URL_STATUS = f"{URL_API}/status"
# The page Safari lands on. It starts the profile download itself and
# offers the way back to the app, because iOS installs a profile from
# Safari and nowhere else.
URL_INSTALL = f"{URL_API}/install"

# How long a download link stays valid. The path goes through the
# Shortcuts app — open, confirm, add — and five minutes was not enough.
LINK_LIFETIME = 900

# The profile link lives inside a page that was itself just opened, so
# it only has to survive the few seconds until Safari follows it.
PROFILE_LINK_LIFETIME = 300

PANEL = "ios-shortcuts"
PANEL_DIR = "panel"

# Where the signing identity lives, relative to the Home Assistant
# configuration directory.
IDENTITY_DIR = f".{DOMAIN}"
