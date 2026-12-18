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
from collections import Counter
from typing import Any

from .builder import HA_APP, PERFORM_ACTION, sealed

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
# thing the shortcut does. A comment is not one of them: it is where
# somebody wrote down what their shortcut is for — and where this
# writes how to make the phone report by itself — so it is carried
# through like anything else.
IDLE = {
    # Added to the end of everything this builds, so dropping it on
    # the way in is what stops a shortcut growing a second one every
    # time it goes round.
    "is.workflow.actions.showresult",
    "is.workflow.actions.nothing",
}

# A Home Assistant action, as written everywhere else.
SERVICE = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")

# Where an attachment sits in the text around it: Apple writes the
# range as "{offset, length}".
RANGE = re.compile(r"^\{\s*(\d+)\s*,\s*(\d+)\s*\}$")

MAX_STEPS = 60
MAX_QUESTIONS = 20

# How much of an action's own name a refusal will quote back.
MAX_SHOWN = 80

# How many values inside a shortcut this will walk through before
# deciding it is not a shortcut anybody wrote. A real one has a few
# thousand; a file built to be hostile claims to have more than can
# be counted.
MAX_PIECES = 200_000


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


def _called(parameters: dict[str, Any]) -> tuple[str, str, str]:
    """The action, its title, and which of the two shapes it is in.

    The app has written this two ways, and both are on phones now.
    Today's App Intent names the action as a thing the app owns.
    The shape before it — which the app still runs, and which most
    shortcuts built a while ago are in — writes `domain.service` as
    a plain string under `service`, with the server beside it as a
    name and an identifier rather than as one of those things.

    Which it was matters: a shortcut is written back in the shape it
    arrived in. Converting one that works into one that ought to is
    how a phone ends up with a shortcut that no longer runs.
    """
    plain = _plain(parameters.get("service")).strip()
    if SERVICE.match(plain):
        return plain, "", "plain"
    service, label = _service(parameters.get("action"))
    return service, label, ""


def _from(parameters: dict[str, Any], shape: str) -> dict[str, str]:
    """What a call needs remembering so it can be written back.

    The server the shortcut names is the phone's own identifier for
    it, which this end has never issued and cannot invent. Keeping
    it is what lets the action go back exactly as it came.
    """
    server = parameters.get("server")
    kept: dict[str, str] = {}
    if shape:
        kept["shape"] = shape
    if isinstance(server, dict):
        kept["server"] = str(server.get("identifier", ""))[:64]
        kept["server_label"] = _plain(
            server.get("displayString") or server.get("title"))[:64]
    return kept


# The iPhone's own actions this end can read into something
# editable. Everything else it meets is carried through untouched.
TEXT_ACTION = "is.workflow.actions.gettext"
DELAY_ACTION = "is.workflow.actions.delay"
NOTIFY_ACTION = "is.workflow.actions.notification"
SPEAK_ACTION = "is.workflow.actions.speaktext"


def _tally(value: Any) -> Counter[str]:
    """Every string inside a structure, and how often it turns up.

    This used to be `repr()` of the whole thing, searched for the
    identifier wanted. A binary property list stores each object
    once and points at it from wherever it is needed, and the parser
    hands back those same objects — so a file of a few hundred bytes
    can describe a structure with more branches than there are
    seconds in the age of the world. Printing it never finishes.
    Nothing here needs it printed: it needs to know how many places
    name a given identifier, which is a walk with a budget.
    """
    found: Counter[str] = Counter()
    stack: list[Any] = [value]
    seen = 1
    while stack:
        one = stack.pop()
        if isinstance(one, str):
            found[one] += 1
            continue
        if isinstance(one, dict):
            inside: Any = (*one.keys(), *one.values())
        elif isinstance(one, (list, tuple)):
            inside = one
        else:
            continue
        seen += len(inside)
        if seen > MAX_PIECES:
            raise Unreadable(
                "That shortcut is built out of more pieces than this "
                "will look through.")
        stack.extend(inside)
    return found


def _only_words(value: Any) -> str | None:
    """The text of a field, when it is only text.

    A field that has something slotted into it — the answer to a
    question, another action's output — is not editable here as
    plain words, and pretending otherwise would drop whatever was
    slotted in. Those are kept as they came instead.
    """
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        inner = value.get("Value")
        if isinstance(inner, str):
            return inner
        if isinstance(inner, dict):
            if inner.get("attachmentsByRange"):
                return None
            said = inner.get("string")
            if isinstance(said, str):
                return said
    return None


def _phone_step(identifier: str, parameters: dict[str, Any],
                action: dict[str, Any],
                tally: Counter[str]) -> dict[str, Any]:
    """One of the iPhone's own actions, read as far as it can be."""
    held = str(parameters.get("UUID", ""))
    # An action whose output something else reads keeps its identity:
    # rewriting it would hand the reader a different action.
    alone = not held or tally[held] <= 1

    if alone:
        if identifier == TEXT_ACTION:
            words = _only_words(parameters.get("WFTextActionText"))
            if words is not None:
                return {"kind": "text", "origin": held, "label": "Text",
                        "data": {"text": words}}

        if identifier == DELAY_ACTION:
            seconds = parameters.get("WFDelayTime")
            if isinstance(seconds, (int, float)) and not isinstance(
                    seconds, bool):
                return {"kind": "wait", "origin": held, "label": "Wait",
                        "data": {"seconds": float(seconds)}}

        if identifier == SPEAK_ACTION:
            # The shape the Shortcuts app writes itself: the words
            # are the action's own, under `WFText`, rather than
            # handed over by the action before it. Every spoken line
            # on a phone is in this shape, and reading only the
            # other one is why they all arrived unreadable.
            words = _only_words(parameters.get("WFText"))
            if words is not None:
                return {"kind": "speak", "origin": held,
                        "label": "Speak Text",
                        "data": _voice(parameters, words)}

        if identifier == NOTIFY_ACTION:
            title = _only_words(parameters.get("WFNotificationActionTitle"))
            body = _only_words(parameters.get("WFNotificationActionBody"))
            if title is not None and body is not None:
                return {
                    "kind": "notify", "origin": held,
                    "label": "Show Notification",
                    "data": {
                        "title": title, "body": body,
                        "sound": bool(parameters.get(
                            "WFNotificationActionSound", True)),
                    },
                }

    return {"kind": "keep", "origin": held, "label": _shown(identifier),
            "data": {"raw": action}}


def _reads(value: Any, identifier: str) -> bool:
    """Whether a field takes its value from a given action's output."""
    if not isinstance(value, dict):
        return False
    inner = value.get("Value")
    if not isinstance(inner, dict):
        return False
    return (inner.get("Type") == "ActionOutput"
            and str(inner.get("OutputUUID", "")) == identifier)


def _number(value: Any) -> float | None:
    """A plain number, or nothing if the field holds something else."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _voice(spoken: dict[str, Any], text: str) -> dict[str, Any]:
    """How a Speak Text action is set, whichever shape it is in."""
    # "Default" is what the editor writes for "whatever the phone is
    # set to"; here that is simply no choice at all.
    chosen = [
        "" if _plain(spoken.get(name)) == "Default"
        else _plain(spoken.get(name))
        for name in ("WFSpeakTextLanguage", "WFSpeakTextVoice")]
    data: dict[str, Any] = {
        "text": text,
        "wait": bool(spoken.get("WFSpeakTextWait", True)),
        "language": chosen[0],
        "voice": chosen[1],
    }
    for key, name in (("rate", "WFSpeakTextRate"),
                      ("pitch", "WFSpeakTextPitch")):
        found = _number(spoken.get(name))
        if found is not None:
            data[key] = found
    return data


def _speech(first: dict[str, Any], second: dict[str, Any],
            tally: Counter[str]) -> dict[str, Any] | None:
    """One Speak Text step, out of the pair the phone stores it as.

    Apple's Speak Text has no text of its own: it says whatever the
    action before it handed over. Read apart, that pair is two
    actions nobody here can edit, so a shortcut built on this end
    would stop being editable the first time the phone reported it
    back. Put back together, it is the step somebody wrote.
    """
    if first.get("kind") != "keep" or second.get("kind") != "keep":
        return None
    said, speaking = first["data"]["raw"], second["data"]["raw"]
    if said.get("WFWorkflowActionIdentifier") != TEXT_ACTION:
        return None
    if speaking.get("WFWorkflowActionIdentifier") != SPEAK_ACTION:
        return None

    words = said.get("WFWorkflowActionParameters", {})
    spoken = speaking.get("WFWorkflowActionParameters", {})
    held = str(words.get("UUID", ""))
    # The words have to be the ones this one speaks, and nothing else
    # may be reading either half: folding a pair somebody else
    # depends on would leave that reader pointing at nothing.
    if not held or not _reads(spoken.get("WFInput"), held):
        return None
    if tally[held] > 2:
        return None
    mine = str(spoken.get("UUID", ""))
    if mine and tally[mine] > 1:
        return None
    text = _only_words(words.get("WFTextActionText"))
    if text is None:
        return None

    return {"kind": "speak", "origin": mine, "label": "Speak Text",
            "data": _voice(spoken, text)}


def _fold(steps: list[dict[str, Any]],
          tally: Counter[str]) -> list[dict[str, Any]]:
    """Put back together the steps the phone stores as several."""
    folded: list[dict[str, Any]] = []
    at = 0
    while at < len(steps):
        if at + 1 < len(steps):
            together = _speech(steps[at], steps[at + 1], tally)
            if together is not None:
                folded.append(together)
                at += 2
                continue
        folded.append(steps[at])
        at += 1
    return folded


def _sealed(step: dict[str, Any]) -> dict[str, Any]:
    """A step with its carried action packed down for storage.

    A shortcut may hold an image, or a date: a property list has
    types JSON has not. Kept as a structure, an everyday shortcut
    with a photo in it could not be written to disk at all — so what
    is carried through is kept as its own property list instead.
    """
    if step.get("kind") != "keep":
        return step
    try:
        packed = sealed(step["data"]["raw"])
    except Exception as why:  # noqa: BLE001 - whatever plistlib minds
        # Turned into the refusal everything else here uses, rather
        # than thrown at whoever called: this runs on the event bus,
        # where a stray exception is only a line in the log.
        raise Unreadable(
            "One of its actions holds something this cannot write "
            "back down.") from why
    return {**step, "data": {"plist": packed}}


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
    # Whether anything in here speaks to Home Assistant at all. The
    # app owns more than one action — Perform action, but also the
    # ones for a switch, a light, a scene — and a shortcut built out
    # of those is still a Home Assistant shortcut, whether or not
    # this end can take any of it apart.
    mentions = False
    # Every string in the file, counted, used to ask whether an
    # action's identifier turns up anywhere but in that action.
    tally = _tally(plist)

    for action in actions:
        if not isinstance(action, dict):
            raise Unreadable("That shortcut is not built the usual way.")
        identifier = str(action.get("WFWorkflowActionIdentifier", ""))
        mentions = mentions or identifier.startswith(HA_APP)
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
                # Something further down may be reading this answer by
                # the identifier it has here, so it keeps it.
                "origin": held,
            })
            if len(questions) > MAX_QUESTIONS:
                raise Unreadable(
                    f"That shortcut asks more than {MAX_QUESTIONS} "
                    "questions.")
            continue

        if identifier == PERFORM or identifier in OUTDATED:
            try:
                service, label, shape = _called(parameters)
                written = {
                    "kind": "call",
                    "action": service,
                    "payload": _payload(parameters.get("payload"), answers),
                    "label": label,
                    "origin": str(parameters.get("UUID", "")),
                    "data": _from(parameters, shape),
                }
            except Unreadable:
                # It is one of ours and it still does not read: an
                # action named in a way this end has not met, or a
                # payload with something in it nobody here can take
                # apart. Refusing the shortcut over it would throw
                # away the twenty other things it does, so it is
                # carried through like any other action instead.
                steps.append(
                    _phone_step(identifier, parameters, action, tally))
            else:
                outdated = outdated or identifier in OUTDATED
                steps.append(written)
        else:
            # Everything else the iPhone can do. The simple ones are
            # read into something editable; the rest are carried
            # through exactly as they came. Nothing is refused for
            # being unfamiliar — a recipe that dropped an action would
            # delete it from the phone on the next install, and this
            # end not recognising something is no reason for that.
            steps.append(
                _phone_step(identifier, parameters, action, tally))

        if len(steps) > MAX_STEPS:
            raise Unreadable(
                f"That shortcut does more than {MAX_STEPS} things.")

    steps = _fold(steps, tally)

    if not mentions:
        raise Unreadable(
            "Nothing in that shortcut speaks to Home Assistant, so it is "
            "none of this end's business.")

    # A question nobody ended up using would be asked for no reason —
    # unless something carried through untouched is reading it, which
    # this end cannot see into well enough to judge.
    used = [step.get("payload", "") for step in steps]
    # Counted once for the lot, not once per question: the walk is
    # the expensive part, and the answer is the same every time.
    inside = _tally([one["data"]["raw"]
                     for one in steps if one.get("kind") == "keep"])
    questions = [
        one for one in questions
        if any("{" + one["name"] + "}" in payload for payload in used)
        or (one["origin"] and one["origin"] in inside)
    ]
    # The passes above search inside the actions carried through, so
    # they need them as structures. Only now are they packed down to
    # something that can be written to disk.
    steps = [_sealed(one) for one in steps]

    # `outdated` says the file was written in a shape the phone no
    # longer runs. Building it again is what repairs it, so the panel
    # offers that in place of a plain install.
    return {"steps": steps, "questions": questions, "outdated": outdated}
