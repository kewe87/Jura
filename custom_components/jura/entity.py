"""Base entities for JURA coffee machines."""

from __future__ import annotations

from homeassistant.helpers.device_registry import (
    CONNECTION_BLUETOOTH,
    CONNECTION_NETWORK_MAC,
    DeviceInfo,
)
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import JuraCoordinator
from .core.device import Device


def device_info(device: Device) -> DeviceInfo:
    """Return the device registry entry of a machine."""
    return DeviceInfo(
        connections={
            (CONNECTION_BLUETOOTH, device.mac),
            # used by versions before 1.3.0, kept so the device is not split
            (CONNECTION_NETWORK_MAC, device.mac),
        },
        identifiers={(DOMAIN, device.mac)},
        manufacturer="JURA",
        model=device.model,
        name=device.name or f"JURA {device.model}",
    )


def unique_id(device: Device, key: str) -> str:
    """Return the unique id of an entity, unchanged since the first versions."""
    return device.mac.replace(":", "") + "_" + key


class JuraEntity(Entity):
    """Entity whose state lives in the Device (selection, connection)."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    # update on every advertisement, not only on state changes
    _listen_to_advertisements = False

    def __init__(self, device: Device, attr: str) -> None:
        """Initialize the entity."""
        self.device = device
        self.attr = attr

        self._attr_translation_key = attr
        self._attr_unique_id = unique_id(device, attr)
        self._attr_device_info = device_info(device)

    @property
    def available(self) -> bool:
        """Return True while the machine is in Bluetooth range."""
        return self.device.available

    async def async_added_to_hass(self) -> None:
        """Write the state on every change of the machine."""
        await super().async_added_to_hass()
        self.async_on_remove(self.device.add_listener(self.async_write_ha_state))
        if self._listen_to_advertisements:
            self.async_on_remove(
                self.device.add_listener(
                    self.async_write_ha_state, advertisements=True
                )
            )


class JuraCoordinatorEntity(CoordinatorEntity[JuraCoordinator]):
    """Entity whose state is read from the machine by the coordinator."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: JuraCoordinator, key: str) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self.device = coordinator.device
        self._attr_translation_key = key
        self._attr_unique_id = unique_id(self.device, key)
        self._attr_device_info = device_info(self.device)

    @property
    def available(self) -> bool:
        """Return True if the machine is in range and the last poll worked."""
        return (
            super().available
            and self.device.available
            and self.coordinator.data is not None
        )

    async def async_added_to_hass(self) -> None:
        """Also follow the availability of the machine."""
        await super().async_added_to_hass()
        self.async_on_remove(self.device.add_listener(self.async_write_ha_state))
