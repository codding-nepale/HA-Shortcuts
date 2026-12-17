"""Adding the integration from the interface.

There is nothing to ask: the recipes are managed in the panel
afterwards. One entry is enough, and the form only confirms — this is
the moment this server's signing identity is created, if it does not
exist yet.
"""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult

from .const import DOMAIN


class IosShortcutsConfigFlow(ConfigFlow, domain=DOMAIN):
    """A single entry, with no settings."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        if user_input is None:
            return self.async_show_form(step_id="user")
        return self.async_create_entry(title="iOS Shortcuts", data={})
