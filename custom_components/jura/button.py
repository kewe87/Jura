"""Buttons to make the selected product and to refresh the statistics."""

from __future__ import annotations

import logging

from bleak.exc import BleakError

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import JuraConfigEntry, JuraCoordinator
from .core.client import ERROR_NO_CONNECTABLE_PATH, NotConnected, NotSent
from .entity import JuraCoordinatorEntity, JuraEntity

_LOGGER = logging.getLogger(__name__)

# one command at a time, the machine allows a single connection anyway
PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: JuraConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the buttons."""
    coordinator = entry.runtime_data
    async_add_entities(
        [
            JuraMakeButton(coordinator.device, "make"),
            JuraRefreshStatsButton(coordinator, "refresh_stats"),
        ]
    )


class JuraMakeButton(JuraEntity, ButtonEntity):
    """Make the selected product."""

    @property
    def available(self) -> bool:
        """Return True if the machine is in range and a product is selected."""
        return super().available and self.device.product is not None

    async def async_press(self) -> None:
        """Make the selected product."""
        if self.device.product is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="no_product_selected"
            )
        try:
            await self.device.start_product()
        except NotConnected as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=(
                    "no_connectable_path"
                    if err.reason == ERROR_NO_CONNECTABLE_PATH
                    else "cannot_connect"
                ),
                translation_placeholders={"name": self.device.name},
            ) from err
        except NotSent as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_not_sent",
                translation_placeholders={"name": self.device.name},
            ) from err
        except (BleakError, ConnectionError, TimeoutError) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"name": self.device.name},
            ) from err


class JuraRefreshStatsButton(JuraCoordinatorEntity, ButtonEntity):
    """Read statistics and alerts now."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: JuraCoordinator, key: str) -> None:
        """Initialize the button."""
        super().__init__(coordinator, key)

    @property
    def available(self) -> bool:
        """Return True while the machine is in range."""
        return self.device.available

    async def async_press(self) -> None:
        """Read statistics and alerts now."""
        await self.coordinator.async_refresh()
        if not self.coordinator.last_update_success:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="refresh_failed",
                translation_placeholders={"name": self.device.name},
            ) from self.coordinator.last_exception
