"""Coordinator for a JURA coffee machine."""

from __future__ import annotations

from dataclasses import dataclass, field
import logging

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_MAC
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    CONF_MANUFACTURER_DATA,
    DOMAIN,
    ISSUE_NO_CONNECTABLE_PATH,
    NO_CONNECTABLE_PATH_ISSUE_AFTER,
    UPDATE_INTERVAL,
    WAKE_CONNECT_TIMEOUT,
)
from .core.client import ERROR_NO_CONNECTABLE_PATH
from .core.device import (
    MANUFACTURER_ID,
    Device,
    Statistics,
    is_complete,
    model_data_changed,
)

_LOGGER = logging.getLogger(__name__)

type JuraConfigEntry = ConfigEntry[JuraCoordinator]


@dataclass
class JuraData:
    """Data read from the machine."""

    statistics: Statistics | None = None
    alerts: dict[int, str] = field(default_factory=dict)


class JuraCoordinator(DataUpdateCoordinator[JuraData]):
    """Track advertisements and poll statistics and alerts of a machine.

    Advertisements are accepted from every scanner, including passive
    proxies, they only tell that the machine is in range. Connections are
    made through a connectable scanner, see Client.
    """

    config_entry: JuraConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: JuraConfigEntry, device: Device
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {device.mac}",
            update_interval=UPDATE_INTERVAL,
        )
        self.device = device
        self.address: str = entry.data[CONF_MAC]
        self._no_connectable_path = 0

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        """Start tracking advertisements, returns a stop function."""
        self.device.set_available(
            bluetooth.async_address_present(self.hass, self.address, False)
        )
        unsubs = [
            # The model data is stored with the entry already, so there is no
            # need to ask scanners for active scans (scan responses): passive
            # advertisements tell whether the machine is in range.
            bluetooth.async_register_callback(
                self.hass,
                self._async_handle_advertisement,
                bluetooth.BluetoothCallbackMatcher(
                    address=self.address, connectable=False
                ),
                bluetooth.BluetoothScanningMode.PASSIVE,
            ),
            bluetooth.async_track_unavailable(
                self.hass, self._async_handle_unavailable, self.address, False
            ),
        ]

        @callback
        def stop() -> None:
            for unsub in unsubs:
                unsub()

        return stop

    @callback
    def _async_handle_advertisement(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        change: bluetooth.BluetoothChange,
    ) -> None:
        _LOGGER.debug(
            "%s: advertisement from %s, connectable %s, rssi %s, data %s",
            self.address,
            service_info.source,
            service_info.connectable,
            service_info.rssi,
            service_info.manufacturer_data,
        )
        self._async_update_manufacturer_data(
            service_info.manufacturer_data.get(MANUFACTURER_ID)
        )
        self.device.update_ble(service_info.rssi, dt_util.utcnow())

        if self.device.available:
            return

        # The machine was out of range or switched off and is back. Connect
        # right away instead of waiting for the next poll, so the machine is
        # ready as soon as it accepts connections.
        _LOGGER.info("%s is back in Bluetooth range", self.device.name)
        self.device.set_available(True)
        self.config_entry.async_create_background_task(
            self.hass, self._async_wake_up(), f"{DOMAIN} wake up"
        )

    async def _async_wake_up(self) -> None:
        """Connect to a machine that just appeared, then poll it.

        After power-on the machine and its dongle advertise a while before
        they accept connections, so connection attempts go on (with backoff)
        for WAKE_CONNECT_TIMEOUT. The connection is held for ACTIVE_TIME.
        """
        if await self.device.client.wait_connected(WAKE_CONNECT_TIMEOUT):
            await self.async_request_refresh()
        else:
            _LOGGER.debug(
                "%s: no connection after wake up: %s",
                self.address,
                self.device.client.last_error,
            )

    @callback
    def _async_handle_unavailable(
        self, service_info: bluetooth.BluetoothServiceInfoBleak
    ) -> None:
        if self.device.available:
            _LOGGER.info("%s is out of Bluetooth range", self.device.name)
        self.device.set_available(False)

    @callback
    def _async_update_manufacturer_data(self, adv: bytes | None) -> None:
        """Keep the newest complete manufacturer data.

        Passive scanners often deliver the advertisement without it, those
        are ignored and the last complete data is kept.
        """
        if adv is None or not is_complete(adv):
            return
        if adv[0] != self.device.key:
            _LOGGER.debug("%s: new key %s", self.address, adv[0])
            self.device.key = adv[0]
        if model_data_changed(self.config_entry.data.get(CONF_MANUFACTURER_DATA), adv):
            self.hass.config_entries.async_update_entry(
                self.config_entry,
                data={**self.config_entry.data, CONF_MANUFACTURER_DATA: adv.hex()},
            )

    async def _async_update_data(self) -> JuraData:
        """Read statistics and alerts.

        Nothing is read while the machine is out of range, its entities are
        unavailable then anyway. This keeps the integration from trying to
        connect to a machine that is switched off.
        """
        if not self.device.available:
            return self.data or JuraData()

        client = self.device.client
        if not await client.wait_connected():
            self._async_connection_failed(client.last_error)

        self._async_connection_ok()

        statistics = await self.device.read_statistics()
        alerts = await self.device.read_alerts()
        if statistics is None and alerts is None:
            raise UpdateFailed(translation_domain=DOMAIN, translation_key="read_failed")

        previous = self.data or JuraData()
        return JuraData(
            statistics=statistics or previous.statistics,
            alerts=alerts if alerts is not None else previous.alerts,
        )

    @callback
    def _async_connection_failed(self, error: str | None) -> None:
        if error == ERROR_NO_CONNECTABLE_PATH:
            self._no_connectable_path += 1
            if self._no_connectable_path >= NO_CONNECTABLE_PATH_ISSUE_AFTER:
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    f"{ISSUE_NO_CONNECTABLE_PATH}_{self.config_entry.entry_id}",
                    is_fixable=False,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key=ISSUE_NO_CONNECTABLE_PATH,
                    translation_placeholders={"name": self.device.name},
                    learn_more_url="https://github.com/kewe87/Jura#bluetooth-proxies",
                )
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="no_connectable_path",
                translation_placeholders={"name": self.device.name},
            )
        raise UpdateFailed(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"name": self.device.name},
        )

    @callback
    def _async_connection_ok(self) -> None:
        if self._no_connectable_path:
            self._no_connectable_path = 0
            ir.async_delete_issue(
                self.hass,
                DOMAIN,
                f"{ISSUE_NO_CONNECTABLE_PATH}_{self.config_entry.entry_id}",
            )
