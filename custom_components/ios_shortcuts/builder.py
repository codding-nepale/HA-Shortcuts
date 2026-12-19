"""Builds .shortcut files for Apple's Shortcuts app.

A shortcut is a plist whose "WFWorkflowActions" key holds the list of
actions. Nothing else is required to write one, so there is no
dependency here — plistlib ships with Python.

The shortcuts built here call the Home Assistant app's "Perform
action" rather than making an HTTP request. Two consequences:

- no access token ever reaches the phone: the app, already
  authenticated, talks to the server;
- Siri can run the shortcut and ask the questions out loud, because
  Apple's own "Ask for Input" action does the asking.

The fiddly part of the format is passing a value from one action to
the next. Apple does not write "the answer" into the text: it drops a
U+FFFC object character and, alongside, a table saying which action
fills that slot. That is what `token_text` builds.
"""

from __future__ import annotations

import base64
import plistlib
import re
import uuid
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from dataclasses import dataclass, field
from typing import Any

from . import natives

# The object replacement character. Apple uses it as the slot where a
# previous action's output will land.
SLOT = "\ufffc"

# The Home Assistant iOS app. An action an app provides carries that
# app's bundle identifier, followed by the intent's own identifier.
HA_APP = "io.robbie.HomeAssistant"
# The app's own name, which is a fixed thing and not the server's: it
# says which app the action belongs to. What the *server* is called is
# whatever this instance was named, and rides in on the shortcut.
HA_APP_NAME = "Home Assistant"
# Apple's team identifier for that app, as the Shortcuts app writes it
# into a shortcut built by hand.
HA_TEAM = "QMQYCKL255"

# "Perform action" is `PerformActionAppIntent` in the app's source, but
# an App Intent carried over from an older SiriKit one is identified by
# that older intent's class name — here `CallServiceIntent`. Naming the
# struct instead is how a shortcut ends up importing as "Unknown
# Action": the phone finds no intent by that name and keeps the entry
# as an opaque stub.
PERFORM_ACTION = "CallServiceIntent"

# Which server the action runs against.
#
# The app identifies a server by a value it generated on this phone,
# which this end has never seen and cannot guess. It does not need to:
# an identifier the app never issued resolves to the only server set
# up, precisely so that a shortcut synced from another device keeps
# working. With several servers in the app, nothing can be assumed and
# the action asks instead.
SERVER_ID = "home-assistant"

# Versions the Shortcuts app advertises. A shortcut demanding a newer
# version than the phone's is refused on import, so we stay low.
CLIENT_VERSION = "1200.1"
CLIENT_RELEASE = "2.2"
MINIMUM_CLIENT_VERSION = 900

# The content types a shortcut accepts as input. Without the list it
# shows up nowhere useful, and Siri will not offer it.
INPUT_CLASSES = [
    "WFAppStoreAppContentItem",
    "WFArticleContentItem",
    "WFContactContentItem",
    "WFDateContentItem",
    "WFEmailAddressContentItem",
    "WFGenericFileContentItem",
    "WFImageContentItem",
    "WFiTunesProductContentItem",
    "WFLocationContentItem",
    "WFDCMapsLinkContentItem",
    "WFAVAssetContentItem",
    "WFPDFContentItem",
    "WFPhoneNumberContentItem",
    "WFRichTextContentItem",
    "WFSafariWebPageContentItem",
    "WFStringContentItem",
    "WFURLContentItem",
]


def text(value: str) -> dict[str, Any]:
    """Plain text, borrowing nothing from another action."""
    return {
        "Value": {"string": value, "attachmentsByRange": {}},
        "WFSerializationType": "WFTextTokenString",
    }


def token_text(parts: list[str | tuple[str, str]]) -> dict[str, Any]:
    """Text mixing literals with earlier actions' outputs.

    Each part is either a string or the (uuid, output name) pair of an
    earlier action. An output takes exactly one character, and the
    attachment table says which one.
    """
    string = ""
    attachments: dict[str, Any] = {}
    for part in parts:
        if isinstance(part, str):
            string += part
            continue
        identifier, output = part
        attachments[f"{{{len(string)}, 1}}"] = {
            "Type": "ActionOutput",
            "OutputUUID": identifier,
            "OutputName": output,
        }
        string += SLOT
    return {
        "Value": {"string": string, "attachmentsByRange": attachments},
        "WFSerializationType": "WFTextTokenString",
    }


def action_output(identifier: str, output: str) -> dict[str, Any]:
    """An earlier action's result, handed whole to another action.

    `token_text` drops an output into the middle of a string. This
    passes the value itself, which is what a list needs: flattened
    into text first, a list of names would arrive as a single line.

    Laying actions out in order is not enough. A shortcut built
    without this reached the phone with its first three inputs
    unbound -- the editor showed them as empty placeholders, with
    none of the connecting lines a linked action draws -- and the
    chain reported an empty list every time.
    """
    return {
        "Value": {
            "Type": "ActionOutput",
            "OutputUUID": identifier,
            "OutputName": output,
        },
        "WFSerializationType": "WFTextTokenAttachment",
    }


def sealed(action: dict[str, Any]) -> str:
    """An action this end does not understand, packed for storage.

    It is kept as its own property list, base64-encoded, rather than
    as a structure: a shortcut may hold an image or a date, and those
    are not JSON. Storing the structure meant an ordinary shortcut
    with a photo in it could not be written down at all.
    """
    return base64.b64encode(
        plistlib.dumps(action, fmt=plistlib.FMT_BINARY)).decode("ascii")


def carried(held: Any) -> dict[str, Any] | None:
    """That action again, or nothing if what was stored is not one."""
    if not isinstance(held, str) or not held:
        return None
    try:
        action = plistlib.loads(base64.b64decode(held, validate=True))
    except Exception:  # noqa: BLE001 - anything unreadable is nothing
        return None
    return action if isinstance(action, dict) else None


# Parameters that hold a shortcut together rather than describing
# what it does. Letting a web page change one of these is how a
# block ends up without its other half, or an action stops being
# the action it says it is.
STRUCTURAL = frozenset({
    "UUID", "AppIntentDescriptor", "GroupingIdentifier",
    "WFControlFlowMode", "WFConditions",
})

# What the Shortcuts app and the companion app call these, where
# taking the key apart would read badly. Everything else is worked
# out from the key itself, so an action nobody here has met still
# shows something a person can read.
LABELS = {
    "ShowWhenRun": "Show when run",
    "WFCondition": "Condition",
    "WFConditionalActionString": "Compared with",
    "WFControlFlowMode": "Block",
    "WFDelayTime": "Seconds",
    "WFInput": "Input",
    "WFNumberValue": "Number",
    "WFSpeakTextLanguage": "Language",
    "WFSpeakTextPitch": "Pitch",
    "WFSpeakTextRate": "Speed",
    "WFSpeakTextVoice": "Voice",
    "WFSpeakTextWait": "Wait until it has finished",
    "WFText": "Text",
    "WFTextActionText": "Text",
    "WFTextSeparator": "Separator",
    "WFVariableName": "Variable name",
    "action": "Action",
    "camera": "Camera",
    "entity": "Entity",
    "eventData": "Event data",
    "eventName": "Event name",
    "payload": "Data",
    "pipeline": "Pipeline",
    "prompt": "Prompt",
    "script": "Script",
    "server": "Server",
    "service": "Action",
    "template": "Template",
    "toggle": "Toggle instead",
    "value": "Turn it on",
}


def label_for(key: str) -> str:
    """What to call a parameter on screen.

    Apple's keys are its own: `WFSpeakTextLanguage`, `WFDelayTime`.
    Stripping the prefix and splitting the humps gets most of them
    to the words the Shortcuts app itself shows, and the ones it
    does not are named above.
    """
    if key in LABELS:
        return LABELS[key]
    plain = key[2:] if key.startswith("WF") else key
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", plain).strip()
    return (words[:1].upper() + words[1:]) if words else key


def _only_words(value: Any) -> str | None:
    """A field's text, when it is only text and nothing slotted in."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        inner = value.get("Value")
        if isinstance(inner, str):
            return inner
        if isinstance(inner, dict) and not inner.get("attachmentsByRange"):
            said = inner.get("string")
            if isinstance(said, str):
                return said
    return None


def _summary(value: Any) -> str:
    """A line standing for something that cannot be edited here."""
    if isinstance(value, dict):
        for key in ("title", "displayString", "identifier"):
            found = value.get(key)
            if isinstance(found, dict):
                found = found.get("key")
            if isinstance(found, str) and found:
                return found[:80]
        return "…"
    if isinstance(value, (list, tuple)):
        return f"{len(value)} items"
    if isinstance(value, bytes):
        return f"{len(value)} bytes"
    return str(value)[:80]


def flow_of(action: dict[str, Any]) -> dict[str, Any] | None:
    """Whether this action opens, divides or closes a block.

    An If is three actions, not one: an opening, sometimes an
    Otherwise, and a close, all three carrying the same grouping
    identifier. The same goes for a Repeat and for a menu. Those two
    keys are structural — changing either is how a block ends up
    without its other half — so they are not offered for editing,
    but what they say is how the panel can lay the list out the way
    the Shortcuts app does rather than as twenty actions in a row.
    """
    parameters = action.get("WFWorkflowActionParameters")
    if not isinstance(parameters, dict):
        return None
    mode = parameters.get("WFControlFlowMode")
    if not isinstance(mode, int) or isinstance(mode, bool):
        return None
    group = parameters.get("GroupingIdentifier")
    return {
        "mode": int(mode),
        "group": str(group)[:64] if isinstance(group, str) else "",
    }


def settings_of(action: dict[str, Any],
                changed: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Every setting of a carried action, as the panel can show it.

    An action this end did not write is still an action somebody
    set up, and the Shortcuts app shows them its settings. Whatever
    is a word, a number or a yes-or-no can be changed here too;
    anything else — an entity, another action's output, a picture —
    is named and left alone, because this end cannot offer a sound
    way to pick a new one.
    """
    parameters = action.get("WFWorkflowActionParameters")
    if not isinstance(parameters, dict):
        return []
    over = changed or {}
    shown: list[dict[str, Any]] = []
    for key in sorted(parameters):
        if key in STRUCTURAL:
            continue
        value = parameters[key]
        if isinstance(value, bool):
            kind, held = "switch", bool(over.get(key, value))
        elif isinstance(value, (int, float)):
            kind, held = "number", over.get(key, value)
        else:
            words = _only_words(value)
            if words is None:
                shown.append({"key": key, "label": label_for(key),
                              "type": "fixed", "value": _summary(value)})
                continue
            kind, held = "text", str(over.get(key, words))
        shown.append({"key": key, "label": label_for(key),
                      "type": kind, "value": held})
    return shown


def dressed(action: dict[str, Any],
            changed: Any) -> dict[str, Any]:
    """A carried action with the settings somebody changed applied.

    Only over a setting that was already there and already of that
    sort: a word stays a word, a number a number. Anything that was
    a reference to an entity or to another action's output is left
    exactly as it was, whatever arrives claiming otherwise.
    """
    if not isinstance(changed, dict) or not changed:
        return action
    parameters = action.get("WFWorkflowActionParameters")
    if not isinstance(parameters, dict):
        return action
    fresh = dict(parameters)
    for key, value in changed.items():
        if key in STRUCTURAL or key not in parameters:
            continue
        was = parameters[key]
        if isinstance(was, bool):
            if isinstance(value, bool):
                fresh[key] = value
        elif isinstance(was, (int, float)):
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                fresh[key] = value
        elif _only_words(was) is not None and isinstance(value, str):
            # Written back the way it was held: a bare string stays
            # bare, and one in Apple's envelope keeps its envelope.
            if isinstance(was, str):
                fresh[key] = value
            else:
                fresh[key] = text(value)
    return {**action, "WFWorkflowActionParameters": fresh}


def app_entity(identifier: str, title: str, subtitle: str = "") -> dict[str, Any]:
    """A reference to something the app owns — a server, an action.

    An App Intent takes these by identifier; the title and subtitle
    are only what the Shortcuts editor shows before the app has been
    asked to describe the real thing.
    """
    value: dict[str, Any] = {
        "identifier": identifier,
        "title": {"key": title},
    }
    if subtitle:
        value["subtitle"] = {"key": subtitle}
    return value


def app_intent(identifier: str,
               parameters: dict[str, Any]) -> dict[str, Any]:
    """One of an app's actions, as a shortcut entry.

    The descriptor is not decoration: without it the Shortcuts app has
    no app to attach the entry to, and shows "Unknown Action".
    """
    return {
        "WFWorkflowActionIdentifier": f"{HA_APP}.{identifier}",
        "WFWorkflowActionParameters": {
            "AppIntentDescriptor": {
                "TeamIdentifier": HA_TEAM,
                "BundleIdentifier": HA_APP,
                "Name": HA_APP_NAME,
                "AppIntentIdentifier": identifier,
            },
            "UUID": str(uuid.uuid4()),
            **parameters,
        },
    }


def dictionary(pairs: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """A Shortcuts dictionary, the way the app serialises one."""
    return {
        "Value": {
            "WFDictionaryFieldValueItems": [
                {"WFItemType": 0, "WFKey": text(key), "WFValue": value}
                for key, value in pairs.items()
            ]
        },
        "WFSerializationType": "WFDictionaryFieldValue",
    }


def variable(name: str, as_text: bool = False) -> dict[str, Any]:
    """A named variable, handed whole to an action.

    `as_text` asks the Shortcuts app to read it as a string. That
    matters for a file: a file holds bytes until something says to
    treat them as text, and a condition tested against an unread file
    matches nothing at all, quietly.
    """
    value: dict[str, Any] = {"Type": "Variable", "VariableName": name}
    if as_text:
        value["Aggrandizements"] = [{
            "Type": "WFCoercionVariableAggrandizement",
            "CoercionItemClass": "WFStringContentItem",
        }]
    return {"Value": value, "WFSerializationType": "WFTextTokenAttachment"}


def keep(name: str, value: dict[str, Any]) -> dict[str, Any]:
    """Put something in a variable, replacing whatever was there."""
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.setvariable",
        "WFWorkflowActionParameters": {
            "WFVariableName": name,
            "WFInput": value,
            "UUID": str(uuid.uuid4()),
        },
    }


def add_to(name: str, value: dict[str, Any]) -> dict[str, Any]:
    """Add something to a variable, which makes it a list."""
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.appendvariable",
        "WFWorkflowActionParameters": {
            "WFVariableName": name,
            "WFInput": value,
            "UUID": str(uuid.uuid4()),
        },
    }


# Reading one shortcut from inside another takes two conversions, both
# Apple's own. A shortcut is a file as far as the Shortcuts app is
# concerned, so it converts to a property list — its actual source —
# and that converts to JSON, which is text and can be searched.
#
# Neither is documented by Apple. Both are what the community's
# shortcut-reading tools have run on for years, which is the only
# evidence there is for anything in this format.
PLIST_FILE = "com.apple.property-list"
JSON_FILE = "public.json"

# What a condition tests. Apple writes these as numbers; 99 is
# "contains", and is how a shortcut is read for a trace of the Home
# Assistant app.
CONTAINS = 99
# And the one that asks whether a thing is exactly that thing.
IS = 4
# And the one that asks about the start of a piece of text,
# which is what checking an address needs: "contains" is true
# of https://elsewhere.example/?x=https://here/ as well.
BEGINS_WITH = 8

# The output every "get file of type" hands on.
FILE_OUT = "File of Type"


def as_file(kind: str, source: dict[str, Any],
            identifier: str) -> dict[str, Any]:
    """Read the input as a file of the given type."""
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.gettypeaction",
        "WFWorkflowActionParameters": {
            "WFFileType": kind,
            "WFInput": source,
            "UUID": identifier,
        },
    }


def for_each(group: str, over: dict[str, Any]) -> dict[str, Any]:
    """Open a loop over a list. `ITEM` names the one in hand."""
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.repeat.each",
        "WFWorkflowActionParameters": {
            "GroupingIdentifier": group,
            "WFControlFlowMode": 0,
            "WFInput": over,
        },
    }


# What the Shortcuts app calls the item a loop is holding.
ITEM = "Repeat Item"


def when_contains(group: str, probe: dict[str, Any],
                  needle: Any) -> dict[str, Any]:
    """Open a branch taken only when `probe` contains `needle`.

    The input is wrapped twice over: a condition does not take an
    attachment the way every other action does, it takes a holder
    saying what kind of thing is being tested and then the attachment.
    """
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
        "WFWorkflowActionParameters": {
            "GroupingIdentifier": group,
            "WFControlFlowMode": 0,
            "WFCondition": CONTAINS,
            "WFConditionalActionString": needle,
            "WFInput": {"Type": "Variable", "Variable": probe},
            "UUID": str(uuid.uuid4()),
        },
    }


def closes(identifier: str, group: str) -> dict[str, Any]:
    """Shut a block. The identifier has to match the one that opened
    it, or the Shortcuts app reads the file as a loop that never
    ends."""
    return {
        "WFWorkflowActionIdentifier": identifier,
        "WFWorkflowActionParameters": {
            "GroupingIdentifier": group,
            "WFControlFlowMode": 2,
            "UUID": str(uuid.uuid4()),
        },
    }


@dataclass
class Question:
    """A value asked for at launch — on screen, or by Siri.

    The name is the handle used to drop the answer into the JSON sent
    to Home Assistant, written as `{name}`.
    """

    name: str
    prompt: str
    # "Number" brings up the numeric keypad and tells Siri a number is
    # expected; "Text" accepts anything.
    input_type: str = "Number"
    default: str | None = None
    # The identifier this question had on the phone, if it came from
    # one. Kept so that an action carried through untouched, which
    # may well be reading this answer, still finds it.
    origin: str = ""

    def action(self, identifier: str) -> dict[str, Any]:
        parameters: dict[str, Any] = {
            "WFAskActionPrompt": self.prompt,
            "WFInputType": self.input_type,
            "UUID": identifier,
        }
        if self.default is not None:
            parameters["WFAskActionDefaultAnswer"] = self.default
        return {
            "WFWorkflowActionIdentifier": "is.workflow.actions.ask",
            "WFWorkflowActionParameters": parameters,
        }


# What a step is. A shortcut on a phone is not only Home Assistant
# actions: it says things out loud, waits, puts a notification up.
# Refusing those made this end useless for most of what people
# actually build, so they are written here too — and anything beyond
# them is carried through exactly as it came, rather than dropped.
CALL = "call"
SPEAK = "speak"
TEXT = "text"
WAIT = "wait"
NOTIFY = "notify"
KEEP = "keep"
# The phone's own blocks, which are three actions in a file and one
# thing on screen. Reading them was not enough: a shortcut that has
# to ask a question and then do one thing or another cannot be built
# here at all unless this end can write an If.
IF = "if"
OTHERWISE = "otherwise"
ENDIF = "endif"
REPEAT = "repeat"
ENDREPEAT = "endrepeat"
COMMENT = "comment"
STOP = "stop"
# Any other action of the phone's own, named by its identifier and
# filled in from the table that says what settings it takes.
NATIVE = "native"

# Which action makes each part, and which part it is. A block is held
# together by its grouping identifier and by nothing else, so the
# three parts have to agree on one.
BLOCK_SHAPE = {
    IF: ("is.workflow.actions.conditional", 0),
    OTHERWISE: ("is.workflow.actions.conditional", 1),
    ENDIF: ("is.workflow.actions.conditional", 2),
    REPEAT: ("is.workflow.actions.repeat.count", 0),
    ENDREPEAT: ("is.workflow.actions.repeat.count", 2),
}

# The comparisons Apple writes as numbers, and the ones among them
# that compare a number rather than a word.
COMPARISONS = frozenset({0, 1, 2, 3, 4, 5, 8, 9, 99, 100, 101, 999, 1003})
NUMERIC = frozenset({0, 1, 2, 3, 1003})
# Having any value at all, or none: nothing is compared with.
BARE = frozenset({100, 101})


@dataclass
class Step:
    """One thing the shortcut does.

    For a `call`, `action` is "domain.service" as in Home Assistant's
    developer tools, and `payload` the JSON sent with it, where
    `{name}` is replaced by the answer to the question of that name.

    The other kinds are the iPhone's own actions. `data` holds what
    each needs, and for `keep` it holds the action exactly as it came
    off the phone — written back out untouched, because this end
    understanding an action is not a condition of keeping it.
    """

    action: str = ""
    payload: str = "{}"
    # What the Shortcuts editor shows for it before the app has been
    # asked. Empty means the action's own name.
    label: str = ""
    kind: str = CALL
    data: dict[str, Any] = field(default_factory=dict)
    # The identifier this action had on the phone, when it came from
    # one. Reusing it is what keeps a later action's reference to
    # this one's output pointing at the same place.
    origin: str = ""


@dataclass
class Shortcut:
    """A shortcut to build: a name, and the steps it runs in order.

    Every question is asked once, before any step runs. So a single
    answer can be used by several of them, and Siri holds one
    conversation rather than one per action.
    """

    name: str
    steps: list[Step] = field(default_factory=list)
    questions: list[Question] = field(default_factory=list)
    server: str | None = None
    # What that server is called. Shown in the Shortcuts editor until
    # the app has been asked to describe the real one, so it costs
    # nothing to be wrong — and everything to be meaningless. A house
    # that named its instance should read its own name there, not the
    # name of the application.
    server_name: str | None = None
    # The tile's glyph and colour in the Shortcuts app.
    glyph: int = 59511
    colour: int = 4274264319
    # Visible feedback reassures when launching from the home screen.
    # Run by Siri, she reads the result out instead.
    show_result: bool = True

    def _payload_value(self, payload: str,
                       ids: dict[str, str]) -> dict[str, Any]:
        """One step's JSON payload, with the answers slotted in."""
        parts: list[str | tuple[str, str]] = []
        rest = payload
        while rest:
            found = _next_slot(rest, ids)
            if found is None:
                parts.append(rest)
                break
            before, name, rest = found
            if before:
                parts.append(before)
            parts.append((ids[name], "Provided Input"))
        return token_text(parts)

    def _words_value(self, words: str,
                     ids: dict[str, str]) -> dict[str, Any]:
        """A piece of text with the answers slotted into it.

        The same `{name}` as a payload uses, so that what Siri was
        told can be said back out loud or written into a
        notification without anybody learning a second notation.
        """
        return self._payload_value(words, ids)

    def _phone_actions(self, step: Step,
                       ids: dict[str, str]) -> list[dict[str, Any]]:
        """The iPhone's own actions, as this end writes them."""
        data = step.data or {}
        identifier = step.origin or str(uuid.uuid4())

        if step.kind == KEEP:
            # As it came, with whatever was changed here laid over
            # the top. Rewriting the rest of an action this end does
            # not understand is how half a shortcut goes missing.
            kept = carried(data.get("plist"))
            if not kept:
                return []
            return [dressed(kept, data.get("set"))]

        if step.kind == TEXT:
            return [{
                "WFWorkflowActionIdentifier": "is.workflow.actions.gettext",
                "WFWorkflowActionParameters": {
                    "WFTextActionText": self._words_value(
                        str(data.get("text", "")), ids),
                    "UUID": identifier,
                },
            }]

        if step.kind == SPEAK:
            # One action, with the words its own, which is what the
            # Shortcuts app writes when somebody adds Speak Text on
            # the phone. An earlier version of this built the pair
            # the documentation describes — a Text action feeding
            # it — which worked but matched nothing on any phone.
            spoken: dict[str, Any] = {
                "UUID": identifier,
                "WFText": self._words_value(str(data.get("text", "")), ids),
                "WFSpeakTextWait": bool(data.get("wait", True)),
            }
            language = str(data.get("language", "") or "")
            if language:
                spoken["WFSpeakTextLanguage"] = language
            voice = str(data.get("voice", "") or "")
            if voice:
                spoken["WFSpeakTextVoice"] = voice
            for key, name in (("rate", "WFSpeakTextRate"),
                              ("pitch", "WFSpeakTextPitch")):
                if data.get(key) not in (None, ""):
                    try:
                        spoken[name] = float(data[key])
                    except (TypeError, ValueError):
                        pass
            return [{
                "WFWorkflowActionIdentifier": "is.workflow.actions.speaktext",
                "WFWorkflowActionParameters": spoken,
            }]

        if step.kind == WAIT:
            try:
                seconds: float = float(data.get("seconds", 1))
            except (TypeError, ValueError):
                seconds = 1.0
            return [{
                "WFWorkflowActionIdentifier": "is.workflow.actions.delay",
                "WFWorkflowActionParameters": {
                    "WFDelayTime": seconds,
                    "UUID": identifier,
                },
            }]

        if step.kind == NOTIFY:
            return [{
                "WFWorkflowActionIdentifier":
                    "is.workflow.actions.notification",
                "WFWorkflowActionParameters": {
                    "WFNotificationActionTitle": self._words_value(
                        str(data.get("title", "")), ids),
                    "WFNotificationActionBody": self._words_value(
                        str(data.get("body", "")), ids),
                    "WFNotificationActionSound": bool(data.get("sound", True)),
                    "UUID": identifier,
                },
            }]

        if step.kind in BLOCK_SHAPE:
            return [self._block(step, ids, identifier)]

        if step.kind == COMMENT:
            return [{
                "WFWorkflowActionIdentifier": "is.workflow.actions.comment",
                "WFWorkflowActionParameters": {
                    "WFCommentActionText": str(data.get("text", "")),
                    "UUID": identifier,
                },
            }]

        if step.kind == STOP:
            return [{
                "WFWorkflowActionIdentifier": "is.workflow.actions.exit",
                "WFWorkflowActionParameters": {"UUID": identifier},
            }]

        if step.kind == NATIVE:
            return self._native(step, ids, identifier)

        return []

    def _native(self, step: Step, ids: dict[str, str],
                identifier: str) -> list[dict[str, Any]]:
        """One of the phone's own actions, as the table describes it.

        Only the settings the table knows are written, and only the
        ones that were actually given a value: Shortcuts leaves every
        default out of the file, and writing an empty string where the
        app would have written nothing is how an action ends up doing
        nothing at all.
        """
        data = step.data or {}
        which = str(data.get("identifier", ""))
        if not natives.known(which):
            return []
        given = data.get("values")
        given = given if isinstance(given, dict) else {}
        parameters: dict[str, Any] = {"UUID": identifier}
        for setting in natives.fields(which):
            key = setting["key"]
            if key not in given:
                continue
            value = given[key]
            sort = setting["sort"]
            if sort == natives.SWITCH:
                parameters[key] = bool(value)
                continue
            if value in (None, ""):
                continue
            if sort == natives.NUMBER:
                try:
                    amount = float(value)
                except (TypeError, ValueError):
                    continue
                parameters[key] = (int(amount) if setting["whole"]
                                   else amount)
                continue
            if sort == natives.CHOICE:
                if str(value) in setting["choices"]:
                    parameters[key] = str(value)
                continue
            if sort == natives.WORDS:
                parameters[key] = self._words_value(str(value), ids)
                continue
            parameters[key] = str(value)
        return [{"WFWorkflowActionIdentifier": which,
                 "WFWorkflowActionParameters": parameters}]

    def _block(self, step: Step, ids: dict[str, str],
               identifier: str) -> dict[str, Any]:
        """One part of a block: If, Otherwise, End If, Repeat, End.

        The grouping identifier is the whole of what ties the parts
        together; written without a matching one the Shortcuts app
        reads the file as a block that never ends.
        """
        data = step.data or {}
        which, mode = BLOCK_SHAPE[step.kind]
        group = str(data.get("group") or "") or str(uuid.uuid4())
        parameters: dict[str, Any] = {
            "GroupingIdentifier": group,
            "WFControlFlowMode": mode,
            "UUID": identifier,
        }

        if step.kind == IF:
            condition = data.get("condition", 4)
            try:
                condition = int(condition)
            except (TypeError, ValueError):
                condition = 4
            if condition not in COMPARISONS:
                condition = 4
            parameters["WFCondition"] = condition

            # What is compared. An answer given at the start, or a
            # variable by name — and if neither is named, nothing at
            # all, which is how the Shortcuts app itself leaves an If
            # that takes whatever the action before it produced.
            asked = str(data.get("ask", "") or "")
            named = str(data.get("variable", "") or "")
            probe = None
            if asked and asked in ids:
                probe = action_output(ids[asked], "Provided Input")
            elif named:
                probe = variable(named, as_text=True)
            if probe is not None:
                parameters["WFInput"] = {"Type": "Variable",
                                         "Variable": probe}

            if condition not in BARE:
                value = data.get("value", "")
                if condition in NUMERIC:
                    try:
                        parameters["WFNumberValue"] = float(value)
                    except (TypeError, ValueError):
                        parameters["WFNumberValue"] = 0.0
                else:
                    parameters["WFConditionalActionString"] = \
                        self._words_value(str(value), ids)

        if step.kind == REPEAT:
            try:
                times = int(data.get("times", 2))
            except (TypeError, ValueError):
                times = 2
            parameters["WFRepeatCount"] = max(1, times)

        return {"WFWorkflowActionIdentifier": which,
                "WFWorkflowActionParameters": parameters}

    def actions(self) -> list[dict[str, Any]]:
        built: list[dict[str, Any]] = []
        ids: dict[str, str] = {}

        # Every question first, so that one answer can serve several
        # steps and Siri asks for it once rather than once per action.
        for question in self.questions:
            # The identifier it had on the phone, when it had one:
            # an action carried through untouched may be reading this
            # answer, and it names it by that identifier.
            identifier = question.origin or str(uuid.uuid4())
            ids[question.name] = identifier
            built.append(question.action(identifier))

        server = self.server or SERVER_ID
        called = self.server_name or HA_APP_NAME
        for step in self.steps:
            if step.kind != CALL:
                built.extend(self._phone_actions(step, ids))
                continue
            # A shortcut off a phone goes back in the shape it came
            # in, naming the server by the identifier the app itself
            # issued. The app runs both shapes; rewriting one that
            # works into the one this end prefers is how somebody
            # ends up with a shortcut that no longer does.
            theirs = step.data or {}
            mine = str(theirs.get("server", "")) or server
            if theirs.get("shape") == "plain":
                parameters: dict[str, Any] = {
                    "service": step.action,
                    "payload": self._payload_value(step.payload, ids),
                    "server": {
                        "identifier": mine,
                        "displayString": str(
                            theirs.get("server_label", "")) or called,
                    },
                    "ShowWhenRun": False,
                }
            else:
                parameters = {
                    "server": app_entity(mine, str(
                        theirs.get("server_label", "")) or called),
                    # The action is a thing the app owns, not a
                    # string: "<server>::<domain>.<service>" is the
                    # identifier it files them under, and the one it
                    # can rebuild an action from when the server is
                    # out of reach.
                    "action": app_entity(
                        f"{mine}::{step.action}",
                        step.label or step.action, step.action),
                    "payload": self._payload_value(step.payload, ids),
                }
            if step.origin:
                parameters["UUID"] = step.origin
            built.append(app_intent(PERFORM_ACTION, parameters))

        if self.show_result:
            # The slot carries the previous action's result, which is
            # the last step's: the one worth reading back.
            built.append({
                "WFWorkflowActionIdentifier":
                    "is.workflow.actions.showresult",
                "WFWorkflowActionParameters": {"Text": text(SLOT)},
            })

        return built

    def plist(self) -> dict[str, Any]:
        return shortcut_plist(self.actions(), self.glyph, self.colour)

    def to_bytes(self) -> bytes:
        return plist_bytes(self.plist())


def _next_slot(source: str, ids: dict[str, str]) -> tuple[str, str, str] | None:
    """Find the next `{name}` that matches a question."""
    position = 0
    while True:
        opening = source.find("{", position)
        if opening == -1:
            return None
        closing = source.find("}", opening)
        if closing == -1:
            return None
        name = source[opening + 1:closing]
        if name in ids:
            return source[:opening], name, source[closing + 1:]
        position = opening + 1


# When the reporting shortcut should run by itself. Deep enough into
# the night that nobody is holding the phone, and not on the hour,
# where everything else in the world is already scheduled.
REPORT_HOUR = 3
REPORT_MINUTE = 17


def nightly_trigger(hour: int = REPORT_HOUR,
                    minute: int = REPORT_MINUTE,
                    where: str = "") -> list[dict[str, Any]]:
    """An automation that runs this shortcut at a time each day.

    Carried inside the file as `WFWorkflowTriggers`, which iOS 27
    reads on import. Before it, an automation was the one thing that
    could not be installed: Apple let a shortcut be shared and an
    automation never, so this integration wrote the steps out in a
    comment and asked people to tap them in.

    The shape is what real exports carry — a trigger identifier, the
    time, and an identifier of its own. The recurrence is deliberately
    not in there: exports leave it out, the phone's own default is
    every day, and inventing a key for it would be inventing.

    Only the time of day is ours to say. The date it is written
    against is never read, which is why it is a fixed one rather than
    today's: a file built twice should come out the same.
    """
    # The hour meant is the hour on the clock beside the bed, not the
    # one in Greenwich. A phone that was sent 03:17 written as UTC
    # showed it back as 04:17, having read the date and converted it:
    # the components are what it displays, the date is what it
    # converts. So both are written, and they agree.
    zone = timezone.utc
    if where:
        try:
            zone = ZoneInfo(where)
        except ZoneInfoNotFoundError:
            zone = timezone.utc
    local = datetime(2026, 1, 1, hour, minute, tzinfo=zone)
    return [{
        "WFTriggerIdentifier": "WFTimeOfDayTrigger",
        "WFTriggerSerializedParameters": {
            "WFTime": local.astimezone(timezone.utc).replace(tzinfo=None),
            # Added by the phone itself when it saves one of these,
            # and read back off a real automation rather than guessed.
            "WFTimeComponents": {"hour": hour, "minute": minute},
        },
        "WFTriggerUUID": str(uuid.uuid4()).upper(),
    }]


def when_shortcuts_opens() -> list[dict[str, Any]]:
    """An automation that runs this shortcut whenever the Shortcuts
    app comes to the front.

    Which is exactly what happens the moment somebody taps Add: the
    app takes the screen to show what it has just added, and in doing
    so ends the run that offered it. This turns that interruption
    into the thing that starts the next one — tap Add, the app comes
    up, the shortcut runs again, the next one is offered. Nothing to
    find and nothing to tap but Add.

    Opening the app for any other reason costs nothing: the run asks
    this server what is waiting and is told nothing unless somebody
    pressed the button within the last ten minutes.

    `WFAppInFocusTrigger` with `WFSelectedApps` is the shape iOS 27's
    own exports carry. The state is left out, because an export of
    "is opened" carries no state key and writing one would be writing
    a key nobody has seen.
    """
    return [{
        "WFTriggerIdentifier": "WFAppInFocusTrigger",
        "WFTriggerSerializedParameters": {
            "WFSelectedApps": [{
                "BundleIdentifier": SHORTCUTS_APP,
                "Name": SHORTCUTS_APP_NAME,
                "TeamIdentifier": APPLE_TEAM,
            }],
        },
        "WFTriggerUUID": str(uuid.uuid4()).upper(),
    }]


# What the one shortcut this integration installs is ever handed: an
# address, as text. Declaring the other sixteen kinds of content made
# its first card read "Receive App Store Apps and 16 more", which is a
# promise about photos and contacts that nothing here keeps.
TEXT_ONLY = ["WFStringContentItem"]


def shortcut_plist(actions: list[dict[str, Any]], glyph: int = 59511,
                   colour: int = 4274264319,
                   triggers: list[dict[str, Any]] | None = None,
                   takes: list[str] | None = None,
                   ) -> dict[str, Any]:
    """The envelope every shortcut shares."""
    made: dict[str, Any] = {
        "WFWorkflowClientVersion": CLIENT_VERSION,
        "WFWorkflowClientRelease": CLIENT_RELEASE,
        "WFWorkflowMinimumClientVersion": MINIMUM_CLIENT_VERSION,
        "WFWorkflowMinimumClientVersionString": str(MINIMUM_CLIENT_VERSION),
        "WFWorkflowIcon": {
            "WFWorkflowIconStartColor": colour,
            "WFWorkflowIconGlyphNumber": glyph,
        },
        "WFWorkflowImportQuestions": [],
        "WFWorkflowTypes": ["NCWidget", "WatchKit"],
        "WFWorkflowInputContentItemClasses": takes or INPUT_CLASSES,
        "WFWorkflowActions": actions,
    }
    if takes:
        # True of the one shortcut here that reads what it was handed.
        # The phone writes this itself when it saves such a shortcut;
        # writing it here saves the phone the correction.
        made["WFWorkflowHasShortcutInputVariables"] = True
    if triggers:
        # A phone older than iOS 27 has no idea what this key is and
        # ignores it, which is why it can go to every phone rather
        # than only to the ones known to be new enough.
        made["WFWorkflowTriggers"] = triggers
    return made


# The other intent this integration uses: firing an event, whose two
# parameters are plain strings. Same rule as "Perform action" — the
# identifier is the older SiriKit intent's class name.
FIRE_EVENT = "FireEventIntent"


# What the shortcut says at the top of itself, in the Shortcuts
# editor. An automation cannot be installed: Apple lets a shortcut be
# shared and an automation never, so the one part nobody can do for
# anybody is written down where the person who has to do it is
# already looking. It is Apple's own suggested way round this.
#
# In the server's language, because the person reading it is the one
# who set that language — the menu names stay in English only where
# iOS itself may well show them in another, and the arrows carry the
# path either way.
HOW_TO_AUTOMATE = {
    "en": ("To have this run on its own, make an automation for it. "
           "Apple does not let one be installed, so this is the one "
           "part that has to be tapped in by hand, once:\n\n"
           "Shortcuts \u2192 Automation \u2192 + \u2192 Time of Day "
           "\u2192 pick a time, Daily \u2192 Run Immediately, and turn "
           "Notify When Run off \u2192 Next \u2192 New Blank Automation "
           "\u2192 add Run Shortcut and choose this one.\n\n"
           "Home Assistant then has the list as of this morning "
           "without anybody opening anything."),
    "fr": ("Pour que ceci se lance tout seul, faites-en une "
           "automatisation. Apple ne permet pas d'en installer une : "
           "c'est la seule partie \u00e0 saisir \u00e0 la main, une "
           "fois :\n\n"
           "Raccourcis \u2192 Automatisation \u2192 + \u2192 Heure de "
           "la journ\u00e9e \u2192 choisissez une heure, Chaque jour "
           "\u2192 Ex\u00e9cuter imm\u00e9diatement, et d\u00e9sactivez "
           "Avertir \u00e0 l'ex\u00e9cution \u2192 Suivant \u2192 "
           "Nouvelle automatisation vide \u2192 ajoutez Ex\u00e9cuter "
           "le raccourci et choisissez celui-ci.\n\n"
           "Home Assistant a alors la liste du matin m\u00eame sans "
           "que personne n'ouvre quoi que ce soit."),
    "de": ("Damit dies von allein l\u00e4uft, machen Sie eine "
           "Automation daraus. Apple l\u00e4sst keine installieren, "
           "das ist der eine Teil, der einmal von Hand eingetippt "
           "werden muss:\n\n"
           "Kurzbefehle \u2192 Automation \u2192 + \u2192 Tageszeit "
           "\u2192 Zeit w\u00e4hlen, T\u00e4glich \u2192 Sofort "
           "ausf\u00fchren, und Bei Ausf\u00fchrung mitteilen "
           "ausschalten \u2192 Weiter \u2192 Neue leere Automation "
           "\u2192 Kurzbefehl ausf\u00fchren hinzuf\u00fcgen und diesen "
           "w\u00e4hlen.\n\n"
           "Home Assistant hat die Liste dann vom selben Morgen, ohne "
           "dass jemand etwas \u00f6ffnet."),
    "es": ("Para que esto se ejecute solo, haz una automatizaci\u00f3n. "
           "Apple no deja instalar ninguna: es la \u00fanica parte que "
           "hay que teclear a mano, una vez:\n\n"
           "Atajos \u2192 Automatizaci\u00f3n \u2192 + \u2192 Hora del "
           "d\u00eda \u2192 elige una hora, Diariamente \u2192 Ejecutar "
           "inmediatamente, y desactiva Notificar al ejecutar \u2192 "
           "Siguiente \u2192 Nueva automatizaci\u00f3n vac\u00eda "
           "\u2192 a\u00f1ade Ejecutar atajo y elige este.\n\n"
           "Home Assistant tendr\u00e1 la lista de esa misma "
           "ma\u00f1ana sin que nadie abra nada."),
    "it": ("Perch\u00e9 parta da solo, fanne un'automazione. Apple non "
           "permette di installarne una: \u00e8 l'unica parte da "
           "digitare a mano, una volta:\n\n"
           "Comandi rapidi \u2192 Automazione \u2192 + \u2192 Ora del "
           "giorno \u2192 scegli un'ora, Ogni giorno \u2192 Esegui "
           "subito, e disattiva Avvisa all'esecuzione \u2192 Avanti "
           "\u2192 Nuova automazione vuota \u2192 aggiungi Esegui "
           "comando rapido e scegli questo.\n\n"
           "Home Assistant avr\u00e0 cos\u00ec l'elenco della mattina "
           "stessa senza che nessuno apra niente."),
    "nl": ("Maak er een automatisering van om dit vanzelf te laten "
           "draaien. Apple laat er geen installeren: dit is het enige "
           "dat \u00e9\u00e9n keer met de hand moet:\n\n"
           "Opdrachten \u2192 Automatisering \u2192 + \u2192 Tijdstip "
           "\u2192 kies een tijd, Dagelijks \u2192 Voer direct uit, en "
           "zet Meld bij uitvoering uit \u2192 Volgende \u2192 Nieuwe "
           "lege automatisering \u2192 voeg Voer opdracht uit toe en "
           "kies deze.\n\n"
           "Home Assistant heeft de lijst dan van dezelfde ochtend, "
           "zonder dat iemand iets opent."),
    "pt": ("Para isto correr sozinho, fa\u00e7a uma automa\u00e7\u00e3o. "
           "A Apple n\u00e3o deixa instalar nenhuma: \u00e9 a \u00fanica "
           "parte a escrever \u00e0 m\u00e3o, uma vez:\n\n"
           "Atalhos \u2192 Automa\u00e7\u00e3o \u2192 + \u2192 Hora do "
           "dia \u2192 escolha uma hora, Diariamente \u2192 Executar "
           "imediatamente, e desligue Notificar ao executar \u2192 "
           "Seguinte \u2192 Nova automa\u00e7\u00e3o vazia \u2192 "
           "adicione Executar atalho e escolha este.\n\n"
           "O Home Assistant fica com a lista dessa mesma manh\u00e3 "
           "sem ningu\u00e9m abrir nada."),
    "pl": ("\u017beby uruchamia\u0142 si\u0119 sam, zr\u00f3b z tego "
           "automatyzacj\u0119. Apple nie pozwala jej zainstalowa\u0107 "
           "\u2014 to jedyna cz\u0119\u015b\u0107 do wyklikania "
           "r\u0119cznie, raz:\n\n"
           "Skr\u00f3ty \u2192 Automatyzacja \u2192 + \u2192 Pora dnia "
           "\u2192 wybierz godzin\u0119, Codziennie \u2192 Uruchom od "
           "razu, i wy\u0142\u0105cz Powiadom po uruchomieniu \u2192 "
           "Dalej \u2192 Nowa pusta automatyzacja \u2192 dodaj Uruchom "
           "skr\u00f3t i wybierz ten.\n\n"
           "Home Assistant ma wtedy list\u0119 z tego samego ranka, "
           "bez otwierania czegokolwiek."),
    "cs": ("Aby se spou\u0161t\u011bl s\u00e1m, ud\u011blejte z toho "
           "automatizaci. Apple \u017e\u00e1dnou nainstalovat "
           "nenech\u00e1 \u2014 tohle je jedin\u00e1 \u010d\u00e1st, "
           "kterou je t\u0159eba jednou naklikat:\n\n"
           "Zkratky \u2192 Automatizace \u2192 + \u2192 Denn\u00ed doba "
           "\u2192 vyberte \u010das, Denn\u011b \u2192 Spustit ihned, a "
           "vypn\u011bte Upozornit p\u0159i spu\u0161t\u011bn\u00ed "
           "\u2192 Dal\u0161\u00ed \u2192 Nov\u00e1 pr\u00e1zdn\u00e1 "
           "automatizace \u2192 p\u0159idejte Spustit zkratku a vyberte "
           "tuto.\n\n"
           "Home Assistant pak m\u00e1 seznam z t\u00e9ho\u017e "
           "r\u00e1na, ani\u017e by kdokoli n\u011bco otev\u0159el."),
    "sk": ("Aby sa spú\u0161\u0165al s\u00e1m, urobte z toho "
           "automatiz\u00e1ciu. Apple \u017eiadnu nain\u0161talova\u0165 "
           "nenech\u00e1 \u2014 toto je jedin\u00e1 \u010das\u0165, "
           "ktor\u00fa treba raz naklika\u0165:\n\n"
           "Skratky \u2192 Automatiz\u00e1cia \u2192 + \u2192 "
           "Den\u006en\u00fd \u010das \u2192 vyberte \u010das, Denne "
           "\u2192 Spusti\u0165 ihne\u010f, a vypnite Upozorni\u0165 "
           "pri spusten\u00ed \u2192 \u010ealej \u2192 Nov\u00e1 "
           "pr\u00e1zdna automatiz\u00e1cia \u2192 pridajte "
           "Spusti\u0165 skratku a vyberte t\u00fato.\n\n"
           "Home Assistant tak m\u00e1 zoznam z toho ist\u00e9ho "
           "r\u00e1na bez toho, aby niekto nie\u010do otv\u00e1ral."),
    "da": ("Lav en automatisering, s\u00e5 denne k\u00f8rer af sig "
           "selv. Apple lader ingen installere \u2014 det er den ene "
           "del, der skal trykkes ind i h\u00e5nden, \u00e9n gang:\n\n"
           "Genveje \u2192 Automatisering \u2192 + \u2192 Tidspunkt "
           "\u2192 v\u00e6lg et tidspunkt, Dagligt \u2192 K\u00f8r "
           "straks, og sl\u00e5 Giv besked ved k\u00f8rsel fra \u2192 "
           "N\u00e6ste \u2192 Ny tom automatisering \u2192 tilf\u00f8j "
           "K\u00f8r genvej og v\u00e6lg denne.\n\n"
           "S\u00e5 har Home Assistant listen fra samme morgen, uden "
           "at nogen \u00e5bner noget."),
    "nb": ("Lag en automasjon, s\u00e5 kj\u00f8rer denne av seg selv. "
           "Apple lar ingen installeres \u2014 det er den ene delen "
           "som m\u00e5 trykkes inn for h\u00e5nd, \u00e9n gang:\n\n"
           "Snarveier \u2192 Automasjon \u2192 + \u2192 Tidspunkt "
           "\u2192 velg et tidspunkt, Daglig \u2192 Kj\u00f8r "
           "umiddelbart, og sl\u00e5 av Varsle ved kj\u00f8ring \u2192 "
           "Neste \u2192 Ny tom automasjon \u2192 legg til Kj\u00f8r "
           "snarvei og velg denne.\n\n"
           "Da har Home Assistant lista fra samme morgen, uten at noen "
           "\u00e5pner noe."),
    "sv": ("G\u00f6r en automation, s\u00e5 k\u00f6rs den h\u00e4r av "
           "sig sj\u00e4lv. Apple l\u00e5ter ingen installeras \u2014 "
           "det \u00e4r den enda delen som m\u00e5ste knappas in "
           "f\u00f6r hand, en g\u00e5ng:\n\n"
           "Genv\u00e4gar \u2192 Automation \u2192 + \u2192 Tid "
           "p\u00e5 dagen \u2192 v\u00e4lj en tid, Dagligen \u2192 "
           "K\u00f6r direkt, och st\u00e4ng av Avisera vid k\u00f6rning "
           "\u2192 N\u00e4sta \u2192 Ny tom automation \u2192 "
           "l\u00e4gg till K\u00f6r genv\u00e4g och v\u00e4lj den "
           "h\u00e4r.\n\n"
           "D\u00e5 har Home Assistant listan fr\u00e5n samma morgon, "
           "utan att n\u00e5gon \u00f6ppnar n\u00e5got."),
    "ru": ("\u0427\u0442\u043e\u0431\u044b \u044d\u0442\u043e "
           "\u0437\u0430\u043f\u0443\u0441\u043a\u0430\u043b\u043e\u0441"
           "\u044c \u0441\u0430\u043c\u043e, \u0441\u0434\u0435\u043b"
           "\u0430\u0439\u0442\u0435 \u0430\u0432\u0442\u043e\u043c"
           "\u0430\u0442\u0438\u0437\u0430\u0446\u0438\u044e. Apple "
           "\u043d\u0435 \u0434\u0430\u0451\u0442 \u0435\u0451 "
           "\u0443\u0441\u0442\u0430\u043d\u043e\u0432\u0438\u0442\u044c "
           "\u2014 \u044d\u0442\u043e \u0435\u0434\u0438\u043d\u0441"
           "\u0442\u0432\u0435\u043d\u043d\u043e\u0435, \u0447\u0442"
           "\u043e \u043d\u0430\u0434\u043e \u043e\u0434\u0438\u043d "
           "\u0440\u0430\u0437 \u0441\u0434\u0435\u043b\u0430\u0442"
           "\u044c \u0440\u0443\u043a\u0430\u043c\u0438:\n\n"
           "\u041a\u043e\u043c\u0430\u043d\u0434\u044b \u2192 \u0410"
           "\u0432\u0442\u043e\u043c\u0430\u0442\u0438\u0437\u0430"
           "\u0446\u0438\u044f \u2192 + \u2192 \u0412\u0440\u0435\u043c"
           "\u044f \u0441\u0443\u0442\u043e\u043a \u2192 \u0432\u044b"
           "\u0431\u0435\u0440\u0438\u0442\u0435 \u0432\u0440\u0435"
           "\u043c\u044f, \u0415\u0436\u0435\u0434\u043d\u0435\u0432"
           "\u043d\u043e \u2192 \u0417\u0430\u043f\u0443\u0441\u043a"
           "\u0430\u0442\u044c \u0441\u0440\u0430\u0437\u0443, "
           "\u0438 \u0432\u044b\u043a\u043b\u044e\u0447\u0438\u0442"
           "\u0435 \u0443\u0432\u0435\u0434\u043e\u043c\u043b\u0435"
           "\u043d\u0438\u0435 \u043e \u0437\u0430\u043f\u0443\u0441"
           "\u043a\u0435 \u2192 \u0414\u0430\u043b\u0435\u0435 \u2192 "
           "\u041d\u043e\u0432\u0430\u044f \u043f\u0443\u0441\u0442"
           "\u0430\u044f \u0430\u0432\u0442\u043e\u043c\u0430\u0442"
           "\u0438\u0437\u0430\u0446\u0438\u044f \u2192 \u0434\u043e"
           "\u0431\u0430\u0432\u044c\u0442\u0435 \u00ab\u0417\u0430"
           "\u043f\u0443\u0441\u0442\u0438\u0442\u044c \u043a\u043e"
           "\u043c\u0430\u043d\u0434\u0443\u00bb \u0438 \u0432\u044b"
           "\u0431\u0435\u0440\u0438\u0442\u0435 \u044d\u0442\u0443.\n\n"
           "\u0422\u043e\u0433\u0434\u0430 \u0443 Home Assistant "
           "\u0441\u043f\u0438\u0441\u043e\u043a \u0441 \u0442\u043e"
           "\u0433\u043e \u0436\u0435 \u0443\u0442\u0440\u0430, "
           "\u0438 \u043d\u0438\u043a\u043e\u043c\u0443 \u043d\u0438"
           "\u0447\u0435\u0433\u043e \u043d\u0435 \u043d\u0430\u0434"
           "\u043e \u043e\u0442\u043a\u0440\u044b\u0432\u0430\u0442"
           "\u044c."),
    "zh-Hans": ("\u8981\u8ba9\u5b83\u81ea\u5df1\u8dd1\uff0c\u7ed9\u5b83"
                "\u505a\u4e00\u4e2a\u81ea\u52a8\u5316\u3002\u82f9\u679c"
                "\u4e0d\u5141\u8bb8\u5b89\u88c5\u81ea\u52a8\u5316\uff0c"
                "\u8fd9\u662f\u552f\u4e00\u9700\u8981\u624b\u52a8\u70b9"
                "\u4e00\u6b21\u7684\u5730\u65b9\uff1a\n\n"
                "\u5feb\u6377\u6307\u4ee4 \u2192 \u81ea\u52a8\u5316 "
                "\u2192 + \u2192 \u6bcf\u65e5\u65f6\u95f4 \u2192 "
                "\u9009\u4e00\u4e2a\u65f6\u95f4\uff0c\u6bcf\u5929 "
                "\u2192 \u7acb\u5373\u8fd0\u884c\uff0c\u5e76\u5173"
                "\u6389\u201c\u8fd0\u884c\u65f6\u901a\u77e5\u201d "
                "\u2192 \u4e0b\u4e00\u6b65 \u2192 \u65b0\u5efa\u7a7a"
                "\u767d\u81ea\u52a8\u5316 \u2192 \u6dfb\u52a0\u201c"
                "\u8fd0\u884c\u5feb\u6377\u6307\u4ee4\u201d\u5e76"
                "\u9009\u4e2d\u5b83\u3002\n\n"
                "\u8fd9\u6837 Home Assistant \u5c31\u80fd\u62ff\u5230"
                "\u5f53\u5929\u65e9\u4e0a\u7684\u6e05\u5355\uff0c"
                "\u8c01\u90fd\u4e0d\u7528\u6253\u5f00\u4ec0\u4e48\u3002"),
}


# What the shortcut that clears the way says about itself, to whoever
# opens it on the phone and finds a thing that deletes shortcuts.
HOW_TO_REPLACE = {
    "en": ("Run this once, then install the updated shortcuts from Home "
           "Assistant.\n\nIt deletes the old copy of each shortcut named "
           "inside it, itself included. iOS never replaces a shortcut "
           "when you install one: it adds a second called \"... 2\", and "
           "which of the two Siri answers to is anybody's guess."),
    "fr": ("Lancez-le une fois, puis installez les raccourcis mis à jour "
           "depuis Home Assistant.\n\nIl supprime l'ancienne copie de "
           "chaque raccourci nommé à l'intérieur, lui compris. iOS ne "
           "remplace jamais un raccourci à l'installation : il en ajoute "
           "un deuxième appelé « ... 2 », et nul ne sait auquel des deux "
           "Siri répondra."),
    "de": ("Einmal ausführen, dann die aktualisierten Kurzbefehle aus "
           "Home Assistant installieren.\n\nEr löscht die alte Kopie "
           "jedes darin genannten Kurzbefehls, sich selbst "
           "eingeschlossen. iOS ersetzt beim Installieren nie einen "
           "Kurzbefehl: Es legt einen zweiten namens „... 2“ an, und "
           "welchem von beiden Siri antwortet, weiß niemand."),
    "es": ("Ejecútelo una vez y luego instale los atajos actualizados "
           "desde Home Assistant.\n\nBorra la copia antigua de cada "
           "atajo nombrado en su interior, él incluido. iOS nunca "
           "sustituye un atajo al instalarlo: añade un segundo llamado "
           "«... 2», y nadie sabe a cuál de los dos responderá Siri."),
    "it": ("Eseguilo una volta, poi installa i comandi rapidi aggiornati "
           "da Home Assistant.\n\nElimina la vecchia copia di ogni "
           "comando nominato al suo interno, sé stesso compreso. iOS non "
           "sostituisce mai un comando quando lo installi: ne aggiunge "
           "un secondo chiamato «... 2», e nessuno sa a quale dei due "
           "risponderà Siri."),
    "nl": ("Voer dit één keer uit en installeer daarna de bijgewerkte "
           "opdrachten vanuit Home Assistant.\n\nHet verwijdert de oude "
           "kopie van elke opdracht die erin genoemd staat, zichzelf "
           "inbegrepen. iOS vervangt een opdracht nooit bij het "
           "installeren: het zet er een tweede bij met \"... 2\", en wie "
           "weet welke van de twee Siri dan neemt."),
    "pt": ("Execute isto uma vez e depois instale os atalhos "
           "atualizados a partir do Home Assistant.\n\nApaga a cópia "
           "antiga de cada atalho nomeado lá dentro, ele próprio "
           "incluído. O iOS nunca substitui um atalho ao instalá-lo: "
           "acrescenta um segundo chamado «... 2», e ninguém sabe a qual "
           "dos dois a Siri responderá."),
    "pl": ("Uruchom to raz, a potem zainstaluj zaktualizowane skróty z "
           "Home Assistanta.\n\nUsuwa starą kopię każdego skrótu "
           "wymienionego w środku, łącznie z samym sobą. iOS nigdy nie "
           "zastępuje skrótu przy instalacji: dodaje drugi o nazwie "
           "„... 2”, i nie wiadomo, któremu z nich odpowie Siri."),
    "cs": ("Spusťte to jednou a potom nainstalujte aktualizované "
           "zkratky z Home Assistanta.\n\nSmaže starou kopii každé "
           "zkratky uvedené uvnitř, včetně sebe samé. iOS při instalaci "
           "zkratku nikdy nenahradí: přidá druhou s názvem „... 2“ a "
           "nikdo neví, které z nich Siri odpoví."),
    "sk": ("Spustite to raz a potom nainštalujte aktualizované skratky "
           "z Home Assistanta.\n\nZmaže starú kópiu každej skratky "
           "uvedenej vnútri, vrátane seba samej. iOS pri inštalácii "
           "skratku nikdy nenahradí: pridá druhú s názvom „... 2“ a "
           "nikto nevie, ktorej z nich Siri odpovie."),
    "da": ("Kør denne én gang, og installer derefter de opdaterede "
           "genveje fra Home Assistant.\n\nDen sletter den gamle kopi af "
           "hver genvej, der er nævnt indeni, sig selv inklusive. iOS "
           "erstatter aldrig en genvej, når du installerer den: den "
           "tilføjer en nummer to med \"... 2\", og hvem ved, hvilken af "
           "de to Siri så svarer på."),
    "nb": ("Kjør denne én gang, og installer så de oppdaterte "
           "snarveiene fra Home Assistant.\n\nDen sletter den gamle "
           "kopien av hver snarvei som er nevnt inni, seg selv "
           "inkludert. iOS erstatter aldri en snarvei når du "
           "installerer den: den legger til en nummer to med \"... 2\", "
           "og hvem vet hvilken av de to Siri svarer på."),
    "sv": ("Kör den här en gång och installera sedan de uppdaterade "
           "genvägarna från Home Assistant.\n\nDen raderar den gamla "
           "kopian av varje genväg som nämns inuti, sig själv inräknad. "
           "iOS ersätter aldrig en genväg när du installerar den: den "
           "lägger till en andra som heter \"... 2\", och vem vet vilken "
           "av de två Siri svarar på."),
    "ru": ("Запустите это один раз, затем установите обновлённые "
           "команды из Home Assistant.\n\nОна удаляет старую копию "
           "каждой команды, названной внутри, включая саму себя. iOS "
           "никогда не заменяет команду при установке: она добавляет "
           "вторую с именем «... 2», и неизвестно, на какую из двух "
           "ответит Siri."),
    "zh-Hans": ("运行一次，然后从 Home Assistant 安装更新后的快捷指令。\n\n"
                "它会删除其中列出的每个快捷指令的旧副本，包括它自己。"
                "iOS 安装快捷指令时从不替换：它会再添加一个名为"
                "「... 2」的副本，而 Siri 会响应哪一个则无从得知。"),
}


# What to say when the automation travels with the file. It arrives
# switched off and nothing can change that: an automation switched on
# by hand and read back carries no key saying so — measured, not
# assumed — so the toggle is Apple's own consent, like the sheet that
# asks before adding a shortcut. One line, at the top, where the
# person who has to tick it is already looking.
TICK_THE_BOX = {
    "en": ("Its automation came with it, switched off: open this "
           "shortcut, find the time below, and turn Automation on. "
           "Once, and it runs by itself every night."),
    "fr": ("Son automatisation est arrivée avec lui, désactivée : "
           "ouvrez ce raccourci, trouvez l'heure ci-dessous et activez "
           "Automatisation. Une fois, et il tourne tout seul chaque "
           "nuit."),
    "de": ("Seine Automation kam mit, ausgeschaltet: Diesen Kurzbefehl "
           "öffnen, unten die Uhrzeit suchen und Automation "
           "einschalten. Einmal, dann läuft er jede Nacht von selbst."),
    "es": ("Su automatización vino con él, desactivada: abra este "
           "atajo, busque la hora más abajo y active Automatización. "
           "Una vez, y se ejecuta solo cada noche."),
    "it": ("La sua automazione è arrivata con lui, disattivata: apri "
           "questo comando rapido, trova l'ora qui sotto e attiva "
           "Automazione. Una volta, e va da solo ogni notte."),
    "nl": ("De automatisering kwam mee, uitgeschakeld: open deze "
           "opdracht, zoek de tijd hieronder en zet Automatisering "
           "aan. Eén keer, en hij draait elke nacht vanzelf."),
    "pt": ("A automação veio com ele, desligada: abra este atalho, "
           "encontre a hora abaixo e ligue Automação. Uma vez, e corre "
           "sozinho todas as noites."),
    "pl": ("Automatyzacja przyszła razem z nim, wyłączona: otwórz ten "
           "skrót, znajdź poniżej godzinę i włącz Automatyzację. Raz, "
           "i będzie działać sam każdej nocy."),
    "cs": ("Automatizace přišla s ním, vypnutá: otevřete tuto zkratku, "
           "najděte níže čas a zapněte Automatizaci. Jednou, a poběží "
           "každou noc sama."),
    "sk": ("Automatizácia prišla s ním, vypnutá: otvorte túto skratku, "
           "nájdite nižšie čas a zapnite Automatizáciu. Raz, a pobeží "
           "každú noc sama."),
    "da": ("Automatiseringen fulgte med, slået fra: åbn denne genvej, "
           "find tidspunktet nedenfor, og slå Automatisering til. Én "
           "gang, så kører den af sig selv hver nat."),
    "nb": ("Automatiseringen fulgte med, slått av: åpne denne "
           "snarveien, finn tidspunktet nedenfor og slå på "
           "Automatisering. Én gang, så går den av seg selv hver natt."),
    "sv": ("Automationen följde med, avstängd: öppna den här genvägen, "
           "hitta tiden nedan och slå på Automation. En gång, sedan "
           "går den av sig själv varje natt."),
    "ru": ("Автоматизация пришла вместе с ним, выключенной: откройте "
           "команду, найдите ниже время и включите «Автоматизация». "
           "Один раз — и она работает каждую ночь сама."),
    "zh-Hans": ("自动化已随它一起到达，但处于关闭状态：打开这个快捷指令，"
                "在下方找到时间，把「自动化」打开。只需一次，"
                "此后每晚自动运行。"),
}


def tick_note(language: str | None) -> str:
    """The one thing left for somebody to do, in their language."""
    spoken = language or "en"
    return (TICK_THE_BOX.get(spoken)
            or TICK_THE_BOX.get(spoken.split("-")[0])
            or TICK_THE_BOX["en"])


def replace_note(language: str | None) -> str:
    """What the clearing shortcut says about itself, in that language."""
    spoken = language or "en"
    return (HOW_TO_REPLACE.get(spoken)
            or HOW_TO_REPLACE.get(spoken.split("-")[0])
            or HOW_TO_REPLACE["en"])


def advice_for(language: str | None) -> str:
    """The automation instructions, in the server's language."""
    spoken = language or "en"
    return (HOW_TO_AUTOMATE.get(spoken)
            or HOW_TO_AUTOMATE.get(spoken.split("-")[0])
            or HOW_TO_AUTOMATE["en"])


def _note(words: str, identifier: str) -> dict[str, Any]:
    """A comment: it does nothing, and is read by whoever opens this."""
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.comment",
        "WFWorkflowActionParameters": {
            "WFCommentActionText": words,
            "UUID": identifier,
        },
    }


def _blank(identifier: str) -> dict[str, Any]:
    """An empty piece of text, to start a tally from."""
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.gettext",
        "WFWorkflowActionParameters": {
            "WFTextActionText": text(""),
            "UUID": identifier,
        },
    }


def _named(source: dict[str, Any], identifier: str) -> dict[str, Any]:
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.getitemname",
        "WFWorkflowActionParameters": {
            "UUID": identifier,
            "WFInput": source,
        },
    }


def _encoded(source: dict[str, Any], identifier: str) -> dict[str, Any]:
    """Base64, because what is being carried may be anything at all.

    A shortcut can be called `Papa's "quick" lights`, and its source
    is a binary file. Either would walk straight out of the JSON the
    event carries.
    """
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.base64encode",
        "WFWorkflowActionParameters": {
            "UUID": identifier,
            "WFInput": source,
            "WFEncodeMode": "Encode",
            # One line, so that what arrives is one value.
            "WFBase64LineBreakMode": "None",
        },
    }


# The variables the reporting shortcut works through. Named plainly
# because they show up in the Shortcuts editor, where somebody may
# well go and look.
FOUND = "Home Assistant shortcuts"
SOURCE = "shortcut source"


def inventory(event: str, carries: str, device: str,
              called: str = "", language: str = "",
              scheduled: bool = False) -> list[dict[str, Any]]:
    """The one shortcut: it hands every Home Assistant shortcut over.

    iOS offers nobody a list of the shortcuts installed on a device —
    not this integration, not any app. The one thing that can read
    that list is a shortcut, from inside the Shortcuts app, using
    Apple's own "Get My Shortcuts". So nothing is fetched; it is
    reported, by a shortcut the phone runs.

    It walks the whole list and, for each one, reads the shortcut as
    its own source — a property list, then JSON, both through Apple's
    own conversions. A shortcut that never mentions the Home Assistant
    app is looked at on the device, found to be none of our business,
    and left there without being named. One that does is sent back
    whole, source and all, in an event of its own: Home Assistant does
    the rest of the sorting at its end, where it can be looked at.

    Nobody picks anything. There is no second shortcut to install and
    no list to choose from — running this one is the whole of it.

    Every action names the one before it as its input. Order alone
    looked like enough and was not: the first build left those inputs
    unset, and the phone dutifully reported nothing at all.
    """
    advice = str(uuid.uuid4())
    empty = str(uuid.uuid4())
    listed = str(uuid.uuid4())
    source = str(uuid.uuid4())
    readable = str(uuid.uuid4())
    names = str(uuid.uuid4())
    titled = str(uuid.uuid4())
    whole = str(uuid.uuid4())
    joined = str(uuid.uuid4())
    encoded = str(uuid.uuid4())
    loop = str(uuid.uuid4())
    branch = str(uuid.uuid4())
    return [
        # When the file carries no automation: how to make one by
        # hand. When it does: the one line that still needs a finger,
        # since an automation arrives switched off and nothing in a
        # file can switch it on.
        _note(tick_note(language) if scheduled else advice_for(language),
              advice),
        # Start the tally empty. Nothing matching is a real answer,
        # and the last actions still have something to read.
        _blank(empty),
        keep(FOUND, action_output(empty, "Text")),
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.getmyworkflows",
            "WFWorkflowActionParameters": {"UUID": listed},
        },
        for_each(loop, action_output(listed, "Shortcuts")),
        as_file(PLIST_FILE, variable(ITEM), source),
        as_file(JSON_FILE, action_output(source, FILE_OUT), readable),
        keep(SOURCE, action_output(readable, FILE_OUT)),
        when_contains(branch, variable(SOURCE, as_text=True), HA_APP),
        _named(variable(ITEM), names),
        # The name and the source of this one, each base64 because a
        # shortcut may be called anything at all and its source is a
        # binary file. One event per shortcut: an event carrying the
        # whole phone at once would be a single refusal for everybody.
        _encoded(action_output(names, "Name"), titled),
        _encoded(action_output(source, FILE_OUT), whole),
        app_intent(FIRE_EVENT, {
            "server": app_entity(SERVER_ID, called or HA_APP_NAME),
            "eventName": carries,
            "eventData": token_text([
                '{"device": "', device, '", "name": "',
                (titled, "Base64 Encoded"),
                '", "source": "',
                (whole, "Base64 Encoded"),
                '"}',
            ]),
        }),
        add_to(FOUND, action_output(names, "Name")),
        closes("is.workflow.actions.conditional", branch),
        closes("is.workflow.actions.repeat.each", loop),
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.text.combine",
            "WFWorkflowActionParameters": {
                "UUID": joined,
                # Every neighbour here takes its input as "WFInput".
                # This one action does not: it reads "text", and an
                # input filed under WFInput is dropped without a
                # murmur, leaving the grey "Text List" placeholder the
                # editor shows for a field nobody filled.
                "text": variable(FOUND),
                "WFTextSeparator": "New Lines",
            },
        },
        _encoded(action_output(joined, "Combined Text"), encoded),
        app_intent(FIRE_EVENT, {
            "server": app_entity(SERVER_ID, called or HA_APP_NAME),
            "eventName": event,
            "eventData": token_text([
                '{"device": "', device, '", "names": "',
                (encoded, "Base64 Encoded"),
                '"}',
            ]),
        }),
    ]


# The Shortcuts app's own actions, which belong to Apple rather than
# to the Home Assistant app. The team identifier is ten zeroes — what
# Apple writes for its own — and these values were read off a phone
# rather than guessed: an action whose descriptor is wrong shows as
# "Unknown Action" and does nothing at all.
SHORTCUTS_APP = "com.apple.shortcuts"
SHORTCUTS_APP_NAME = "Shortcuts"
APPLE_TEAM = "0000000000"
DELETE_SHORTCUT = "DeleteWorkflowAction"
MOVE_SHORTCUT = "MoveShortcutToFolderAction"
RENAME_SHORTCUT = "RenameShortcutAction"

# What a shortcut answers when asked where it lives, and the
# comparison that asks whether an answer came back at all.
FOLDER_OF = "Folder"
HAS_ANY_VALUE = 100

# What the collected shortcuts are held in while the loop runs. It is
# a variable name, so it is what somebody reading the shortcut on the
# phone will see.
DOOMED = "Shortcuts to replace"
# And what it collects itself under, on the way out. A second name,
# because the first list is already spent by then and appending to it
# would hand the last deletion both.
ITSELF = "This shortcut"
# And where the one being replaced was kept, carried across the
# import so that the new copy lands in the same folder.
FOLDER_HELD = "Folder it was in"
# What the old copy is called while its replacement is on its
# way in. Renaming it rather than deleting it is what lets the
# new one land under the real name instead of "... 2", and
# what leaves something to go back to if the add is refused.
STEPPED_ASIDE = " \u27f2"

# Something no shortcut name contains, wrapped around each name so
# that "Allume La Clim" cannot match "Allume La Clim 2".
FENCE = "\u2022|\u2022"


def apple_intent(identifier: str,
                 parameters: dict[str, Any]) -> dict[str, Any]:
    """One of the Shortcuts app's own actions."""
    return {
        "WFWorkflowActionIdentifier": f"{SHORTCUTS_APP}.{identifier}",
        "WFWorkflowActionParameters": {
            "AppIntentDescriptor": {
                "AppIntentIdentifier": identifier,
                "BundleIdentifier": SHORTCUTS_APP,
                "Name": SHORTCUTS_APP_NAME,
                "TeamIdentifier": APPLE_TEAM,
            },
            "UUID": str(uuid.uuid4()),
            **parameters,
        },
    }


# What a shortcut was handed when it was launched. A notification can
# carry one through `shortcuts://run-shortcut?name=...&input=...`,
# which is how this end asks a phone to do something it was not
# already carrying instructions for.
SHORTCUT_INPUT = {"Value": {"Type": "ExtensionInput"},
                  "WFSerializationType": "WFTextTokenAttachment"}

# How the list of work arrives: one shortcut per line, its name and
# its link either side of a tab. Both are chosen for being characters
# no shortcut name contains.
LINE_BREAK = "New Lines"
COLUMN = "\t"


def _fenced(attached: dict[str, Any], suffix: str = "") -> dict[str, Any]:
    """A name read from somewhere, fenced for comparison."""
    return {
        "Value": {
            "string": FENCE + "\ufffc" + suffix + FENCE,
            "attachmentsByRange": {f"{{{len(FENCE)}, 1}}": attached["Value"]},
        },
        "WFSerializationType": "WFTextTokenString",
    }


def _wanted(name: Any, identifier: str,
            suffix: str = "") -> dict[str, Any]:
    """The name being looked for, whether it is known here or not."""
    held = (text(FENCE + name + suffix + FENCE) if isinstance(name, str)
            else _fenced(name, suffix))
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.gettext",
        "WFWorkflowActionParameters": {
            "WFTextActionText": held,
            "UUID": identifier,
        },
    }


def _fetch(url: dict[str, Any], identifier: str) -> dict[str, Any]:
    """Read what is at an address."""
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.downloadurl",
        "WFWorkflowActionParameters": {
            "UUID": identifier,
            "WFHTTPMethod": "GET",
            "WFURL": url,
        },
    }


def _split(source: dict[str, Any], identifier: str,
           separator: str = LINE_BREAK,
           custom: str = "") -> dict[str, Any]:
    """Cut text into a list."""
    parameters: dict[str, Any] = {
        "UUID": identifier,
        "text": source,
        "WFTextSeparator": separator,
    }
    if custom:
        parameters["WFTextCustomSeparator"] = text(custom)
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.text.split",
        "WFWorkflowActionParameters": parameters,
    }


def _item(source: dict[str, Any], index: int,
          identifier: str) -> dict[str, Any]:
    """One item out of a list, counted from one as the app counts."""
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.getitemfromlist",
        "WFWorkflowActionParameters": {
            "UUID": identifier,
            "WFInput": source,
            "WFItemSpecifier": "Item At Index",
            "WFItemIndex": index,
        },
    }


def _sweep(names: list[str], bucket: str) -> list[dict[str, Any]]:
    """Gather every shortcut with one of these names, then delete them.

    Kept for deleting a batch in one go. The catching-up shortcut no
    longer works this way: it takes each one as its turn comes, so
    that an old copy leaves and its replacement arrives together,
    rather than every shortcut on the phone being missing at once
    while somebody taps through thirteen import sheets.
    """
    listed = str(uuid.uuid4())
    wanted = str(uuid.uuid4())
    named = str(uuid.uuid4())
    loop = str(uuid.uuid4())
    branch = str(uuid.uuid4())
    # Every name, fenced, in one piece of text: the branch then asks
    # whether that text contains the name in hand, which is one
    # comparison however many names there are.
    roll = FENCE + FENCE.join(names) + FENCE
    return [
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.gettext",
            "WFWorkflowActionParameters": {
                "WFTextActionText": text(roll),
                "UUID": wanted,
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.getmyworkflows",
            "WFWorkflowActionParameters": {"UUID": listed},
        },
        for_each(loop, action_output(listed, "Shortcuts")),
        _named(variable(ITEM), named),
        when_contains(
            branch, action_output(wanted, "Text"),
            token_text([FENCE, (named, "Name"), FENCE])),
        add_to(bucket, variable(ITEM)),
        closes("is.workflow.actions.conditional", branch),
        closes("is.workflow.actions.repeat.each", loop),
        apple_intent(DELETE_SHORTCUT, {"entities": variable(bucket)}),
    ]


def _opens(url: str) -> dict[str, Any]:
    """Open an address.

    For a signed `.shortcut` link that is an install: the Shortcuts
    app takes the file, shows what is in it, and asks. Opening the
    link is the only way in — iOS answers `shortcuts://import-shortcut`
    with "the shortcut URL provided was invalid" for anything it did
    not host itself, however well signed the file behind it is.
    """
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.openurl",
        "WFWorkflowActionParameters": {
            "UUID": str(uuid.uuid4()),
            "WFInput": text(url),
        },
    }


def _just(attached: dict[str, Any]) -> dict[str, Any]:
    """A piece of text that is nothing but one variable."""
    return {
        "Value": {
            "string": "\ufffc",
            "attachmentsByRange": {"{0, 1}": attached["Value"]},
        },
        "WFSerializationType": "WFTextTokenString",
    }


def _hand_over(file: dict[str, Any]) -> dict[str, Any]:
    """Show the file, which for a shortcut is an offer to add it.

    Three ways in have been tried on a phone. Opening the link sends
    it to whatever browser it is set to, which offers to download a
    file the shortcut already has. Handing the file to the Shortcuts
    app works, but adding it then opens the new shortcut, and that
    navigation ends whatever was running — one installed, the rest
    abandoned.

    Quick Look shows the file where it is. For a shortcut that is the
    card with Add Shortcut at the bottom, and dismissing it puts
    somebody back where they were, which is the only one of the three
    that leaves a loop able to come round.
    """
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.previewdocument",
        "WFWorkflowActionParameters": {
            "UUID": str(uuid.uuid4()),
            "WFInput": file,
            "WFQuickLookActionFullScreen": False,
        },
    }


def _wait() -> dict[str, Any]:
    """Stop until whoever is holding the phone comes back.

    Opening a link hands the phone to the Shortcuts app's import
    sheet. Without this the next line runs straight away and the
    sheets pile up on one another; with it, each shortcut is offered,
    waited for, and only then is the next one fetched.
    """
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.waittoreturn",
        "WFWorkflowActionParameters": {"UUID": str(uuid.uuid4())},
    }


def _property(name: str, of: str = ITEM) -> dict[str, Any]:
    """One property of a variable, the way the editor reads one.

    A shortcut in a list is an object, not a name: asked for its
    Folder it answers with the folder itself, which can then be handed
    straight to the action that moves a shortcut into one. Nothing
    here has to know what a folder looks like — it is carried from the
    one that is leaving to the one that arrives.
    """
    return {
        "Value": {
            "Type": "Variable",
            "VariableName": of,
            "Aggrandizements": [{
                "Type": "WFPropertyVariableAggrandizement",
                "PropertyName": name,
            }],
        },
        "WFSerializationType": "WFTextTokenAttachment",
    }


def when_begins(group: str, probe: dict[str, Any],
                needle: Any) -> dict[str, Any]:
    """Open a branch taken only when `probe` starts with `needle`."""
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
        "WFWorkflowActionParameters": {
            "GroupingIdentifier": group,
            "WFControlFlowMode": 0,
            "WFCondition": BEGINS_WITH,
            "WFConditionalActionString": needle,
            "WFInput": {"Type": "Variable", "Variable": probe},
            "UUID": str(uuid.uuid4()),
        },
    }


def _when_any(group: str, probe: dict[str, Any]) -> dict[str, Any]:
    """Open a branch taken only when that variable holds something.

    A shortcut sitting in no folder answers nothing when asked for
    one, and moving something into nothing is an error rather than a
    no-op.
    """
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
        "WFWorkflowActionParameters": {
            "GroupingIdentifier": group,
            "WFControlFlowMode": 0,
            "WFCondition": HAS_ANY_VALUE,
            "WFInput": {"Type": "Variable", "Variable": probe},
            "UUID": str(uuid.uuid4()),
        },
    }


def _named_text(name: str, identifier: str) -> dict[str, Any]:
    """The name to look for, fenced so that a longer one cannot match."""
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.gettext",
        "WFWorkflowActionParameters": {
            "WFTextActionText": text(FENCE + name + FENCE),
            "UUID": identifier,
        },
    }


# How long to give somebody to tap "Add Shortcut", and how often to
# look. Thirty seconds of looking, a second and a half apart: long
# enough to read what is being added, short enough that refusing one
# does not feel like the shortcut has hung.
WAITING_TURNS = 20
WAITING_PAUSE = 1.5

# What the waiting is told to look for, and what it says when it has.
ARRIVED = "It arrived"
YES, NO = "yes", "no"


def _says(value: str, identifier: str) -> dict[str, Any]:
    """A piece of text, to put in a variable."""
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.gettext",
        "WFWorkflowActionParameters": {
            "WFTextActionText": text(value),
            "UUID": identifier,
        },
    }


def _note_down(name: str, value: str) -> list[dict[str, Any]]:
    """Put a plain word in a variable, the way the editor does it."""
    said = str(uuid.uuid4())
    return [_says(value, said), keep(name, action_output(said, "Text"))]


def when_is(group: str, probe: dict[str, Any],
            value: str) -> dict[str, Any]:
    """Open a branch taken only when `probe` is exactly that word."""
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
        "WFWorkflowActionParameters": {
            "GroupingIdentifier": group,
            "WFControlFlowMode": 0,
            "WFCondition": IS,
            "WFConditionalActionString": text(value),
            "WFInput": {"Type": "Variable", "Variable": probe},
            "UUID": str(uuid.uuid4()),
        },
    }


def _repeat(group: str, times: int) -> dict[str, Any]:
    """Open a loop that runs a fixed number of times."""
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.repeat.count",
        "WFWorkflowActionParameters": {
            "GroupingIdentifier": group,
            "WFControlFlowMode": 0,
            "WFRepeatCount": times,
            "UUID": str(uuid.uuid4()),
        },
    }


def _pause(seconds: float) -> dict[str, Any]:
    """Wait, in seconds."""
    return {
        "WFWorkflowActionIdentifier": "is.workflow.actions.delay",
        "WFWorkflowActionParameters": {
            "WFDelayTime": seconds,
            "UUID": str(uuid.uuid4()),
        },
    }


def _until_it_lands(name: Any) -> list[dict[str, Any]]:
    """Hold here until that shortcut appears, or until it is plainly
    not going to.

    The Shortcuts app does not block while it asks whether to add a
    shortcut, and the action meant for this — wait until you come
    back — waits for a return from an app nobody left. So the waiting
    is done by looking: is it there yet? Thirty times a minute's
    patience, and then on with the next one, because an add that was
    refused is a thing to carry on past rather than hang on.
    """
    turning = str(uuid.uuid4())
    still = str(uuid.uuid4())
    again = str(uuid.uuid4())
    return [
        *_note_down(ARRIVED, NO),
        _repeat(turning, WAITING_TURNS),
        when_is(still, variable(ARRIVED), NO),
        *_over(name, _note_down(ARRIVED, YES)),
        when_is(again, variable(ARRIVED), NO),
        _pause(WAITING_PAUSE),
        closes("is.workflow.actions.conditional", again),
        closes("is.workflow.actions.conditional", still),
        closes("is.workflow.actions.repeat.count", turning),
    ]


def _fenced_name(attached: dict[str, Any]) -> dict[str, Any]:
    """That name with the mark that says "about to be replaced"."""
    return {
        "Value": {
            "string": "\ufffc" + STEPPED_ASIDE,
            "attachmentsByRange": {"{0, 1}": attached["Value"]},
        },
        "WFSerializationType": "WFTextTokenString",
    }


def _rename(what: dict[str, Any], called: Any) -> dict[str, Any]:
    """Call a shortcut something else."""
    return apple_intent(RENAME_SHORTCUT, {
        "shortcut": what,
        "name": called if isinstance(called, dict) else text(called),
    })


def _over(name: Any, doing: list[dict[str, Any]],
          suffix: str = "") -> list[dict[str, Any]]:
    """Walk the library and do something to the one with that name.

    The library is read afresh every time. Each turn looks for a
    different name, so there is nothing to be gained by holding on to
    an older list and something to be lost: the copy that arrives
    during a turn is one the next turn must be able to see.
    """
    wanted = str(uuid.uuid4())
    listed = str(uuid.uuid4())
    named = str(uuid.uuid4())
    loop = str(uuid.uuid4())
    branch = str(uuid.uuid4())
    return [
        _wanted(name, wanted, suffix),
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.getmyworkflows",
            "WFWorkflowActionParameters": {"UUID": listed},
        },
        for_each(loop, action_output(listed, "Shortcuts")),
        _named(variable(ITEM), named),
        when_contains(
            branch, action_output(wanted, "Text"),
            token_text([FENCE, (named, "Name"), FENCE])),
        *doing,
        closes("is.workflow.actions.conditional", branch),
        closes("is.workflow.actions.repeat.each", loop),
    ]


def _drop(name: Any, among: dict[str, Any] | None = None,
          remember: str = "") -> list[dict[str, Any]]:
    """Delete the one shortcut of that name.

    `among` is a list already in hand; without one it reads the
    library itself, which is what the update does. Reading it again
    each time is safe here and one fewer thing to go wrong: what is
    looked for on each turn is a name whose old copy is still there
    and whose new copy has not arrived.

    `remember` names a variable to put its folder in first. Read
    before the deletion, for the obvious reason.
    """
    wanted = str(uuid.uuid4())
    named = str(uuid.uuid4())
    listed = str(uuid.uuid4())
    loop = str(uuid.uuid4())
    branch = str(uuid.uuid4())
    inside: list[dict[str, Any]] = []
    if remember:
        inside.append(keep(remember, _property(FOLDER_OF)))
    inside.append(apple_intent(DELETE_SHORTCUT, {"entities": variable(ITEM)}))
    reading: list[dict[str, Any]] = []
    if among is None:
        reading = [{
            "WFWorkflowActionIdentifier": "is.workflow.actions.getmyworkflows",
            "WFWorkflowActionParameters": {"UUID": listed},
        }]
        among = action_output(listed, "Shortcuts")
    return [
        _wanted(name, wanted),
        *reading,
        for_each(loop, among),
        _named(variable(ITEM), named),
        when_contains(
            branch, action_output(wanted, "Text"),
            token_text([FENCE, (named, "Name"), FENCE])),
        *inside,
        closes("is.workflow.actions.conditional", branch),
        closes("is.workflow.actions.repeat.each", loop),
    ]


def _refile(name: Any, folder: str) -> list[dict[str, Any]]:
    """Put the shortcut that just arrived back where the old one was.

    The list is read again here, and has to be: what is being looked
    for did not exist a moment ago. The one it finds is the new copy —
    the old one of that name was deleted before the import.
    """
    listed = str(uuid.uuid4())
    wanted = str(uuid.uuid4())
    named = str(uuid.uuid4())
    loop = str(uuid.uuid4())
    branch = str(uuid.uuid4())
    held = str(uuid.uuid4())
    return [
        _wanted(name, wanted),
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.getmyworkflows",
            "WFWorkflowActionParameters": {"UUID": listed},
        },
        for_each(loop, action_output(listed, "Shortcuts")),
        _named(variable(ITEM), named),
        when_contains(
            branch, action_output(wanted, "Text"),
            token_text([FENCE, (named, "Name"), FENCE])),
        _when_any(held, variable(folder)),
        apple_intent(MOVE_SHORTCUT, {
            "folder": variable(folder),
            "shortcuts": variable(ITEM),
        }),
        closes("is.workflow.actions.conditional", held),
        closes("is.workflow.actions.conditional", branch),
        closes("is.workflow.actions.repeat.each", loop),
    ]


def replacer(names: list[str], links: list[str], myself: str,
             language: str = "") -> list[dict[str, Any]]:
    """One shortcut that brings a phone up to date and then leaves.

    iOS never replaces a shortcut on import. Installing one that is
    already there leaves two, the second called "... 2", and which of
    them Siri answers to is anybody's guess. So the old copy goes
    first — and nothing outside the Shortcuts app may delete a
    shortcut, which leaves exactly one way: a shortcut that does it.

    One at a time, each in its turn: delete this one, offer its
    replacement, wait for the person to add it, move on. A shortcut is
    therefore missing for as long as it takes to tap Add, rather than
    all thirteen being gone at once while somebody works through a
    stack of sheets.

    The list of what is on the phone is taken once, at the start, and
    never refreshed. That is not laziness: the copy added on the third
    turn carries the same name as the one deleted on the third turn,
    and a list read again on the fourth would hand it to the fourth
    deletion. The shortcuts in hand are the ones that were there
    before any of this began, which is exactly the set meant to go.

    Last, it deletes itself. Its own name is kept out of every earlier
    turn: deleting the thing that is running before it has done the
    work is a way to do none of it.
    """
    listed = str(uuid.uuid4())
    held = "All my shortcuts"
    among = variable(held)
    done: list[dict[str, Any]] = [
        _note(replace_note(language), str(uuid.uuid4())),
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.getmyworkflows",
            "WFWorkflowActionParameters": {"UUID": listed},
        },
        keep(held, action_output(listed, "Shortcuts")),
    ]
    for name, link in zip(names, links):
        done.extend(_drop(name, among, remember=FOLDER_HELD))
        done.append(_opens(link))
        done.append(_wait())
        done.extend(_refile(name, FOLDER_HELD))
    done.extend(_drop(myself, among))
    return done


# The word a notification hands over to say "and bring the phone up to
# date while you are at it". A word rather than an address: the
# address is written into the shortcut when it is built, so nobody
# can hand it a different one, and a word fits in a notification with
# room to spare.
CATCHUP_WORD = "update"


# What iOS calls a shortcut whose name is already taken. Measured,
# not assumed: every import of a name already in the library has come
# back as that name, a space, and a two.
IOS_COPY = " 2"


def finish_previous(finish: str = "") -> list[dict[str, Any]]:
    """Finish the replacement the Shortcuts app interrupted.

    Adding a shortcut brings that app to the front and ends whatever
    was running, which used to be the end of the story: the new copy
    sat there called "Something 2", the old one kept the real name,
    and the new one was nowhere near the folder the old one lived in.

    Nothing on the phone remembers which name was being replaced, so
    this asks: the server offered it, the server knows. Then, and only
    if the new copy really is there:

    1. the old one goes, its folder noted on the way out;
    2. the new one takes its place in that folder;
    3. and finally its name.

    In that order, because the name cannot be taken while the old one
    still holds it, and because deleting first and finding nothing to
    rename would be the one outcome worth avoiding — hence the check
    that comes before any of it.
    """
    told = str(uuid.uuid4())
    found = str(uuid.uuid4())
    held = str(uuid.uuid4())
    name_of = action_output(told, "Contents of URL")
    return [
        _fetch(text(finish), told),
        *_note_down(ARRIVED, NO),
        *_over(name_of, _note_down(ARRIVED, YES), suffix=IOS_COPY),
        when_is(found, variable(ARRIVED), YES),
        *_over(name_of, [
            keep(FOLDER_HELD, _property(FOLDER_OF)),
            apple_intent(DELETE_SHORTCUT, {"entities": variable(ITEM)}),
        ]),
        *_over(name_of, [
            _when_any(held, variable(FOLDER_HELD)),
            apple_intent(MOVE_SHORTCUT, {
                "folder": variable(FOLDER_HELD),
                "shortcuts": variable(ITEM),
            }),
            closes("is.workflow.actions.conditional", held),
            _rename(variable(ITEM), _just(name_of)),
        ], suffix=IOS_COPY),
        closes("is.workflow.actions.conditional", found),
    ]


def catchup(language: str = "", pending: str = "",
            files: str = "") -> list[dict[str, Any]]:
    """What the reporting shortcut does besides reporting.

    Run by its automation in the middle of the night it asks what is
    waiting, is told nothing, and stops. Run after somebody pressed
    the button, it is told: a line per shortcut, its name, a tab, and
    a link to the file.

    What comes back is one line, because the server hands out one at
    a time: tapping Add ends this run, so anything after the offer is
    something that will not happen. The file is fetched and shown,
    the person taps Add, the app takes the screen, and this stops
    there.

    Nothing is renamed or deleted first. The old copy keeps its name
    and its folder until the new one is really on the phone, and the
    tidying — old one out, new one into its folder and under its
    name — is the first thing the next run does. See
    `finish_previous`.
    """
    fetched = str(uuid.uuid4())
    lines = str(uuid.uuid4())
    loop = str(uuid.uuid4())
    parts = str(uuid.uuid4())
    named = str(uuid.uuid4())
    linked = str(uuid.uuid4())
    got = str(uuid.uuid4())
    sound = str(uuid.uuid4())
    return [
        # No question is asked of what the shortcut was handed. Two
        # comparisons were tried there and the Shortcuts app refused
        # both — "please choose a value for each parameter in this
        # action" — and the question belongs at the other end anyway:
        # this address answers with an empty page unless somebody
        # asked for an update a moment ago.
        _note(replace_note(language), str(uuid.uuid4())),
        _fetch(text(pending), fetched),
        _split(action_output(fetched, "Contents of URL"), lines),
        for_each(loop, action_output(lines, "Split Text")),
        _split(variable(ITEM), parts, separator="Custom", custom=COLUMN),
        _item(action_output(parts, "Split Text"), 1, named),
        _item(action_output(parts, "Split Text"), 2, linked),
        # A link that did not come from this server is a link this
        # does not follow, and a name beside it is a name this does
        # not touch.
        *([when_contains(sound, action_output(linked, "Item from List"),
                         text(files))] if files else []),

        # The file, and then the card that offers to add it. This is
        # the last thing that happens: the moment somebody taps Add,
        # the Shortcuts app comes to the front and this run is over.
        _fetch(_just(action_output(linked, "Item from List")), got),
        _hand_over(action_output(got, "Contents of URL")),

        *([closes("is.workflow.actions.conditional", sound)] if files
          else []),
        closes("is.workflow.actions.repeat.each", loop),
    ]


def plist_bytes(content: dict[str, Any]) -> bytes:
    """The .shortcut file, as an XML plist.

    Apple takes binary plists too; XML reads back by eye, which helps
    when a shortcut is refused without explanation.
    """
    return plistlib.dumps(content, fmt=plistlib.FMT_XML, sort_keys=False)
