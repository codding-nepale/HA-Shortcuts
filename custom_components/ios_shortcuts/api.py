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
from typing import Any

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import Unauthorized

try:
    # aiohttp's typed application keys are not interchangeable with
    # the plain strings that used to address the same slot, so the
    # right one has to be asked for by name.
    from homeassistant.components.http import KEY_HASS
except ImportError:  # pragma: no cover - older Home Assistant
    KEY_HASS = "hass"

from . import builder, profile, signing
from .const import DOMAIN, URL_API, URL_FILE, URL_PROFILE, URL_STATUS
from .identity import Identity
from .store import Definition, InvalidDefinition, ShortcutStore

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


def _require_admin(request: web.Request) -> None:
    """Managing shortcuts is an administrator's job.

    A shortcut names any action on this server, so whoever writes one
    is choosing what the Home Assistant app will be asked to do.
    """
    user = request.get("hass_user")
    if user is None or not user.is_admin:
        raise Unauthorized()


def _json_body(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise InvalidDefinition("The body must be a JSON object.")
    return raw


def to_shortcut(definition: Definition) -> builder.Shortcut:
    """Turn a stored recipe into a shortcut to build."""
    return builder.Shortcut(
        name=definition.name,
        action=definition.action,
        payload=definition.payload,
        questions=[
            builder.Question(
                name=q.name,
                prompt=q.prompt,
                input_type=q.type,
                default=q.default,
            )
            for q in definition.questions
        ],
        glyph=definition.glyph,
        colour=definition.colour,
    )


def _filename(name: str) -> str:
    """A safe name, rebuilt rather than passed through.

    A name chosen elsewhere has no business in a response header: only
    harmless characters survive.
    """
    safe = "".join(
        c if c.isalnum() or c in "-_" else "-" for c in name.strip()
    ).strip("-")
    return safe[:60] or "shortcut"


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


class ListView(HomeAssistantView):
    """The collection: list and create."""

    url = f"{URL_API}/definitions"
    name = f"api:{DOMAIN}:definitions"

    async def get(self, request: web.Request) -> web.Response:
        _require_admin(request)
        store = _store(request)
        return self.json({"shortcuts": [d.to_dict() for d in store.all()]})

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
        return self.json(definition.to_dict(), status_code=201)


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
        return self.json(definition.to_dict())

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
    name = f"api:{DOMAIN}:file"

    async def get(self, request: web.Request, ident: str) -> web.Response:
        # A signed link carries the identity of whoever asked for it,
        # so this costs the phone nothing and shuts the door on anyone
        # else with an account and a guess at the identifier.
        _require_admin(request)
        store = _store(request)
        definition = store.get(ident)
        if definition is None:
            return web.Response(status=404, text="Unknown shortcut")
        if not store.certificate_installed:
            return web.Response(status=409, text=CERTIFICATE_REQUIRED)

        try:
            signed = await signing.sign(
                to_shortcut(definition).to_bytes(), _identity(request))
        except signing.SigningError as error:
            _LOGGER.error("Could not sign %s: %s", definition.name, error)
            return web.Response(status=500, text=f"Signing failed: {error}")

        return web.Response(
            body=signed,
            headers={
                "Content-Type": "application/octet-stream",
                "Content-Disposition":
                    f'attachment; filename="{_filename(definition.name)}'
                    '.shortcut"',
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; sandbox",
                "Cache-Control": "no-store",
            },
        )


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


class PreviewView(HomeAssistantView):
    """The plist in the clear, to see what reaches the phone."""

    url = f"{URL_API}/preview/{{ident}}"
    name = f"api:{DOMAIN}:preview"

    async def get(self, request: web.Request, ident: str) -> web.Response:
        _require_admin(request)
        definition = _store(request).get(ident)
        if definition is None:
            return self.json({"error": "Unknown shortcut."}, status_code=404)
        shortcut = to_shortcut(definition)
        return self.json({
            "name": definition.name,
            "actions": [
                a["WFWorkflowActionIdentifier"] for a in shortcut.actions()
            ],
            "plist": shortcut.to_bytes().decode("utf-8"),
        })


def register(hass: HomeAssistant) -> None:
    for view in (StatusView(), ListView(), ItemView(), FileView(),
                 ProfileView(), PreviewView()):
        hass.http.register_view(view)
