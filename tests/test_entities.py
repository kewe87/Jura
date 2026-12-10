"""Tests for the entities."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, SERVICE_PRESS
from homeassistant.components.number import (
    ATTR_VALUE,
    DOMAIN as NUMBER_DOMAIN,
    SERVICE_SET_VALUE,
)
from homeassistant.components.select import (
    ATTR_OPTION,
    DOMAIN as SELECT_DOMAIN,
    SERVICE_SELECT_OPTION,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_FRIENDLY_NAME,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from custom_components.jura.core import client as client_module, device as device_module
from custom_components.jura.core.client import UUIDs

from .conftest import KEY, SOURCE_PASSIVE, Connector, inject, service_info

PRODUCT = "select.jura_e8_eb_product"
STRENGTH = "select.jura_e8_eb_coffee_strength"
WATER = "number.jura_e8_eb_water_amount"
MAKE = "button.jura_e8_eb_make"
REFRESH = "button.jura_e8_eb_refresh_statistics"
SWITCH = "switch.jura_e8_eb_connection"


async def _select(hass: HomeAssistant, entity_id: str, option: str) -> None:
    await hass.services.async_call(
        SELECT_DOMAIN,
        SERVICE_SELECT_OPTION,
        {ATTR_ENTITY_ID: entity_id, ATTR_OPTION: option},
        blocking=True,
    )


def _entity(hass: HomeAssistant, domain: str, entity_id: str):
    return hass.data["entity_components"][domain].get_entity(entity_id)


async def test_names_and_categories(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Entities are named by translations and categorized."""
    assert hass.states.get(PRODUCT).attributes[ATTR_FRIENDLY_NAME] == (
        "JURA E8 (EB) Product"
    )
    assert hass.states.get("binary_sensor.jura_e8_eb_cleaning_needed")

    entries = er.async_entries_for_config_entry(entity_registry, loaded_entry.entry_id)
    by_id = {e.entity_id: e for e in entries}
    assert by_id[SWITCH].entity_category == "config"
    assert by_id[REFRESH].entity_category == "diagnostic"
    assert by_id["sensor.jura_e8_eb_signal_strength"].disabled_by == "integration"
    assert by_id["sensor.jura_e8_eb_espresso_count"].disabled_by == "integration"
    assert by_id["sensor.jura_e8_eb_espresso_count"].unique_id == (
        "AABBCCDDEEFF_product_espresso"
    )
    assert by_id["sensor.jura_e8_eb_espresso_count"].translation_key == (
        "product_count"
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_disabled_sensors(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    """Signal strength and product counters work when enabled."""
    await loaded_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.jura_e8_eb_espresso_count").state == "10"
    assert hass.states.get("sensor.jura_e8_eb_signal_strength").state == "-60"

    inject(hass, service_info(b"\x2a\x05\x08\x03\xfb\x3b\x00", rssi=-70))
    await hass.async_block_till_done()
    assert hass.states.get("sensor.jura_e8_eb_signal_strength").state == "-70"


async def test_make_product(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, connector: Connector
) -> None:
    """Select a product, change its settings and make it."""
    assert hass.states.get(MAKE).state == "unavailable"
    assert hass.states.get(STRENGTH).state == "unavailable"
    assert hass.states.get(WATER).state == "unavailable"

    await _select(hass, PRODUCT, "Cafe Barista")
    assert hass.states.get(PRODUCT).state == "Cafe Barista"
    assert hass.states.get(STRENGTH).state == "6"
    state = hass.states.get(WATER)
    assert state.state == "90"
    assert state.attributes["min"] == 25
    assert state.attributes["max"] == 240
    assert state.attributes["step"] == 5

    await _select(hass, STRENGTH, "10")
    assert hass.states.get(STRENGTH).state == "10"
    await hass.services.async_call(
        NUMBER_DOMAIN,
        SERVICE_SET_VALUE,
        {ATTR_ENTITY_ID: WATER, ATTR_VALUE: 50},
        blocking=True,
    )
    assert hass.states.get(WATER).state == "50"

    await hass.services.async_call(
        BUTTON_DOMAIN, SERVICE_PRESS, {ATTR_ENTITY_ID: MAKE}, blocking=True
    )
    command = bytes.fromhex("0028000a0a0000010000090000000000002a")
    assert (UUIDs.START_PRODUCT, bytes([KEY]) + command[1:]) in (
        connector.client.writes
    )


async def test_make_errors(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, connector: Connector
) -> None:
    """Pressing make reports why nothing was made."""
    button = _entity(hass, BUTTON_DOMAIN, MAKE)
    with pytest.raises(ServiceValidationError) as err:
        await button.async_press()
    assert err.value.translation_key == "no_product_selected"

    await _select(hass, PRODUCT, "Espresso")
    await loaded_entry.runtime_data.device.client.wait_connected()
    connector.client.fail_writes = True
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            BUTTON_DOMAIN, SERVICE_PRESS, {ATTR_ENTITY_ID: MAKE}, blocking=True
        )
    assert err.value.translation_key == "command_failed"

    # no connection within the time limit
    client = loaded_entry.runtime_data.device.client
    await client.disconnect()
    connector.fail = True
    with (
        patch.object(device_module, "MAKE_CONNECT_TIMEOUT", 0.05),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN, SERVICE_PRESS, {ATTR_ENTITY_ID: MAKE}, blocking=True
        )
    assert err.value.translation_key == "cannot_connect"
    await client.close()


async def test_make_retries_commands_that_were_not_sent(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, connector: Connector
) -> None:
    """A command lost before it reached the machine is sent again."""
    client = loaded_entry.runtime_data.device.client
    await _select(hass, PRODUCT, "Espresso")
    with (
        patch.object(device_module, "MAKE_RETRY_DELAY", 0),
        patch.object(
            client, "write", side_effect=[client_module.NotSent("lost"), None]
        ) as write,
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN, SERVICE_PRESS, {ATTR_ENTITY_ID: MAKE}, blocking=True
        )
    assert write.call_count == 2

    with (
        patch.object(device_module, "MAKE_RETRY_DELAY", 0),
        patch.object(
            client, "write", side_effect=client_module.NotSent("lost")
        ) as write,
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN, SERVICE_PRESS, {ATTR_ENTITY_ID: MAKE}, blocking=True
        )
    assert err.value.translation_key == "command_not_sent"
    assert write.call_count == device_module.MAKE_WRITE_ATTEMPTS


async def test_make_without_connectable_path(
    hass: HomeAssistant,
    enable_bluetooth: None,
    connector: Connector,
    entry: MockConfigEntry,
) -> None:
    """Make tells the user that no proxy can connect."""
    inject(hass, service_info(connectable=False, source=SOURCE_PASSIVE))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    await _select(hass, PRODUCT, "Espresso")
    with (
        patch.object(device_module, "MAKE_CONNECT_TIMEOUT", 0.1),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN, SERVICE_PRESS, {ATTR_ENTITY_ID: MAKE}, blocking=True
        )
    assert err.value.translation_key == "no_connectable_path"
    await hass.config_entries.async_unload(entry.entry_id)


async def test_in_range_sensor(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    """The in range sensor follows the advertisements."""
    entity_id = "binary_sensor.jura_e8_eb_in_range"
    assert hass.states.get(entity_id).state == "on"
    loaded_entry.runtime_data._async_handle_unavailable(service_info())
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "off"


async def test_refresh_button(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, connector: Connector
) -> None:
    """The refresh button polls now and reports failures."""
    coordinator = loaded_entry.runtime_data
    await hass.services.async_call(
        BUTTON_DOMAIN, SERVICE_PRESS, {ATTR_ENTITY_ID: REFRESH}, blocking=True
    )
    assert hass.states.get("sensor.jura_e8_eb_total_products").state == "1234"

    with (
        patch.object(
            coordinator.device.client, "read_statistics_data", return_value=None
        ),
        patch.object(
            coordinator.device.client, "read_machine_status", return_value=None
        ),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN, SERVICE_PRESS, {ATTR_ENTITY_ID: REFRESH}, blocking=True
        )
    assert err.value.translation_key == "refresh_failed"


async def test_connection_switch(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, connector: Connector
) -> None:
    """The switch opens and closes the connection."""
    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: SWITCH}, blocking=True
    )
    assert hass.states.get(SWITCH).state == "off"
    assert hass.states.get("binary_sensor.jura_e8_eb_connection").state == "off"

    client = loaded_entry.runtime_data.device.client
    assert not client.closed
    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: SWITCH}, blocking=True
    )
    assert hass.states.get(SWITCH).state == "on"

    await client.disconnect()
    connector.fail = True
    with (
        patch.object(client_module, "CONNECT_TIMEOUT", 0.05),
        patch("custom_components.jura.switch.CONNECT_TIMEOUT", 0.05),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: SWITCH}, blocking=True
        )
    assert err.value.translation_key == "cannot_connect"
    await client.close()


async def test_connection_switch_without_connectable_path(
    hass: HomeAssistant,
    enable_bluetooth: None,
    connector: Connector,
    entry: MockConfigEntry,
) -> None:
    """Turning on tells the user that no proxy can connect."""
    inject(hass, service_info(connectable=False, source=SOURCE_PASSIVE))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    with (
        patch("custom_components.jura.switch.CONNECT_TIMEOUT", 0.1),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: SWITCH}, blocking=True
        )
    assert err.value.translation_key == "no_connectable_path"
    assert err.value.translation_placeholders == {"name": "JURA E8 (EB)"}
    await hass.config_entries.async_unload(entry.entry_id)
