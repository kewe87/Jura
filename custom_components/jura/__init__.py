"""The JURA coffee machines integration."""

from __future__ import annotations

import logging

from bleak.backends.device import BLEDevice

from homeassistant.components import bluetooth
from homeassistant.const import CONF_MAC, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import issue_registry as ir

from .const import (
    ADVERTISEMENT_TIMEOUT,
    CONF_MANUFACTURER_DATA,
    DOMAIN,
    ISSUE_NO_CONNECTABLE_PATH,
)
from .coordinator import JuraConfigEntry, JuraCoordinator
from .core.device import (
    MANUFACTURER_ID,
    Device,
    EmptyModel,
    UnsupportedModel,
    get_machine,
    is_complete,
    model_data_changed,
)

__all__ = ["get_machine"]

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]


async def _async_get_manufacturer_data(
    hass: HomeAssistant, entry: JuraConfigEntry
) -> bytes:
    """Return complete manufacturer data of the machine.

    Prefer a current advertisement (from any scanner, passive ones too), fall
    back to the data stored with the entry and wait for an advertisement only
    if neither has it.
    """
    address: str = entry.data[CONF_MAC]
    for connectable in (False, True):
        info = bluetooth.async_last_service_info(hass, address, connectable)
        if info and is_complete(adv := info.manufacturer_data.get(MANUFACTURER_ID)):
            assert adv is not None
            return adv

    if stored := entry.data.get(CONF_MANUFACTURER_DATA):
        return bytes.fromhex(stored)

    def is_complete_advertisement(info: bluetooth.BluetoothServiceInfoBleak) -> bool:
        return is_complete(info.manufacturer_data.get(MANUFACTURER_ID))

    try:
        # ACTIVE also asks scanners in "auto" mode for an active scan, the
        # model is often only in the scan response
        info = await bluetooth.async_process_advertisements(
            hass,
            is_complete_advertisement,
            bluetooth.BluetoothCallbackMatcher(address=address, connectable=False),
            bluetooth.BluetoothScanningMode.ACTIVE,
            ADVERTISEMENT_TIMEOUT,
        )
    except TimeoutError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="waiting_for_advertisement",
            translation_placeholders={"address": address},
        ) from err
    return info.manufacturer_data[MANUFACTURER_ID]


async def async_setup_entry(hass: HomeAssistant, entry: JuraConfigEntry) -> bool:
    """Set up a JURA coffee machine from a config entry."""
    address: str = entry.data[CONF_MAC]
    adv = await _async_get_manufacturer_data(hass, entry)

    try:
        machine = await hass.async_add_executor_job(get_machine, adv)
    except (EmptyModel, UnsupportedModel) as err:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="unsupported_model",
            translation_placeholders={"model": str(err.args[0] if err.args else 0)},
        ) from err

    # keep the model data for the next start, passive scanners often deliver
    # advertisements without it
    if model_data_changed(entry.data.get(CONF_MANUFACTURER_DATA), adv):
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_MANUFACTURER_DATA: adv.hex()}
        )
    if not entry.title:
        hass.config_entries.async_update_entry(entry, title=f"JURA {machine['model']}")

    ble_device = bluetooth.async_ble_device_from_address(
        hass, address, connectable=False
    )
    if ble_device is None:
        # not in range right now, connections look the device up anyway
        ble_device = BLEDevice(address, None, None)

    @callback
    def connectable_device() -> BLEDevice | None:
        return bluetooth.async_ble_device_from_address(hass, address, connectable=True)

    device = Device(
        entry.title,
        machine["model"],
        machine["products"],
        machine["alerts"],
        machine["key"],
        ble_device,
        connectable_device,
    )
    coordinator = JuraCoordinator(hass, entry, device)
    entry.runtime_data = coordinator
    entry.async_on_unload(coordinator.async_start())

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # first poll in the background, the machine may be switched off and
    # setup must not wait for a Bluetooth connection
    entry.async_create_background_task(
        hass, coordinator.async_refresh(), f"{DOMAIN} first refresh"
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: JuraConfigEntry) -> bool:
    """Unload a config entry and close the Bluetooth connection."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await entry.runtime_data.device.client.close()
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: JuraConfigEntry) -> None:
    """Remove repair issues of a removed entry."""
    ir.async_delete_issue(hass, DOMAIN, f"{ISSUE_NO_CONNECTABLE_PATH}_{entry.entry_id}")


async def async_migrate_entry(hass: HomeAssistant, entry: JuraConfigEntry) -> bool:
    """Migrate old entries, newer versions are refused by Home Assistant."""
    if entry.minor_version < 2:
        # 1.1: no unique id, bluetooth discovery needs it to find the entry
        unique_id = entry.unique_id or entry.data[CONF_MAC].upper()
        hass.config_entries.async_update_entry(
            entry, unique_id=unique_id, minor_version=2
        )
        _LOGGER.debug("Migrated %s to version 1.2", entry.entry_id)

    return True
