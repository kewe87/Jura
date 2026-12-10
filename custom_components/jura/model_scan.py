"""Find the model of a machine that was set up without it.

The machine sends its manufacturer data (key and model) only in the scan
response, so only scanners that scan actively see it. Until the model is
known, scanners in "auto" mode are asked for active scans of the machine at
a short interval. This stops as soon as the data is stored, when setup
succeeds or when the entry is unloaded, disabled or removed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
import time

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_MAC
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.util.hass_dict import HassKey

from .const import (
    CONF_MANUFACTURER_DATA,
    DOMAIN,
    MODEL_SCAN_DURATION,
    MODEL_SCAN_INTERVAL,
)
from .core.device import MANUFACTURER_ID, is_complete

_LOGGER = logging.getLogger(__name__)

DATA_MODEL_SCANS: HassKey[dict[str, ModelScan]] = HassKey(f"{DOMAIN}_model_scans")
# time of the last one-shot sweep per entry, kept across setup retries
DATA_SWEEPS: HassKey[dict[str, float]] = HassKey(f"{DOMAIN}_sweeps")

# states in which the entry still waits for the model
WAITING_STATES = {ConfigEntryState.SETUP_RETRY, ConfigEntryState.SETUP_IN_PROGRESS}


@dataclass
class ModelScan:
    """Active scan request for one entry."""

    unsubs: list[CALLBACK_TYPE] = field(default_factory=list)
    done: bool = False


@callback
def async_start_model_scan(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Ask for active scans until complete manufacturer data arrives."""
    scans = hass.data.setdefault(DATA_MODEL_SCANS, {})
    if entry.entry_id in scans:
        return
    entry_id = entry.entry_id
    scan = scans[entry_id] = ModelScan()

    @callback
    def advertisement(
        info: bluetooth.BluetoothServiceInfoBleak, change: bluetooth.BluetoothChange
    ) -> None:
        adv = info.manufacturer_data.get(MANUFACTURER_ID)
        if adv is None or not is_complete(adv):
            # The machine advertises (it was just switched on) but this
            # scanner did not scan actively: ask all "auto" scanners for one
            # sweep now instead of waiting for the next scheduled window.
            _async_request_sweep(hass, entry_id, scan)
            return
        if scan.done:
            return
        _LOGGER.debug("%s: model data found", info.address)
        async_stop_model_scan(hass, entry_id)
        current = hass.config_entries.async_get_entry(entry_id)
        if current is None:
            return
        hass.config_entries.async_update_entry(
            current, data={**current.data, CONF_MANUFACTURER_DATA: adv.hex()}
        )
        if current.state is ConfigEntryState.SETUP_RETRY:
            hass.config_entries.async_schedule_reload(entry_id)

    @callback
    def state_changed() -> None:
        current = hass.config_entries.async_get_entry(entry_id)
        if current is None or current.state not in WAITING_STATES:
            # loaded, unloaded or disabled: nothing to wait for any more
            async_stop_model_scan(hass, entry_id)

    # register first, the advertisement callback may fire right away
    remove_state_listener = entry.async_on_state_change(state_changed)

    @callback
    def remove_state_listener_later() -> None:
        # removing a listener while the entry runs them would skip one
        hass.loop.call_soon(remove_state_listener)

    scan.unsubs.append(remove_state_listener_later)

    matcher = bluetooth.BluetoothCallbackMatcher(
        address=entry.data[CONF_MAC], connectable=False
    )
    try:
        unsub = bluetooth.async_register_callback(
            hass,
            advertisement,
            matcher,
            bluetooth.BluetoothScanningMode.ACTIVE,
            scan_interval=MODEL_SCAN_INTERVAL,
            scan_duration=MODEL_SCAN_DURATION,
        )
    except TypeError:  # pragma: no cover - Home Assistant before 2026.x
        unsub = bluetooth.async_register_callback(
            hass, advertisement, matcher, bluetooth.BluetoothScanningMode.ACTIVE
        )
    if scan.done:
        # complete data came with the replayed history
        unsub()
    else:
        scan.unsubs.append(unsub)


@callback
def async_stop_model_scan(hass: HomeAssistant, entry_id: str) -> None:
    """Stop asking for active scans for an entry."""
    scan = hass.data.get(DATA_MODEL_SCANS, {}).pop(entry_id, None)
    if scan is None:
        return
    scan.done = True
    for unsub in scan.unsubs:
        unsub()
    scan.unsubs.clear()


@callback
def _async_request_sweep(hass: HomeAssistant, entry_id: str, scan: ModelScan) -> None:
    """Request one active sweep, at most once per scan interval."""
    request = getattr(bluetooth, "async_request_active_scan", None)
    if request is None or scan.done:
        return  # pragma: no cover - Home Assistant before 2026.x
    sweeps = hass.data.setdefault(DATA_SWEEPS, {})
    now = time.monotonic()
    if now - sweeps.get(entry_id, -MODEL_SCAN_INTERVAL) < MODEL_SCAN_INTERVAL:
        return
    sweeps[entry_id] = now
    hass.async_create_background_task(
        request(hass, MODEL_SCAN_DURATION), f"{DOMAIN} model scan"
    )
