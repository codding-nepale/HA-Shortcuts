"""Entry point for the iOS Shortcuts integration.

It keeps the recipes, serves the panel, builds and signs the files on
demand, and hands out the short-lived signed link the phone follows to
fetch them.

The signing identity is created once, here, the first time the
integration is set up. It never leaves this server: only the
certificate does, and a certificate is public by nature.
"""

from __future__ import annotations

import base64
import logging
import plistlib
import unicodedata
import re
from binascii import Error as BinasciiError
from dataclasses import asdict
from datetime import timedelta
from pathlib import Path
from typing import Any

try:
    # Home Assistant swapped voluptuous for probatio along the way.
    # The two agree on the handful of names used here, so supporting
    # both costs one import and spares anyone on an older release.
    import probatio as validation
except ImportError:  # pragma: no cover - depends on the running version
    import voluptuous as validation

from homeassistant.components import panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.components.http.auth import async_sign_path
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import (
    Event, HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.network import NoURLAvailableError, get_url
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_integration

from . import api, identity as identity_module, prover, reader
from .const import (
    DOMAIN, EVENT_IMPORT, EVENT_INVENTORY, IDENTITY_DIR, LINK_LIFETIME,
    PANEL, PANEL_DIR, REPORT_NAME, is_report_copy,
    URL_INSTALL, URL_INVENTORY,
    URL_PENDING,
)
from .store import Definition, InvalidDefinition, ShortcutStore

_LOGGER = logging.getLogger(__name__)

STATIC_PATH = f"/{DOMAIN}_static"

# What this integration puts in the entity registry: a button
# per phone, so that updating one is a thing a dashboard can do.
PLATFORMS = [Platform.BUTTON]

# Where the webhook identifier is kept once minted.
CONF_WEBHOOK_ID = "webhook_id"

SERVICE_LINK = "link"
LINK_SCHEMA = validation.Schema({
    validation.Required("shortcut"): str,
})

SERVICE_CERTIFICATE_LINK = "certificate_link"
CERTIFICATE_LINK_SCHEMA = validation.Schema({
    # Which phone is asking, when the panel knows. It only decides
    # whose record gets the note that the profile went out.
    validation.Optional("device"): str,
})

SERVICE_INVENTORY_LINK = "inventory_link"
SERVICE_SEND_UPDATE = "send_update"
SEND_UPDATE_SCHEMA = validation.Schema({
    # Which phone to put it on.
    validation.Required("device"): str,
    validation.Optional("language"): str,
})
REPLACE_LINK_SCHEMA = validation.Schema({
    # Which language to write the note inside it in.
    validation.Optional("language"): str,
})
INVENTORY_LINK_SCHEMA = validation.Schema({
    # Which phone is to report. Its identifier is baked into the
    # shortcut, so what comes back can be filed against it.
    validation.Required("device"): str,
    # Which language to write the instructions inside it in. The
    # panel sends the one it is being read in, which is the person's
    # own rather than the server's; left out, the server's is used.
    validation.Optional("language"): str,
})

SERVICE_REFRESH = "refresh"
REFRESH_SCHEMA = validation.Schema({
    # Which phone to ask for a fresh report.
    validation.Required("device"): str,
})

DEVICE_PATTERN = re.compile(r"^[a-f0-9]{1,32}$")

# A language tag, as the frontend writes them: "fr", "pt-BR",
# "zh-Hans". Nothing else goes into a link.
LANGUAGE_PATTERN = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?$")

# And how many recipes a phone may fill this list with on its own.
# The same number as the names one may report: a phone past it was
# never going to have its list read by a person anyway.
MAX_FROM_PHONE = 200

# Names reported in one go, and how long one may be. The shortcut
# sends what Apple's own action gave it; this end still decides what
# it is willing to keep.
MAX_REPORTED_NAMES = 200
MAX_REPORTED_BYTES = 40000

# And for a whole shortcut coming back. A long one runs to tens of
# kilobytes before base64 pads it by a third; half a megabyte is far
# past anything the panel can edit, and still small enough that a
# phone cannot fill the disk with one event.
MAX_SOURCE_BYTES = 512000
MAX_NAME_BYTES = 1000
MAX_NAME = 100

# Where the companion app files the account a phone was registered
# under, and the name of that field in the entry it keeps.
MOBILE_APP = "mobile_app"
REGISTERED_BY = "user_id"


def _bare(step: dict[str, Any]) -> dict[str, Any]:
    """One step, without the bookkeeping that cannot survive a trip.

    `origin` is the identifier an action had in the file it came
    from. A step written here has none until it is built, and the
    copy read back off a phone always has one — so comparing it
    compared the label rather than the thing, and a shortcut
    installed a minute ago read as different from the recipe that
    made it. For ever: never counted as installed, never off the
    queue, "the phone is behind" however many times anybody tapped.
    """
    return {key: value for key, value in step.items() if key != "origin"}


def _asked(question: dict[str, Any]) -> dict[str, Any]:
    """One question, without the two fields a round trip invents.

    The name is this end's own handle for the answer; the file holds
    no name, so reading one back makes a name out of the prompt. Two
    questions that ask the same thing in the same way are the same
    question whatever either end calls it.
    """
    return {key: value for key, value in question.items()
            if key not in ("origin", "name")}


def _settled(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The same actions, with every identifier made positional.

    Two recipes that build the same shortcut use different
    identifiers for everything: each action's own, the one that ties
    a block's three parts together, and the one an attachment names
    to say which action's answer it wants. All three are made fresh
    at build time, so comparing them compares nothing.

    Each is replaced by where it first appears. What is left is the
    shape: the actions, in order, with their settings, and which
    earlier action each attachment reaches back to.
    """
    seen: dict[str, str] = {}

    def placed(value: str) -> str:
        if value not in seen:
            seen[value] = f"#{len(seen)}"
        return seen[value]

    # Every action's own identifier first, so that an attachment
    # naming one is written as the place that action holds.
    for action in actions:
        own = action.get("WFWorkflowActionParameters", {}).get("UUID")
        if isinstance(own, str):
            placed(own)

    def walk(value: Any, key: str = "") -> Any:
        if isinstance(value, dict):
            return {k: walk(v, k) for k, v in value.items() if k != "UUID"}
        if isinstance(value, list):
            return [walk(one) for one in value]
        if isinstance(value, str) and key in (
                "GroupingIdentifier", "OutputUUID"):
            return placed(value)
        return value

    return [walk(one) for one in actions]


def _builds_the_same(here: Definition, there: Definition) -> bool:
    """Would installing one produce the shortcut the other already is?

    Asked of what they build, not of how they are written. The same
    shortcut can be held here as blocks this end understands and come
    back off a phone as the actions those blocks are made of — the
    reader keeps a conditional as it found it rather than taking it
    apart — and a comparison of the writing says they differ, for
    ever. So: build both, make the identifiers positional, and look.
    """
    try:
        mine = _settled(api.to_shortcut(here).actions())
        theirs = _settled(api.to_shortcut(there).actions())
    except Exception:                                    # noqa: BLE001
        # A recipe that cannot be built is one this cannot judge;
        # falling back to the written form is no worse than before.
        return ([_bare(asdict(one)) for one in here.steps]
                == [_bare(asdict(one)) for one in there.steps])
    return mine == theirs


def _same(here: Definition, there: Definition) -> bool:
    """Do these two recipes do the same thing?

    Names, dates and identifiers aside: what matters is whether
    installing one would produce the shortcut the other already is.
    """
    if ([_bare(asdict(one)) for one in here.steps]
            == [_bare(asdict(one)) for one in there.steps]
            and [_asked(asdict(one)) for one in here.questions]
            == [_asked(asdict(one)) for one in there.questions]):
        return True
    return _builds_the_same(here, there)


def _folder_in(source: bytes) -> dict[str, Any]:
    """The folder named by a Move Shortcut action, if the file has one.

    Read straight out of the file rather than out of what the reader
    made of it: this is Apple's own value, and the point is to write
    it back exactly as it came.
    """
    try:
        whole = plistlib.loads(source)
    except Exception:                                    # noqa: BLE001
        return {}
    for action in (whole.get("WFWorkflowActions") or []):
        if not isinstance(action, dict):
            continue
        if "MoveShortcutToFolderAction" not in str(
                action.get("WFWorkflowActionIdentifier", "")):
            continue
        found = (action.get("WFWorkflowActionParameters") or {}).get("folder")
        if isinstance(found, dict) and found.get("identifier"):
            return dict(found)
    return {}


def _copy_of_one_here(name: str, held: list[Definition]) -> bool:
    """Is that iOS's copy of a shortcut this already knows?

    A name already in the library comes back as that name, a space
    and a number. During a replacement both copies are on the phone
    for a moment — the old one still under the real name, the new one
    numbered — and a report that catches that moment used to write
    the numbered one down as a shortcut of its own, which is how
    "Report my shortcuts 2" came to exist here.

    It is not a shortcut anybody wrote. The next run gives it the
    real name and deletes the old one; until then it is ignored.
    """
    head, _, tail = name.rpartition(" ")
    if not head or not tail.isdigit():
        return False
    return any(one.name.casefold() == head.casefold() for one in held)


def _edited_since(definition: Definition) -> bool:
    """Has this recipe been changed here and not yet handed over?

    The question is not whether the edit is recent. It is whether the
    phone has ever been given this version — because a phone reports
    every half hour whatever it is carrying, and an edit measured
    against the last report survives exactly one report before the
    copy nobody installed overwrites it. Measured against the last
    time the file went out, an edit waits as long as it takes.

    Both dates are written by this server in the same format, so
    comparing the strings compares the moments. A recipe with no
    date at all counts as not edited: the phone's copy is then the
    only version anybody has.
    """
    return bool(getattr(definition, "awaiting_phone", False))


async def _administrator(hass: HomeAssistant, user_id: str | None) -> bool:
    """Does that account administer this house?

    None is Home Assistant itself — a time trigger, a script, a
    restart — acting on nobody's behalf but the server's. That is the
    context a scheduled automation runs in, and refusing it would
    make the schedule this integration recommends impossible.

    Everything the panel writes is behind an administrator. Anything
    arriving another way is held to the same bar, so that a second
    account in the house cannot put a recipe in front of the first
    one and have it installed in good faith.
    """
    if user_id is None:
        return True
    user = await hass.auth.async_get_user(user_id)
    return user is not None and user.is_admin


def _owner(hass: HomeAssistant, device_id: str) -> str | None:
    """Which account the companion app registered that phone under.

    The same value the app stamps on every event it relays, so it is
    what a report can be measured against. None when the phone is
    unknown, or was registered too long ago to have recorded one — in
    which case there is nothing to measure against and the caller
    should say so rather than guess.
    """
    from homeassistant.helpers import device_registry

    device = device_registry.async_get(hass).async_get(device_id)
    if device is None:
        return None
    # Home Assistant 2026.8 settled every device on a single config
    # entry; reading the old plural warns its way towards 2027.10.
    # Releases before that have only the plural, so ask for both.
    if hasattr(device, "config_entry_id"):
        held = [device.config_entry_id] if device.config_entry_id else []
    else:
        held = list(device.config_entries)
    for entry_id in held:
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is not None and entry.domain == MOBILE_APP:
            registered = entry.data.get(REGISTERED_BY)
            if registered:
                return str(registered)
    return None


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Declare the actions, even with no entry loaded.

    An action declared here stays visible in the editor. Declared when
    the entry loads, it would vanish whenever the integration fails to
    load, and the automations using it would look like the ones at
    fault.
    """

    async def _signed(path: str, call: ServiceCall) -> str:
        """An absolute, signed, short-lived URL for that path."""
        refresh_token_id = None
        if call.context.user_id:
            # Called from an automation there is no request to borrow a
            # token from, so one of the caller's own is used instead.
            # If that token is ever revoked the link dies with it,
            # which is the right way round.
            user = await hass.auth.async_get_user(call.context.user_id)
            if user is not None and user.refresh_tokens:
                refresh_token_id = sorted(user.refresh_tokens)[0]

        try:
            signed = async_sign_path(
                hass, path, timedelta(seconds=LINK_LIFETIME),
                refresh_token_id=refresh_token_id)
        except ValueError as error:
            raise ServiceValidationError(
                "Home Assistant would not sign the link: " + str(error)
            ) from error

        try:
            # The external address first. A phone is not reliably on
            # the house network — and when it is, the external address
            # still works, while the internal one fails the moment the
            # user steps outside.
            return get_url(hass, prefer_external=True) + signed
        except NoURLAvailableError as error:
            raise ServiceValidationError(
                "This server has no URL the phone could reach. Set one in "
                "Settings > System > Network."
            ) from error

    async def link(call: ServiceCall) -> ServiceResponse:
        """Return a download link, good for a few minutes."""
        store: ShortcutStore | None = hass.data.get(DOMAIN, {}).get("store")
        if store is None:
            raise ServiceValidationError(
                "The iOS Shortcuts integration is not loaded.")
        if not store.certificate_installed:
            raise ServiceValidationError(
                "Install and trust the signing certificate on the iPhone "
                "first — iOS refuses shortcuts it cannot check."
            )

        wanted = call.data["shortcut"]
        found = store.get(wanted) or next(
            (d for d in store.all() if d.name == wanted), None)
        if found is None:
            raise ServiceValidationError(f"No shortcut named '{wanted}'.")

        return {
            "name": found.name,
            # The address ends in the name and ".shortcut":
            # iOS judges an import by its URL before fetching.
            "link": await _signed(
                api.file_path(found.id, found.name), call),
            "valid_seconds": LINK_LIFETIME,
        }

    async def certificate_link(call: ServiceCall) -> ServiceResponse:
        """Return the link that installs the certificate.

        It points at a page rather than straight at the profile,
        because the profile has to be fetched by Safari itself: iOS
        installs one from there and nowhere else. The page starts the
        download and offers the way back to the app.

        Useful for sending to a phone by notification, which is often
        easier than reading a URL off a screen.
        """
        if DOMAIN not in hass.data:
            raise ServiceValidationError(
                "The iOS Shortcuts integration is not loaded.")

        path = URL_INSTALL
        device = call.data.get("device")
        if device:
            if not DEVICE_PATTERN.match(device):
                raise ServiceValidationError(
                    f"'{device}' is not a device id.")
            # Carried through the signature, so it cannot be swapped
            # for another phone's id on the way.
            path = f"{URL_INSTALL}?device={device}"

        return {
            "link": await _signed(path, call),
            "valid_seconds": LINK_LIFETIME,
        }

    async def inventory_link(call: ServiceCall) -> ServiceResponse:
        """Return the link that installs the reporting shortcut.

        That shortcut is what reads the phone's own list of shortcuts:
        iOS offers it to nobody else, and a shortcut running inside
        the Shortcuts app is the only thing that can see it.
        """
        if DOMAIN not in hass.data:
            raise ServiceValidationError(
                "The iOS Shortcuts integration is not loaded.")

        device = call.data.get("device", "")
        if not DEVICE_PATTERN.match(device):
            raise ServiceValidationError(f"'{device}' is not a device id.")

        # Written into the link before it is signed, so that what the
        # view reads is what was asked for and not what somebody
        # appended to the URL afterwards.
        asked = str(call.data.get("language", ""))
        spoken = f"&lang={asked}" if LANGUAGE_PATTERN.match(asked) else ""
        return {
            "link": await _signed(
                f"{URL_INVENTORY}?device={device}{spoken}", call),
            "valid_seconds": LINK_LIFETIME,
        }

    async def send_update(call: ServiceCall) -> None:
        """Put the catching-up shortcut on a phone, from here.

        The panel's own button hands it over to whoever is holding the
        phone. This one does it from across the house: a notification
        whose tap opens the same short-lived link. Useful from an
        automation, and useful from a desk.
        """
        if DOMAIN not in hass.data:
            raise ServiceValidationError(
                "The iOS Shortcuts integration is not loaded.")
        if not await _administrator(hass, call.context.user_id):
            raise ServiceValidationError(
                "Only an administrator can put a shortcut on a phone.")

        store: ShortcutStore = hass.data[DOMAIN]["store"]
        if not api.waiting_for(store):
            raise ServiceValidationError(
                "Every shortcut here has already been handed over.")

        device = call.data.get("device", "")
        if not DEVICE_PATTERN.match(device):
            raise ServiceValidationError(f"'{device}' is not a device id.")
        if device not in {one["id"] for one in api.phones(hass)}:
            raise ServiceValidationError(
                f"'{device}' is not a phone this knows.")

        asked = str(call.data.get("language", ""))
        spoken = f"?lang={asked}" if LANGUAGE_PATTERN.match(asked) else ""
        try:
            await api.offer(hass, device)
        except api.Unreachable as missing:
            raise ServiceValidationError(str(missing)) from missing

    async def refresh(call: ServiceCall) -> None:
        """Ask one phone to report what it carries, right now.

        Nothing here reaches into the phone. It puts a notification
        on it whose tap opens the reporting shortcut; somebody still
        has to tap. Run it on a schedule and the list stays roughly
        current without anyone remembering to open the panel.
        """
        if DOMAIN not in hass.data:
            raise ServiceValidationError(
                "The iOS Shortcuts integration is not loaded.")

        # The panel's button is behind an administrator; so is this,
        # for the same reason — it reaches somebody else's phone. A
        # scheduled automation runs as the server and is let through.
        if not await _administrator(hass, call.context.user_id):
            raise ServiceValidationError(
                "Only an administrator can ask a phone to report.")

        device = call.data.get("device", "")
        if not DEVICE_PATTERN.match(device):
            raise ServiceValidationError(f"'{device}' is not a device id.")
        if device not in {one["id"] for one in api.phones(hass)}:
            raise ServiceValidationError(
                f"'{device}' is not a phone this knows.")

        try:
            await api.nudge(hass, device)
        except api.Unreachable as missing:
            raise ServiceValidationError(str(missing)) from missing

    hass.services.async_register(
        DOMAIN, SERVICE_LINK, link, schema=LINK_SCHEMA,
        supports_response=SupportsResponse.ONLY)
    hass.services.async_register(
        DOMAIN, SERVICE_REFRESH, refresh, schema=REFRESH_SCHEMA)
    hass.services.async_register(
        DOMAIN, SERVICE_INVENTORY_LINK, inventory_link,
        schema=INVENTORY_LINK_SCHEMA,
        supports_response=SupportsResponse.ONLY)
    hass.services.async_register(
        DOMAIN, SERVICE_SEND_UPDATE, send_update,
        schema=SEND_UPDATE_SCHEMA)
    hass.services.async_register(
        DOMAIN, SERVICE_CERTIFICATE_LINK, certificate_link,
        schema=CERTIFICATE_LINK_SCHEMA,
        supports_response=SupportsResponse.ONLY)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    store = ShortcutStore(hass)
    await store.load()

    # Phones used to be invented here, one per browser that showed up.
    # They belong to Home Assistant's registry, where the Home
    # Assistant app put them under the name their owner gave them, so
    # whatever was learned about the invented ones moves across.
    await store.adopt([one["id"] for one in api.phones(hass)])

    # Minting a key and three certificates blocks for a moment; the
    # event loop should not be the one waiting.
    #
    # An identity minted before the trust check existed has no
    # certificate to present, and the only way to add one is to mint
    # the lot again — which quietly revokes the profile already sitting
    # on somebody's phone. So that is offered only while no phone has
    # accepted anything yet, where starting over costs nobody a thing.
    directory = Path(hass.config.path(IDENTITY_DIR))
    identity = await hass.async_add_executor_job(
        identity_module.create, directory, not store.certificate_installed)

    hass.data.setdefault(DOMAIN, {}).update(
        {"store": store, "identity": identity})

    # The check answers on the house network only, and losing it costs
    # a convenience rather than a feature: the panel keeps its button.
    hass.data[DOMAIN]["prover"] = await prover.start(hass, identity)

    def _sender(event: Event, about: str) -> str | None:
        """Which phone an event really came from, or nothing.

        Fired by a shortcut running there, through the companion
        app's own connection. Everything in it is treated as coming
        from outside, because it is: the phone is told which device
        it is, and nothing stops that being edited.
        """
        data = event.data if isinstance(event.data, dict) else {}
        device = str(data.get("device", ""))
        if not DEVICE_PATTERN.match(device):
            return None
        # Only a phone Home Assistant itself knows about, so that an
        # event cannot invent devices to fill the store with.
        if device not in {one["id"] for one in api.phones(hass)}:
            _LOGGER.debug("%s for an unknown phone, ignored", about)
            return None

        # And only from whoever that phone belongs to. The event says
        # which phone it is about, and nothing stops a phone saying
        # the wrong one: in a house where several people carry the
        # app, one of them could otherwise file a report in somebody
        # else's name. The app stamps every event it relays with the
        # account that registered the phone it came from, so the two
        # have to agree.
        owner = _owner(hass, device)
        if owner is None:
            _LOGGER.warning(
                "No account is recorded against that phone, so the %s "
                "it sent could not be checked and was ignored",
                about.lower())
            return None
        if event.context.user_id != owner:
            _LOGGER.warning(
                "A %s named a phone it did not come from, and was "
                "ignored", about.lower())
            return None
        return device

    def _unpacked(packed: str, limit: int) -> bytes | None:
        """Base64 in, bytes out.

        A shortcut may be called anything at all — quotation marks and
        newlines included — and its source is a binary file. Either
        would walk straight out of the JSON an event carries, so both
        travel encoded.
        """
        # Whitespace first. The phone's own encoder breaks long
        # output into lines, and a strict reading of base64 refuses a
        # line break — quietly, since there is nothing to do with a
        # payload that will not decode but carry on without it. One
        # list of places arrived that way and was thrown out whole,
        # which looked from here exactly like a phone that had sent
        # none.
        # The cap comes first, before anything is built out of what
        # arrived: taking the whitespace out of an unbounded string
        # and trimming afterwards is a cap that does not hold. Twice
        # the limit is room enough for line breaks and nothing like
        # room for a second payload.
        if len(packed) > limit * 2:
            return None
        try:
            return base64.b64decode("".join(packed.split())[:limit],
                                    validate=True)
        except (ValueError, BinasciiError):
            return None

    async def reported(event: Event) -> None:
        """A phone saying which Home Assistant shortcuts are on it."""
        device = _sender(event, "Inventory report")
        if device is None:
            return

        data = event.data if isinstance(event.data, dict) else {}
        raw = _unpacked(str(data.get("names", "")), MAX_REPORTED_BYTES)
        if raw is None:
            _LOGGER.warning("A phone reported a list that is not base64")
            return

        names = [one.strip() for one in raw.decode("utf-8", "replace")
                 .splitlines()]
        # Where each of those sits in the phone's library, in the same
        # order. Its own list, so that a phone too old to send it — or
        # a text that would not build — costs the places and not the
        # names.
        sent = str(data.get("places", ""))
        # Said plainly, once per report. Two measurements have now
        # disagreed about what this handler receives — the event on
        # the bus carried a list of places, and this end behaved as
        # though it had carried none — and no amount of reasoning
        # settles that. The keys it actually sees do.
        _LOGGER.warning(
            "A report arrived carrying %s; %d characters of places",
            sorted(data), len(sent))
        found = _unpacked(sent, MAX_REPORTED_BYTES)
        places = [one.strip() for one in
                  (found or b"").decode("utf-8", "replace").splitlines()]
        # Said out loud rather than swallowed. Without the places
        # nothing can be tidied on that phone, and the difference
        # between "the phone sent none" and "this end threw them
        # away" is the whole of the problem when it happens.
        if sent and found is None:
            _LOGGER.warning(
                "A phone sent %d characters of places and none of it "
                "could be read", len(sent))
        elif places and len(places) != len(names):
            _LOGGER.warning(
                "A phone sent %d names and %d places; they have to "
                "match, so the places were left", len(names), len(places))
        # Both lists go over as they came, line for line. Dropping
        # the blanks here and not there would shift one against the
        # other, and a place that has slipped by one names a
        # different shortcut — which is then the one deleted.
        await store.record_inventory(
            device, names[:MAX_REPORTED_NAMES], places[:MAX_REPORTED_NAMES])

        # And, if this report came in the middle of somebody updating
        # a phone, the offer of the next one.
        #
        # The Shortcuts app ends the run when a shortcut is added, so
        # a run installs one and stops. Without this, carrying on
        # means finding the button again for each of twenty-six; with
        # it, the next tap is already on the lock screen, and it goes
        # quiet by itself when the queue is empty, which is also how
        # somebody knows it is finished.
        if api.asked_for(hass, device) and api.waiting_for(store):
            try:
                await api.offer(hass, device)
            except api.Unreachable as missing:
                _LOGGER.debug(
                    "Could not offer the next shortcut: %s", missing)

    async def imported(event: Event) -> None:
        """A phone handing one of its shortcuts over, whole.

        What comes back is the shortcut's own source. It is read into
        a recipe like any other — editable, removable, and buildable
        again — which is the only way to change a shortcut that was
        made on the phone, or one left over from a version of this
        integration the Shortcuts app no longer recognises.
        """
        device = _sender(event, "Shortcut")
        if device is None:
            return

        # A recipe is written here and installed, later, by somebody
        # else — so writing one is an administrator's doing, whether
        # it arrives through the panel or off a phone.
        if not await _administrator(hass, event.context.user_id):
            _LOGGER.warning(
                "A shortcut was sent by an account that does not "
                "administer this house, and was ignored")
            return

        data = event.data if isinstance(event.data, dict) else {}
        titled = _unpacked(str(data.get("name", "")), MAX_NAME_BYTES)
        source = _unpacked(str(data.get("source", "")), MAX_SOURCE_BYTES)
        if titled is None or source is None:
            _LOGGER.warning("A phone sent a shortcut that is not base64")
            return

        # Whatever the phone calls it, printable and on one line: this
        # name goes into the log, the store and the panel, and a
        # newline in a log line is somebody else's forged log line.
        # Composed, before anything is compared with it: see the note
        # in the store's `_clean`. A name that differs only in how its
        # accents are spelled is the same name.
        name = unicodedata.normalize("NFC", "".join(
            c for c in titled.decode("utf-8", "replace") if c.isprintable()
        ).strip())[:MAX_NAME] or "Shortcut from this phone"

        # The one shortcut this end built and sent is not a recipe to
        # keep. It is too long to be stored, so keeping it was never
        # going to work anyway — it was refused, and the refusal said
        # it had too many steps, and because it was never stored it
        # was for ever out of date and for ever at the end of the
        # queue. Nothing to record and nothing to complain about.
        if is_report_copy(name):
            await store.note_refusal(device, name, "")
            return

        try:
            read = reader.read(source)
        except reader.Unreadable as error:
            _LOGGER.debug(
                "The shortcut '%s' could not be read back: %s", name, error)
            await store.note_refusal(device, name, str(error))
            return

        # Whatever folder somebody picked by hand, wherever they
        # picked it. iOS will not take a folder's name when moving a
        # shortcut — only the thing itself, which cannot be made up
        # here — so it is taken from any shortcut that comes back
        # carrying one. See `ShortcutStore.note_folder`.
        picked = _folder_in(source)
        if picked:
            await store.note_folder(device, picked)

        held = store.all()
        if _copy_of_one_here(name, held):
            _LOGGER.debug(
                "'%s' is iOS's copy of one already here, and is left for "
                "the next run to tidy away", name)
            return
        existing = next(
            (one for one in held
             if one.name.casefold() == name.casefold()), None)
        # Every shortcut on the phone arrives on every report now, so
        # a phone with hundreds of them would write hundreds of
        # recipes without anybody choosing anything.
        if existing is None and len(held) >= MAX_FROM_PHONE:
            await store.note_refusal(device, name, (
                f"There are already {MAX_FROM_PHONE} shortcuts here, "
                "which is as many as this will keep."))
            return
        definition = Definition.from_dict({
            "name": name,
            "steps": read["steps"],
            "questions": read["questions"],
        })

        if existing is not None:
            if _same(existing, definition):
                # The phone is carrying exactly what is written here,
                # which is the only confirmation that exists that it
                # took what it was given. Rewriting the recipe would
                # only move its modified date; saying the two are in
                # step is the point.
                await store.note_in_step(existing.id)
                await store.note_refusal(device, name, "")
                return
            # Every shortcut comes past on every report, so a recipe
            # edited here and not yet installed would be overwritten
            # by the older copy still on the phone, silently, within
            # the half hour. Whichever was touched last wins, and the
            # other is named rather than lost.
            if _edited_since(existing):
                await store.note_refusal(device, name, (
                    "Edited here and not installed on the phone yet, "
                    "so the copy on the phone was left alone. Install "
                    "this one to put them back in step."))
                return

        try:
            if existing is not None:
                await store.replace(existing.id, definition)
            else:
                await store.add(definition)
            # Taking the phone's copy puts the two in step, which is
            # what lets the phone's next copy of it win in turn. The
            # alternative — an imported recipe looking forever like
            # something edited here and never installed — would stop
            # the phone updating anything it was the source of.
            await store.note_in_step(definition.id)
        except InvalidDefinition as error:
            _LOGGER.debug(
                "The shortcut '%s' came back in a shape this end will "
                "not keep: %s", name, error)
            await store.note_refusal(device, name, str(error))
            return

        await store.note_refusal(device, name, "")
        _LOGGER.info(
            "Took a copy of '%s' from a phone%s", name,
            ", and it was built in an older format" if read["outdated"]
            else "")

    entry.async_on_unload(
        hass.bus.async_listen(EVENT_INVENTORY, reported))
    entry.async_on_unload(
        hass.bus.async_listen(EVENT_IMPORT, imported))

    api.register(hass)

    static = Path(__file__).parent / PANEL_DIR
    await hass.http.async_register_static_paths(
        [StaticPathConfig(STATIC_PATH, str(static), False)])

    # The version rides along in the address. Without it a phone that
    # already has the panel in its cache keeps running the old one
    # after an update, and the bug just fixed is still there to see.
    integration = await async_get_integration(hass, DOMAIN)

    await panel_custom.async_register_panel(
        hass,
        webcomponent_name="ios-shortcuts-panel",
        frontend_url_path=PANEL,
        module_url=f"{STATIC_PATH}/panel.js?v={integration.version}",
        sidebar_title="iOS Shortcuts",
        sidebar_icon="mdi:apple",
        require_admin=True,
        config={},
        embed_iframe=False,
    )

    # A way in that carries no account at all: one address, kept
    # secret by being unguessable, whose only power is to put a
    # notification on a phone asking it to run a shortcut by name.
    # Nothing is installed by it and nothing is read out of it — the
    # whole of what it can do is make a phone offer to run something
    # that is already on it.
    await _webhook(hass, entry)

    # One button per phone, for the dashboards and the automations:
    # everything else this integration offers needs somebody standing
    # in the panel.
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _webhook(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Register the address that asks a phone to run a shortcut.

    The identifier is minted once and kept in the config entry, so
    that an automation written against it keeps working across
    restarts. Anybody holding it can make one phone show one
    notification; that is the whole of the authority being handed
    out, which is why it is allowed to travel without an account.
    """
    from homeassistant.components import webhook

    ident = entry.data.get(CONF_WEBHOOK_ID)
    if not ident:
        ident = webhook.async_generate_id()
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_WEBHOOK_ID: ident})

    async def asked(hass_: HomeAssistant, webhook_id: str,
                    request: Any) -> None:
        """Ask one phone to run one shortcut."""
        said: dict[str, Any] = {}
        if request.body_exists:
            try:
                said = await request.json()
            except ValueError:
                said = {}
        if not isinstance(said, dict):
            said = {}
        if "device" in request.query:
            said["device"] = request.query["device"]

        known = {one["id"]: one["name"] for one in api.phones(hass_)}
        device = str(said.get("device", "")).strip()
        if not device:
            # One phone in the house is the ordinary case, and asking
            # an automation to name it would be asking for nothing.
            device = next(iter(known), "")
        if device not in known:
            _LOGGER.warning(
                "A webhook asked for a phone this does not know")
            return

        # Always this integration's own shortcut. The address carries
        # no account, so whoever holds it should not be able to name
        # what runs on somebody's phone — "tap to update" opening
        # something else entirely is a trick worth not enabling.
        try:
            await api.nudge(hass_, device, REPORT_NAME)
        except api.Unreachable as missing:
            _LOGGER.warning("The webhook could not reach that phone: %s",
                            missing)

    # POST only: a GET is something a web page can cause a browser to
    # make on its own, and this one ends in a notification on
    # somebody's phone.
    webhook.async_register(
        hass, DOMAIN, "iOS Shortcuts", ident, asked,
        allowed_methods=["POST", "PUT"])


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    from homeassistant.components import frontend, webhook

    ident = entry.data.get(CONF_WEBHOOK_ID)
    if ident:
        webhook.async_unregister(hass, ident)
    await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    frontend.async_remove_panel(hass, PANEL)
    data = hass.data.get(DOMAIN, {})
    data.pop("store", None)
    data.pop("identity", None)
    running = data.pop("prover", None)
    if running is not None:
        # The port and the mDNS name both have to go, or a reload
        # finds them taken and the check never comes back.
        await running.stop()
    # The HTTP views stay registered: Home Assistant has no way to
    # remove one, and registering them again on reload is harmless.
    return True
