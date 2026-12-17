"""Shortcut definitions, and keeping them on disk.

A definition here is only a recipe: a name, a Home Assistant action,
the JSON payload that goes with it, and the questions to ask before
sending it. The file the phone installs is built on demand from that
recipe — the binary is never kept, since it would go stale the moment
the recipe is edited.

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


class InvalidDefinition(Exception):
    """The proposed recipe does not hold together."""


@dataclass
class Question:
    name: str
    prompt: str
    type: str = "Number"
    default: str | None = None


@dataclass
class Definition:
    name: str
    action: str
    payload: str = "{}"
    questions: list[Question] = field(default_factory=list)
    glyph: int = 59511
    colour: int = 4274264319
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    created: str = ""
    modified: str = ""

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
        return Definition(
            name=str(raw.get("name", "")),
            action=str(raw.get("action", "")),
            payload=str(raw.get("payload", "{}")),
            questions=questions,
            glyph=_as_int(raw.get("glyph"), 59511),
            colour=_as_int(raw.get("colour"), 4274264319),
            id=str(raw.get("id") or uuid.uuid4().hex[:12]),
            created=str(raw.get("created", "")),
            modified=str(raw.get("modified", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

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
        if not ACTION_PATTERN.match(self.action):
            raise InvalidDefinition(
                "The action must read 'domain.service', for example "
                "'cover.set_cover_position'."
            )
        if len(self.payload) > MAX_PAYLOAD:
            raise InvalidDefinition(
                f"The payload is longer than {MAX_PAYLOAD} characters.")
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

        # The payload has to be real JSON once the answers are
        # substituted. Try a number, then a string: '{"p": {h}}' only
        # parses with the first, '{"n": "{h}"}' only with the second,
        # and both have to be allowed.
        for replacement in ("0", '"x"'):
            attempt = self.payload
            for question in self.questions:
                attempt = attempt.replace(
                    "{" + question.name + "}", replacement)
            try:
                payload = json.loads(attempt)
            except ValueError:
                continue
            if not isinstance(payload, dict):
                raise InvalidDefinition(
                    "The action data must be a JSON object.")
            break
        else:
            raise InvalidDefinition(
                "The action data is not valid JSON once the answers are "
                "substituted."
            )

        unknown = set(
            re.findall(r"\{([a-zA-Z_][a-zA-Z_0-9]*)\}", self.payload)
        ) - seen
        if unknown:
            raise InvalidDefinition(
                "These placeholders have no matching question: "
                + ", ".join(sorted(unknown))
            )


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
        self._certificate_installed = False

    async def load(self) -> None:
        data = await self._store.async_load() or {}
        self._by_id = {
            d["id"]: Definition.from_dict(d)
            for d in data.get("shortcuts", [])
            if isinstance(d, dict) and d.get("id")
        }
        self._certificate_installed = bool(data.get("certificate_installed"))

    async def _save(self) -> None:
        await self._store.async_save({
            "shortcuts": [d.to_dict() for d in self._by_id.values()],
            "certificate_installed": self._certificate_installed,
        })

    @property
    def certificate_installed(self) -> bool:
        """Whether someone has confirmed trusting the root on a phone.

        Only the person holding the phone can know this: iOS gives no
        way to ask. So it is a confirmation, not a measurement.
        """
        return self._certificate_installed

    async def set_certificate_installed(self, installed: bool) -> None:
        if self._certificate_installed == installed:
            return
        self._certificate_installed = installed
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
