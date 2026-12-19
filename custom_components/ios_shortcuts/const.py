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
# The one shortcut: it walks everything on a phone and hands back
# every shortcut that speaks to Home Assistant, whole.
URL_INVENTORY = f"{URL_API}/inventory"
# Asking a phone to run its reporting shortcut again.
URL_REFRESH = f"{URL_API}/refresh"
# The shortcut that brings a phone up to date: it deletes the old
# copies, opens each new one's link in turn, and deletes itself.
URL_REPLACE = f"{URL_API}/replace"
# What the one shortcut on the phone reads when it is handed a
# link: a line per shortcut waiting for it, name and address.
URL_PENDING = f"{URL_API}/pending"
# And the name of the replacement it was in the middle of when the
# Shortcuts app cut it off, so the next run can finish the job: iOS
# names the new copy "… 2", the old one has to go, and the new one
# takes its name and its folder.
URL_FINISH = f"{URL_API}/finish"

# What the reporting shortcut is called once it lands on a phone. It
# is the download's filename, which is where iOS takes the name from,
# and it is also how the phone is asked to run it again.
REPORT_NAME = "Report my shortcuts"

# And what the catching-up shortcut is called. It looks for its own
# name on the way out, so this is the one string that has to agree
# with the name the download is served under.
REPLACE_NAME = "Update my shortcuts"


def is_report_copy(name: str) -> bool:
    """Is that the reporting shortcut, or something iOS made of it?

    This one is not a recipe anybody wrote. It is built fresh on every
    download out of whatever the panel holds, and it is the shortcut
    that does the asking. Two things follow, and both have bitten.

    It must never be offered as an update: replacing it means the
    Shortcuts app adding a shortcut over the one that is running,
    which ends that run, and the queue it was working through with it.

    And it must never be kept when it comes back off a phone. It is
    longer than anything this will store, so it is refused, so it
    never counts as installed, so it waits at the end of the queue for
    ever and offers to replace itself on every run.

    "Report my shortcuts 2" is the same shortcut under the name iOS
    gives a copy whose name is taken.
    """
    plain = " ".join(name.split()).casefold()
    base = REPORT_NAME.casefold()
    if plain == base:
        return True
    return (plain.startswith(f"{base} ")
            and plain[len(base):].strip().isdigit())

# The event that shortcut fires. iOS lets nobody read the list of
# shortcuts on a device, so the list is not fetched: a shortcut on the
# phone reads it with Apple's own "Get My Shortcuts" and fires this,
# through the companion app's authenticated connection.
EVENT_INVENTORY = f"{DOMAIN}_inventory"
# And the one it fires once per shortcut on the way, each carrying
# that shortcut whole. The inventory event closes the run.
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

# How long the address written inside the reporting shortcut stays
# good. It is not a link somebody is about to click: it sits on a
# phone and is read whenever an update is asked for, so it cannot be
# minutes. It is a credential all the same — anybody who can read the
# shortcut off that phone can ask this server what is waiting, and
# follow the short-lived links it answers with — so it is a week
# rather than a month, and installing the shortcut again mints a new
# one. A phone that can be read by somebody else has the companion
# app's own token on it too, which is a larger key than this one.
PENDING_LINK_LIFETIME = 7 * 24 * 3600

# The profile link lives inside a page that was itself just opened, so
# it only has to survive the few seconds until Safari follows it.
PROFILE_LINK_LIFETIME = 300

PANEL = "ios-shortcuts"
PANEL_DIR = "panel"

# Where the signing identity lives, relative to the Home Assistant
# configuration directory.
IDENTITY_DIR = f".{DOMAIN}"
