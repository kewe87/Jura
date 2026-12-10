"""Selects for the product and its settings."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import JuraConfigEntry
from .entity import JuraEntity

# selecting only changes local state, nothing is sent to the machine
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: JuraConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the selects."""
    device = entry.runtime_data.device
    async_add_entities(JuraSelect(device, attr) for attr in device.selects())


class JuraSelect(JuraEntity, SelectEntity):
    """Product or a setting of the selected product.

    Settings are available once a product is selected and offer the options
    of that product.
    """

    @property
    def available(self) -> bool:
        """Return True if the machine is in range and the option applies."""
        return super().available and "default" in self.device.attribute(self.attr)

    @property
    def options(self) -> list[str]:
        """Return the options."""
        return self.device.attribute(self.attr).get("options", [])

    @property
    def current_option(self) -> str | None:
        """Return the selected option."""
        return self.device.attribute(self.attr).get("default")

    async def async_select_option(self, option: str) -> None:
        """Select an option."""
        self.device.select_option(self.attr, option)
