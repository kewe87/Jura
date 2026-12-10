"""Config flow for JURA coffee machines."""

from __future__ import annotations

from typing import Any

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_MAC

try:
    import probatio as vol
except ImportError:  # pragma: no cover - Home Assistant before probatio
    import voluptuous as vol  # type: ignore[no-redef]

from .const import CONF_MANUFACTURER_DATA, DOMAIN
from .core.device import (
    MANUFACTURER_ID,
    UnsupportedModel,
    get_machine,
    is_complete,
)

# local name of the Smart Connect dongle, passive scanners may not have it
LOCAL_NAME = "TT214H BlueFrog"


class JuraConfigFlow(ConfigFlow, domain=DOMAIN):
    """Config flow for JURA coffee machines."""

    VERSION = 1
    MINOR_VERSION = 2

    def __init__(self) -> None:
        """Initialize the flow."""
        self._discovery: bluetooth.BluetoothServiceInfoBleak | None = None
        # address: (model, manufacturer data)
        self._discovered: dict[str, tuple[str | None, bytes | None]] = {}

    async def _async_model(self, adv: bytes | None) -> str | None:
        """Return the model name, None if the advertisement has none.

        Raises UnsupportedModel for an unknown model.
        """
        if adv is None or not is_complete(adv):
            return None
        machine = await self.hass.async_add_executor_job(get_machine, adv)
        return machine["model"]

    def _create_entry(self, address: str) -> ConfigFlowResult:
        model, adv = self._discovered[address]
        data = {CONF_MAC: address}
        if adv is not None and is_complete(adv):
            data[CONF_MANUFACTURER_DATA] = adv.hex()
        # without a model setup names the entry once it knows the model
        return self.async_create_entry(title=_name(model) if model else "", data=data)

    async def async_step_bluetooth(
        self, discovery_info: bluetooth.BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle a machine discovered by any Bluetooth scanner."""
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()

        adv = discovery_info.manufacturer_data.get(MANUFACTURER_ID)
        try:
            model = await self._async_model(adv)
        except UnsupportedModel:
            return self.async_abort(reason="not_supported")

        self._discovery = discovery_info
        self._discovered[discovery_info.address] = (model, adv)
        self.context["title_placeholders"] = {"name": _name(model)}
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm a discovered machine."""
        assert self._discovery is not None
        address = self._discovery.address
        if user_input is not None:
            return self._create_entry(address)

        self._set_confirm_only()
        return self.async_show_form(
            step_id="bluetooth_confirm",
            description_placeholders={
                "name": _name(self._discovered[address][0]),
                "address": address,
            },
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick a machine from the discovered ones."""
        if user_input is not None:
            address: str = user_input[CONF_MAC]
            await self.async_set_unique_id(address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            return self._create_entry(address)

        configured = self._async_current_ids(include_ignore=False)
        for info in bluetooth.async_discovered_service_info(self.hass, False):
            address = info.address
            if address in configured or address in self._discovered:
                continue
            adv = info.manufacturer_data.get(MANUFACTURER_ID)
            if adv is None and info.name != LOCAL_NAME:
                continue
            try:
                model = await self._async_model(adv)
            except UnsupportedModel:
                continue
            self._discovered[address] = (model, adv)

        if not self._discovered:
            return self.async_abort(reason="no_devices_found")

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_MAC): vol.In(
                        {
                            address: f"{_name(model)} ({address})"
                            for address, (model, _) in self._discovered.items()
                        }
                    )
                }
            ),
        )


def _name(model: str | None) -> str:
    return f"JURA {model}" if model else "JURA"
