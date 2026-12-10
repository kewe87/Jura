"""Tests for the diagnostics."""

from __future__ import annotations

from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from homeassistant.core import HomeAssistant

from .conftest import E8_ADV, MAC


async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    loaded_entry: MockConfigEntry,
) -> None:
    """Diagnostics show the state without address and key."""
    await loaded_entry.runtime_data.async_refresh()
    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, loaded_entry
    )

    text = str(diagnostics)
    assert MAC not in text
    assert E8_ADV.hex() not in text

    assert diagnostics["entry"]["data"] == {
        "mac": "**REDACTED**",
        "manufacturer_data": "**REDACTED**",
    }
    assert diagnostics["machine"]["model"] == "E8 (EB)"
    assert diagnostics["machine"]["available"] is True
    assert diagnostics["bluetooth"]["connectable_path"] is True
    assert diagnostics["bluetooth"]["last_advertisement"]["source"] == "**REDACTED**"
    assert diagnostics["client"]["last_error"] is None
    assert diagnostics["coordinator"]["last_update_success"] is True
    assert diagnostics["coordinator"]["data"]["statistics"]["total_products"] == 1234
    assert diagnostics["coordinator"]["data"]["alerts"] == {"1": "fill water"}
