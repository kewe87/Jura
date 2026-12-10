"""Sensors for statistics, alerts and signal strength."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import SIGNAL_STRENGTH_DECIBELS_MILLIWATT, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import JuraConfigEntry, JuraCoordinator, JuraData
from .entity import JuraCoordinatorEntity, JuraEntity, unique_id

# the coordinator reads the machine
PARALLEL_UPDATES = 0

UNIT_PRODUCTS = "products"

# alert bits that are no problem the user has to act on
IGNORED_ALERT_BITS = {12, 13, 36, 37, 148, 149, 150, 151}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: JuraConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors."""
    coordinator = entry.runtime_data
    device = coordinator.device

    entities: list[SensorEntity] = [
        JuraTotalProductsSensor(coordinator, "total_product"),
        JuraAlertSensor(coordinator, "alerts"),
        JuraSignalStrengthSensor(device, "rssi"),
    ]
    entities.extend(
        JuraProductCountSensor(coordinator, product)
        for product in device.active_products()
    )
    async_add_entities(entities)


class JuraTotalProductsSensor(JuraCoordinatorEntity, SensorEntity):
    """Number of products made by the machine."""

    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UNIT_PRODUCTS

    @property
    def native_value(self) -> int | None:
        """Return the total."""
        # None until the first poll
        data: JuraData | None = self.coordinator.data
        if data is None or data.statistics is None:
            return None
        return data.statistics.total_products


class JuraProductCountSensor(JuraCoordinatorEntity, SensorEntity):
    """Number of times one product was made, disabled by default."""

    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UNIT_PRODUCTS
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: JuraCoordinator, product: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, "product_count")
        self.product = product
        self._attr_unique_id = unique_id(
            self.device, f"product_{product.lower().replace(' ', '_')}"
        )
        self._attr_translation_placeholders = {"product": product}

    @property
    def native_value(self) -> int | None:
        """Return the count."""
        # None until the first poll
        data: JuraData | None = self.coordinator.data
        if data is None or data.statistics is None:
            return None
        return data.statistics.product_counts.get(self.product)


class JuraAlertSensor(JuraCoordinatorEntity, SensorEntity):
    """Summary of the alerts the user has to act on."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["ok", "alert"]

    def _active_alerts(self) -> list[dict[str, Any]]:
        # None until the first poll
        data: JuraData | None = self.coordinator.data
        if data is None:
            return []
        return [
            {"bit": bit, "name": name}
            for bit, name in data.alerts.items()
            if bit not in IGNORED_ALERT_BITS
        ]

    @property
    def native_value(self) -> str:
        """Return ok or alert."""
        return "alert" if self._active_alerts() else "ok"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the active alerts."""
        return {"active_alerts": self._active_alerts()}


class JuraSignalStrengthSensor(JuraEntity, SensorEntity):
    """Signal strength of the last advertisement, disabled by default."""

    _attr_device_class = SensorDeviceClass.SIGNAL_STRENGTH
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = SIGNAL_STRENGTH_DECIBELS_MILLIWATT
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _listen_to_advertisements = True

    @property
    def native_value(self) -> int | None:
        """Return the RSSI."""
        return self.device.rssi
