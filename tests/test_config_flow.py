"""Tests for the config flow."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_BLUETOOTH, SOURCE_USER
from homeassistant.const import CONF_MAC
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.jura.const import CONF_MANUFACTURER_DATA, DOMAIN

from .conftest import E8_ADV, MAC, SOURCE_PASSIVE, UNKNOWN_ADV, inject, service_info

pytestmark = pytest.mark.usefixtures("enable_bluetooth")


@pytest.fixture(autouse=True)
def no_setup():
    """Do not set up the created entries."""
    with patch("custom_components.jura.async_setup_entry", return_value=True):
        yield


async def test_bluetooth_discovery(hass: HomeAssistant) -> None:
    """A machine discovered by a passive scanner is confirmed and added."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_BLUETOOTH},
        data=service_info(connectable=False, source=SOURCE_PASSIVE),
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "bluetooth_confirm"
    assert result["description_placeholders"] == {
        "name": "JURA E8 (EB)",
        "address": MAC,
    }

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "JURA E8 (EB)"
    assert result["data"] == {CONF_MAC: MAC, CONF_MANUFACTURER_DATA: E8_ADV.hex()}
    assert result["result"].unique_id == MAC


async def test_bluetooth_discovery_without_model(hass: HomeAssistant) -> None:
    """Without manufacturer data the model is detected during setup."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_BLUETOOTH},
        data=service_info(b"", connectable=False, source=SOURCE_PASSIVE),
    )
    assert result["description_placeholders"]["name"] == "JURA"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == ""
    assert result["data"] == {CONF_MAC: MAC}


async def test_bluetooth_discovery_unsupported(hass: HomeAssistant) -> None:
    """Unknown models are not offered."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=service_info(UNKNOWN_ADV)
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_supported"


async def test_bluetooth_discovery_already_configured(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    """A configured machine is not discovered again."""
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=service_info()
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_user_no_devices(hass: HomeAssistant) -> None:
    """Abort when no machine is in range."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


async def test_user(hass: HomeAssistant) -> None:
    """Pick a machine from the discovered ones."""
    other = "11:11:11:11:11:11"
    named = "22:22:22:22:22:22"
    unsupported = "33:33:33:33:33:33"
    configured = "44:44:44:44:44:44"
    MockConfigEntry(domain=DOMAIN, unique_id=configured, data={}).add_to_hass(hass)
    inject(hass, service_info(connectable=False, source=SOURCE_PASSIVE))
    inject(hass, service_info(None, address=other, name="Some speaker"))
    inject(hass, service_info(None, address=named))
    inject(hass, service_info(UNKNOWN_ADV, address=unsupported))
    inject(hass, service_info(address=configured))
    await hass.async_block_till_done()
    # discovery flows started by the manifest matcher are not in the way
    for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN):
        hass.config_entries.flow.async_abort(flow["flow_id"])

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    options = result["data_schema"].schema[CONF_MAC].container
    assert options == {
        MAC: f"JURA E8 (EB) ({MAC})",
        named: f"JURA ({named})",
    }

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_MAC: MAC}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "JURA E8 (EB)"
    assert result["data"] == {CONF_MAC: MAC, CONF_MANUFACTURER_DATA: E8_ADV.hex()}
    assert result["result"].unique_id == MAC


async def test_user_configured_meanwhile(hass: HomeAssistant) -> None:
    """Abort if the machine was added while the form was open."""
    inject(hass, service_info())
    await hass.async_block_till_done()
    for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN):
        hass.config_entries.flow.async_abort(flow["flow_id"])

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    MockConfigEntry(domain=DOMAIN, unique_id=MAC, data={}).add_to_hass(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_MAC: MAC}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
