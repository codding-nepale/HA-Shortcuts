"""Reads a shortcut off a phone back into a recipe that can be edited.

The panel could always build a shortcut and send it out. The way back
was missing: a shortcut somebody made on the phone, or one built here
and then changed there, could be listed and nothing more.

A phone can hand one over — its source, as the Shortcuts app itself
would export it — and this turns that source back into the steps and
questions the panel edits. What cannot be turned back is refused by
name rather than half-read: a recipe that quietly dropped an action
would delete that action from the phone on the next install.
"""

from __future__ import annotations

import plistlib
import re
from typing import Any

from .builder import HA_APP, PERFORM_ACTION

# Actions this end understands.
ASK = "is.workflow.actions.ask"
PERFORM = f"{HA_APP}.{PERFORM_ACTION}"

# The same action under the name it was written with before. An App
# Intent carried over from an older SiriKit one is identified by that
# older intent's class name; naming the struct instead is what makes a
# shortcut land on the phone as "Unknown Action". Shortcuts built here
# before 0.5.0 carry the wrong name and sit on phones, broken.
#
# They are read all the same. Rebuilding one from what comes back
# writes today's name, which is the whole of the repair.
OUTDATED = {f"{HA_APP}.PerformActionAppIntent"}

# Actions that carry nothing and can be dropped without losing a
# thing the shortcut does.
IDLE = {
    "is.workflow.actions.showresult",
    "is.workflow.actions.comment",
    "is.workflow.actions.nothing",
}

# A Home Assistant action, as written everywhere else.
SERVICE = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")

# Where an attachment sits in the text around it: Apple writes the
# range as "{offset, length}".
RANGE = re.compile(r"^\{\s*(\d+)\s*,\s*(\d+)\s*\}$")

MAX_STEPS = 40
MAX_QUESTIONS = 20

# How much of an action's own name a refusal will quote back.
MAX_SHOWN = 80


class Unreadable(Exception):
    """This shortcut cannot be kept as a recipe, and why."""


def _plain(value: Any) -> str:
    """A field that may be a bare string or Apple's text envelope."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        inner = value.get("Value")
        if isinstance(inner, str):
            return inner
        if isinstance(inner, dict):
            return str(inner.get("string", ""))
    return ""


def _slug(prompt: str, taken: set[str]) -> str:
    """A handle for an answer, from the question that asks for it.

    The name is never written in the shortcut: it exists here, as the
    `{...}` a payload refers to. So one has to be invented, and the
    question's own wording makes a better one than a number would.
    """
    base = re.sub(r"[^a-z0-9]+", "_", prompt.lower()).strip("_")[:24]
    if not base or base[0].isdigit():
        base = f"a{base}" if base else "answer"
    name = base
    count = 2
    while name in taken:
        name = f"{base}_{count}"
        count += 1
    return name


def _payload(value: Any, answers: dict[str, str]) -> str:
    """One step's JSON, with each borrowed value named again.

    Apple does not write an answer into the text. It leaves a slot and,
    alongside, a table saying which action fills it. Going the other
    way, each slot becomes the `{name}` of the question that fills it.
    """
    if isinstance(value, str):
        return value
    if not isinstance(value, dict):
        raise Unreadable("One of its actions carries no data at all.")

    inner = value.get("Value")
    if isinstance(inner, str):
        return inner
    if not isinstance(inner, dict):
        raise Unreadable("One of its actions carries data in a shape "
                         "this end does not know.")

    string = str(inner.get("string", ""))
    ranges = inner.get("attachmentsByRange")
    marks: list[tuple[int, int, str]] = []
    for where, attachment in (ranges or {}).items():
        found = RANGE.match(str(where))
        if not found or not isinstance(attachment, dict):
            raise Unreadable("One of its actions borrows a value in a "
                             "way this end cannot follow.")
        source = str(attachment.get("OutputUUID", ""))
        if attachment.get("Type") != "ActionOutput" or source not in answers:
            raise Unreadable(
                "One of its actions uses a value that does not come "
                "from a question. Only answers asked for at the start "
                "can be carried into an action here.")
        marks.append((int(found.group(1)), int(found.group(2)),
                      answers[source]))

    marks.sort()
    rebuilt: list[str] = []
    at = 0
    for start, length, name in marks:
        if start < at:
            raise Unreadable("Two of its values sit on top of each other.")
        rebuilt.append(string[at:start])
        rebuilt.append("{" + name + "}")
        at = start + length
    rebuilt.append(string[at:])
    return "".join(rebuilt)


def _service(entity: Any) -> tuple[str, str]:
    """Which Home Assistant action a step calls, and what it is called.

    The app files its actions under `<server>::<domain>.<service>`, and
    shows a title beside it. The identifier is the part that matters;
    the title is whatever the editor had to show that day.
    """
    if not isinstance(entity, dict):
        raise Unreadable("One of its actions does not say what it calls.")
    identifier = str(entity.get("identifier", ""))
    service = identifier.rsplit("::", 1)[-1].strip()
    if not SERVICE.match(service):
        # Older shortcuts, and some written by hand, carry it as the
        # subtitle instead.
        subtitle = entity.get("subtitle")
        service = _plain(
            subtitle.get("key") if isinstance(subtitle, dict) else subtitle
        ).strip()
    if not SERVICE.match(service):
        raise Unreadable(
            "One of its actions names something that is not a Home "
            "Assistant action.")
    title = entity.get("title")
    label = _plain(title.get("key") if isinstance(title, dict) else title)
    return service, label


def _shown(identifier: str) -> str:
    """An action's name, for a refusal somebody has to act on.

    It comes out of a file the phone sent, so it is kept printable
    and short: this string ends up in a log line and in the panel,
    and neither wants a page of escape codes.
    """
    if identifier.startswith("is.workflow.actions."):
        identifier = identifier[len("is.workflow.actions."):]
    return "".join(c for c in identifier if c.isprintable())[:MAX_SHOWN]


def read(source: bytes) -> dict[str, Any]:
    """Turn a shortcut's source into the makings of a recipe.

    Returns the steps and questions, ready for a definition. The name
    is not in the file: iOS keeps it beside the shortcut rather than
    inside it, so it travels separately.
    """
    try:
        plist = plistlib.loads(source)
    except Exception as error:  # plistlib raises several of its own
        raise Unreadable("That file is not a shortcut.") from error

    if not isinstance(plist, dict):
        raise Unreadable("That file is not a shortcut.")
    actions = plist.get("WFWorkflowActions")
    if not isinstance(actions, list) or not actions:
        raise Unreadable("That shortcut does nothing at all.")

    answers: dict[str, str] = {}
    questions: list[dict[str, Any]] = []
    steps: list[dict[str, Any]] = []
    outdated = False

    for action in actions:
        if not isinstance(action, dict):
            raise Unreadable("That shortcut is not built the usual way.")
        identifier = str(action.get("WFWorkflowActionIdentifier", ""))
        parameters = action.get("WFWorkflowActionParameters")
        if not isinstance(parameters, dict):
            parameters = {}

        if identifier in IDLE:
            continue

        if identifier == ASK:
            prompt = _plain(parameters.get("WFAskActionPrompt"))
            name = _slug(prompt, set(answers.values()))
            held = str(parameters.get("UUID", ""))
            if held:
                answers[held] = name
            default = parameters.get("WFAskActionDefaultAnswer")
            questions.append({
                "name": name,
                "prompt": prompt,
                "type": str(parameters.get("WFInputType", "Text")),
                "default": None if default is None else _plain(default),
            })
            if len(questions) > MAX_QUESTIONS:
                raise Unreadable(
                    f"That shortcut asks more than {MAX_QUESTIONS} "
                    "questions.")
            continue

        if identifier == PERFORM or identifier in OUTDATED:
            outdated = outdated or identifier in OUTDATED
            service, label = _service(parameters.get("action"))
            steps.append({
                "action": service,
                "payload": _payload(parameters.get("payload"), answers),
                "label": label,
            })
            if len(steps) > MAX_STEPS:
                raise Unreadable(
                    f"That shortcut does more than {MAX_STEPS} things.")
            continue

        raise Unreadable(
            f"It uses an action this end cannot keep: {_shown(identifier)}. "
            "Only Home Assistant actions and the questions asked before "
            "them can be edited here.")

    if not steps:
        raise Unreadable(
            "Nothing in that shortcut calls Home Assistant, so there is "
            "nothing here to edit.")

    # A question nobody ended up using would be asked for no reason.
    used = [step["payload"] for step in steps]
    questions = [
        one for one in questions
        if any("{" + one["name"] + "}" in payload for payload in used)
    ]
    # `outdated` says the file was written in a shape the phone no
    # longer runs. Building it again is what repairs it, so the panel
    # offers that in place of a plain install.
    return {"steps": steps, "questions": questions, "outdated": outdated}
