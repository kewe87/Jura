"""Model of a JURA coffee machine."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
import logging
from pathlib import Path
from typing import Any, TypedDict
from zipfile import ZipFile

from bleak.backends.device import BLEDevice
import xmltodict

from .client import (
    BLEDeviceCallback,
    Client,
    NotConnected,
    NotSent,
    UUIDs,
)

_LOGGER = logging.getLogger(__name__)

# Making a product waits this long for a connection. The machine and its
# Bluetooth dongle need a while after power-on before they accept one.
MAKE_CONNECT_TIMEOUT = 120
# a command that never reached the machine is sent again this often
MAKE_WRITE_ATTEMPTS = 3
MAKE_RETRY_DELAY = 2

# Bluetooth SIG company identifier used by the JURA Smart Connect dongle
MANUFACTURER_ID = 171
# key, versions, unused, article number (bytes 4-5)
MIN_MANUFACTURER_DATA = 6

SELECTS = [
    "product",  # 1
    "grinder_ratio",  # 2
    "coffee_strength",  # 3
    "temperature",  # 7
]

NUMBERS = [
    "water_amount",  # 4
    "milk_amount",  # 5
    "milk_foam_amount",  # 6
    "bypass",  # 10
    "milk_break",  # 11
]

type Product = dict[str, Any]


class Attribute(TypedDict, total=False):
    """State of a select or number."""

    options: list[str]
    default: str | None

    min: int
    max: int
    step: int
    value: int


class Machine(TypedDict):
    """Machine description from the J.O.E. resources."""

    model: str
    products: list[Product]
    alerts: dict[int, str]
    key: int


@dataclass
class Statistics:
    """Product counters of the machine."""

    total_products: int | None = None
    product_counts: dict[str, int] = field(default_factory=dict)


class Device:
    """A JURA coffee machine."""

    def __init__(
        self,
        name: str,
        model: str,
        products: list[Product],
        alerts: dict[int, str],
        key: int,
        device: BLEDevice,
        ble_device_callback: BLEDeviceCallback | None = None,
    ) -> None:
        """Initialize the machine."""
        self.name = name
        self.model = model
        self.products = products
        self.alerts = alerts

        self.client = Client(device, self.set_connected, key, ble_device_callback)
        self.mac: str = device.address

        self.connected = False
        # True while Home Assistant receives advertisements of the machine
        self.available = True
        self.rssi: int | None = None
        self.last_seen: datetime | None = None

        self.options = get_options(self.products)

        self.product: Product | None = None
        self.values: dict[str, int] = {}
        self._listeners: list[Callable[[], None]] = []
        # one product at a time
        self._make_lock = asyncio.Lock()
        self._advertisement_listeners: list[Callable[[], None]] = []

        self.statistics = Statistics()
        self.active_alerts: dict[int, str] = {}

    @property
    def key(self) -> int:
        """Return the encryption key."""
        return self.client.key

    @key.setter
    def key(self, key: int) -> None:
        self.client.key = key

    def add_listener(
        self, handler: Callable[[], None], *, advertisements: bool = False
    ) -> Callable[[], None]:
        """Call handler on every state change, returns a remove function.

        With advertisements=True the handler is called on new advertisements
        instead, they can arrive often when several scanners hear the machine.
        """
        listeners = self._advertisement_listeners if advertisements else self._listeners
        listeners.append(handler)

        def remove() -> None:
            listeners.remove(handler)

        return remove

    def _notify(self) -> None:
        for handler in list(self._listeners):
            handler()

    def update_ble(self, rssi: int | None, last_seen: datetime) -> None:
        """Remember the last advertisement."""
        self.rssi = rssi
        self.last_seen = last_seen
        for handler in list(self._advertisement_listeners):
            handler()

    def set_available(self, available: bool) -> None:
        """Set whether the machine is in Bluetooth range."""
        if self.available != available:
            self.available = available
            self._notify()

    def set_connected(self, connected: bool) -> None:
        """Set the connection state, called by the client."""
        if self.connected != connected:
            self.connected = connected
            self._notify()

    def selects(self) -> list[str]:
        """Return the selects this machine supports."""
        products = str(self.products).lower()
        return [k for k in SELECTS if k in products]

    def numbers(self) -> list[str]:
        """Return the numbers this machine supports."""
        products = str(self.products).lower()
        return [k for k in NUMBERS if k in products]

    def active_products(self) -> list[str]:
        """Return the names of the products the machine offers."""
        return [i["@Name"] for i in self.products if i.get("@Active") != "false"]

    def attribute(self, attr: str) -> Attribute:
        """Return the state of a select or number."""
        if attr == "product":
            return Attribute(
                options=self.active_products(),
                default=self.product["@Name"] if self.product else None,
            )

        attribute = self.product and self.product.get(attr.upper())
        if not attribute:
            return {"options": self.options[attr]} if attr in self.options else {}

        if "@Value" in attribute:
            return Attribute(
                min=int(attribute["@Min"]),
                max=int(attribute["@Max"]),
                step=int(attribute["@Step"]),
                value=int(self.values.get(attr, attribute["@Value"])),
            )

        default = self.values.get(attr)
        items = attribute["ITEM"]
        if default is None:
            default = int(attribute["@Default"], 16)
        return Attribute(
            options=[i["@Name"] for i in items],
            default=next(
                (i["@Name"] for i in items if int(i["@Value"], 16) == default),
                None,
            ),
        )

    def select_option(self, attr: str, option: str) -> None:
        """Select an option of a select."""
        if attr == "product":
            self.select_product(option)
            return

        attribute = self.product and self.product.get(attr.upper())
        if not attribute:
            return

        value = next(i["@Value"] for i in attribute["ITEM"] if i["@Name"] == option)
        self.set_value(attr, int(value, 16))

    def set_value(self, attr: str, value: int) -> None:
        """Set the value of a number or select of the selected product."""
        # connect early, the user is going to make a product
        self.client.ping()

        self.values[attr] = value
        self._notify()

    def select_product(self, product: str) -> None:
        """Select a product and reset its settings to the defaults."""
        # connect early, the user is going to make a product
        self.client.ping()

        self.product = next(i for i in self.products if i["@Name"] == product)
        self.values = {}
        self._notify()

    async def start_product(self) -> None:
        """Make the selected product.

        Waits up to MAKE_CONNECT_TIMEOUT for a connection. A command that
        never reached the machine (the connection dropped while it was
        queued) is sent again; a write that failed on the machine is not, it
        may have started the product.

        Raises NotConnected, NotSent or the error of the failed write.
        """
        if self.product is None:
            raise ValueError("no product selected")
        command = self.command()

        async with self._make_lock:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + MAKE_CONNECT_TIMEOUT
            for attempt in range(1, MAKE_WRITE_ATTEMPTS + 1):
                remaining = deadline - loop.time()
                if remaining <= 0 or not await self.client.wait_connected(remaining):
                    raise NotConnected(self.client.last_error)
                try:
                    await self.client.write(command, UUIDs.START_PRODUCT)
                except NotSent:
                    if attempt == MAKE_WRITE_ATTEMPTS:
                        raise
                    _LOGGER.debug("command not sent, attempt %s", attempt)
                    await asyncio.sleep(MAKE_RETRY_DELAY)
                else:
                    _LOGGER.debug("product %s started", self.product["@Name"])
                    return

    def command(self) -> bytes:
        """Return the command to make the selected product."""
        assert self.product is not None
        data = bytearray(18)

        # set product
        data[1] = int(self.product["@Code"], 16)

        for attr in SELECTS + NUMBERS:
            attribute = self.product.get(attr.upper())
            if not attribute:
                continue

            if attr in self.values:
                # set user's value
                value = self.values[attr]
            elif "@Value" in attribute:
                # set default int value
                value = int(attribute["@Value"])
            else:
                # set default list value
                value = int(attribute["@Default"], 16)

            if step := int(attribute.get("@Step", 0)):
                value = int(value / step)

            pos = int(attribute["@Argument"][1:])
            data[pos] = value

        # additional data (some unknown)
        # data[0] = self.client.key
        # data[9] = 1
        # data[16] = 6
        # need to be set or the machine will go into a half broken state
        data[17] = self.client.key

        return bytes(data)

    async def read_statistics(self) -> Statistics | None:
        """Read the product counters, None if the machine did not answer."""
        data = await self.client.read_statistics_data()
        if data is None:
            _LOGGER.debug("Failed to read statistics data")
            return None

        statistics = parse_statistics(data, self.products)
        if statistics is None:
            return None

        self.statistics = statistics
        return statistics

    async def read_alerts(self) -> dict[int, str] | None:
        """Read the active alerts, None if the machine did not answer."""
        data = await self.client.read_machine_status()
        if data is None:
            _LOGGER.debug("Failed to read machine status data")
            return None

        self.active_alerts = parse_alerts(data, self.alerts)
        return self.active_alerts


def parse_statistics(data: bytes, products: list[Product]) -> Statistics | None:
    """Parse the statistics characteristic, None for implausible data."""
    # Convert all 3-byte chunks to integers
    counts = []
    for i in range(0, len(data) - 2, 3):
        count = int.from_bytes(data[i : i + 3], "big")
        if count == 0xFFFF:  # means 0 it seems
            count = 0
        counts.append(count)

    total = counts[0] if counts else None
    _LOGGER.debug("Total products from data: %s", total)

    # remove aberrant values if any
    if not total or total > 1000000:
        _LOGGER.debug("Implausible total %s, ignoring statistics", total)
        return None

    # get the names associated to the products counts
    product_counts = {}
    for i, count in enumerate(counts[1:], start=1):
        product = next((p for p in products if int(p["@Code"], 16) == i), None)
        if product:
            product_counts[product["@Name"]] = count

    return Statistics(total_products=total, product_counts=product_counts)


def parse_alerts(data: bytes, alerts: dict[int, str]) -> dict[int, str]:
    """Parse the machine status characteristic into the active alerts."""
    active = {}
    for i in range((len(data) - 1) * 8):
        offset_abs = (i >> 3) + 1
        offset_byte = 7 - (i & 0b111)
        if (data[offset_abs] >> offset_byte) & 0b1:
            active[i] = alerts.get(i, f"unknown alert {i}")
    return active


class EmptyModel(Exception):
    """The advertisement does not contain a model."""


class UnsupportedModel(Exception):
    """The model is not in the J.O.E. resources."""


def is_complete(adv: bytes | None) -> bool:
    """Return True if manufacturer data contains a model id.

    Passive scanners may deliver the advertisement without (or with
    truncated) manufacturer data.
    """
    return (
        adv is not None
        and len(adv) >= MIN_MANUFACTURER_DATA
        and int.from_bytes(adv[4:6], "little") != 0
    )


def model_data_changed(stored: str | None, adv: bytes) -> bool:
    """Return True if key or model in adv differ from the stored hex data.

    The rest of the advertisement (versions, last connected app) may change
    often and is not worth storing.
    """
    if stored is None:
        return True
    return (
        bytes.fromhex(stored)[:MIN_MANUFACTURER_DATA] != (adv[:MIN_MANUFACTURER_DATA])
    )


def get_machine(adv: bytes) -> Machine:
    """Return the machine description for manufacturer data.

    Does blocking I/O, run it in an executor inside Home Assistant.
    """
    if not is_complete(adv):
        raise EmptyModel()
    model_id = int.from_bytes(adv[4:6], "little")

    path = Path(__file__).parent / "resources.zip"
    with ZipFile(path) as f:
        prefix = str(model_id).encode()
        with f.open("JOE_MACHINES.TXT") as txt:
            try:
                line = next(i for i in txt.readlines() if i.startswith(prefix))
            except StopIteration:
                raise UnsupportedModel(model_id) from None
            items = line.decode().split(";")

        dirname = f"documents/xml/{items[2].upper()}/"
        filename = next(
            i.filename
            for i in f.filelist
            if i.filename.startswith(dirname) and i.filename.endswith(".xml")
        )

        with f.open(filename) as xml:
            raw = xmltodict.parse(xml.read())
            products = raw["JOE"]["PRODUCTS"]["PRODUCT"]
            if isinstance(products, dict):
                products = [products]

            try:
                alerts = {
                    int(i["@Bit"]): i["@Name"] for i in raw["JOE"]["ALERTS"]["ALERT"]
                }
            except (KeyError, TypeError):
                alerts = {}

    # First byte is the encryption key
    return Machine(model=items[1], products=products, alerts=alerts, key=adv[0])


def get_options(products: list[Product]) -> dict[str, list[str]]:
    """Return all options of every select over all products."""
    return {
        attr: list(
            {
                option["@Name"]: None
                for product in products
                for option in product.get(attr.upper(), {}).get("ITEM", [])
            }.keys()  # unique keys with save order
        )
        for attr in SELECTS
    }
