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

import hmac
import json
import re
import secrets
import unicodedata
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from math import isfinite
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from . import natives
from .builder import STRUCTURAL, carried, flow_of, settings_of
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
MAX_STEPS = 60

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
    # The secret in the two addresses the shortcut on this phone
    # reads. It is here, rather than in a signed link, because Home
    # Assistant's signing secret is made in memory and never written
    # down: every restart invalidates every link signed before it,
    # and the addresses inside a shortcut on a phone are written once
    # and kept for months. One restart and the phone was locked out,
    # which is exactly what happened — repeatedly.
    queue_key: str = ""
    # Where each of those sits in the phone's own library, counted
    # from one. The only handle anything has on a shortcut over
    # there: the Shortcuts app will act on the Nth item of a list it
    # was handed, and will not find one by a name worked out while it
    # runs.
    places: dict[str, str] = field(default_factory=dict)
    # The folder a replaced shortcut should be put back into, as the
    # Shortcuts app itself writes one: an identifier and a title. It
    # cannot be made up here — iOS will not take a folder's name,
    # only the thing itself — so it is learned, from any shortcut
    # that comes back carrying a Move Shortcut action somebody filled
    # in by hand. Once, on one shortcut, and every replacement after
    # that goes to the right place without asking.
    folder: dict[str, Any] = field(default_factory=dict)

    @property
    def trusted(self) -> bool:
        return bool(self.trusted_at)

    @staticmethod
    def from_dict(raw: dict[str, Any]) -> "Device":
        return Device(
            id=str(raw.get("id", ""))[:32],
            name=_clean(raw.get("name"), MAX_NAME),
            queue_key=_hex(raw.get("queue_key")),
            folder=_folder(raw.get("folder")),
            places={_clean(k, MAX_NAME): str(v)[:8]
                    for k, v in (raw.get("places") or {}).items()
                    if str(v)[:8].isdigit()},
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
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Question:
    name: str
    prompt: str
    type: str = "Number"
    default: str | None = None
    # The identifier this question had on the phone, if it came from
    # one. An action carried through untouched may be reading the
    # answer, and it knows it by that identifier.
    origin: str = ""


# The kinds of thing a step can be. A shortcut on a phone is not
# only Home Assistant actions, and the ones this end cannot write
# are carried through as they came rather than refused.
CALL = "call"
PHONE_KINDS = ("speak", "text", "wait", "notify")
KEEP = "keep"
# The phone's own blocks. Each is three actions in the file and one
# thing on screen, and the three are held together by nothing but a
# grouping identifier they share — so they are checked here as a
# whole: every opening closed, every close belonging to an opening.
OPENS = {"if": "endif", "repeat": "endrepeat"}
MIDDLES = {"otherwise": "if"}
CLOSES = {"endif": "if", "endrepeat": "repeat"}
BLOCK_KINDS = tuple(OPENS) + tuple(MIDDLES) + tuple(CLOSES)
PLAIN_KINDS = ("comment", "stop")
# Any other action of the phone's own, named by the identifier the
# Shortcuts app gives it and filled in from the shipped table.
NATIVE = "native"
KINDS = ((CALL,) + PHONE_KINDS + BLOCK_KINDS + PLAIN_KINDS
         + (NATIVE, KEEP))

# The comparisons an If may make, as Apple numbers them, and how many
# times a Repeat may go round.
COMPARISONS = frozenset({0, 1, 2, 3, 4, 5, 8, 9, 99, 100, 101, 999, 1003})
MAX_TIMES = 1000

# How long a piece of spoken or written text in one of those may be,
# and how big an action carried through untouched may get.
MAX_WORDS = 1000
MAX_KEPT = 8000

# And all of them together, so that one recipe cannot become the
# whole storage file.
MAX_KEPT_TOTAL = 60000

# The longest a shortcut may be told to wait. An hour is already
# longer than iOS will keep one running.
MAX_WAIT = 3600

# What Apple's Speak Text accepts for how fast and how high the
# voice is. One is the ordinary voice in both.
MIN_SPEED, MAX_SPEED = 0.1, 4.0
MIN_PITCH, MAX_PITCH = 0.5, 2.0

# How many settings of one carried action may be changed here. No
# action in the Shortcuts app has anywhere near this many.
MAX_CHANGED = 40

# The largest whole number a plist can hold.
MAX_NUMBER = 2 ** 63 - 1

# How long an identifier the phone issued may be: the server a call
# names, and the shape the call arrived in.
MAX_ORIGIN = 64

# What each sort of step is allowed to carry. Anything else sent
# under `data` is dropped rather than stored: the checks below bound
# what is listed here, and a key nobody reads would be an unbounded
# thing written to disk for no reason at all.
SETTINGS: dict[str, tuple[str, ...]] = {
    # `set` is what somebody changed in an action this end carries
    # through but did not write: the action itself stays as it came,
    # and these go over the top of it on the way out.
    KEEP: ("plist", "set"),
    # Which of the app's two shapes this call arrived in, and the
    # phone's own identifier for the server it names.
    CALL: ("shape", "server", "server_label"),
    "text": ("text",),
    "speak": ("text", "wait", "language", "voice", "rate", "pitch"),
    "wait": ("seconds",),
    "notify": ("title", "body", "sound"),
    # A block part carries the identifier its parts share, and the
    # opening carries what it is for: what an If compares, and how
    # many times a Repeat goes round.
    "if": ("group", "condition", "value", "ask", "variable"),
    "otherwise": ("group",),
    "endif": ("group",),
    "repeat": ("group", "times"),
    "endrepeat": ("group",),
    "comment": ("text",),
    "stop": (),
    # Which of the phone's own actions this is, and what was put in
    # its settings. Both are checked against the shipped table.
    NATIVE: ("identifier", "values"),
}


def _part(step: "Step") -> tuple[int, str] | None:
    """Which part of a block a step is, and which block it belongs to.

    Nought opens one, one divides it, two closes it — Apple's own
    numbering. Steps written here say so by their kind; steps carried
    through from a phone say so inside the action itself, and both
    have to be counted or a block half of each would pass unchecked.
    """
    if step.kind in OPENS:
        return 0, str(step.data.get("group") or "")
    if step.kind in MIDDLES:
        return 1, str(step.data.get("group") or "")
    if step.kind in CLOSES:
        return 2, str(step.data.get("group") or "")
    if step.kind == KEEP:
        kept = carried(step.data.get("plist"))
        flow = flow_of(kept) if kept else None
        if flow:
            return int(flow["mode"]), str(flow["group"] or "")
    return None


def _settings(kind: str, data: Any) -> dict[str, Any]:
    """A step's settings, with only the keys its kind actually uses."""
    if not isinstance(data, dict):
        return {}
    allowed = SETTINGS.get(kind, ())
    return {key: data[key] for key in allowed if key in data}


@dataclass
class Step:
    """One thing a shortcut does.

    A Home Assistant call, one of the iPhone's own actions this end
    knows how to write, or one kept exactly as it came off the
    phone. The last of those is what stops a shortcut being refused
    for containing something ordinary.
    """

    action: str = ""
    payload: str = "{}"
    # What the Shortcuts app shows for this step before it has asked
    # Home Assistant: the action's own name, in the language of
    # whoever built it. Cosmetic, and never trusted for anything.
    label: str = ""
    kind: str = CALL
    data: dict[str, Any] = field(default_factory=dict)
    # The identifier this action had on the phone, if it came from
    # one, so that references between actions survive the round trip.
    origin: str = ""

    @staticmethod
    def from_dict(raw: dict[str, Any]) -> "Step":
        kind = str(raw.get("kind", CALL)) or CALL
        kind = kind if kind in KINDS else CALL
        return Step(
            action=str(raw.get("action", "")),
            payload=str(raw.get("payload", "{}")),
            label=_clean(raw.get("label"), MAX_NAME),
            kind=kind,
            data=_settings(kind, raw.get("data")),
            origin=str(raw.get("origin", ""))[:64],
        )

    def to_dict(self, shown: bool = False) -> dict[str, Any]:
        """As stored, or — for the panel — with the settings to show.

        `shown` is the difference between the file on disk and the
        answer to a request. What a carried action's settings are
        comes straight off the action itself, so it is worked out
        when asked for rather than written down beside it, where a
        second copy could only drift.
        """
        written = asdict(self)
        if shown and self.kind == KEEP:
            kept = carried(self.data.get("plist"))
            written["fields"] = settings_of(
                kept, self.data.get("set")) if kept else []
            # Whether this action opens, divides or closes a block,
            # so that the panel can lay a shortcut out as the shape
            # it is rather than as a column of twenty equals.
            flow = flow_of(kept) if kept else None
            if flow:
                written["flow"] = flow
        return written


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
    # When this recipe was last handed to a phone as a file. What it
    # answers is the only question that matters when a phone reports
    # an older copy of it: has the phone had this version yet? A
    # report is not the same question — a phone reports every half
    # hour whatever it is carrying, so comparing against the last
    # report lets an edit survive exactly one report and then be
    # overwritten by the copy nobody installed.
    handed_at: str = ""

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
                origin=str(q.get("origin", ""))[:64],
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
            # `handed_at` is deliberately not read here. It is this
            # server's own record of having handed the recipe to a
            # phone, and a browser that could set it could tell the
            # server a recipe it has just rewritten was installed
            # long ago — which is exactly the right to let the
            # phone's older copy overwrite it.
        )

    def to_dict(self, shown: bool = False) -> dict[str, Any]:
        data = asdict(self)
        # `asdict` walks the steps itself and never asks them, so
        # the steps have to be put back for any of them to be asked.
        data["steps"] = [one.to_dict(shown) for one in self.steps]
        # The first step under the old names as well. A panel still
        # running from a browser cache, or anything written against
        # the single-action shape, then shows a shortcut rather than
        # a blank row.
        data["action"] = self.action
        data["payload"] = self.payload
        return data

    def _check_native(self, step: "Step", number: int) -> None:
        """One of the phone's own actions, against the shipped table.

        The identifier is not taken on trust: a browser that asks for
        an action nobody listed is asking for an identifier to be
        written into a file somebody installs, and the answer is no.
        """
        which = step.data.get("identifier")
        if not isinstance(which, str) or not natives.known(which):
            raise InvalidDefinition(
                f"Action {number} is not one of the phone's own actions "
                "this end knows how to write.")
        given = step.data.get("values")
        if given is None:
            return
        if not isinstance(given, dict):
            raise InvalidDefinition(
                f"The settings of action {number} are not a list of "
                "settings.")
        if len(given) > MAX_CHANGED:
            raise InvalidDefinition(
                f"Action {number} sets more than {MAX_CHANGED} settings.")
        for key, value in given.items():
            setting = natives.field(which, str(key))
            if setting is None:
                raise InvalidDefinition(
                    f"Action {number} has no setting called "
                    f"'{_clean(str(key), 40)}'.")
            said = _clean(str(key), 40)
            sort = setting["sort"]
            if sort == natives.SWITCH:
                if not isinstance(value, bool):
                    raise InvalidDefinition(
                        f"The {said} of action {number} has to be a "
                        "yes-or-no.")
                continue
            if sort == natives.NUMBER:
                if isinstance(value, str) and not value.strip():
                    continue
                try:
                    amount = float(value)
                except (TypeError, ValueError):
                    raise InvalidDefinition(
                        f"The {said} of action {number} has to be a "
                        "number.") from None
                if not isfinite(amount) or not (
                        -MAX_NUMBER <= amount <= MAX_NUMBER):
                    raise InvalidDefinition(
                        f"The {said} of action {number} is not a number "
                        "that can be written.")
                continue
            if not isinstance(value, str):
                raise InvalidDefinition(
                    f"The {said} of action {number} has to be text.")
            if len(value) > MAX_WORDS:
                raise InvalidDefinition(
                    f"The {said} of action {number} is longer than "
                    f"{MAX_WORDS} characters.")
            if (sort == natives.CHOICE and value
                    and value not in setting["choices"]):
                raise InvalidDefinition(
                    f"The {said} of action {number} is not one of the "
                    "things it can be.")

    def _check_blocks(self) -> None:
        """Every block opened, closed, and closed in the right order.

        A block is three actions sharing a grouping identifier and
        nothing else. An End If with no If, or an If with no End If,
        gives a file the Shortcuts app reads to the bottom looking for
        the other half — so it is refused here, where it can be said
        why, rather than installed and found wanting.
        """
        open_now: list[tuple[str, int]] = []
        for number, step in enumerate(self.steps, start=1):
            part = _part(step)
            if part is None:
                continue
            mode, group = part
            if not group:
                raise InvalidDefinition(
                    f"Action {number} is part of a block but says nothing "
                    "about which one.")
            if mode == 0:
                open_now.append((group, number))
                continue
            if not open_now or open_now[-1][0] != group:
                raise InvalidDefinition(
                    f"Action {number} belongs to a block that is not open "
                    "at that point.")
            if mode != 1:
                open_now.pop()
        if open_now:
            raise InvalidDefinition(
                f"Action {open_now[-1][1]} opens a block that nothing "
                "closes.")

    @property
    def awaiting_phone(self) -> bool:
        """Changed here, and not handed to a phone since.

        The one question worth asking before letting a phone's older
        copy overwrite this, and before offering it for installation:
        both are the same question.
        """
        if not self.modified:
            return False
        return self.modified > self.handed_at if self.handed_at else True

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
            if step.kind == KEEP:
                held = step.data.get("plist")
                # Checked for size before being unpacked: a short
                # string cannot unpack into something enormous, and
                # the order matters more than the message does.
                if not isinstance(held, str) or len(held) > MAX_KEPT:
                    raise InvalidDefinition(
                        f"Action {number} is not something this can "
                        f"carry through, or is longer than {MAX_KEPT} "
                        "characters.")
                kept = carried(held)
                if kept is None or not str(
                        kept.get("WFWorkflowActionIdentifier", "")):
                    raise InvalidDefinition(
                        f"Action {number} came off a phone in a shape "
                        "this cannot write back.")
                changed = step.data.get("set")
                if changed is not None:
                    if not isinstance(changed, dict):
                        raise InvalidDefinition(
                            f"The settings of action {number} are not a "
                            "list of settings.")
                    if len(changed) > MAX_CHANGED:
                        raise InvalidDefinition(
                            f"Action {number} changes more than "
                            f"{MAX_CHANGED} settings.")
                    inside = kept.get("WFWorkflowActionParameters", {})
                    for key, value in changed.items():
                        if key in STRUCTURAL or key not in inside:
                            raise InvalidDefinition(
                                f"Action {number} has no setting called "
                                f"'{_clean(key, 40)}' to change.")
                        if isinstance(value, str) and len(value) > MAX_WORDS:
                            raise InvalidDefinition(
                                f"The {_clean(key, 40)} of action {number} "
                                f"is longer than {MAX_WORDS} characters.")
                        if not isinstance(value, (str, bool, int, float)):
                            raise InvalidDefinition(
                                f"The {_clean(key, 40)} of action {number} "
                                "has to be a word, a number or a yes-or-no.")
                        # A plist holds a whole number in 64 bits and
                        # has no way to write one that is not a
                        # number at all. Refused here, where it can
                        # be said why, rather than at the moment the
                        # file is built and nobody is listening.
                        if isinstance(value, bool):
                            continue
                        if isinstance(value, int) and not (
                                -MAX_NUMBER <= value <= MAX_NUMBER):
                            raise InvalidDefinition(
                                f"The {_clean(key, 40)} of action {number} "
                                "is too large a number to write.")
                        if isinstance(value, float) and not isfinite(value):
                            raise InvalidDefinition(
                                f"The {_clean(key, 40)} of action {number} "
                                "has to be a number.")
                continue

            if step.kind == CALL:
                # Both come off the phone and go back out in the
                # file; neither is ever long.
                for key in ("shape", "server", "server_label"):
                    value = step.data.get(key)
                    if value is not None and len(str(value)) > MAX_ORIGIN:
                        raise InvalidDefinition(
                            f"The {key} of action {number} is longer than "
                            f"{MAX_ORIGIN} characters.")

            if step.kind in BLOCK_KINDS:
                group = step.data.get("group")
                if not isinstance(group, str) or not group.strip():
                    raise InvalidDefinition(
                        f"Action {number} is part of a block but says "
                        "nothing about which one.")
                if len(group) > MAX_ORIGIN:
                    raise InvalidDefinition(
                        f"The block of action {number} is named by more "
                        f"than {MAX_ORIGIN} characters.")
                if step.kind == "if":
                    condition = step.data.get("condition", 4)
                    if isinstance(condition, bool) or not isinstance(
                            condition, int) or condition not in COMPARISONS:
                        raise InvalidDefinition(
                            f"Action {number} compares in a way this does "
                            "not know how to write.")
                    value = step.data.get("value", "")
                    if isinstance(value, str) and len(value) > MAX_WORDS:
                        raise InvalidDefinition(
                            f"What action {number} compares with is longer "
                            f"than {MAX_WORDS} characters.")
                    if not isinstance(value, (str, int, float, bool)):
                        raise InvalidDefinition(
                            f"What action {number} compares with has to be "
                            "a word or a number.")
                    if isinstance(value, float) and not isfinite(value):
                        raise InvalidDefinition(
                            f"What action {number} compares with has to be "
                            "a number.")
                    for key in ("ask", "variable"):
                        said = step.data.get(key)
                        if said is not None and len(str(said)) > MAX_NAME:
                            raise InvalidDefinition(
                                f"The {key} of action {number} is longer "
                                f"than {MAX_NAME} characters.")
                if step.kind == "repeat":
                    try:
                        times = int(step.data.get("times", 2))
                    except (TypeError, ValueError):
                        raise InvalidDefinition(
                            f"Action {number} has to repeat a whole number "
                            "of times.") from None
                    if not 1 <= times <= MAX_TIMES:
                        raise InvalidDefinition(
                            f"Action {number} may repeat between 1 and "
                            f"{MAX_TIMES} times.")
                continue

            if step.kind == "comment":
                said = step.data.get("text", "")
                if not isinstance(said, str) or len(said) > MAX_WORDS:
                    raise InvalidDefinition(
                        f"The note on action {number} has to be text, and "
                        f"no longer than {MAX_WORDS} characters.")
                continue

            if step.kind == NATIVE:
                self._check_native(step, number)
                continue

            if step.kind == "stop":
                continue

            if step.kind in PHONE_KINDS:
                for key in ("text", "title", "body", "voice", "language"):
                    value = step.data.get(key)
                    if value is not None and len(str(value)) > MAX_WORDS:
                        raise InvalidDefinition(
                            f"The {key} of action {number} is longer than "
                            f"{MAX_WORDS} characters.")
                if step.kind == "wait":
                    try:
                        seconds = float(step.data.get("seconds", 1))
                    except (TypeError, ValueError):
                        raise InvalidDefinition(
                            f"Action {number} has to wait a number of "
                            "seconds.") from None
                    if not 0 <= seconds <= MAX_WAIT:
                        raise InvalidDefinition(
                            f"Action {number} may wait between 0 and "
                            f"{MAX_WAIT} seconds.")
                if step.kind == "speak":
                    # Apple's own range. Outside it the phone ignores
                    # the setting, and whoever typed 40 would be left
                    # wondering why nothing sounded any different.
                    for key, low, high in (("rate", MIN_SPEED, MAX_SPEED),
                                           ("pitch", MIN_PITCH, MAX_PITCH)):
                        said = step.data.get(key)
                        if said in (None, ""):
                            continue
                        try:
                            amount = float(said)
                        except (TypeError, ValueError):
                            raise InvalidDefinition(
                                f"The {key} of action {number} has to be "
                                "a number.") from None
                        if not low <= amount <= high:
                            raise InvalidDefinition(
                                f"The {key} of action {number} has to be "
                                f"between {low} and {high}.")
                continue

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
        self._check_blocks()

        altogether = sum(
            len(str(step.data.get("plist", "")))
            for step in self.steps if step.kind == KEEP)
        if altogether > MAX_KEPT_TOTAL:
            raise InvalidDefinition(
                "Taken together, the actions carried through untouched "
                f"are larger than this will keep ({MAX_KEPT_TOTAL} "
                "characters).")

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
            if step.kind != CALL:
                # Nothing here sends JSON. What they say out loud or
                # write on screen is text, and a brace in it is a
                # brace.
                continue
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


def _folder(value: Any) -> dict[str, Any]:
    """A folder as the Shortcuts app writes one, or nothing.

    Kept as it came — identifier, title, whatever else the app put
    there — because what it means is Apple's business and writing it
    back exactly is the whole point. Only the shape is checked, and
    the size, since it arrives from a phone.
    """
    if not isinstance(value, dict):
        return {}
    named = value.get("identifier")
    if not isinstance(named, str) or not 1 <= len(named) <= 128:
        return {}
    if len(json.dumps(value, default=str)) > MAX_TROUBLE:
        return {}
    return value


def _hex(value: Any) -> str:
    """A secret as it was written, or nothing at all.

    Anything that is not thirty-two hexadecimal characters is not one
    of ours, and treating it as one would mean comparing a stranger's
    string against every phone's key.
    """
    text = "" if value is None else str(value)
    return text if re.fullmatch(r"[0-9a-f]{32}", text) else ""


def _clean(value: Any, limit: int) -> str:
    """A short, printable, single-line version of whatever came in.

    Device names and user agents are chosen elsewhere and shown in
    the panel. The panel builds its DOM node by node, so none of this
    can be read as markup — but control characters in a stored name
    help nobody either.
    """
    text = "" if value is None else str(value)
    text = "".join(c for c in text if c.isprintable())
    # Composed, always. A phone sent a name back with its accent
    # written as a letter and a mark of its own, while the same name
    # here had it as one character. The two look identical and
    # compare unequal, so iOS's numbered copy was not recognised as a
    # copy and was kept as a shortcut of its own.
    return unicodedata.normalize("NFC", text.strip())[:limit]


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
        self._by_id = {}
        for raw in data.get("shortcuts", []):
            if not isinstance(raw, dict) or not raw.get("id"):
                continue
            kept = Definition.from_dict(raw)
            # Put back here rather than in `from_dict`, which also
            # reads what browsers send: this one is the server's own
            # note of having handed the recipe over, and nobody else
            # gets to write it.
            # A recipe stored before this was written down has no
            # such date, and most of them came off a phone in the
            # first place. Counting those as in step is what keeps an
            # upgrade from treating every shortcut on the phone as
            # something nobody wants.
            kept.handed_at = str(raw.get("handed_at", "")) or kept.modified
            self._by_id[kept.id] = kept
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

    async def record_inventory(self, ident: str, names: list[str],
                               places: list[str] | None = None) -> None:
        """What a phone says is installed on it.

        Replaces the previous answer rather than adding to it: the
        report is the whole list every time, so anything missing from
        it has been deleted on the phone.
        """
        device = self._record(ident)
        # Each line is the place it holds in the library, a tab, and
        # its name. An older phone sends the name alone, and is read
        # as having no places to offer rather than refused.
        # The two lists arrive side by side and in the same order:
        # the name of each shortcut that speaks to Home Assistant,
        # and where it sits in the phone's whole library. A phone
        # that sends no places is simply one nothing can be tidied
        # on; its names are kept all the same.
        cleaned = [_clean(one, MAX_NAME) for one in names]
        beside = list(places or [])
        # Paired strictly, and only when the two lists are the same
        # length. A place that has slipped by one names a different
        # shortcut, and what is done with a place is to delete what
        # sits there — so a pairing that cannot be trusted is not
        # used at all.
        where: dict[str, str] = {}
        if len(beside) == len(cleaned):
            for name, seat in zip(cleaned, beside):
                spot = str(seat).strip()
                if name and spot.isdigit():
                    where[name] = spot[:8]
        device.shortcuts = [one for one in cleaned if one][:MAX_REPORTED]
        device.places = where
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

    async def note_folder(self, ident: str,
                          folder: dict[str, Any]) -> None:
        """Remember the folder somebody picked on that phone."""
        kept = _folder(folder)
        if not kept:
            return
        device = self._record(ident)
        if device.folder == kept:
            return
        device.folder = kept
        await self._save()

    async def queue_key(self, ident: str, name: str = "") -> str:
        """The secret in the addresses this phone's shortcut reads.

        Made once and kept, which is the whole point of it. Home
        Assistant's own signed links are signed with a secret made in
        memory at startup and never written down, so every restart
        invalidates every link signed before it — and the addresses
        inside a shortcut on a phone are written once and expected to
        work for months. This one survives.
        """
        device = self._record(ident, name)
        if not device.queue_key:
            device.queue_key = secrets.token_hex(16)
            await self._save()
        return device.queue_key

    def device_for_key(self, key: str) -> Device | None:
        """Whose phone that secret belongs to, if anybody's.

        Compared without giving away how much of it was right.
        """
        wanted = _hex(key)
        if not wanted:
            return None
        for device in self._devices.values():
            if device.queue_key and hmac.compare_digest(
                    device.queue_key, wanted):
                return device
        return None

    async def mark_profile_sent(self, ident: str, name: str = "") -> None:
        self._record(ident, name).profile_at = _now()
        await self._save()

    async def set_device_trusted(self, ident: str, trusted: bool,
                                 how: str = BY_HAND,
                                 name: str = "") -> Device:
        """Record that a phone does — or no longer does — trust the root.

        Reversible on purpose: a phone that was reset has lost the
        certificate, and saying so has to be possible.

        Saying so also throws away the secret in the addresses that
        phone's shortcut reads. A phone that is no longer trusted is
        a phone that was reset, sold or lost, and whatever is still
        carrying its shortcut should stop being answered. It is the
        one revocation there is, so it is worth it being the obvious
        one: turn trust off here and the old addresses go dead. The
        next download mints a new secret.
        """
        device = self._record(ident, name)
        device.trusted_at = _now() if trusted else ""
        device.how = how if trusted else ""
        if not trusted:
            device.queue_key = ""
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
        # When the phone was last given this recipe is a fact about
        # what happened, not about the version just written: an edit
        # does not un-hand what was handed, and the two dates
        # together are what say the phone is behind.
        definition.handed_at = previous.handed_at
        self._by_id[ident] = definition
        await self._save()
        return definition

    async def note_in_step(self, ident: str) -> None:
        """Remember that this recipe is what the phone is carrying.

        Said when a copy taken off a phone is written here: the two
        agree as of now, so the phone's next copy of it is allowed to
        land. Without this an imported recipe would look like
        something edited here and never installed, and the phone
        would never be able to update what it was the source of.
        """
        definition = self._by_id.get(ident)
        if definition is None:
            return
        definition.handed_at = definition.modified
        await self._save()

    async def note_handed(self, ident: str) -> None:
        """Remember that the file for this recipe has gone out.

        Said by the server about itself, when it signs and serves the
        file. Until it is said, a phone reporting an older copy of
        this recipe is reporting one it was never given, and its copy
        does not get to overwrite what is here.
        """
        definition = self._by_id.get(ident)
        if definition is None:
            return
        definition.handed_at = _now()
        await self._save()

    async def remove(self, ident: str) -> bool:
        if self._by_id.pop(ident, None) is None:
            return False
        await self._save()
        return True
