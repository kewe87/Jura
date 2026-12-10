"""Diagnostics for JURA coffee machines."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components import bluetooth
from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_MAC
from homeassistant.core import HomeAssistant

from .const import CONF_MANUFACTURER_DATA
from .coordinator import JuraConfigEntry

# the manufacturer data contains the encryption key and serial numbers, the
# source is the address of the scanner
TO_REDACT = {CONF_MAC, CONF_MANUFACTURER_DATA, "source"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: JuraConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data
    device = coordinator.device
    client = device.client
    address = coordinator.address

    advertisement: dict[str, Any] | None = None
    if info := bluetooth.async_last_service_info(hass, address, False):
        adv = info.manufacturer_data.get(171)
        advertisement = {
            "source": info.source,
            "connectable": info.connectable,
            "rssi": info.rssi,
            "manufacturer_data_length": None if adv is None else len(adv),
        }

    return {
        "entry": {
            "title": entry.title,
            "version": entry.version,
            "minor_version": entry.minor_version,
            "data": async_redact_data(dict(entry.data), TO_REDACT),
        },
        "machine": {
            "model": device.model,
            "products": device.active_products(),
            "selects": device.selects(),
            "numbers": device.numbers(),
            "alert_bits": len(device.alerts),
            "available": device.available,
            "connected": device.connected,
            "rssi": device.rssi,
            "last_seen": device.last_seen.isoformat() if device.last_seen else None,
        },
        "bluetooth": {
            "last_advertisement": async_redact_data(advertisement, TO_REDACT)
            if advertisement
            else None,
            "connectable_path": bluetooth.async_ble_device_from_address(
                hass, address, connectable=True
            )
            is not None,
            "scanners": bluetooth.async_scanner_count(hass, connectable=False),
            "connectable_scanners": bluetooth.async_scanner_count(
                hass, connectable=True
            ),
        },
        "client": {
            "connected": client.is_connected,
            "last_error": client.last_error,
            "queued_operations": len(client.queue),
        },
        "coordinator": {
            "last_update_success": coordinator.last_update_success,
            "last_exception": repr(coordinator.last_exception)
            if coordinator.last_exception
            else None,
            "data": asdict(coordinator.data) if coordinator.data else None,
        },
    }
