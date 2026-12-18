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
URL_DEVICES = f"{URL_API}/devices"
# The shortcut that reports what is already on a phone.
URL_INVENTORY = f"{URL_API}/inventory"
# The shortcut that hands one of the phone's own shortcuts back, so
# that it can be edited here rather than merely listed.
URL_IMPORTER = f"{URL_API}/importer"
# Asking a phone to run its reporting shortcut again.
URL_REFRESH = f"{URL_API}/refresh"

# What the reporting shortcut is called once it lands on a phone. It
# is the download's filename, which is where iOS takes the name from,
# and it is also how the phone is asked to run it again.
REPORT_NAME = "Report my shortcuts"

# The event that shortcut fires. iOS lets nobody read the list of
# shortcuts on a device, so the list is not fetched: a shortcut on the
# phone reads it with Apple's own "Get My Shortcuts" and fires this,
# through the companion app's authenticated connection.
EVENT_INVENTORY = f"{DOMAIN}_inventory"
# And the one that carries a whole shortcut back from the phone.
EVENT_IMPORT = f"{DOMAIN}_import"

# The trust check. A phone that completes a TLS handshake with a
# certificate issued by this installation's own root has installed
# that root and switched trust on: nothing else explains it, and iOS
# offers no way to ask the question directly.
#
# The name is published over mDNS, so a phone on the same network
# resolves it without anyone configuring an address. Off the network
# the check does not answer, and the panel falls back to asking.
CHECK_HOST = "ios-shortcuts.local"
CHECK_PORT = 8129
CHECK_PATH = "/trust"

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
