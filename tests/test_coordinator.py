"""Tests for advertisement tracking and polling."""

from __future__ import annotations

from unittest.mock import patch

from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from custom_components.jura.const import CONF_MANUFACTURER_DATA, DOMAIN
from custom_components.jura.core import client as client_module
from custom_components.jura.core.client import UUIDs

from .conftest import (
    E8_ADV,
    SOURCE_PASSIVE,
    Connector,
    inject,
    service_info,
)

TOTAL = "sensor.jura_e8_eb_total_products"


async def test_poll(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, connector: Connector
) -> None:
    """Statistics and alerts are read through the connection."""
    coordinator = loaded_entry.runtime_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.last_update_success
    assert coordinator.data.statistics.total_products == 1234
    assert coordinator.data.statistics.product_counts["Espresso"] == 10
    assert coordinator.data.alerts == {1: "fill water"}
    assert (UUIDs.STATS_COMMAND, bytes([0x2A, 0x00, 0x01, 0xFF, 0xFF])) in (
        connector.client.writes
    )
    state = hass.states.get("sensor.jura_e8_eb_alerts")
    assert state.state == "alert"
    assert state.attributes["active_alerts"] == [{"bit": 1, "name": "fill water"}]


async def test_partial_read_keeps_previous_data(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, connector: Connector
) -> None:
    """Statistics that cannot be read keep the last values."""
    coordinator = loaded_entry.runtime_data
    await coordinator.async_refresh()
    # implausible total
    connector.client.reads[UUIDs.STATS_DATA] = bytes(12)
    await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert coordinator.data.statistics.total_products == 1234

    # nothing readable at all
    with (
        patch.object(
            coordinator.device.client, "read_statistics_data", return_value=None
        ),
        patch.object(
            coordinator.device.client, "read_machine_status", return_value=None
        ),
    ):
        await coordinator.async_refresh()
    assert not coordinator.last_update_success
    await hass.async_block_till_done()
    assert hass.states.get(TOTAL).state == "unavailable"


async def test_cannot_connect(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, connector: Connector
) -> None:
    """A failing connection makes the polled entities unavailable."""
    coordinator = loaded_entry.runtime_data
    await coordinator.device.client.disconnect()
    connector.fail = True
    with patch.object(client_module, "CONNECT_TIMEOUT", 0.1):
        await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert not coordinator.last_update_success
    assert hass.states.get(TOTAL).state == "unavailable"
    await coordinator.device.client.close()


async def test_out_of_range_and_back(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, connector: Connector
) -> None:
    """Out of range nothing is polled, an advertisement wakes the machine."""
    coordinator = loaded_entry.runtime_data
    device = coordinator.device
    await coordinator.async_refresh()
    await device.client.disconnect()

    coordinator._async_handle_unavailable(service_info())
    await hass.async_block_till_done()
    assert not device.available
    assert hass.states.get(TOTAL).state == "unavailable"
    assert hass.states.get("select.jura_e8_eb_product").state == "unavailable"
    assert hass.states.get("binary_sensor.jura_e8_eb_connection").state == "off"

    # no connection attempt while out of range
    connects = len(connector.devices)
    await coordinator.async_refresh()
    assert len(connector.devices) == connects
    assert coordinator.last_update_success

    # the machine is switched on again: connect without waiting for the poll
    with patch.object(coordinator, "async_request_refresh") as request_refresh:
        inject(hass, service_info(E8_ADV + b"\x01"))
        await hass.async_block_till_done(wait_background_tasks=True)
    assert device.available
    assert device.connected
    assert len(connector.devices) == connects + 1
    request_refresh.assert_called_once()
    # only key and model are stored, the rest changes too often
    assert loaded_entry.data[CONF_MANUFACTURER_DATA] == E8_ADV.hex()


async def test_wake_up_tolerates_slow_start(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, connector: Connector
) -> None:
    """A machine that refuses connections at first is connected later."""
    coordinator = loaded_entry.runtime_data
    device = coordinator.device
    await device.client.disconnect()
    coordinator._async_handle_unavailable(service_info())

    attempts = 0
    original = Connector.__call__

    async def slow_start(self, *args, **kwargs):
        nonlocal attempts
        attempts += 1
        self.fail = attempts < 4
        return await original(self, *args, **kwargs)

    with (
        patch.object(Connector, "__call__", slow_start),
        patch.object(coordinator, "async_request_refresh") as request_refresh,
    ):
        inject(hass, service_info(E8_ADV + b"\x02"))
        await hass.async_block_till_done(wait_background_tasks=True)
    assert attempts == 4
    assert device.connected
    request_refresh.assert_called_once()


async def test_wake_up_without_connection(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, connector: Connector
) -> None:
    """If the machine never accepts a connection, the next poll tries again."""
    coordinator = loaded_entry.runtime_data
    await coordinator.device.client.disconnect()
    coordinator._async_handle_unavailable(service_info())
    connector.fail = True
    with (
        patch("custom_components.jura.coordinator.WAKE_CONNECT_TIMEOUT", 0.1),
        patch.object(coordinator, "async_request_refresh") as request_refresh,
    ):
        inject(hass, service_info(E8_ADV + b"\x03"))
        await hass.async_block_till_done(wait_background_tasks=True)
    request_refresh.assert_not_called()
    await coordinator.device.client.close()


async def test_incomplete_advertisement_keeps_model(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    """Passive scanners without manufacturer data change nothing."""
    device = loaded_entry.runtime_data.device
    inject(hass, service_info(b"", connectable=False, source=SOURCE_PASSIVE))
    inject(hass, service_info(b"\x00", connectable=False, rssi=-90))
    await hass.async_block_till_done()
    assert loaded_entry.data[CONF_MANUFACTURER_DATA] == E8_ADV.hex()
    assert device.key == 0x2A


async def test_new_key(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    """A new key from the advertisement is used for the next commands."""
    device = loaded_entry.runtime_data.device
    inject(hass, service_info(b"\x2b" + E8_ADV[1:]))
    await hass.async_block_till_done()
    assert device.key == 0x2B
    assert device.client.key == 0x2B
    assert loaded_entry.data[CONF_MANUFACTURER_DATA] == "2b" + E8_ADV[1:].hex()


async def test_no_connectable_path_issue(
    hass: HomeAssistant,
    enable_bluetooth: None,
    connector: Connector,
    entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Only passive scanners hear the machine: raise a repair issue."""
    inject(hass, service_info(connectable=False, source=SOURCE_PASSIVE))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    issue_id = f"no_connectable_path_{entry.entry_id}"

    for _ in range(3):
        await coordinator.async_refresh()
    assert not coordinator.last_update_success
    assert connector.devices == []
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_placeholders == {"name": "JURA E8 (EB)"}

    # an active proxy comes into range
    inject(hass, service_info())
    await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

    # the issue goes away with the entry
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="no_connectable_path",
    )
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
