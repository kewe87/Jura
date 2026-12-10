"""Binary sensors for the connection and the alerts of the machine."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import JuraConfigEntry, JuraCoordinator, JuraData
from .entity import JuraCoordinatorEntity, JuraEntity

# the coordinator reads the machine
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class JuraAlertDescription(BinarySensorEntityDescription):
    """Alert, matched by a part of the alert name in the machine file."""

    name_pattern: str


def _alert(key: str, pattern: str) -> JuraAlertDescription:
    return JuraAlertDescription(
        key=f"alert_{key}",
        translation_key=key,
        name_pattern=pattern,
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
    )


ALERTS = [
    # maintenance
    _alert("insert_tray", "insert tray"),
    _alert("fill_water", "fill water"),
    _alert("empty_grounds", "empty grounds"),
    _alert("empty_tray", "empty tray"),
    # service
    _alert("cleaning_alert", "cleaning alert"),
    _alert("filter_alert", "filter alert"),
    _alert("cappu_rinse_alert", "cappu rinse alert"),
    _alert("cappu_clean_alert", "cappu clean alert"),
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: JuraConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the binary sensors."""
    coordinator = entry.runtime_data
    entities: list[BinarySensorEntity] = [
        JuraConnectionSensor(coordinator.device, "connection"),
        JuraInRangeSensor(coordinator.device, "in_range"),
    ]
    entities.extend(JuraAlertBinarySensor(coordinator, alert) for alert in ALERTS)
    async_add_entities(entities)


class JuraConnectionSensor(JuraEntity, BinarySensorEntity):
    """Whether Home Assistant is connected to the machine right now."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def available(self) -> bool:
        """Always available, it shows the connection state."""
        return True

    @property
    def is_on(self) -> bool:
        """Return True while connected."""
        return self.device.connected


class JuraInRangeSensor(JuraEntity, BinarySensorEntity):
    """Whether a Bluetooth scanner hears the machine, passive ones included.

    Turns on when the machine advertises again (for example after it was
    switched on), before a connection is possible.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def available(self) -> bool:
        """Always available, it shows whether the machine is in range."""
        return True

    @property
    def is_on(self) -> bool:
        """Return True while the machine is in range."""
        return self.device.available


class JuraAlertBinarySensor(JuraCoordinatorEntity, BinarySensorEntity):
    """On while the machine reports the alert."""

    entity_description: JuraAlertDescription

    def __init__(
        self, coordinator: JuraCoordinator, description: JuraAlertDescription
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description
        # the translation key of the description, not the unique id key
        self._attr_translation_key = description.translation_key

    @property
    def is_on(self) -> bool | None:
        """Return True if the alert is active."""
        # None until the first poll
        data: JuraData | None = self.coordinator.data
        if data is None:
            return None
        pattern = self.entity_description.name_pattern
        return any(pattern in name.lower() for name in data.alerts.values())
