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

import plistlib
import uuid
from dataclasses import dataclass, field
from typing import Any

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


@dataclass
class Step:
    """One thing the shortcut does.

    `action` is "domain.service", as in Home Assistant's developer
    tools. `payload` is the JSON sent with it, where `{name}` is
    replaced by the answer to the question of that name.
    """

    action: str
    payload: str = "{}"
    # What the Shortcuts editor shows for it before the app has been
    # asked. Empty means the action's own name.
    label: str = ""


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

    def actions(self) -> list[dict[str, Any]]:
        built: list[dict[str, Any]] = []
        ids: dict[str, str] = {}

        # Every question first, so that one answer can serve several
        # steps and Siri asks for it once rather than once per action.
        for question in self.questions:
            identifier = str(uuid.uuid4())
            ids[question.name] = identifier
            built.append(question.action(identifier))

        server = self.server or SERVER_ID
        called = self.server_name or HA_APP_NAME
        for step in self.steps:
            built.append(app_intent(PERFORM_ACTION, {
                "server": app_entity(server, called),
                # The action is a thing the app owns, not a string:
                # "<server>::<domain>.<service>" is the identifier it
                # files them under, and the one it can rebuild an
                # action from when the server is out of reach.
                "action": app_entity(
                    f"{server}::{step.action}", step.label or step.action,
                    step.action),
                "payload": self._payload_value(step.payload, ids),
            }))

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


def shortcut_plist(actions: list[dict[str, Any]], glyph: int = 59511,
                   colour: int = 4274264319) -> dict[str, Any]:
    """The envelope every shortcut shares."""
    return {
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
        "WFWorkflowInputContentItemClasses": INPUT_CLASSES,
        "WFWorkflowActions": actions,
    }


# The other intent this integration uses: firing an event, whose two
# parameters are plain strings. Same rule as "Perform action" — the
# identifier is the older SiriKit intent's class name.
FIRE_EVENT = "FireEventIntent"


def inventory(event: str, device: str,
              called: str = "") -> list[dict[str, Any]]:
    """A shortcut that tells Home Assistant what is on this phone.

    iOS offers nobody a list of the shortcuts installed on a device —
    not this integration, not any app. The one thing that can read
    that list is a shortcut, from inside the Shortcuts app, using
    Apple's own "Get My Shortcuts". So the list is not fetched; it is
    reported, by a shortcut the phone runs.

    Every action names the one before it as its input. Order alone
    looked like enough and was not: the first build left those inputs
    unset, and the phone dutifully reported nothing at all.

    The names are base64-encoded before they go anywhere near the
    event: a shortcut called `Papa's "quick" lights` would otherwise
    walk straight through the JSON the event carries.
    """
    listed = str(uuid.uuid4())
    names = str(uuid.uuid4())
    joined = str(uuid.uuid4())
    encoded = str(uuid.uuid4())
    return [
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.getmyworkflows",
            "WFWorkflowActionParameters": {"UUID": listed},
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.getitemname",
            "WFWorkflowActionParameters": {
                "UUID": names,
                "WFInput": action_output(listed, "Shortcuts"),
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.text.combine",
            "WFWorkflowActionParameters": {
                "UUID": joined,
                # Every neighbour here takes its input as "WFInput".
                # This one action does not: it reads "text", and an
                # input filed under WFInput is dropped without a
                # murmur, leaving the grey "Text List" placeholder the
                # editor shows for a field nobody filled.
                "text": action_output(names, "Name"),
                "WFTextSeparator": "New Lines",
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.base64encode",
            "WFWorkflowActionParameters": {
                "UUID": encoded,
                "WFInput": action_output(joined, "Combined Text"),
                "WFEncodeMode": "Encode",
                # One line, so that what arrives is one value.
                "WFBase64LineBreakMode": "None",
            },
        },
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


def plist_bytes(content: dict[str, Any]) -> bytes:
    """The .shortcut file, as an XML plist.

    Apple takes binary plists too; XML reads back by eye, which helps
    when a shortcut is refused without explanation.
    """
    return plistlib.dumps(content, fmt=plistlib.FMT_XML, sort_keys=False)
