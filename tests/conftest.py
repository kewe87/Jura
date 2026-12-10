"""Common fixtures for the Jura tests."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Generator
import time
from typing import Any
from unittest.mock import PropertyMock, patch

from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.const import CONF_MAC
from homeassistant.core import HomeAssistant

from custom_components.jura.const import CONF_MANUFACTURER_DATA, DOMAIN
from custom_components.jura.core import client as client_module
from custom_components.jura.core.client import UUIDs
from custom_components.jura.core.encryption import encdec

MAC = "AA:BB:CC:DD:EE:FF"
KEY = 0x2A
# E8 (EB)
E8_ADV = b"*\x05\x08\x03\xfb;"
# article number 0xFFFF does not exist
UNKNOWN_ADV = b"*\x05\x08\x03\xff\xff"

SOURCE_ACTIVE = "00:00:00:00:00:01"
SOURCE_PASSIVE = "11:22:33:44:55:66"

# total 1234, Espresso (code 02) 10, Coffee (code 03) 20
STATISTICS = (
    (1234).to_bytes(3, "big")
    + (0).to_bytes(3, "big")
    + (10).to_bytes(3, "big")
    + (20).to_bytes(3, "big")
)
# bit 1: "fill water" on the E8
STATUS = bytes([KEY, 0x40]) + bytes(18)


def service_info(
    adv: bytes | None = E8_ADV,
    *,
    connectable: bool = True,
    source: str = SOURCE_ACTIVE,
    address: str = MAC,
    name: str = "TT214H BlueFrog",
    rssi: int = -60,
) -> BluetoothServiceInfoBleak:
    """Return an advertisement of the machine."""
    manufacturer_data = {} if adv is None else {171: adv}
    return BluetoothServiceInfoBleak(
        name=name,
        address=address,
        rssi=rssi,
        manufacturer_data=manufacturer_data,
        service_data={},
        service_uuids=[],
        source=source,
        device=BLEDevice(address, name, {}),
        advertisement=AdvertisementData(
            local_name=name,
            manufacturer_data=manufacturer_data,
            service_data={},
            service_uuids=[],
            rssi=rssi,
            tx_power=-127,
            platform_data=(),
        ),
        connectable=connectable,
        time=time.monotonic(),
        tx_power=-127,
    )


def inject(hass: HomeAssistant, info: BluetoothServiceInfoBleak) -> None:
    """Feed an advertisement to the Bluetooth manager."""
    bluetooth.async_get_advertisement_callback(hass)(info)


class FakeBleakClient:
    """GATT server of a machine, answers reads with encrypted payloads."""

    def __init__(self) -> None:
        """Initialize the fake."""
        self.is_connected = True
        self.writes: list[tuple[str, bytes]] = []
        self.reads: dict[str, bytes] = {
            UUIDs.STATS_COMMAND: bytes([KEY, 0x00]),
            UUIDs.STATS_DATA: encdec(STATISTICS, KEY),
            UUIDs.MACHINE_STATUS: encdec(STATUS, KEY),
        }
        self.fail_writes = False

    async def write_gatt_char(self, uuid: str, data: bytes, response: bool) -> None:
        """Record a write."""
        if self.fail_writes and uuid != UUIDs.P_MODE:
            raise client_module.BleakError("write failed")
        self.writes.append((uuid, encdec(data, KEY)))

    async def read_gatt_char(self, uuid: str) -> bytes:
        """Answer a read."""
        return self.reads[uuid]

    async def disconnect(self) -> None:
        """Disconnect."""
        self.is_connected = False


class Connector:
    """Replacement for establish_connection."""

    def __init__(self) -> None:
        """Initialize."""
        self.client = FakeBleakClient()
        self.devices: list[BLEDevice] = []
        self.fail = False

    async def __call__(
        self, cls: Any, device: BLEDevice, name: str, **kwargs: Any
    ) -> FakeBleakClient:
        """Connect to the fake machine."""
        self.devices.append(device)
        await asyncio.sleep(0)
        if self.fail:
            raise client_module.BleakError("no slot")
        self.client = FakeBleakClient() if not self.client.is_connected else self.client
        return self.client


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Allow Home Assistant to load the integration under test."""


@pytest.fixture
def entity_registry_enabled_by_default() -> Generator[None]:
    """Enable entities that are disabled by default."""
    with patch(
        "homeassistant.helpers.entity.Entity.entity_registry_enabled_default",
        new_callable=PropertyMock,
        return_value=True,
    ):
        yield


@pytest.fixture
def connector() -> Generator[Connector]:
    """Replace the Bluetooth connection with a fake machine."""
    connector = Connector()
    with (
        patch.object(client_module, "establish_connection", connector),
        patch.object(client_module, "TICK", 0.01),
        patch.object(client_module, "RETRY_DELAY", 0.01),
        patch.object(client_module, "MAX_RETRY_DELAY", 0.01),
        patch.object(client_module, "CONNECT_TIMEOUT", 0.5),
    ):
        yield connector


@pytest.fixture
def entry() -> MockConfigEntry:
    """Return a config entry with known model data."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="JURA E8 (EB)",
        unique_id=MAC,
        data={CONF_MAC: MAC, CONF_MANUFACTURER_DATA: E8_ADV.hex()},
        version=1,
        minor_version=2,
    )


@pytest.fixture
async def loaded_entry(
    hass: HomeAssistant,
    enable_bluetooth: None,
    connector: Connector,
    entry: MockConfigEntry,
) -> AsyncGenerator[MockConfigEntry]:
    """Set up the integration with the machine in range."""
    inject(hass, service_info())
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    # includes the first poll, it runs as a background task
    await hass.async_block_till_done(wait_background_tasks=True)
    yield entry
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
