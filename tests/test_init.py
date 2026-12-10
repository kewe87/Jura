"""Tests for setup, unload and migration."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.const import CONF_MAC
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.jura.const import CONF_MANUFACTURER_DATA, DOMAIN
from custom_components.jura.model_scan import (
    DATA_MODEL_SCANS,
    async_start_model_scan,
    async_stop_model_scan,
)

from .conftest import (
    E8_ADV,
    MAC,
    SOURCE_PASSIVE,
    UNKNOWN_ADV,
    Connector,
    inject,
    service_info,
)


async def test_setup_and_unload(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    connector: Connector,
    device_registry: dr.DeviceRegistry,
) -> None:
    """The machine is set up, polled once and closed on unload."""
    assert loaded_entry.state is ConfigEntryState.LOADED
    await loaded_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    [device] = dr.async_entries_for_config_entry(device_registry, loaded_entry.entry_id)
    assert device.identifiers == {(DOMAIN, MAC)}
    assert device.model == "E8 (EB)"
    assert device.name == "JURA E8 (EB)"
    assert device.manufacturer == "JURA"

    assert hass.states.get("sensor.jura_e8_eb_total_products").state == "1234"
    assert hass.states.get("binary_sensor.jura_e8_eb_fill_water").state == "on"
    assert hass.states.get("binary_sensor.jura_e8_eb_connection").state == "on"

    client = loaded_entry.runtime_data.device.client
    await hass.config_entries.async_unload(loaded_entry.entry_id)
    await hass.async_block_till_done()
    assert loaded_entry.state is ConfigEntryState.NOT_LOADED
    assert not connector.client.is_connected
    assert client.ping_task is None


async def test_setup_from_passive_scanner_without_model(
    hass: HomeAssistant, enable_bluetooth: None, connector: Connector
) -> None:
    """A passive proxy without manufacturer data is enough with stored data."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="",
        unique_id=MAC,
        data={CONF_MAC: MAC, CONF_MANUFACTURER_DATA: E8_ADV.hex()},
        minor_version=2,
    )
    inject(hass, service_info(None, connectable=False, source=SOURCE_PASSIVE))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.title == "JURA E8 (EB)"
    # passive only: in range, but nothing can connect
    assert hass.states.get("select.jura_e8_eb_product").state == "unknown"
    assert connector.devices == []
    await hass.config_entries.async_unload(entry.entry_id)


async def test_setup_learns_model_from_advertisement(
    hass: HomeAssistant, enable_bluetooth: None, connector: Connector
) -> None:
    """Old entries without model data take it from an advertisement."""
    entry = MockConfigEntry(
        domain=DOMAIN, title="", unique_id=MAC, data={CONF_MAC: MAC}, minor_version=2
    )
    inject(hass, service_info(connectable=False, source=SOURCE_PASSIVE))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.data[CONF_MANUFACTURER_DATA] == E8_ADV.hex()
    await hass.config_entries.async_unload(entry.entry_id)


async def test_model_scan_until_complete_advertisement(
    hass: HomeAssistant, enable_bluetooth: None, connector: Connector
) -> None:
    """Without model data setup asks for active scans until it arrives."""
    entry = MockConfigEntry(
        domain=DOMAIN, title="", unique_id=MAC, data={CONF_MAC: MAC}, minor_version=2
    )
    inject(hass, service_info(None, connectable=False, source=SOURCE_PASSIVE))
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.bluetooth.async_request_active_scan",
        new_callable=AsyncMock,
    ) as request_scan:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.SETUP_RETRY
        assert entry.entry_id in hass.data[DATA_MODEL_SCANS]

        # the machine advertises, but without the scan response
        inject(hass, service_info(b"\x2a", connectable=False, source=SOURCE_PASSIVE))
        inject(
            hass, service_info(b"\x2a\x05", connectable=False, source=SOURCE_PASSIVE)
        )
        await hass.async_block_till_done()
    # one sweep per interval
    request_scan.assert_called_once()

    # an active scan delivers the model: reload right away
    inject(hass, service_info(E8_ADV + b"\x00"))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data[CONF_MANUFACTURER_DATA] == (E8_ADV + b"\x00").hex()
    assert entry.entry_id not in hass.data[DATA_MODEL_SCANS]
    await hass.config_entries.async_unload(entry.entry_id)


async def test_model_scan_stops_with_entry(
    hass: HomeAssistant, enable_bluetooth: None, connector: Connector
) -> None:
    """Disabling or removing a waiting entry stops the active scans."""
    entry = MockConfigEntry(
        domain=DOMAIN, title="", unique_id=MAC, data={CONF_MAC: MAC}, minor_version=2
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.entry_id in hass.data[DATA_MODEL_SCANS]
    # a retry does not start a second scan
    scan = hass.data[DATA_MODEL_SCANS][entry.entry_id]
    async_start_model_scan(hass, entry)
    assert hass.data[DATA_MODEL_SCANS][entry.entry_id] is scan

    await hass.config_entries.async_set_disabled_by(
        entry.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert entry.entry_id not in hass.data[DATA_MODEL_SCANS]

    # enabled again it waits again, until it is removed
    await hass.config_entries.async_set_disabled_by(entry.entry_id, None)
    await hass.async_block_till_done()
    assert entry.entry_id in hass.data[DATA_MODEL_SCANS]
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.entry_id not in hass.data[DATA_MODEL_SCANS]


async def test_model_scan_with_replayed_history(
    hass: HomeAssistant, enable_bluetooth: None
) -> None:
    """Complete data already in the history ends the scan at once."""
    entry = MockConfigEntry(
        domain=DOMAIN, title="", unique_id=MAC, data={CONF_MAC: MAC}, minor_version=2
    )
    entry.add_to_hass(hass)
    inject(hass, service_info())
    async_start_model_scan(hass, entry)
    assert entry.entry_id not in hass.data[DATA_MODEL_SCANS]
    assert entry.data[CONF_MANUFACTURER_DATA] == E8_ADV.hex()
    # stopping twice does no harm
    async_stop_model_scan(hass, entry.entry_id)


async def test_setup_out_of_range(
    hass: HomeAssistant, enable_bluetooth: None, connector: Connector, entry
) -> None:
    """With stored model data the machine does not have to be in range."""
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("select.jura_e8_eb_product").state == "unavailable"
    assert connector.devices == []

    # the machine is switched on
    inject(hass, service_info())
    await hass.async_block_till_done()
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.jura_e8_eb_total_products").state == "1234"
    await hass.config_entries.async_unload(entry.entry_id)


async def test_setup_unsupported_model(
    hass: HomeAssistant, enable_bluetooth: None, connector: Connector
) -> None:
    """An unknown model is a permanent setup error."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="",
        unique_id=MAC,
        data={CONF_MAC: MAC, CONF_MANUFACTURER_DATA: UNKNOWN_ADV.hex()},
        minor_version=2,
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR


async def test_migrate_unique_id(
    hass: HomeAssistant,
    enable_bluetooth: None,
    connector: Connector,
    entity_registry: er.EntityRegistry,
) -> None:
    """Entries of 1.2 get a unique id, entity ids stay the same."""
    entry = MockConfigEntry(
        domain=DOMAIN, title="", data={CONF_MAC: MAC}, version=1, minor_version=1
    )
    entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "AABBCCDDEEFF_total_product",
        suggested_object_id="aabbccddeeff_total_product",
        config_entry=entry,
    )
    inject(hass, service_info())
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.unique_id == MAC
    assert entry.minor_version == 2
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.aabbccddeeff_total_product").state == "1234"
    await hass.config_entries.async_unload(entry.entry_id)


async def test_migrate_newer_version(
    hass: HomeAssistant, enable_bluetooth: None
) -> None:
    """Entries of a newer version are not touched."""
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_MAC: MAC}, version=2)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.MIGRATION_ERROR
