"""Validate existing credentials over a short-lived connection before saving."""

import re
from contextlib import nullcontext

import voluptuous as vol
from homeassistant.components import bluetooth
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from . import DOMAIN, READ_ONLY, TOUCH_MODELS, SesameEntry, make_client
from .ble import TRANSPORT_ERRORS, Failure, Link
from .credentials import MODELS, CredentialError, parse_secret

PASSWORD = TextSelector(
    TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="off")
)
ADDRESS = re.compile(r"(?:[A-F0-9]{2}:){5}[A-F0-9]{2}")


class MonitoringOptions(OptionsFlow):
    async def async_step_init(self, user_input: dict | None = None) -> ConfigFlowResult:
        options = self.config_entry.options
        if self.config_entry.data.get("model") in TOUCH_MODELS:
            return self.async_abort(reason="touch_read_only")
        if user_input is not None:
            return self.async_create_entry(
                data={**options, READ_ONLY: user_input[READ_ONLY]}
            )
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {vol.Required(READ_ONLY, default=options.get(READ_ONLY, False)): bool}
            ),
        )


class SesameFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1
    _address: str | None = None
    _advertisement = b""

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return MonitoringOptions()

    async def async_step_bluetooth(
        self, discovery_info: bluetooth.BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        data = discovery_info.manufacturer_data.get(0x055A, b"")
        address = discovery_info.address.upper()
        if (
            not discovery_info.connectable
            or len(data) < 19
            or data[0] not in MODELS
            or not ADDRESS.fullmatch(address)
        ):
            return self.async_abort(reason="not_supported")
        self._address = address
        self._advertisement = data
        await self.async_set_unique_id(address)
        self._abort_if_unique_id_configured()
        self.context["title_placeholders"] = {"address": address}
        return await self.async_step_user()

    async def async_step_user(self, user_input: dict | None = None) -> ConfigFlowResult:
        return await self._credentials("user", user_input)

    async def async_step_reauth(self, entry_data: dict) -> ConfigFlowResult:
        # Never use the existing secret as a form default or submission.
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        return await self._credentials(
            "reauth_confirm", user_input, self._get_reauth_entry()
        )

    async def async_step_reconfigure(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        return await self._credentials(
            "reconfigure", user_input, self._get_reconfigure_entry()
        )

    async def _credentials(
        self, step: str, user_input: dict | None, entry: SesameEntry | None = None
    ) -> ConfigFlowResult:
        if entry:
            self._address = entry.data["address"]
            if entry.unique_id != self._address:
                return self.async_abort(reason="unique_id_mismatch")
            self.context["title_placeholders"] = {"address": self._address}
        errors = {}
        if user_input is not None:
            address = self._address or user_input.get("address", "").strip().upper()
            if not ADDRESS.fullmatch(address):
                errors["address"] = "invalid_address"
            else:
                # A pending discovery card must not block manual setup.
                if not entry:
                    await self.async_set_unique_id(address, raise_on_progress=False)
                    self._abort_if_unique_id_configured()
                touch = (
                    entry.data.get("model") in TOUCH_MODELS
                    if entry
                    else not self._advertisement and user_input.get("touch") is True
                )
                data, errors = await self._validate(
                    address, user_input["secret"], entry, touch
                )
                if not errors:
                    if entry:
                        return self.async_update_reload_and_abort(
                            entry, data_updates=data
                        )
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(
                        title=(
                            f"Sesame {TOUCH_MODELS[data['model']]} UNTESTED {address[-5:]}"
                            if touch
                            else f"Sesame {address[-5:]}"
                        ),
                        data=data,
                        options={READ_ONLY: touch or user_input.get(READ_ONLY, False)},
                    )
        fields = {} if self._address else {vol.Required("address"): str}
        fields[vol.Required("secret")] = PASSWORD
        if not entry and not self._advertisement:
            fields[vol.Optional("touch", default=False)] = bool
        if not entry:
            fields[
                vol.Required(
                    READ_ONLY, default=(user_input or {}).get(READ_ONLY, False)
                )
            ] = bool
        return self.async_show_form(
            step_id=step,
            data_schema=vol.Schema(fields),
            errors=errors,
            description_placeholders={"address": self._address or "AA:BB:CC:DD:EE:FF"},
        )

    async def _validate(
        self, address: str, value: str, entry: SesameEntry | None, touch: bool
    ) -> tuple[dict, dict]:
        info = bluetooth.async_last_service_info(self.hass, address, connectable=True)
        adv = info.manufacturer_data.get(0x055A, b"") if info else self._advertisement
        if touch and (len(adv) < 19 or adv[0] not in TOUCH_MODELS):
            return {}, {"base": "touch_required"}
        if not touch and adv and (len(adv) < 19 or adv[0] not in MODELS):
            return {}, {"base": "unsupported_model"}
        if adv and entry and entry.data.get("model", adv[0]) != adv[0]:
            return {}, {"base": "wrong_lock"}
        try:
            secret = parse_secret(value, adv)
        except CredentialError as err:
            return {}, {"secret": str(err)}

        # A lock may have only one slot. Let the running session close fully
        # before probing, without unloading entities or interrupting a command.
        runtime = getattr(entry, "runtime_data", None)
        if runtime and runtime.link:
            if runtime.link.command_pending:
                return {}, {"base": "busy"}
            runtime.link.invalidate()
        async with runtime.slot if runtime else nullcontext():
            link = Link(
                make_client(secret, adv[0] if adv else None), lambda status: None
            )
            try:
                await link.open(self.hass, address)
            except TRANSPORT_ERRORS:
                error = {
                    Failure.AUTH: "invalid_auth",
                    Failure.PROTOCOL: "protocol",
                }.get(link.failure, "cannot_connect")
                return {}, {"base": error}
            finally:
                await link.close()
        data = {"address": address, "secret": secret}
        if adv:
            data["model"] = adv[0]
        return data, {}
