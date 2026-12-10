"""Numbers for the settings of the selected product."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import JuraConfigEntry
from .entity import JuraEntity

# setting a value only changes local state, nothing is sent to the machine
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: JuraConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the numbers."""
    device = entry.runtime_data.device
    async_add_entities(JuraNumber(device, attr) for attr in device.numbers())


class JuraNumber(JuraEntity, NumberEntity):
    """Setting of the selected product, available if the product has it."""

    @property
    def available(self) -> bool:
        """Return True if the machine is in range and the product has it."""
        return super().available and "value" in self.device.attribute(self.attr)

    @property
    def native_min_value(self) -> float:
        """Return the minimum."""
        return self.device.attribute(self.attr).get("min", 0)

    @property
    def native_max_value(self) -> float:
        """Return the maximum."""
        return self.device.attribute(self.attr).get("max", 0)

    @property
    def native_step(self) -> float | None:
        """Return the step."""
        return self.device.attribute(self.attr).get("step")

    @property
    def native_value(self) -> float | None:
        """Return the value."""
        return self.device.attribute(self.attr).get("value")

    async def async_set_native_value(self, value: float) -> None:
        """Set the value."""
        self.device.set_value(self.attr, int(value))
