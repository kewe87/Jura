"""Switch to open or close the Bluetooth connection."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import JuraConfigEntry
from .core.client import ERROR_NO_CONNECTABLE_PATH
from .entity import JuraEntity

PARALLEL_UPDATES = 1

# how long turning on waits for the connection
CONNECT_TIMEOUT = 20


async def async_setup_entry(
    hass: HomeAssistant,
    entry: JuraConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the connection switch."""
    async_add_entities([JuraSwitch(entry.runtime_data.device, "connection")])


class JuraSwitch(JuraEntity, SwitchEntity):
    """Connection to the machine.

    Turning it on connects for two minutes (extended by every use), turning
    it off disconnects, for example to use the J.O.E. app.
    """

    _attr_entity_category = EntityCategory.CONFIG

    @property
    def is_on(self) -> bool:
        """Return True while connected."""
        return self.device.connected

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Connect to the machine."""
        client = self.device.client
        if await client.wait_connected(CONNECT_TIMEOUT):
            return
        key = (
            "no_connectable_path"
            if client.last_error == ERROR_NO_CONNECTABLE_PATH
            else "cannot_connect"
        )
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=key,
            translation_placeholders={"name": self.device.name},
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disconnect from the machine, the next poll or action connects again."""
        await self.device.client.disconnect()
