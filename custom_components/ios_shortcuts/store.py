"""Shortcut definitions, and keeping them on disk.

A definition here is only a recipe: a name, the Home Assistant actions
it runs in order with the JSON that goes with each, and the questions
to ask before any of them run. The file the phone installs is built on
demand from that recipe — the binary is never kept, since it would go
stale the moment the recipe is edited.

The certificate flag lives here too. Nothing in this integration is
usable until the signing root is trusted on the phone, so that one
fact has to survive a restart like the rest.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import STORAGE_KEY, STORAGE_VERSION

# A Home Assistant service name: "domain.service".
ACTION_PATTERN = re.compile(r"^[a-z_0-9]+\.[a-z_0-9]+$")
# The question names accepted inside a payload, between braces.
NAME_PATTERN = re.compile(r"^[a-zA-Z_][a-zA-Z_0-9]*$")

INPUT_TYPES = ("Number", "Text")

# Long enough for anything reasonable, short enough that a definition
# cannot be used to park megabytes in the storage file.
MAX_NAME = 120
MAX_PROMPT = 200
MAX_PAYLOAD = 4000
MAX_QUESTIONS = 10
# Steps in one shortcut. Generous for anything a person assembles by
# hand, and a bound on what a single recipe can cost to store.
MAX_STEPS = 20

# Phones, not a fleet. The limit is there so that a loop somewhere
# cannot quietly fill the storage file with them.
MAX_DEVICES = 25

# How many shortcut names a phone may report. A phone with more than
# this many is a phone whose list was never going to be read anyway,
# and the cap is what stops the report being a way to write megabytes
# into the storage file.
MAX_REPORTED = 200

# How long a note about a refused import may be. It is written for a
# person to read on one line, not for a stack trace.
MAX_TROUBLE = 300

# And how many such notes are kept. A phone sends one event per
# shortcut now, so this is what stops a phone full of them from
# becoming a storage file full of complaints.
MAX_REFUSED = 50

# How a device came to be trusted: the check answered, or someone
# said so.
BY_CHECK = "checked"
BY_HAND = "confirmed"


class InvalidDefinition(Exception):
    """The proposed recipe does not hold together."""


@dataclass
class Device:
    """What this integration remembers about one phone.

    Only what it learned itself: whether the profile went out, whether
    the root is trusted, and how that was established. The phone's
    name, model and very existence belong to Home Assistant's own
    device registry, where the Home Assistant app put them — there is
    no second list of phones here to drift out of step with it.

    Trust is held per phone because that is how iOS holds it: a
    certificate approved on one means nothing on the next.
    """

    id: str
    # The last name seen, kept only so a record whose phone has left
    # the registry can still be named in a log line.
    name: str = ""
    profile_at: str = ""
    trusted_at: str = ""
    how: str = ""
    # What the phone last said is on it, and when it said so. Reported
    # by a shortcut running there: iOS tells nobody otherwise, and
    # only the shortcuts that speak to Home Assistant are named.
    shortcuts: list[str] = field(default_factory=list)
    reported_at: str = ""
    # The ones that came over and could not be kept, by name and
    # reason. Each report overwrites its own entry and the ones no
    # longer on the phone are dropped, so a complaint never outlives
    # what it was about.
    refused: dict[str, str] = field(default_factory=dict)
    # Something wrong with the whole report rather than one shortcut.
    trouble: str = ""
    # Whether Home Assistant asks this phone on its own, every half
    # hour. Set when the reporting shortcut is handed to it, because
    # installing that shortcut is the whole of what the schedule
    # needs — there is no second thing to set up.
    auto: bool = False

    @property
    def trusted(self) -> bool:
        return bool(self.trusted_at)

    @staticmethod
    def from_dict(raw: dict[str, Any]) -> "Device":
        return Device(
            id=str(raw.get("id", ""))[:32],
            name=_clean(raw.get("name"), MAX_NAME),
            profile_at=str(raw.get("profile_at", "")),
            trusted_at=str(raw.get("trusted_at", "")),
            how=str(raw.get("how", "")),
            shortcuts=[
                _clean(one, MAX_NAME)
                for one in raw.get("shortcuts", [])
            ][:MAX_REPORTED],
            reported_at=str(raw.get("reported_at", "")),
            refused=_notes(raw.get("refused")),
            trouble=_clean(raw.get("trouble"), MAX_TROUBLE),
            auto=bool(raw.get("auto", False)),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Question:
    name: str
    prompt: str
    type: str = "Number"
    default: str | None = None


@dataclass
class Step:
    """One thing a shortcut does: an action and the data for it."""

    action: str
    payload: str = "{}"
    # What the Shortcuts app shows for this step before it has asked
    # Home Assistant: the action's own name, in the language of
    # whoever built it. Cosmetic, and never trusted for anything.
    label: str = ""

    @staticmethod
    def from_dict(raw: dict[str, Any]) -> "Step":
        return Step(
            action=str(raw.get("action", "")),
            payload=str(raw.get("payload", "{}")),
            label=_clean(raw.get("label"), MAX_NAME),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Definition:
    """A recipe: a name, the steps it runs in order, and what to ask
    before any of them do.

    A shortcut used to be one action. It is now a list, because that
    is what anybody actually wants out of one — turn the lamp on *and*
    close the blind — and because asking Siri the same question twice
    to do two things is not an interface.
    """

    name: str
    steps: list[Step] = field(default_factory=list)
    questions: list[Question] = field(default_factory=list)
    glyph: int = 59511
    colour: int = 4274264319
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    created: str = ""
    modified: str = ""

    @property
    def action(self) -> str:
        """The first action, for whatever still thinks in the singular."""
        return self.steps[0].action if self.steps else ""

    @property
    def payload(self) -> str:
        return self.steps[0].payload if self.steps else "{}"

    @staticmethod
    def from_dict(raw: dict[str, Any]) -> "Definition":
        questions = [
            Question(
                name=str(q.get("name", "")),
                prompt=str(q.get("prompt", "")),
                type=str(q.get("type", "Number")),
                default=(None if q.get("default") is None
                         else str(q.get("default"))),
            )
            for q in raw.get("questions", [])
            if isinstance(q, dict)
        ][:MAX_QUESTIONS + 1]

        # A recipe written before this was a list — on disk, or by a
        # caller that never heard of steps — is one step.
        listed = raw.get("steps")
        if isinstance(listed, list) and listed:
            steps = [
                Step.from_dict(one) for one in listed
                if isinstance(one, dict)
            ][:MAX_STEPS + 1]
        else:
            steps = [Step(
                action=str(raw.get("action", "")),
                payload=str(raw.get("payload", "{}")),
            )]

        return Definition(
            name=str(raw.get("name", "")),
            steps=steps,
            questions=questions,
            glyph=_as_int(raw.get("glyph"), 59511),
            colour=_as_int(raw.get("colour"), 4274264319),
            id=str(raw.get("id") or uuid.uuid4().hex[:12]),
            created=str(raw.get("created", "")),
            modified=str(raw.get("modified", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        # The first step under the old names as well. A panel still
        # running from a browser cache, or anything written against
        # the single-action shape, then shows a shortcut rather than
        # a blank row.
        data["action"] = self.action
        data["payload"] = self.payload
        return data

    def validate(self) -> None:
        """Refuse early what would build an unusable shortcut.

        A readable refusal at creation beats a silent shortcut on the
        phone, where nothing explains the failure.
        """
        if not self.name.strip():
            raise InvalidDefinition("The name cannot be empty.")
        if len(self.name) > MAX_NAME:
            raise InvalidDefinition(
                f"The name is longer than {MAX_NAME} characters.")
        if not self.steps:
            raise InvalidDefinition("A shortcut has to do at least one thing.")
        if len(self.steps) > MAX_STEPS:
            raise InvalidDefinition(
                f"A shortcut may run at most {MAX_STEPS} actions.")
        for number, step in enumerate(self.steps, start=1):
            if not ACTION_PATTERN.match(step.action):
                raise InvalidDefinition(
                    f"Action {number} must read 'domain.service', for "
                    "example 'cover.set_cover_position'."
                )
            if len(step.payload) > MAX_PAYLOAD:
                raise InvalidDefinition(
                    f"The data of action {number} is longer than "
                    f"{MAX_PAYLOAD} characters."
                )
        if len(self.questions) > MAX_QUESTIONS:
            raise InvalidDefinition(
                f"A shortcut may ask at most {MAX_QUESTIONS} questions.")

        seen: set[str] = set()
        for question in self.questions:
            if not NAME_PATTERN.match(question.name):
                raise InvalidDefinition(
                    f"'{question.name}' is not a valid question name: "
                    "letters, digits and underscores."
                )
            if question.name in seen:
                raise InvalidDefinition(
                    f"The question '{question.name}' is defined twice.")
            seen.add(question.name)
            if question.type not in INPUT_TYPES:
                raise InvalidDefinition(
                    f"Unknown answer type: {question.type}.")
            if not question.prompt.strip():
                raise InvalidDefinition(
                    f"The question '{question.name}' has no wording — "
                    "Siri would have nothing to ask."
                )
            if len(question.prompt) > MAX_PROMPT:
                raise InvalidDefinition(
                    f"The wording of '{question.name}' is longer than "
                    f"{MAX_PROMPT} characters."
                )

        # Each payload has to be real JSON once the answers are
        # substituted. Try a number, then a string: '{"p": {h}}' only
        # parses with the first, '{"n": "{h}"}' only with the second,
        # and both have to be allowed.
        for number, step in enumerate(self.steps, start=1):
            for replacement in ("0", '"x"'):
                attempt = step.payload
                for question in self.questions:
                    attempt = attempt.replace(
                        "{" + question.name + "}", replacement)
                try:
                    payload = json.loads(attempt)
                except ValueError:
                    continue
                if not isinstance(payload, dict):
                    raise InvalidDefinition(
                        f"The data of action {number} must be a JSON "
                        "object."
                    )
                break
            else:
                raise InvalidDefinition(
                    f"The data of action {number} is not valid JSON once "
                    "the answers are substituted."
                )

            unknown = set(
                re.findall(r"\{([a-zA-Z_][a-zA-Z_0-9]*)\}", step.payload)
            ) - seen
            if unknown:
                raise InvalidDefinition(
                    f"These placeholders in action {number} have no "
                    "matching question: " + ", ".join(sorted(unknown))
                )


def _clean(value: Any, limit: int) -> str:
    """A short, printable, single-line version of whatever came in.

    Device names and user agents are chosen elsewhere and shown in
    the panel. The panel builds its DOM node by node, so none of this
    can be read as markup — but control characters in a stored name
    help nobody either.
    """
    text = "" if value is None else str(value)
    text = "".join(c for c in text if c.isprintable())
    return text.strip()[:limit]


def _notes(value: Any) -> dict[str, str]:
    """Refusals as they come back off disk: name to reason, cleaned."""
    if not isinstance(value, dict):
        return {}
    kept: dict[str, str] = {}
    for name, why in list(value.items())[:MAX_REFUSED]:
        title = _clean(name, MAX_NAME)
        if title:
            kept[title] = _clean(why, MAX_TROUBLE)
    return kept


def _as_int(value: Any, fallback: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ShortcutStore:
    """Reads and writes the definitions, and nothing else."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, STORAGE_KEY)
        self._by_id: dict[str, Definition] = {}
        self._devices: dict[str, Device] = {}
        self._certificate_installed = False

    async def load(self) -> None:
        data = await self._store.async_load() or {}
        self._by_id = {
            d["id"]: Definition.from_dict(d)
            for d in data.get("shortcuts", [])
            if isinstance(d, dict) and d.get("id")
        }
        devices = [
            Device.from_dict(d) for d in data.get("devices", [])
            if isinstance(d, dict) and d.get("id")
        ][:MAX_DEVICES]
        self._devices = {d.id: d for d in devices}
        # Installations that predate the device list kept one flag for
        # the whole house. It still counts, so that nobody is locked
        # out by an upgrade.
        self._certificate_installed = bool(data.get("certificate_installed"))

    async def _save(self) -> None:
        await self._store.async_save({
            "shortcuts": [d.to_dict() for d in self._by_id.values()],
            "devices": [d.to_dict() for d in self._devices.values()],
            "certificate_installed": self._certificate_installed,
        })

    # --- devices ---------------------------------------------------------

    def devices(self) -> list[Device]:
        return sorted(
            self._devices.values(),
            key=lambda d: (not d.trusted, d.name.lower()),
        )

    def device(self, ident: str) -> Device | None:
        return self._devices.get(ident)

    def _record(self, ident: str, name: str = "") -> Device:
        """The record for a phone, made on the spot if there is none.

        Which phones exist is Home Assistant's business, not this
        file's: a record appears here the first time there is
        something to remember about one.
        """
        device = self._devices.get(ident)
        if device is None:
            if len(self._devices) >= MAX_DEVICES:
                raise InvalidDefinition(
                    f"This installation already knows {MAX_DEVICES} phones.")
            device = Device(id=ident)
            self._devices[ident] = device
        if name:
            device.name = _clean(name, MAX_NAME)
        return device

    async def adopt(self, known: list[str]) -> None:
        """Move what was learned onto the phones the registry names.

        Before this, the panel invented an identifier of its own for
        each browser it met. Those say nothing about which phone is
        which, so they go — but the trust they carry was earned, and
        throwing it away would lock someone out for no reason. Where
        exactly one registry phone has no record yet, it inherits;
        otherwise the old whole-house flag takes the strain.
        """
        stale = [d for d in self._devices.values() if d.id not in known]
        if not stale:
            return

        free = [one for one in known if one not in self._devices]
        for device in stale:
            del self._devices[device.id]
            if not device.trusted:
                continue
            if len(free) == 1:
                heir = free.pop()
                self._devices[heir] = Device(
                    id=heir, name=device.name,
                    profile_at=device.profile_at,
                    trusted_at=device.trusted_at, how=device.how)
            else:
                self._certificate_installed = True
        await self._save()

    async def record_inventory(self, ident: str,
                               names: list[str]) -> None:
        """What a phone says is installed on it.

        Replaces the previous answer rather than adding to it: the
        report is the whole list every time, so anything missing from
        it has been deleted on the phone.
        """
        device = self._record(ident)
        cleaned = [_clean(one, MAX_NAME) for one in names]
        device.shortcuts = [one for one in cleaned if one][:MAX_REPORTED]
        device.reported_at = _now()
        # This event closes a run: every shortcut on the phone has
        # already come past. A complaint about one that is no longer
        # there is about something that cannot be put right.
        kept = {one.casefold() for one in device.shortcuts}
        device.refused = {
            name: why for name, why in device.refused.items()
            if name.casefold() in kept
        }
        await self._save()

    async def note_refusal(self, ident: str, name: str, why: str) -> None:
        """Why one shortcut off a phone could not be kept.

        An empty reason clears the note: the shortcut came through
        this time, and a complaint about something already put right
        is worse than no complaint. The shortcut on the phone has no
        way to report back what this end made of what it sent, so
        this is the only place anybody finds out.
        """
        device = self._record(ident)
        title = _clean(name, MAX_NAME)
        if not title:
            return
        if why:
            if (title not in device.refused
                    and len(device.refused) >= MAX_REFUSED):
                return
            device.refused[title] = _clean(why, MAX_TROUBLE)
        else:
            device.refused.pop(title, None)
        await self._save()

    async def set_auto(self, ident: str, auto: bool) -> None:
        """Whether Home Assistant asks this phone on its own."""
        device = self._record(ident)
        if device.auto == auto:
            return
        device.auto = auto
        await self._save()

    def scheduled(self) -> list[str]:
        """The phones that asked to be asked."""
        return [one.id for one in self._devices.values()
                if one.auto and one.trusted]

    async def mark_profile_sent(self, ident: str, name: str = "") -> None:
        self._record(ident, name).profile_at = _now()
        await self._save()

    async def set_device_trusted(self, ident: str, trusted: bool,
                                 how: str = BY_HAND,
                                 name: str = "") -> Device:
        """Record that a phone does — or no longer does — trust the root.

        Reversible on purpose: a phone that was reset has lost the
        certificate, and saying so has to be possible.
        """
        device = self._record(ident, name)
        device.trusted_at = _now() if trusted else ""
        device.how = how if trusted else ""
        await self._save()
        return device

    # --- the lock --------------------------------------------------------

    @property
    def certificate_installed(self) -> bool:
        """Whether any phone here is known to trust the signing root.

        Either the trust check answered on one of them — which only a
        phone that installed and trusted the root can do — or someone
        said so by hand, because off the home network that check
        cannot be run at all.
        """
        return self._certificate_installed or any(
            d.trusted for d in self._devices.values())

    async def set_certificate_installed(self, installed: bool) -> None:
        """The old whole-house answer, kept for callers that have no device.

        Clearing it clears the devices too: saying "no phone here
        trusts this" and leaving three marked as trusting it would be
        a contradiction the panel then has to display.
        """
        changed = False
        if self._certificate_installed != installed:
            self._certificate_installed = installed
            changed = True
        if not installed:
            for device in self._devices.values():
                if device.trusted:
                    device.trusted_at = ""
                    device.how = ""
                    changed = True
        if changed:
            await self._save()

    def all(self) -> list[Definition]:
        return sorted(self._by_id.values(), key=lambda d: d.name.lower())

    def get(self, ident: str) -> Definition | None:
        return self._by_id.get(ident)

    async def add(self, definition: Definition) -> Definition:
        definition.validate()
        definition.created = definition.modified = _now()
        self._by_id[definition.id] = definition
        await self._save()
        return definition

    async def replace(self, ident: str,
                      definition: Definition) -> Definition:
        previous = self._by_id.get(ident)
        if previous is None:
            raise InvalidDefinition("That shortcut does not exist.")
        definition.validate()
        definition.id = ident
        definition.created = previous.created
        definition.modified = _now()
        self._by_id[ident] = definition
        await self._save()
        return definition

    async def remove(self, ident: str) -> bool:
        if self._by_id.pop(ident, None) is None:
            return False
        await self._save()
        return True
