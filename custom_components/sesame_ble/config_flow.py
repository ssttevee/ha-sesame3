"""Validate existing credentials over a short-lived connection before saving."""

import asyncio
import re
from contextlib import nullcontext
from dataclasses import dataclass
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
from pysesame_os3 import Advertisement, Endpoints, parse_advertisement

from . import DOMAIN, READ_ONLY, TOUCH_MODELS, SesameEntry, make_client
from .ble import TRANSPORT_ERRORS, Failure, Link
from .calibration import SAMPLE_AGE, CalibrationOptions
from .contact import CONTACT
from .credentials import MODELS, Credential, CredentialError, parse_credential
from .qr import read_upload

PASSWORD = TextSelector(
    TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="off")
)
ADDRESS = re.compile(r"(?:[A-F0-9]{2}:){5}[A-F0-9]{2}")


class MonitoringOptions(CalibrationOptions):
    async def async_step_init(self, user_input: dict | None = None) -> ConfigFlowResult:
        if self.config_entry.data.get("model") in TOUCH_MODELS:
            return self.async_abort(reason="touch_read_only")
        return self.async_show_menu(
            step_id="init", menu_options=["calibrate", "contact", "access", "info"]
        )

    async def async_step_info(self, user_input=None) -> ConfigFlowResult:
        if user_input is not None:
            return await self.async_step_init()
        entry = self.config_entry
        runtime = getattr(entry, "runtime_data", None)
        settings = runtime.protocol.settings if runtime and runtime.status else None
        return self.async_show_form(
            step_id="info",
            description_placeholders={
                "model": MODELS.get(entry.data.get("model"), "Sesame 5 family"),
                "address": entry.data["address"],
                "status": "Connected" if runtime and runtime.status else "Offline",
                "access": "Read-only" if entry.options.get(READ_ONLY) else "Control enabled",
                "contact": entry.options.get(CONTACT, "—"),
                "locked": str(settings.lock_position) if settings else "—",
                "unlocked": str(settings.unlock_position) if settings else "—",
            },
            data_schema=vol.Schema({}),
        )

    async def async_step_access(self, user_input=None) -> ConfigFlowResult:
        options = self.config_entry.options
        if user_input is not None:
            if options is not self._access_options:
                return self.async_abort(reason="access_changed")
            return self.async_create_entry(
                data={**options, READ_ONLY: user_input[READ_ONLY]}
            )
        self._access_options = options
        return self.async_show_form(
            step_id="access",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        READ_ONLY, default=options.get(READ_ONLY, False)
                    ): bool,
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
        if entry.options.get(READ_ONLY):
            return self.async_abort(reason="contact_read_only")
        if (
            not sensor.startswith("binary_sensor.")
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
        if not self._contact_ready():
            return self.async_abort(reason="contact_unavailable")
        if self._delay.raw == 5:
            return self.async_create_entry(data={**entry.options, CONTACT: self._sensor})
        return self._save_once(
            self._write_delay, self._wait_contact, "verify_contact", "contact_saved"
        )

    def _contact_ready(self) -> bool:
        link = self._contact_link
        if (
            not self._contact_current()
            or self._contact_runtime.link is not link
            or link.calibration is not None
            or link.protocol.ops_delay != self._delay
            or not link.protocol.settings
            or link.protocol.settings.auto_lock_seconds != self._ordinary
        ):
            return False
        try:
            link.check_idle()
            if self._delay.raw != 5:
                if not link.protocol.status or monotonic() - link.sample_time > SAMPLE_AGE:
                    return False
                Endpoints.sample(link.protocol.status)
        except (ConnectionError, ValueError):
            return False
        return True

    async def _write_delay(self) -> str | None:
        if not self._contact_ready():
            return "contact_unavailable"
        try:
            await self._contact_link.set_post_close()
        except TRANSPORT_ERRORS:
            return "contact_unverified"
        self._verify_until = monotonic() + 300
        return None

    def _readback_link(self) -> Link | None:
        runtime = self._contact_runtime
        link = runtime.link
        if (
            not runtime.status
            or not link
            or link is self._contact_link
            or not link.protocol.settings
            or not link.protocol.ops_delay
        ):
            return None
        return link

    async def _wait_contact(self) -> str | None:
        # Late delay notifications do not emit a status event. Inspect only local
        # login data; never request a BLE read or repeat the approved write.
        while self._contact_current() and monotonic() < self._verify_until:
            if self._readback_link():
                return None
            await asyncio.sleep(0.25)
        return "contact_unverified"

    async def async_step_contact_saved(self, user_input=None) -> ConfigFlowResult:
        if self._reason:
            return self.async_abort(reason=self._reason)
        if not self._contact_current() or monotonic() >= self._verify_until:
            return self.async_abort(reason="contact_unverified")
        link = self._readback_link()
        if not link:
            return self.async_abort(reason="contact_unverified")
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


RETRY_SECONDS = 600


@dataclass(frozen=True, repr=False)
class Attempt:
    step: str
    address: str
    credential: Credential
    touch: bool
    read_only: bool
    field: str


class SesameFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1
    _address: str | None = None
    _advertisement: Advertisement | None = None
    _review_data: bytes | None = None
    _pending: Attempt | None = None
    _retry_error = ""
    _expired_step: str | None = None
    _timer: asyncio.TimerHandle | None = None
    _removed = False

    @callback
    def _clear(self) -> None:
        self._pending = None
        self._expired_step = None
        if self._timer:
            self._timer.cancel()
            self._timer = None

    @callback
    def _expire(self) -> None:
        if self._pending:
            step = self._pending.step
            self._clear()
            self._expired_step = step

    def _expired_form(self) -> ConfigFlowResult:
        step = self._expired_step
        self._clear()
        if not step or step in ("share", "manual"):
            return self.async_abort(reason="expired")
        return self._form(step, {"base": "expired"}, False)

    @callback
    def async_remove(self) -> None:
        self._removed = True
        self._clear()
        super().async_remove()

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
        return await self.async_step_discovered()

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
        if user_input:
            # Core can also initialize a flow with credentials directly.
            if user_input.get("touch") or re.fullmatch(
                r"[a-fA-F0-9]{32}", user_input.get("secret", "")
            ):
                return await self.async_step_manual(user_input)
            return await self.async_step_share(user_input)
        return self.async_show_menu(step_id="user", menu_options=["share", "manual"])

    async def async_step_discovered(self, user_input=None) -> ConfigFlowResult:
        return await self._credentials("discovered", user_input)

    async def async_step_share(self, user_input=None) -> ConfigFlowResult:
        return await self._credentials("share", user_input)

    async def async_step_manual(self, user_input=None) -> ConfigFlowResult:
        return await self._credentials("manual", user_input)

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
        pending = self._pending
        if user_input is None and pending:
            return self._form(
                step, {}, pending.read_only, pending.address, pending.touch
            )
        if self._expired_step and not user_input:
            return self._expired_form()
        errors = {}
        if user_input is not None:
            address = self._address or user_input.get("address", "").strip().upper()
            value = user_input.get("secret", "")
            upload = user_input.get("qr_image")
            if value or upload:
                self._clear()
            elif self._expired_step:
                self._clear()
                errors["base"] = "expired"
            elif not pending:
                errors["base"] = "choose_one"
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
            if address and not ADDRESS.fullmatch(address):
                errors["address"] = "invalid_address"
            if not errors:
                touch = (
                    entry.data.get("model") in TOUCH_MODELS
                    if entry
                    else not self._advertisement and user_input.get("touch") is True
                )
                held = self._pending
                field = held.field if held else ("qr_image" if upload else "secret")
                self._clear()
                try:
                    credential = held.credential if held else parse_credential(value)
                except CredentialError as err:
                    errors[field] = str(err)
                else:
                    if (touch or step == "manual") and credential.identity:
                        errors[field] = "manual_secret"
                    elif step == "share" and not credential.identity and not pending:
                        errors[field] = "invalid_share"
                    elif not address and not credential.identity:
                        errors["address"] = "invalid_address"
                    else:
                        return await self._attempt(
                            Attempt(
                                step,
                                address,
                                credential,
                                touch,
                                user_input.get(READ_ONLY, False),
                                field,
                            ),
                            retry=pending is not None,
                        )
        return self._form(step, errors, (user_input or {}).get(READ_ONLY, False))

    def _form(
        self,
        step: str,
        errors: dict,
        read_only: bool,
        address: str = "",
        touch: bool = False,
    ) -> ConfigFlowResult:
        fields = {} if self._address else {vol.Optional("address"): str}
        fields[vol.Optional("secret")] = PASSWORD
        if step != "manual":
            fields[vol.Optional("qr_image")] = FileSelector(
                FileSelectorConfig(accept="image/png")
            )
        if step == "manual":
            fields[vol.Optional("touch", default=touch)] = bool
        if step in ("manual", "share", "discovered"):
            fields[vol.Required(READ_ONLY, default=read_only)] = bool
        schema = vol.Schema(fields)
        if address and not self._address:
            schema = self.add_suggested_values_to_schema(schema, {"address": address})
        return self.async_show_form(
            step_id=step,
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "address": self._address or "AA:BB:CC:DD:EE:FF",
                "held": (
                    "Leave key inputs blank to reuse the temporary key. "
                    if self._pending
                    else ""
                ),
            },
        )

    def _retry(self, attempt: Attempt, error: str) -> ConfigFlowResult:
        self._pending = attempt
        self._retry_error = error
        self._timer = self.hass.loop.call_later(RETRY_SECONDS, self._expire)
        return self._retry_form(attempt)

    def _retry_form(self, attempt: Attempt) -> ConfigFlowResult:
        error = self._retry_error
        choices = {"retry": "Retry", "edit": "Edit"}
        if (
            error == "cannot_connect"
            and attempt.step in ("share", "discovered")
            and attempt.credential.identity
        ):
            choices["later"] = "Finish later in this dialog"
        return self.async_show_form(
            step_id="retry",
            data_schema=vol.Schema(
                {vol.Required("action", default="retry"): vol.In(choices)}
            ),
            errors={"base": error},
        )

    async def async_step_retry(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        attempt = self._pending
        if not attempt:
            return self._expired_form()
        if user_input is None:
            return self._retry_form(attempt)
        if user_input["action"] == "later":
            return await self.async_step_paused()
        if user_input["action"] == "edit":
            return self._form(
                attempt.step, {}, attempt.read_only, attempt.address, attempt.touch
            )
        self._clear()
        return await self._attempt(attempt, retry=True)

    async def async_step_paused(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        if not self._pending:
            return self._expired_form()
        if user_input is None:
            return self.async_show_form(step_id="paused", data_schema=vol.Schema({}))
        return await self.async_step_retry({"action": "retry"})

    async def _attempt(
        self, attempt: Attempt, *, retry: bool = False
    ) -> ConfigFlowResult:
        if self._removed:
            return self.async_abort(reason="expired")
        address = attempt.address
        if not address:
            # Local scanners and active proxies may see the same address.
            matches = {
                info.address.upper()
                for info in bluetooth.async_discovered_service_info(
                    self.hass, connectable=True
                )
                if info.connectable
                and ADDRESS.fullmatch(info.address.upper())
                and parse_advertisement(info.manufacturer_data.get(0x055A, b""))
                == attempt.credential.identity
            }
            if len(matches) != 1:
                return self._retry(
                    attempt, "ambiguous" if matches else "missing_advertisement"
                )
            address = matches.pop()
        entry = None
        if attempt.step == "reconfigure":
            entry = self._get_reconfigure_entry()
        elif attempt.step == "reauth_confirm":
            entry = self._get_reauth_entry()
        else:
            await self.async_set_unique_id(address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
        if entry and (entry.unique_id != address or entry.data["address"] != address):
            return self.async_abort(reason="unique_id_mismatch")
        data, errors = await self._validate(address, attempt, entry, retry)
        if self._removed:
            return self.async_abort(reason="expired")
        if errors.get("base") in ("cannot_connect", "missing_advertisement"):
            return self._retry(attempt, errors["base"])
        if errors:
            return self._form(
                attempt.step, errors, attempt.read_only, attempt.address, attempt.touch
            )
        if entry:
            return self.async_update_reload_and_abort(entry, data_updates=data)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=(
                f"Sesame {TOUCH_MODELS[data['model']]} UNTESTED {address[-5:]}"
                if attempt.touch
                else f"Sesame {address[-5:]}"
            ),
            data=data,
            options={READ_ONLY: attempt.touch or attempt.read_only},
        )

    async def _validate(
        self, address: str, attempt: Attempt, entry: SesameEntry | None, retry: bool
    ) -> tuple[dict, dict]:
        info = bluetooth.async_last_service_info(self.hass, address, connectable=True)
        model = None
        # On retry the discovery card is only a constraint, not a fresh sighting.
        adv = None if retry else self._advertisement
        if (
            retry
            and self._advertisement
            and (not info or 0x055A not in info.manufacturer_data)
        ):
            return {}, {"base": "missing_advertisement"}
        if attempt.touch:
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
        if attempt.credential.identity:
            if not adv:
                return {}, {"base": "missing_advertisement"}
            if adv != attempt.credential.identity:
                return {}, {attempt.field: "wrong_lock"}
        secret = attempt.credential.secret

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
