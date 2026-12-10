"""Tests for the machine model."""

from __future__ import annotations

import io
from unittest.mock import patch
import zipfile

from bleak.backends.device import BLEDevice
import pytest

from custom_components.jura.core import device as device_module
from custom_components.jura.core.device import (
    Device,
    EmptyModel,
    get_machine,
    is_complete,
    parse_alerts,
    parse_statistics,
)

E8_ADV = b"*\x05\x08\x03\xfb;"


def make_device() -> Device:
    machine = get_machine(E8_ADV)
    device = Device(
        "Jura",
        machine["model"],
        machine["products"],
        machine["alerts"],
        machine["key"],
        BLEDevice("AA:BB:CC:DD:EE:FF", None, None),
    )
    device.client.ping = lambda *args: None
    return device


@pytest.mark.parametrize("adv", [b"", b"*", b"*\x05\x08\x03", b"*\x05\x08\x03\x00\x00"])
def test_incomplete_manufacturer_data(adv: bytes) -> None:
    """Passive scanners deliver truncated data, it never selects a model."""
    assert not is_complete(adv)
    with pytest.raises(EmptyModel):
        get_machine(adv)


def test_parse_statistics() -> None:
    """Counters of 0xFFFF mean zero, an implausible total is ignored."""
    products = make_device().products
    data = (5).to_bytes(3, "big") + bytes(3) + (0xFFFF).to_bytes(3, "big") + b"\x01"
    statistics = parse_statistics(data, products)
    assert statistics is not None
    assert statistics.total_products == 5
    assert statistics.product_counts == {"Espresso": 0}

    assert parse_statistics(bytes(6), products) is None
    assert parse_statistics((2000000).to_bytes(3, "big"), products) is None
    assert parse_statistics(b"", products) is None


def test_parse_alerts() -> None:
    """Unknown bits are named by their number."""
    assert parse_alerts(bytes([0x2A, 0xC0, 0x00, 0x01]), {0: "insert tray"}) == {
        0: "insert tray",
        1: "unknown alert 1",
        23: "unknown alert 23",
    }


async def test_settings_need_a_product() -> None:
    """Settings and making need a selected product."""
    device = make_device()
    device.select_option("coffee_strength", "10")
    assert device.values == {}
    with pytest.raises(ValueError):
        await device.start_product()


def test_machine_file_variants(tmp_path) -> None:
    """A single product and a file without alerts are handled."""
    xml = (
        '<JOE><PRODUCTS><PRODUCT Name="Espresso" Code="02"/></PRODUCTS></JOE>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as f:
        f.writestr("JOE_MACHINES.TXT", "15355;TEST;EF1;0\n")
        f.writestr("documents/xml/EF1/test.xml", xml)
    path = tmp_path / "resources.zip"
    path.write_bytes(buf.getvalue())

    with patch.object(device_module, "Path") as mock_path:
        mock_path.return_value.parent.__truediv__.return_value = path
        machine = get_machine(E8_ADV)

    assert machine["model"] == "TEST"
    assert machine["products"] == [{"@Name": "Espresso", "@Code": "02"}]
    assert machine["alerts"] == {}
