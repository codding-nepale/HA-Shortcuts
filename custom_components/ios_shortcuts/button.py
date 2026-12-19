"""A button per phone: bring its shortcuts up to date.

Everything this integration does from the panel needs somebody in the
panel. A button is a thing on a dashboard, in an automation, on a
wall tablet — press it and the phone gets a notification whose tap
installs whatever has changed here since it last saw it.

There is one per phone rather than one for the house: shortcuts are
installed on a phone, not on a home, and a button that asked "which
one?" would be a button nobody could put on a wall.
"""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import phones
from .const import DOMAIN


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry,
                            add: AddEntitiesCallback) -> None:
    """One button for each phone the companion app has registered."""
    add([Catchup(hass, one["id"], one["name"]) for one in phones(hass)])


class Catchup(ButtonEntity):
    """Press to put the catching-up shortcut on one phone."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:cellphone-arrow-down"

    def __init__(self, hass: HomeAssistant, device: str, called: str) -> None:
        self._hass = hass
        self._device = device
        # Named after the phone rather than after this integration: on
        # a dashboard, "Update shortcuts on <phone>" says what pressing
        # it will do, and the device it sits under says who wrote it.
        self._attr_name = f"Update shortcuts on {called}"
        self._attr_unique_id = f"{DOMAIN}_update_{device}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, "shortcuts")},
            name="iOS Shortcuts",
        )

    async def async_press(self) -> None:
        """Send it, and let the service say why not if it cannot.

        Pressing with nothing waiting is an answer rather than a
        failure to handle here: the service knows what is pending and
        says so in words somebody can read.
        """
        await self._hass.services.async_call(
            DOMAIN, "send_update",
            {"device": self._device,
             "language": self._hass.config.language or ""},
            blocking=True, context=self._context)
