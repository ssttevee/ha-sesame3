"""Validate existing credentials over a short-lived connection before saving."""

import asyncio
import re
from contextlib import nullcontext
from time import monotonic

import voluptuous as vol
from homeassistant.components import bluetooth
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    FileSelector,
    FileSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from pysesame_os3 import Advertisement, parse_advertisement

from . import DOMAIN, READ_ONLY, TOUCH_MODELS, SesameEntry, make_client
from .ble import TRANSPORT_ERRORS, Failure, Link
from .calibration import CalibrationOptions
from .contact import CONTACT
from .credentials import MODELS, CredentialError, parse_secret
from .qr import read_upload

PASSWORD = TextSelector(
    TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="off")
)
ADDRESS = re.compile(r"(?:[A-F0-9]{2}:){5}[A-F0-9]{2}")


class MonitoringOptions(CalibrationOptions):
    async def async_step_init(self, user_input: dict | None = None) -> ConfigFlowResult:
        options = self.config_entry.options
        if self.config_entry.data.get("model") in TOUCH_MODELS:
            return self.async_abort(reason="touch_read_only")
        if user_input is not None:
            if user_input.get("configure_contact"):
                self._read_only = user_input[READ_ONLY]
                return await self.async_step_contact()
            if user_input.get("calibrate"):
                return self.start_calibration(user_input[READ_ONLY])
            return self.async_create_entry(
                data={**options, READ_ONLY: user_input[READ_ONLY]}
            )
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        READ_ONLY, default=options.get(READ_ONLY, False)
                    ): bool,
                    vol.Optional("calibrate", default=False): bool,
                    vol.Optional("configure_contact", default=False): bool,
                }
            ),
        )

    async def async_step_contact(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        entry = self.config_entry
        if user_input is None:
            schema = vol.Schema(
                {
                    vol.Optional(CONTACT): EntitySelector(
                        EntitySelectorConfig(domain="binary_sensor")
                    )
                }
            )
            return self.async_show_form(
                step_id="contact",
                data_schema=self.add_suggested_values_to_schema(schema, entry.options),
            )
        sensor = user_input.get(CONTACT)
        if not sensor:
            options = dict(entry.options)
            options.pop(CONTACT, None)
            return self.async_create_entry(data=options)
        if (
            self._read_only
            or entry.options.get(READ_ONLY)
            or not sensor.startswith("binary_sensor.")
            or entry.state is not ConfigEntryState.LOADED
        ):
            return self.async_abort(reason="contact_unavailable")
        link = entry.runtime_data.link
        if not link or not link.protocol.ops_delay or not link.protocol.settings:
            return self.async_abort(reason="contact_unavailable")
        self._contact_link = link
        self._contact_runtime = entry.runtime_data
        self._contact_data = entry.data
        self._contact_options = entry.options
        self._sensor = sensor
        self._delay = link.protocol.ops_delay
        self._ordinary = link.protocol.settings.auto_lock_seconds
        return await self.async_step_confirm_contact()

    def _contact_current(self) -> bool:
        entry = self.config_entry
        return (
            entry.state is ConfigEntryState.LOADED
            and entry.disabled_by is None
            and entry.options is self._contact_options
            and entry.data is self._contact_data
            and not entry.options.get(READ_ONLY)
            and entry.runtime_data is self._contact_runtime
        )

    async def async_step_confirm_contact(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        entry = self.config_entry
        if user_input is None:
            return self.async_show_form(
                step_id="confirm_contact",
                description_placeholders={
                    "name": entry.title,
                    "sensor": self._sensor,
                    "delay": str(self._delay.raw),
                    "ordinary": str(self._ordinary),
                },
                data_schema=vol.Schema({vol.Required("confirm", default=False): bool}),
            )
        if user_input.get("confirm") is not True:
            return self.async_abort(reason="contact_cancelled")
        link = self._contact_link
        if (
            not self._contact_current()
            or entry.runtime_data.link is not link
            or link.calibration is not None
            or link.protocol.ops_delay != self._delay
            or not link.protocol.settings
            or link.protocol.settings.auto_lock_seconds != self._ordinary
        ):
            return self.async_abort(reason="contact_unavailable")
        try:
            link.check_idle()
            if self._delay.raw != 5:
                await link.set_post_close()
                self._verify_until = monotonic() + 300
                return await self.async_step_verify_contact()
        except TRANSPORT_ERRORS:
            return self.async_abort(reason="contact_unverified")
        return self.async_create_entry(data={**entry.options, CONTACT: self._sensor})

    async def async_step_verify_contact(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        """Sample the normal reconnect only; never dispatch another command."""
        if not self._contact_current() or monotonic() >= self._verify_until:
            return self.async_abort(reason="contact_unverified")
        runtime = self._contact_runtime
        link = runtime.link
        if (
            user_input is None
            or not runtime.status
            or not link
            or link is self._contact_link
            or not link.protocol.settings
            or not link.protocol.ops_delay
        ):
            return self.async_show_form(
                step_id="verify_contact",
                description_placeholders={"sensor": self._sensor},
                data_schema=vol.Schema({}),
            )
        try:
            link.check_idle()
        except TRANSPORT_ERRORS:
            return self.async_abort(reason="contact_unverified")
        if (
            link.calibration is not None
            or link.protocol.settings.auto_lock_seconds != self._ordinary
            or link.protocol.ops_delay.raw != 5
        ):
            return self.async_abort(reason="contact_unverified")
        return self.async_create_entry(
            data={**self._contact_options, CONTACT: self._sensor}
        )


class SesameFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1
    _address: str | None = None
    _advertisement: Advertisement | None = None
    _review_data: bytes | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return MonitoringOptions()

    async def async_step_bluetooth(
        self, discovery_info: bluetooth.BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        adv = parse_advertisement(discovery_info.manufacturer_data.get(0x055A, b""))
        address = discovery_info.address.upper()
        if (
            not discovery_info.connectable
            or adv is None
            or not ADDRESS.fullmatch(address)
        ):
            return self.async_abort(reason="not_supported")
        self._address = address
        self._advertisement = adv
        await self.async_set_unique_id(address)
        self._abort_if_unique_id_configured()
        self.context["title_placeholders"] = {"address": address}
        if not adv.registered:
            self._review_data = bytes(discovery_info.manufacturer_data[0x055A])
            return await self.async_step_registration()
        return await self.async_step_user()

    async def async_step_registration(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        """Review only. No safe recovery contract for a lost registration reply."""
        if not self._address or not self._advertisement or not self._review_data:
            return self.async_abort(reason="not_supported")
        if user_input is not None and user_input.get("possession") is True:
            self._abort_if_unique_id_configured()
            info = bluetooth.async_last_service_info(
                self.hass, self._address, connectable=True
            )
            if (
                not info
                or not info.connectable
                or info.address.upper() != self._address
                or info.manufacturer_data.get(0x055A) != self._review_data
            ):
                return self.async_abort(reason="registration_changed")
            return self.async_abort(reason="registration_unavailable")
        return self.async_show_form(
            step_id="registration",
            data_schema=vol.Schema({vol.Required("possession", default=False): bool}),
            errors={} if user_input is None else {"possession": "confirm_possession"},
            description_placeholders={
                "model": MODELS[self._advertisement.model],
                "address": self._address,
            },
        )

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
            value = user_input.get("secret", "")
            upload = user_input.get("qr_image")
            if upload:
                # Consume even on invalid addresses, conflicting input or duplicates.
                decoded = await asyncio.shield(
                    self.hass.async_add_executor_job(read_upload, self.hass, upload)
                )
                if value:
                    errors["base"] = "choose_one"
                elif decoded is None:
                    errors["qr_image"] = "invalid_image"
                else:
                    value = decoded
            elif not value:
                errors["base"] = "choose_one"
            if not ADDRESS.fullmatch(address):
                errors["address"] = "invalid_address"
            if not errors:
                # A pending discovery card must not block manual setup.
                if not entry:
                    await self.async_set_unique_id(address, raise_on_progress=False)
                    self._abort_if_unique_id_configured()
                touch = (
                    entry.data.get("model") in TOUCH_MODELS
                    if entry
                    else not self._advertisement and user_input.get("touch") is True
                )
                if touch and upload:
                    errors["qr_image"] = "invalid_share"
                else:
                    data, errors = await self._validate(address, value, entry, touch)
                if upload and "secret" in errors:
                    errors["qr_image"] = errors.pop("secret")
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
        fields[vol.Optional("secret")] = PASSWORD
        fields[vol.Optional("qr_image")] = FileSelector(
            FileSelectorConfig(accept="image/png")
        )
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
        model = None
        adv = self._advertisement
        if touch:
            raw = info.manufacturer_data.get(0x055A, b"") if info else b""
            if len(raw) < 19 or raw[0] not in TOUCH_MODELS:
                return {}, {"base": "touch_required"}
            model = raw[0]
        elif info is not None and 0x055A in info.manufacturer_data:
            adv = parse_advertisement(info.manufacturer_data[0x055A])
            if adv is None:
                return {}, {"base": "unsupported_model"}
        if adv:
            if not adv.registered:
                return {}, {"base": "needs_setup"}
            if self._advertisement and adv != self._advertisement:
                return {}, {"base": "wrong_lock"}
            model = adv.model
        if model is not None and entry and entry.data.get("model", model) != model:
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
            link = Link(make_client(secret, model), lambda status: None)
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
        if model is not None:
            data["model"] = model
        return data, {}
