"""The trust check: a question only a phone that trusts us can answer.

iOS offers no way to ask whether a certificate is installed and
trusted. So this asks the only question that answers itself. A small
HTTPS listener presents a certificate issued by this installation's
own root. A phone that completes the handshake has installed that
root and switched trust on; a phone that has not, cannot — the
handshake fails, and there is nothing left to interpret.

The name it answers to is published over mDNS, which every iPhone
speaks, so nobody has to configure an address anywhere. The reverse
of that is that the check only works on the same network: from
outside, the name does not resolve, the panel hears nothing back, and
falls back to asking the question out loud.

What it serves is one fixed word. No token reaches it, nothing it
says is worth overhearing, and it holds no authority: the root's own
key was thrown away the moment the certificates were minted.
"""

from __future__ import annotations

import logging
import socket
import ssl
from dataclasses import dataclass
from typing import Any

from aiohttp import web

from homeassistant.core import HomeAssistant

from .const import CHECK_HOST, CHECK_PATH, CHECK_PORT
from .identity import Identity

_LOGGER = logging.getLogger(__name__)

# The panel runs on the Home Assistant origin and asks this one from
# there, so the answer has to be readable across origins. It says
# nothing a stranger on the network could not already guess.
CORS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, OPTIONS",
    "Cache-Control": "no-store",
}

SERVICE_TYPE = "_https._tcp.local."
SERVICE_NAME = f"iOS Shortcuts trust check.{SERVICE_TYPE}"


async def _trust(_request: web.Request) -> web.Response:
    return web.json_response({"trusted": True}, headers=CORS)


async def _preflight(_request: web.Request) -> web.Response:
    return web.Response(status=204, headers=CORS)


def _context(identity: Identity) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(identity.check))
    return context


@dataclass
class Prover:
    """The running check, and what it takes to put it away again."""

    runner: web.AppRunner
    zeroconf: Any = None
    service: Any = None

    async def stop(self) -> None:
        if self.zeroconf is not None and self.service is not None:
            try:
                await self.zeroconf.async_unregister_service(self.service)
            except Exception as error:  # pragma: no cover - teardown
                _LOGGER.debug("Could not withdraw the mDNS name: %s", error)
        await self.runner.cleanup()


async def _publish(hass: HomeAssistant) -> tuple[Any, Any] | tuple[None, None]:
    """Announce the name over mDNS, or carry on without it."""
    try:
        from zeroconf import ServiceInfo

        from homeassistant.components import network, zeroconf

        aiozc = await zeroconf.async_get_async_instance(hass)
        address = await network.async_get_source_ip(
            hass, network.MDNS_TARGET_IP)
        service = ServiceInfo(
            SERVICE_TYPE,
            SERVICE_NAME,
            addresses=[socket.inet_aton(address)],
            port=CHECK_PORT,
            server=f"{CHECK_HOST}.",
            properties={"path": CHECK_PATH},
        )
        await aiozc.async_register_service(service, allow_name_change=True)
        return aiozc, service
    except Exception as error:
        # Without the name the check is unreachable, which costs a
        # convenience and nothing else: the panel still has its button.
        _LOGGER.debug("The trust check has no mDNS name: %s", error)
        return None, None


async def start(hass: HomeAssistant, identity: Identity) -> Prover | None:
    """Put the check on the air, if this installation has one."""
    if not identity.can_check():
        # An installation minted before the check existed. Its phone
        # is not going to be made to start over for this.
        return None

    try:
        context = await hass.async_add_executor_job(_context, identity)
    except (OSError, ssl.SSLError) as error:
        _LOGGER.warning("The trust check has no usable certificate: %s", error)
        return None

    app = web.Application()
    app.router.add_get(CHECK_PATH, _trust)
    app.router.add_options(CHECK_PATH, _preflight)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, port=CHECK_PORT, ssl_context=context)
    try:
        await site.start()
    except OSError as error:
        # A port already taken is not worth failing a setup over.
        await runner.cleanup()
        _LOGGER.warning(
            "The trust check could not take port %s: %s", CHECK_PORT, error)
        return None

    aiozc, service = await _publish(hass)
    _LOGGER.debug("Trust check listening on %s:%s", CHECK_HOST, CHECK_PORT)
    return Prover(runner=runner, zeroconf=aiozc, service=service)
