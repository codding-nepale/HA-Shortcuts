"""The HTTP routes: manage the recipes, and hand over the files.

Two audiences, so two regimes. The management routes want a Home
Assistant token and an administrator behind it, like the rest of the
API. The routes the phone opens — the signed shortcut and the
certificate profile — are reached from Safari, which has no token to
present: they rely on a link Home Assistant signed, good for a few
minutes.

Nothing can be built or downloaded until someone confirms the signing
root is trusted on their phone. A shortcut signed by a root the phone
does not know is refused on import with no useful message, so letting
one through would only waste the user's time.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from datetime import timedelta
from typing import Any
from urllib.parse import quote

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.components.http.auth import async_sign_path
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from homeassistant.helpers.network import (
    NoURLAvailableError, get_url)
from homeassistant.exceptions import Unauthorized

try:
    # aiohttp's typed application keys are not interchangeable with
    # the plain strings that used to address the same slot, so the
    # right one has to be asked for by name.
    from homeassistant.components.http import KEY_HASS
except ImportError:  # pragma: no cover - older Home Assistant
    KEY_HASS = "hass"

from . import builder, page, profile, signing
from .const import (
    CHECK_HOST, CHECK_PATH, CHECK_PORT, DOMAIN, EVENT_IMPORT,
    EVENT_INVENTORY, EVENT_TIDY, LINK_LIFETIME,
    PENDING_LINK_LIFETIME,
    PROFILE_LINK_LIFETIME,
    REPORT_NAME, is_report_copy,
    URL_API, URL_DEVICES, URL_FILE, URL_INSTALL,
    URL_FINISH, URL_INVENTORY, URL_PENDING, URL_PROFILE,
    URL_REFRESH,
    URL_STATUS,
)
from .identity import Identity
from .store import (
    BY_CHECK, BY_HAND, Definition, Device, InvalidDefinition,
    ShortcutStore,
)

# A device identifier, as Home Assistant's registry mints them.
DEVICE_PATTERN = re.compile(r"^[a-f0-9]{1,32}$")

# A language tag, as the frontend writes them: "fr", "pt-BR",
# "zh-Hans". Anything else is not a language and is ignored.
LANGUAGE_PATTERN = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?$")

# The integration the Home Assistant app registers itself under. A
# phone that is not in there is a phone this cannot reach, which is
# why the panel sends people to install the app first.
APP_DOMAIN = "mobile_app"

# What an Apple device calls itself to that registration. The model
# is the fallback for a registration that left the maker out.
APPLE = "Apple"
APPLE_MODELS = ("iPhone", "iPad", "iPod")

_LOGGER = logging.getLogger(__name__)

CERTIFICATE_REQUIRED = (
    "Install and trust the signing certificate on your iPhone first. "
    "iOS refuses a shortcut whose signature it cannot check."
)

def _part(request: web.Request, name: str) -> Any:
    """One piece of the loaded integration, or a plain 503.

    Home Assistant cannot unregister an HTTP view, so these routes
    outlive the entry that set them up. Reloading or removing the
    integration leaves them answering with nothing behind them, and a
    service-unavailable reply says that far better than a traceback.
    """
    hass: HomeAssistant = request.app[KEY_HASS]
    part = hass.data.get(DOMAIN, {}).get(name)
    if part is None:
        raise web.HTTPServiceUnavailable(
            text="The iOS Shortcuts integration is not loaded.")
    return part


def _store(request: web.Request) -> ShortcutStore:
    return _part(request, "store")


def _identity(request: web.Request) -> Identity:
    return _part(request, "identity")


# What Home Assistant calls the signature it puts on a link. Named
# here so that a view can ask whether it was shown one.
SIGNED = "authSig"


def _require_admin(request: web.Request) -> None:
    """Managing shortcuts is an administrator's job.

    A shortcut names any action on this server, so whoever writes one
    is choosing what the Home Assistant app will be asked to do.
    """
    user = request.get("hass_user")
    if user is None or not user.is_admin:
        raise Unauthorized()


def _refresh_token_id(request: web.Request) -> str | None:
    """The token this request arrived with, when it can be read here.

    A link signed against a token dies when that token is revoked,
    which is the right way round — and it has to be *this* token, not
    merely one of the same user's: handing the new link a longer-lived
    sibling would outlive the revocation that should have ended it.

    Returning None is safe. Home Assistant then reads the token off the
    request it is already handling, which is the same one.
    """
    token_id = request.get("hass_refresh_token_id")
    return token_id if isinstance(token_id, str) else None


def _json_body(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise InvalidDefinition("The body must be a JSON object.")
    return raw


def phones(hass: HomeAssistant) -> list[dict[str, str]]:
    """The Apple devices the Home Assistant app has registered here.

    Taken from Home Assistant's own device registry rather than kept
    in a list of our own. The app put them there, under the name the
    phone actually carries — "Dad's iPhone" and not "iPhone" —
    and a phone that is missing from it is a phone with no app on it,
    which is the one thing worth saying to its owner.
    """
    from homeassistant.helpers import device_registry

    registry = device_registry.async_get(hass)
    found = []
    for entry in registry.devices:
        # Home Assistant 2026.9 made this a plain run of devices, and
        # asking it for `.values()` now draws a warning that promises
        # to become an error in 2027.9. Older releases call the same
        # thing a mapping, where walking it hands out bare ids — so
        # whichever one turns up, carry on from the device itself.
        if isinstance(entry, str):
            entry = registry.async_get(entry)
        if entry is None:
            continue
        if not any(domain == APP_DOMAIN for domain, _ in entry.identifiers):
            continue
        model = entry.model or ""
        if entry.manufacturer != APPLE and not model.startswith(APPLE_MODELS):
            continue
        found.append({
            # The name its owner gave it in Home Assistant wins over
            # the one the phone announced, because that is the name
            # they will be looking for.
            "id": entry.id,
            "name": entry.name_by_user or entry.name or model or "iPhone",
            "model": model,
        })
    found.sort(key=lambda one: one["name"].lower())
    return found


def _webhook_url(hass: HomeAssistant) -> str:
    """Where the asking address lives, as somebody would paste it."""
    from homeassistant.components import webhook

    entries = hass.config_entries.async_entries(DOMAIN)
    ident = entries[0].data.get("webhook_id") if entries else None
    if not ident:
        return ""
    try:
        return webhook.async_generate_url(hass, ident)
    except NoURLAvailableError:
        # An instance with no address of its own cannot say where its
        # own webhook is. That is a thing to leave blank, not a thing
        # to fail a page over.
        return ""


def _merged(hass: HomeAssistant, store: ShortcutStore) -> list[dict[str, Any]]:
    """Each phone, with whatever is remembered about it."""
    rows = []
    for phone in phones(hass):
        device = store.device(phone["id"])
        rows.append({
            **phone,
            "trusted": bool(device and device.trusted),
            "trusted_at": device.trusted_at if device else "",
            "how": device.how if device else "",
            "profile_at": device.profile_at if device else "",
            # What that phone last reported is on it, if it ever has.
            "shortcuts": list(device.shortcuts) if device else [],
            "reported_at": device.reported_at if device else "",
            # The ones it handed over that could not be kept, by name
            # and reason. The shortcut on the phone cannot say so
            # itself, so this is where anybody finds out.
            "refused": dict(device.refused) if device else {},
            "trouble": device.trouble if device else "",
            # When that phone last read each of its two addresses,
            # which is the only sign from here that the shortcut on
            # it is alive and talking to this server.
            "read_at": _read_at(hass, phone["id"]),
            # How many of its shortcuts this end knows the place of,
            # and whether a folder was ever learned from it. Shown
            # because they were not: an evening went into chasing a
            # list that was arriving and being stored correctly all
            # along, because the one view anybody could read did not
            # mention it. A thing worth knowing about should be
            # visible somewhere.
            "placed": len(device.places) if device else 0,
            "folder": bool(device and device.folder),
        })
    # The ones that are ready first: on a phone, that is the one the
    # panel should be defaulting to.
    rows.sort(key=lambda one: (not one["trusted"], one["name"].lower()))
    return rows


# How much of an instance's name is carried into a shortcut. It is a
# label in an editor, not something anyone searches on, and a name
# longer than this is a sentence somebody pasted.
SERVER_NAME_MAX = 60


def server_name(hass: HomeAssistant) -> str:
    """What this instance calls itself.

    The Shortcuts editor shows this until the app has been asked to
    describe the real server, so being wrong costs nothing — but
    "Home Assistant", in a house that took the trouble to name its
    instance, is a label nobody recognises. The name the instance
    answers to is the one the app was set up against.
    """
    name = " ".join(str(hass.config.location_name or "").split())
    name = "".join(one for one in name if one.isprintable())
    return name[:SERVER_NAME_MAX] or builder.HA_APP_NAME


def to_shortcut(definition: Definition, called: str = "") -> builder.Shortcut:
    """Turn a stored recipe into a shortcut to build."""
    return builder.Shortcut(
        name=definition.name,
        server_name=called or None,
        steps=[
            builder.Step(action=step.action, payload=step.payload,
                         label=step.label, kind=step.kind,
                         data=dict(step.data), origin=step.origin)
            for step in definition.steps
        ],
        questions=[
            builder.Question(
                name=q.name,
                prompt=q.prompt,
                input_type=q.type,
                default=q.default,
                origin=q.origin,
            )
            for q in definition.questions
        ],
        glyph=definition.glyph,
        colour=definition.colour,
    )


# What may not go into the name of a file this server hands over: the
# two characters that would end the header's own quoting, the three
# that make a path out of a name, and the shell of punctuation that
# some filesystem somewhere still refuses. Everything else printable
# stays as it is — a name in Devanagari is made of marks that are not
# letters by themselves, and an allowlist of letters eats it alive.
UNSAFE_IN_NAME = frozenset('"\\/;:*?<>|')


def _filename(name: str) -> str:
    """A safe name, rebuilt rather than passed through.

    A name chosen elsewhere has no business in a response header: only
    harmless characters survive. Spaces are among them — iOS names the
    shortcut it imports after the file, so turning them into dashes
    renamed every shortcut this server ever handed over, and left the
    phone reporting back a name this end had never heard of.

    What does not survive: quotes and backslashes, which would end the
    header's own quoting, and anything unprintable, which is how a
    newline gets into a response.
    """
    safe = "".join(
        "-" if c in UNSAFE_IN_NAME else c
        for c in name.strip() if c.isprintable()
    )
    safe = re.sub(r"\s+", " ", safe).strip(" -.")
    return safe[:60] or "shortcut"


def file_path(ident: str, name: str) -> str:
    """Where to point a phone for one shortcut's file.

    The address ends in the shortcut's own name and `.shortcut`,
    which is not decoration: iOS looks at the address before it
    fetches anything, and refuses an import whose URL does not end
    the way a shortcut's does.

    Plain ASCII, and nothing that would have to be percent-encoded:
    the signature is computed over the path as written and checked
    against the path as received, and a space that travels as `%20`
    is not the same string at both ends. What the file is actually
    called still travels in the header, where every character of it
    survives.
    """
    plain = "".join(
        c if c.isascii() and (c.isalnum() or c in "-_") else "-"
        for c in _filename(name)).strip("-") or "shortcut"
    return f"{URL_FILE}/{ident}/{plain}.shortcut"


def _disposition(name: str) -> str:
    """The header that names the file being handed over.

    Twice: once in plain ASCII for anything old, and once as the
    characters actually are. A name with an accent in it reads as
    written on every browser since 2012, and as its nearest ASCII
    on whatever does not know the longer form.
    """
    safe = f"{_filename(name)}.shortcut"
    plain = safe.encode("ascii", "replace").decode("ascii").replace("?", "-")
    return (f'attachment; filename="{plain}"; '
            f"filename*=UTF-8''{quote(safe, safe='')}")


class StatusView(HomeAssistantView):
    """What the panel needs to know before it shows anything."""

    url = URL_STATUS
    name = f"api:{DOMAIN}:status"

    async def get(self, request: web.Request) -> web.Response:
        _require_admin(request)
        store = _store(request)
        identity = _identity(request)

        try:
            signer = (await signing.signer_path()).name
            signer_error = None
        except signing.SigningError as error:
            signer = None
            signer_error = str(error)

        return self.json({
            "certificate_installed": store.certificate_installed,
            "identity_ready": identity.exists(),
            "signer": signer,
            "signer_error": signer_error,
            "profile_url": URL_PROFILE,
            "shortcuts": len(store.all()),
            "devices": _merged(request.app[KEY_HASS], store),
            # The address that asks a phone to run a shortcut. Shown
            # so that somebody writing an automation elsewhere can
            # copy it; it carries no account, so it is only as secret
            # as wherever they paste it.
            "webhook": _webhook_url(request.app[KEY_HASS]),
            # Where the panel should knock to find out whether this
            # phone trusts the root. Absent when this installation
            # predates the check and cannot mint its certificate.
            "check": {
                "host": CHECK_HOST,
                "port": CHECK_PORT,
                "path": CHECK_PATH,
            } if identity.can_check() else None,
        })

    async def post(self, request: web.Request) -> web.Response:
        """Record that the certificate is — or is no longer — trusted.

        iOS offers no way to ask the phone, so this is the user's word.
        It is reversible on purpose: a phone that was reset has lost
        the certificate, and saying so has to be possible.
        """
        _require_admin(request)
        try:
            body = _json_body(await request.json())
        except ValueError as error:
            return self.json({"error": str(error)}, status_code=400)

        installed = bool(body.get("certificate_installed"))
        await _store(request).set_certificate_installed(installed)
        return self.json({"certificate_installed": installed})


class DeviceListView(HomeAssistantView):
    """The phones the Home Assistant app has registered here."""

    url = URL_DEVICES
    name = f"api:{DOMAIN}:devices"

    async def get(self, request: web.Request) -> web.Response:
        _require_admin(request)
        return self.json({
            "devices": _merged(request.app[KEY_HASS], _store(request)),
        })


class DeviceItemView(HomeAssistantView):
    """One phone, and whether it trusts the signing root."""

    url = f"{URL_DEVICES}/{{ident}}"
    name = f"api:{DOMAIN}:device"

    async def put(self, request: web.Request, ident: str) -> web.Response:
        _require_admin(request)
        try:
            body = _json_body(await request.json())
        except ValueError as error:
            return self.json({"error": str(error)}, status_code=400)

        # Only a phone Home Assistant itself knows about. Anything
        # else would be a row nobody can see and nobody can clear.
        known = {one["id"]: one["name"] for one in phones(
            request.app[KEY_HASS])}
        if ident not in known:
            return self.json(
                {"error": "No such phone is registered here."},
                status_code=404)

        trusted = bool(body.get("trusted"))
        # The caller says how it knows; only the two answers this
        # integration recognises are kept.
        how = BY_CHECK if body.get("how") == BY_CHECK else BY_HAND
        try:
            device = await _store(request).set_device_trusted(
                ident, trusted, how, known[ident])
        except InvalidDefinition as error:
            return self.json({"error": str(error)}, status_code=400)
        # Everything but the phone's secret, which has no business in
        # a browser: the panel never needs it and a page that holds
        # it is one more place it can leak from.
        said = {k: v for k, v in device.to_dict().items() if k != "queue_key"}
        return self.json(said)


class ListView(HomeAssistantView):
    """The collection: list and create."""

    url = f"{URL_API}/definitions"
    name = f"api:{DOMAIN}:definitions"

    async def get(self, request: web.Request) -> web.Response:
        _require_admin(request)
        store = _store(request)
        return self.json(
            {"shortcuts": [d.to_dict(shown=True) for d in store.all()]})

    async def post(self, request: web.Request) -> web.Response:
        _require_admin(request)
        store = _store(request)
        if not store.certificate_installed:
            return self.json({"error": CERTIFICATE_REQUIRED}, status_code=409)
        try:
            body = _json_body(await request.json())
            definition = await store.add(Definition.from_dict(body))
        except (ValueError, InvalidDefinition) as error:
            return self.json({"error": str(error)}, status_code=400)
        return self.json(definition.to_dict(shown=True), status_code=201)


class ItemView(HomeAssistantView):
    """One shortcut: replace or remove."""

    url = f"{URL_API}/definitions/{{ident}}"
    name = f"api:{DOMAIN}:definition"

    async def put(self, request: web.Request, ident: str) -> web.Response:
        _require_admin(request)
        store = _store(request)
        if not store.certificate_installed:
            return self.json({"error": CERTIFICATE_REQUIRED}, status_code=409)
        try:
            body = _json_body(await request.json())
            definition = await store.replace(
                ident, Definition.from_dict(body))
        except (ValueError, InvalidDefinition) as error:
            return self.json({"error": str(error)}, status_code=400)
        return self.json(definition.to_dict(shown=True))

    async def delete(self, request: web.Request, ident: str) -> web.Response:
        _require_admin(request)
        if not await _store(request).remove(ident):
            return self.json({"error": "Unknown shortcut."}, status_code=404)
        # The shortcut already on the phone stays: iOS lets nobody
        # delete a shortcut remotely.
        return self.json({"removed": ident, "on_the_phone": "remove_by_hand"})


class FileView(HomeAssistantView):
    """The .shortcut file, built and signed on demand.

    Reached from the phone through a signed link. Home Assistant checks
    that signature itself, before this code runs.
    """

    url = f"{URL_FILE}/{{ident}}"
    # The same file under an address that ends in the shortcut's own
    # name. Nothing here reads that last part: it is there because
    # some of what opens a link looks at the address rather than at
    # the header that names the file — and because iOS refuses an
    # import whose URL it does not like the look of.
    extra_urls = [f"{URL_FILE}/{{ident}}/{{named}}"]
    name = f"api:{DOMAIN}:file"

    async def get(self, request: web.Request, ident: str,
                  named: str = "") -> web.Response:
        # A signature is the authorisation, and for the phone it has
        # to be: these links are minted for something that holds no
        # account, against Home Assistant's own read-only content
        # user, so demanding an administrator as well turned every
        # download into "401: Unauthorized" on a link this server had
        # just handed out.
        #
        # Without one, the old rule stands. An account is not a
        # reason to be given somebody else's shortcut, even if its
        # identifier were ever guessed.
        if not request.query.get(SIGNED):
            _require_admin(request)
        store = _store(request)
        definition = store.get(ident)
        if definition is None:
            return web.Response(status=404, text="Unknown shortcut")
        if not store.certificate_installed:
            return web.Response(status=409, text=CERTIFICATE_REQUIRED)

        try:
            signed = await signing.sign(
                to_shortcut(
                    definition, server_name(request.app[KEY_HASS]),
                ).to_bytes(),
                _identity(request))
        except signing.SigningError as error:
            _LOGGER.error("Could not sign %s: %s", definition.name, error)
            return web.Response(status=500, text=f"Signing failed: {error}")

        # Nothing is written down here. Handing the file over is not
        # the same as the phone having it: an update that fetched
        # thirty files and installed one would have emptied the queue
        # of twenty-nine shortcuts the phone never took. The phone
        # says when it has them, by reporting them back.

        return web.Response(
            body=signed,
            headers={
                "Content-Type": "application/octet-stream",
                "Content-Disposition": _disposition(definition.name),
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; sandbox",
                "Cache-Control": "no-store",
            },
        )


# How long after the button is pressed the phone may still collect
# its work. Long enough to put the phone down, find it again and tap
# the notification; short enough that a run tomorrow finds nothing.
ASKED_FOR_SECONDS = 600


def ask_for(hass: HomeAssistant, device_id: str) -> None:
    """Note that somebody asked for this phone to catch up."""
    hass.data.setdefault(DOMAIN, {}).setdefault("asked", {})[device_id] = (
        dt_util.utcnow())


def asked_for(hass: HomeAssistant, device_id: str) -> bool:
    """Whether that was recently enough to still mean it.

    Kept in memory rather than on disk on purpose: a restart should
    forget it. An update nobody is waiting for is an import sheet
    nobody taps.
    """
    when = hass.data.get(DOMAIN, {}).get("asked", {}).get(device_id)
    if when is None:
        return False
    return (dt_util.utcnow() - when).total_seconds() <= ASKED_FOR_SECONDS


# How long one offer holds the floor. The phone may start a run
# whenever the Shortcuts app comes to the front, which during an
# update is every few seconds, and each run asks what is waiting. One
# answer at a time, and silence to the rest, is the only thing
# standing between a person and six import sheets stacked on top of
# one another.
#
# Long enough that two runs starting together do not both get work,
# short enough to be invisible to a person. An add normally ends the
# wait early anyway — what was installed leaves the queue on the next
# report, and the floor is free at once — so this only ever bites
# when something did not land, and then it should bite briefly:
# somebody who taps again a few seconds later means it.
OFFER_HOLDS_FOR = 20


def _offered(hass: HomeAssistant, device_id: str) -> tuple[str, Any] | None:
    return hass.data.get(DOMAIN, {}).get("offered", {}).get(device_id)


def next_for(hass: HomeAssistant, device_id: str,
             queue: list[Definition]) -> Definition | None:
    """The one shortcut to offer this phone now, if any.

    Three rules, and between them they turn any number of overlapping
    runs into one orderly queue:

    1. While an offer is still warm, nobody gets anything. A second
       run that starts because the app came to the front again is told
       nothing and goes quietly away.
    2. What was offered and then installed is gone from the queue, so
       the next request moves on to the one after it — immediately,
       with no waiting at all.
    3. What was offered and is still waiting when the floor comes free
       was refused, missed, or interrupted. The queue moves on anyway
       and comes back to it on the next lap, which is better than one
       refusal holding up the other five.
    """
    if not queue:
        return None
    held = _offered(hass, device_id)
    order = [one.id for one in queue]
    after = 0
    if held is not None:
        name, when = held
        if name in order:
            if (dt_util.utcnow() - when).total_seconds() < OFFER_HOLDS_FOR:
                return None
            after = (order.index(name) + 1) % len(order)
    chosen = queue[after]
    hass.data.setdefault(DOMAIN, {}).setdefault("offered", {})[device_id] = (
        chosen.id, dt_util.utcnow())
    return chosen


def waiting_for(store: ShortcutStore) -> list[Definition]:
    """Everything edited here since a phone last took a copy.

    Everything but the shortcut doing the asking: see
    `is_report_copy`. Offering that one is how a run of twenty-six
    replacements ended with the twenty-seventh closing the Shortcuts
    app over itself, and how the same one came back round on the next
    run, and the one after that.
    """
    return [one for one in store.all()
            if one.awaiting_phone and not is_report_copy(one.name)]


PLAIN_LINES = {
    "Content-Type": "text/plain; charset=utf-8",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; sandbox",
    "Cache-Control": "no-store",
}


def _both_spellings(name: str) -> list[str]:
    """That name the two ways an accent can be written.

    The phone compares the text it is sent against the names in its
    own library, letter by letter, and it writes some accents as a
    letter followed by a mark where this end writes one character.
    The two look identical and never match. Measured rather than
    guessed: in one queue, every name carrying an accent was still
    sitting beside its numbered copy after several tidy-ups, and
    every name without one had been put right the first time.

    Nothing here can know which spelling a given phone holds, so both
    are sent. The one that matches does the work and the other finds
    nothing, which costs a walk through the library and no harm.
    """
    composed = unicodedata.normalize("NFC", name)
    decomposed = unicodedata.normalize("NFD", name)
    return [composed] if composed == decomposed else [composed, decomposed]


def _noted(hass: HomeAssistant, device_id: str, which: str) -> None:
    """Remember that a phone read one of its two addresses.

    Shown in the panel beside the phone. Not decoration: whether the
    shortcut on a phone is reaching this server at all has been the
    blind spot behind every evening spent guessing — a phone running
    an older copy, or refused, or never asking, all look alike from
    here, which is to say they look like a bug in whatever was
    changed last.
    """
    hass.data.setdefault(DOMAIN, {}).setdefault("read", {}).setdefault(
        device_id, {})[which] = dt_util.utcnow().isoformat()


def _read_at(hass: HomeAssistant, device_id: str) -> dict[str, str]:
    return dict(hass.data.get(DOMAIN, {}).get("read", {}).get(device_id, {}))


def _pairs_for(store: ShortcutStore, phone: Device) -> list[str]:
    """Each numbered copy, by place, beside the place and the name of
    the one it replaces.

    iOS names a copy after the name it could not use, so what a phone
    carries is "Evening" and "Evening 2": the old one holding the
    name every report describes, the new one numbered and ignored.

    Three fields, and two of them are numbers on purpose. A name
    worked out while a shortcut runs cannot be used to find anything
    over there — a comparison against one matches nothing, which was
    measured the hard way: a hundred and twenty lines, every one
    "not found", on a phone whose library held every one of them.
    What the Shortcuts app will do is act on the Nth item of a list
    it was handed. So this sends N, and the phone counts.

    The places come from the report the phone sent a moment earlier
    in the same run, which is why the report now goes first.
    """
    carried = set(phone.shortcuts)
    lines: list[str] = []
    for one in waiting_for(store):
        base = one.name.replace("\t", " ").replace("\n", " ")
        where = phone.places.get(base)
        if not where:
            continue
        for number in range(2, 6):
            numbered = f"{base} {number}"
            if numbered not in carried:
                continue
            place = phone.places.get(numbered)
            if place:
                lines.append(f"{place}\t{where}\t{base}")
    return lines


class FinishView(HomeAssistantView):
    """The names of the replacements that may be half done.

    Adding a shortcut ends the run that offered it, which leaves the
    job unfinished: the new copy is there under the name iOS gives a
    copy whose name is taken, the old one is still there under the
    real name, and the new one is not in the folder the old one was
    in. Nothing on the phone remembers which name that was.

    What this answers with is the queue — everything still waiting,
    which is where a half-swapped shortcut necessarily is, since the
    copy the phone keeps reporting is the old one. Answering with the
    last name offered was narrower and wrong: that lives in memory, a
    restart forgets it, and after one neither end knew there was a
    job to finish.
    """

    url = f"{URL_FINISH}/{{key}}"
    name = f"api:{DOMAIN}:finish"
    # The secret in the address is the whole of the authorisation,
    # and it has to be: see `ShortcutStore.queue_key`. What it buys
    # whoever holds it is the names of the shortcuts waiting for one
    # phone — names, and nothing else.
    requires_auth = False

    async def get(self, request: web.Request, key: str) -> web.Response:
        hass: HomeAssistant = request.app[KEY_HASS]
        store = _store(request)
        if not store.certificate_installed:
            return web.Response(status=409, text=CERTIFICATE_REQUIRED)

        # No ten-minute window here, and that was a real fault: the
        # queue is gated because an unattended run must not open
        # import cards at a sleeping phone, but tidying up shows
        # nothing and asks nothing. Gated, it could only ever run
        # inside the window — so a shortcut run by hand, or run after
        # the window closed while somebody was tapping Add, left the
        # phone with a numbered copy beside the original for ever,
        # and the queue never went down.
        phone = store.device_for_key(key)
        if phone is None:
            return web.Response(text="", headers=PLAIN_LINES)
        _noted(hass, phone.id, "finish")
        # One kind of line now: where the numbered copy sits, where
        # the one it replaces sits, and the name it should take.
        return web.Response(text="\n".join(_pairs_for(store, phone)),
                            headers=PLAIN_LINES)


class PendingView(HomeAssistantView):
    """What is waiting for this phone, as plain lines of text.

    Read by the shortcut on the phone when it is handed this address,
    which is the whole of how a button here becomes work there. One
    line: one shortcut's name, a tab, and a link to its file — and
    never more than one line, because adding a shortcut ends the run
    that was offering it.

    The links are minted here and live fifteen minutes, so the page is
    an answer to a question asked a moment ago rather than a key left
    lying about.
    """

    url = f"{URL_PENDING}/{{key}}"
    name = f"api:{DOMAIN}:pending"
    # As with the address above: the secret is the authorisation, and
    # the file links handed out here are signed and live fifteen
    # minutes.
    requires_auth = False

    async def get(self, request: web.Request, key: str) -> web.Response:
        hass: HomeAssistant = request.app[KEY_HASS]
        store = _store(request)
        if not store.certificate_installed:
            return web.Response(status=409, text=CERTIFICATE_REQUIRED)

        # The shortcut asks this every time it runs, including at
        # three in the morning with nobody there. It is answered with
        # nothing unless somebody pressed the button a moment ago —
        # which is what keeps an unattended run from opening thirteen
        # import sheets at a sleeping phone.
        phone = store.device_for_key(key)
        if phone is None or not asked_for(hass, phone.id):
            return web.Response(text="", headers=PLAIN_LINES)

        # Absolute, because the phone has nothing to resolve a path
        # against: a line reading "/api/ios_shortcuts/file/..." is a
        # line Open URL quietly does nothing with, which is exactly
        # how this looked when it was wrong.
        try:
            base = get_url(hass).rstrip("/")
        except NoURLAvailableError:
            _LOGGER.error("This instance has no address to hand out")
            return web.Response(
                status=503, text="This instance has no address of its own.")

        lines = []
        # One at a time, chosen here rather than there. The phone has
        # no way of knowing what another run of itself is doing.
        _noted(hass, phone.id, "pending")
        chosen = next_for(hass, phone.id, waiting_for(store))
        for one in ([chosen] if chosen is not None else []):
            try:
                # Signed against Home Assistant's own content user
                # rather than whoever asked: this request carries no
                # account at all, and the link is wanted for the next
                # quarter of an hour by a phone, not by a person.
                link = async_sign_path(
                    hass, file_path(one.id, one.name),
                    timedelta(seconds=LINK_LIFETIME),
                    use_content_user=True)
            except (ValueError, KeyError) as error:
                _LOGGER.error("Could not sign a shortcut link: %s", error)
                return web.Response(
                    status=500,
                    text="Home Assistant would not sign the links.")
            # The name, a tab, the address. The name is read again
            # now: the phone has to find the copy already there and
            # step it aside, so that what arrives is called what it
            # should be called rather than that name and a two.
            #
            # A tab or a newline in a name would make two halves out
            # of one, or two lines. Neither survives the filename
            # rules, but the line is written here, not there.
            # Decomposed, because that is how the phone holds the
            # name it has to find and rename out of the way. What
            # lands afterwards is named from the file instead, which
            # is composed — and that is the spelling every later
            # comparison here is made in.
            clean = one.name.replace("\t", " ").replace("\n", " ")
            lines.append(
                f"{unicodedata.normalize('NFD', clean)}\t{base}{link}")

        return web.Response(
            text="\n".join(lines),
            headers={
                "Content-Type": "text/plain; charset=utf-8",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; sandbox",
                "Cache-Control": "no-store",
            },
        )


def _mine(hass: HomeAssistant, key: str) -> tuple[str, str, str]:
    """The addresses the shortcut reads, and the files it may open.

    Baked into it when it is built: what is waiting, what is still to
    be finished, and the beginning of every file address it is
    allowed to follow. Anything else handed to that shortcut — by a
    web page opening `shortcuts://run-shortcut` with an input of its
    own, say — fails the comparison and nothing happens.

    The two addresses carry the phone's own secret rather than a
    signature, and they have to: Home Assistant's signing secret is
    made in memory at startup and never written down, so every
    restart would lock the phone out of a shortcut it had been
    carrying happily for weeks.

    An instance with no address of its own leaves all three empty,
    and the shortcut falls back to acting on anything it is handed,
    which is what it did before this and no worse.
    """
    try:
        base = get_url(hass).rstrip("/")
    except NoURLAvailableError:
        return ("", "", "")
    return (f"{base}{URL_PENDING}/{key}",
            f"{base}{URL_FILE}/",
            f"{base}{URL_FINISH}/{key}")


def _spoken(request: web.Request, hass: HomeAssistant) -> str:
    """Which language to write the shortcut's instructions in.

    The person downloading it reads Home Assistant in their own
    language, which is not always the server's — a house set up in
    English, read in French. The panel says which when it asks for
    the link, and the signature covers that, so it cannot be a
    stranger's choice. Without one, the server's.
    """
    asked = request.query.get("lang", "")
    if LANGUAGE_PATTERN.match(asked):
        return asked
    return hass.config.language or ""


class InventoryView(HomeAssistantView):
    """The shortcut that reports what is already on a phone.

    Not a stored recipe: it is built from scratch for one phone, whose
    identifier it carries, so that what comes back can be filed
    against the right one.
    """

    url = URL_INVENTORY
    name = f"api:{DOMAIN}:inventory"

    async def get(self, request: web.Request) -> web.Response:
        _require_admin(request)
        hass: HomeAssistant = request.app[KEY_HASS]
        store = _store(request)
        if not store.certificate_installed:
            return web.Response(status=409, text=CERTIFICATE_REQUIRED)

        device_id = request.query.get("device", "")
        known = {one["id"]: one["name"] for one in phones(hass)}
        if not DEVICE_PATTERN.match(device_id) or device_id not in known:
            return web.Response(
                status=404, text="No such phone is registered here.")

        pending, files, finish = _mine(hass, await store.queue_key(
            device_id, known.get(device_id, "")))
        body = builder.plist_bytes(builder.shortcut_plist(
            # Before anything else, the job the last run was cut off
            # in the middle of: the copy that arrived as "… 2" takes
            # the old one's name and folder, and the old one goes.
            # First, because the report below should describe a phone
            # that has been tidied rather than one caught mid-swap.
            builder.inventory(EVENT_INVENTORY, EVENT_IMPORT, device_id,
                              server_name(hass), _spoken(request, hass),
                              scheduled=True)
            # The tidy comes after the report now, and must: it works
            # from places in the library, and the places it is given
            # are the ones the report it has just sent described.
            + builder.finish_previous(
                finish, EVENT_TIDY, device_id, server_name(hass),
                folder=(store.device(device_id).folder
                        if store.device(device_id) else None))
            +
            # Reporting comes next, and it has to, because of what
            # the Shortcuts app does at the other end: tapping Add
            # opens the shortcut it has just added, and that ends the
            # run. One add per run is all anybody gets — three ways
            # in were tried on a phone and all three end the same way.
            #
            # So the run cannot report what it installed. It reports
            # what it is carrying, at the start, and that is what
            # moves the queue on: the copy added a moment ago now
            # matches the recipe here and drops out of the queue, and
            # the one whose add was refused does not and stays. Then
            # it offers the next one and is cut off, and the phone is
            # sent a fresh notification so the next tap is to hand.
            # One shortcut on the phone, not two: handed a link it
            # also brings everything else up to date, and handed
            # nothing — which is what its nightly automation hands
            # it — it just reports.
            builder.catchup(_spoken(request, hass), pending, files),
            # The automation travels inside the file now. A phone on
            # iOS 27 reads it and schedules itself; an older one
            # ignores the key and still has the instructions written
            # at the top of the shortcut.
            triggers=builder.nightly_trigger(
                where=hass.config.time_zone or ""),
            # It is handed an address and nothing else. Saying so is
            # what keeps its first card from offering to receive
            # photos, contacts and fourteen other things.
            takes=builder.TEXT_ONLY))
        try:
            signed = await signing.sign(body, _identity(request))
        except signing.SigningError as error:
            _LOGGER.error("Could not sign the inventory shortcut: %s", error)
            return web.Response(status=500, text=f"Signing failed: {error}")

        return web.Response(
            body=signed,
            headers={
                "Content-Type": "application/octet-stream",
                "Content-Disposition": _disposition(REPORT_NAME),
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; sandbox",
                "Cache-Control": "no-store",
            },
        )


# What the nudge says on the phone. Short, because a notification is
# read on a lock screen, and in the language the server was set to —
# this one is written by Home Assistant rather than by the panel, so
# the panel's language is not the one to use.
NUDGE = {
    "en": ("iOS Shortcuts", "Tap to send back what is on this phone."),
    "fr": ("Raccourcis iOS", "Touchez pour renvoyer ce qu'il y a sur ce téléphone."),
    "de": ("iOS-Kurzbefehle", "Tippen, um zu melden, was auf diesem Telefon ist."),
    "es": ("Atajos de iOS", "Toca para enviar lo que hay en este teléfono."),
    "it": ("Comandi rapidi iOS", "Tocca per rimandare cosa c'è su questo telefono."),
    "nl": ("iOS-opdrachten", "Tik om terug te sturen wat op deze telefoon staat."),
    "pt": ("Atalhos do iOS", "Toque para enviar o que há neste telefone."),
    "pl": ("Skróty iOS", "Dotknij, aby odesłać to, co jest na tym telefonie."),
    "cs": ("Zkratky iOS", "Klepnutím pošlete zpět, co je v tomto telefonu."),
    "sk": ("Skratky iOS", "Klepnutím pošlete späť, čo je v tomto telefóne."),
    "da": ("iOS-genveje", "Tryk for at sende tilbage, hvad der er på denne telefon."),
    "nb": ("iOS-snarveier", "Trykk for å sende tilbake hva som er på denne telefonen."),
    "sv": ("iOS-genvägar", "Tryck för att skicka tillbaka vad som finns på telefonen."),
    "ru": ("Команды iOS", "Нажмите, чтобы отправить, что есть на этом телефоне."),
    "zh-Hans": ("iOS 快捷指令", "轻点即可把这台手机上的内容发回来。"),
}


def _notifier(hass: HomeAssistant, device_id: str) -> str | None:
    """Which notify action reaches that phone, if any.

    The companion app registers one per phone, named after the name
    the phone gave at registration. That name is not always the one
    the device registry shows — somebody may have renamed it since —
    so the registration is what gets asked.
    """
    from homeassistant.helpers import device_registry
    from homeassistant.util import slugify

    registry = device_registry.async_get(hass)
    device = registry.async_get(device_id)
    if device is None:
        return None

    if hasattr(device, "config_entry_id"):
        held = [device.config_entry_id] if device.config_entry_id else []
    else:  # Home Assistant before 2026.8
        held = list(device.config_entries)

    names: list[str] = []
    for entry_id in held:
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != APP_DOMAIN:
            continue
        for key in ("device_name", "name"):
            called = entry.data.get(key)
            if called:
                names.append(str(called))
    # Last resort, for a registration that named itself nothing: the
    # name the registry shows. It is usually the same string.
    names.extend(
        one for one in (device.name_by_user, device.name) if one)

    for called in names:
        # Home Assistant slugs the name, then slugs the service built
        # from it. Doing the same twice here is what matches.
        service = slugify(f"{APP_DOMAIN}_{slugify(called)}")
        if hass.services.has_service("notify", service):
            return service
    return None


class Unreachable(Exception):
    """No notification can be delivered to that phone."""


async def nudge(hass: HomeAssistant, device_id: str,
                shortcut: str = REPORT_NAME) -> None:
    """Put the tap-to-report notification on one phone.

    Home Assistant cannot run anything on an iPhone, and nothing it
    sends can. What it can do is put a notification there whose tap
    opens the Shortcuts app on that one shortcut — one tap, on the
    phone, by whoever is holding it. That is as close to a refresh
    button as iOS allows anybody, and it is close enough to be worth
    a button and an automation.
    """
    service = _notifier(hass, device_id)
    if service is None:
        raise Unreachable(
            "Home Assistant has no way to notify that phone. Sign in to "
            "the companion app on it and allow notifications.")

    spoken = hass.config.language or "en"
    title, message = (
        NUDGE.get(spoken)
        or NUDGE.get(spoken.split("-")[0])
        or NUDGE["en"])
    await hass.services.async_call("notify", service, {
        "title": title,
        "message": message,
        "data": {
            # Apple's own scheme for running a shortcut by name. The
            # app hands a link it cannot open itself to iOS, which is
            # exactly what is wanted here.
            "url": f"shortcuts://run-shortcut?name={quote(shortcut)}",
            "push": {"interruption-level": "passive"},
        },
    }, blocking=True)


OFFER = {
    "en": ("iOS Shortcuts",
           "Tap to update this phone's shortcuts. You confirm each one."),
    "fr": ("Raccourcis iOS",
           "Touchez pour mettre à jour les raccourcis. Vous validez chacun."),
    "de": ("iOS-Kurzbefehle",
           "Tippen zum Aktualisieren. Jeden bestätigen Sie selbst."),
    "es": ("Atajos de iOS",
           "Toca para actualizar los atajos. Confirmas cada uno."),
    "it": ("Comandi rapidi iOS",
           "Tocca per aggiornare i comandi rapidi. Confermi ognuno."),
    "nl": ("iOS-opdrachten",
           "Tik om bij te werken. Elke opdracht bevestig je zelf."),
    "pt": ("Atalhos do iOS",
           "Toque para atualizar os atalhos. Confirma cada um."),
    "pl": ("Skróty iOS",
           "Dotknij, aby zaktualizować skróty. Każdy potwierdzasz sam."),
    "cs": ("Zkratky iOS",
           "Klepnutím aktualizujete zkratky. Každou potvrdíte sami."),
    "sk": ("Skratky iOS",
           "Klepnutím aktualizujete skratky. Každú potvrdíte sami."),
    "da": ("iOS-genveje",
           "Tryk for at opdatere genvejene. Du bekræfter hver enkelt."),
    "nb": ("iOS-snarveier",
           "Trykk for å oppdatere snarveiene. Du bekrefter hver enkelt."),
    "sv": ("iOS-genvägar",
           "Tryck för att uppdatera genvägarna. Du bekräftar varje."),
    "ru": ("Команды iOS",
           "Нажмите, чтобы обновить команды. Каждую подтверждаете вы."),
    "zh-Hans": ("iOS 快捷指令", "点按以更新快捷指令。每一个都由你确认。"),
}


async def offer(hass: HomeAssistant, device_id: str) -> None:
    """Ask one phone to run its shortcut, and to catch up while it does.

    The phone already carries the one shortcut this integration
    installs, and that shortcut already knows where to ask what has
    changed — the address was written into it when it was built. All
    this sends is the word that tells it to ask.

    Which is also why the word is safe to send: anybody who can make
    that shortcut run can at most make it read this server's own list
    of what is waiting, which is a thing its owner was going to be
    offered anyway.
    """
    service = _notifier(hass, device_id)
    if service is None:
        raise Unreachable(
            "Home Assistant has no way to notify that phone. Sign in to "
            "the companion app on it and allow notifications.")

    # Said here rather than carried in the notification: the phone
    # asks this end what to do, and this end has just been told.
    ask_for(hass, device_id)

    spoken = hass.config.language or "en"
    title, message = (
        OFFER.get(spoken)
        or OFFER.get(spoken.split("-")[0])
        or OFFER["en"])
    await hass.services.async_call("notify", service, {
        "title": title,
        "message": message,
        "data": {
            # Apple's own scheme for running a shortcut by name, with
            # what it should work on. Everything the phone needs is in
            # this one short address; the list itself is fetched by
            # the shortcut, because a push notification carries about
            # four kilobytes and thirteen signed links are more.
            "url": f"shortcuts://run-shortcut?name={quote(REPORT_NAME)}",
            # Louder than the reporting nudge: this one answers a
            # button somebody just pressed, and it expires.
            "push": {"interruption-level": "active"},
            # One of these per shortcut installed, so they replace
            # one another rather than filling the lock screen with
            # thirty identical offers.
            "tag": f"{DOMAIN}_update",
        },
    }, blocking=True)


class RefreshView(HomeAssistantView):
    """The panel's button behind the notification above."""

    url = URL_REFRESH
    name = f"api:{DOMAIN}:refresh"

    async def post(self, request: web.Request) -> web.Response:
        _require_admin(request)
        hass: HomeAssistant = request.app[KEY_HASS]
        body = _json_body(await request.json())
        device_id = str(body.get("device", ""))
        known = {one["id"] for one in phones(hass)}
        if not DEVICE_PATTERN.match(device_id) or device_id not in known:
            return self.json(
                {"error": "No such phone is registered here."},
                status_code=404)

        try:
            await nudge(hass, device_id)
        except Unreachable as missing:
            return self.json({"error": str(missing)}, status_code=409)
        return self.json({"sent": True})


class ProfileView(HomeAssistantView):
    """The configuration profile carrying the root certificate.

    This one stays reachable while everything else is locked: it is
    how the lock gets opened. It carries a certificate, which is
    public by nature — never the private key.
    """

    url = URL_PROFILE
    name = f"api:{DOMAIN}:profile"

    async def get(self, request: web.Request) -> web.Response:
        _require_admin(request)
        hass: HomeAssistant = request.app[KEY_HASS]
        identity = _identity(request)
        if not identity.exists():
            return web.Response(
                status=503, text="The signing identity is not ready yet.")

        body = await hass.async_add_executor_job(
            profile.build, identity.root, hass.config.location_name or "")

        return web.Response(
            body=body,
            headers={
                # The type is what makes iOS offer to install it
                # instead of showing the XML.
                "Content-Type": "application/x-apple-aspen-config",
                "Content-Disposition":
                    'attachment; filename="home-assistant-shortcuts'
                    '.mobileconfig"',
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; sandbox",
                "Cache-Control": "no-store",
            },
        )


class InstallView(HomeAssistantView):
    """The page Safari lands on, which fetches the profile itself.

    It exists because of one Apple rule: iOS installs a configuration
    profile from Safari and nowhere else — not from an app's web view,
    not from an in-app browser. The panel runs inside the app, so it
    sends the phone out here rather than fetching anything itself, and
    this page starts the download, says what the two remaining taps
    are, and offers the way back.

    The profile link is minted here, now, against the token this
    request arrived with: the page is reached from a signed link, and
    hands on another one rather than exposing anything unsigned.
    """

    url = URL_INSTALL
    name = f"api:{DOMAIN}:install"

    async def get(self, request: web.Request) -> web.Response:
        _require_admin(request)
        hass: HomeAssistant = request.app[KEY_HASS]
        if not _identity(request).exists():
            return web.Response(
                status=503, text="The signing identity is not ready yet.")

        # Which phone this is, when the panel said so when asking for
        # the link. It is only a note of what was handed over; trust
        # is established elsewhere, by the check.
        device_id = request.query.get("device", "")
        if DEVICE_PATTERN.match(device_id):
            named = {one["id"]: one["name"] for one in phones(hass)}
            if device_id in named:
                await _store(request).mark_profile_sent(
                    device_id, named[device_id])

        try:
            profile_url = async_sign_path(
                hass, URL_PROFILE,
                timedelta(seconds=PROFILE_LINK_LIFETIME),
                refresh_token_id=_refresh_token_id(request))
        except ValueError as error:
            _LOGGER.error("Could not sign the profile link: %s", error)
            return web.Response(
                status=500, text="Home Assistant would not sign the link.")

        body = await hass.async_add_executor_job(
            page.build, profile_url, hass.config.language)

        return web.Response(
            body=body,
            headers={
                "Content-Type": "text/html; charset=utf-8",
                "X-Content-Type-Options": "nosniff",
                # The page loads nothing and posts nowhere: its own
                # inline stylesheet is the only thing it needs.
                "Content-Security-Policy":
                    "default-src 'none'; style-src 'unsafe-inline'; "
                    "base-uri 'none'; form-action 'none'; "
                    # Nothing frames a page carrying a signed link.
                    "frame-ancestors 'none'",
                # A signed link has no business travelling in a header
                # to whatever the user opens next.
                "Referrer-Policy": "no-referrer",
                "Cache-Control": "no-store",
            },
        )


class PreviewView(HomeAssistantView):
    """The plist in the clear, to see what reaches the phone."""

    url = f"{URL_API}/preview/{{ident}}"
    name = f"api:{DOMAIN}:preview"

    async def get(self, request: web.Request, ident: str) -> web.Response:
        _require_admin(request)
        definition = _store(request).get(ident)
        if definition is None:
            return self.json({"error": "Unknown shortcut."}, status_code=404)
        shortcut = to_shortcut(definition, server_name(request.app[KEY_HASS]))
        return self.json({
            "name": definition.name,
            "actions": [
                a["WFWorkflowActionIdentifier"] for a in shortcut.actions()
            ],
            "plist": shortcut.to_bytes().decode("utf-8"),
        })


def register(hass: HomeAssistant) -> None:
    for view in (StatusView(), DeviceListView(), DeviceItemView(),
                 ListView(), ItemView(), FileView(), ProfileView(),
                 InstallView(), PreviewView(), InventoryView(),
                 PendingView(), FinishView(),
                 RefreshView()):
        hass.http.register_view(view)
