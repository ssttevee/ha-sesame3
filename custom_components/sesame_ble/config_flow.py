"""Validate existing credentials over a short-lived connection before saving."""

import re

import voluptuous as vol
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from sesame_protocol import Client

from . import DOMAIN
from .ble import TRANSPORT_ERRORS, Link

PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


class SesameFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1
    _address: str | None = None

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        data = discovery_info.manufacturer_data.get(0x055A, b"")
        if (
            not discovery_info.connectable
            or len(data) < 19
            or data[0] not in (5, 7, 16)
        ):
            return self.async_abort(reason="not_supported")
        self._address = discovery_info.address.upper()
        await self.async_set_unique_id(self._address)
        self._abort_if_unique_id_configured()
        self.context["title_placeholders"] = {"address": self._address}
        return await self.async_step_user()

    async def async_step_user(self, user_input: dict | None = None) -> ConfigFlowResult:
        errors = {}
        if user_input is not None:
            address = self._address or user_input.get("address", "").strip().upper()
            secret = user_input["secret"].strip()
            if not re.fullmatch(r"(?:[A-F0-9]{2}:){5}[A-F0-9]{2}", address):
                errors["address"] = "invalid_address"
            elif not re.fullmatch("[a-fA-F0-9]{32}", secret):
                errors["secret"] = "invalid_secret"
            else:
                # A pending Bluetooth card must not block manual setup.
                await self.async_set_unique_id(address, raise_on_progress=False)
                self._abort_if_unique_id_configured()
                link = Link(Client(bytes.fromhex(secret)), lambda status: None)
                try:
                    await link.open(self.hass, address)
                except TRANSPORT_ERRORS:
                    errors["base"] = (
                        "invalid_auth" if link.invalid else "cannot_connect"
                    )
                finally:
                    await link.close()
                if not errors:
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(
                        title=f"Sesame {address[-5:]}",
                        data={"address": address, "secret": secret},
                    )
        fields = {} if self._address else {vol.Required("address"): str}
        fields[vol.Required("secret")] = PASSWORD
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(fields),
            errors=errors,
            description_placeholders={"address": self._address or "AA:BB:CC:DD:EE:FF"},
        )
