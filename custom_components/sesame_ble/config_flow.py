"""Import existing credentials and verify them against one lock."""

import asyncio
import re
from contextlib import nullcontext
from dataclasses import dataclass, replace
from hashlib import sha256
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
from homeassistant.helpers import issue_registry as ir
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

from . import (
    DOMAIN,
    PENDING,
    READ_ONLY,
    REJECTED,
    TOUCH_MODELS,
    SesameEntry,
    make_client,
)
from .ble import TRANSPORT_ERRORS, Failure, Link
from .calibration import SAMPLE_AGE, CalibrationOptions
from .contact import CONTACT
from .credentials import MODELS, Credential, CredentialError, parse_credential
from .qr import read_upload
from .target import ADDRESS, claimed, conflicts, matches, stable

PASSWORD = TextSelector(
    TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="off")
)


class MonitoringOptions(CalibrationOptions):
    async def async_step_init(self, user_input: dict | None = None) -> ConfigFlowResult:
        if PENDING in self.config_entry.data:
            return self.async_abort(reason="pending")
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
                "access": "Read-only"
                if entry.options.get(READ_ONLY)
                else "Control enabled",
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
            return self.async_create_entry(
                data={**entry.options, CONTACT: self._sensor}
            )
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
                if (
                    not link.protocol.status
                    or monotonic() - link.sample_time > SAMPLE_AGE
                ):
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
DEFER = "add_without_verifying"


@dataclass(frozen=True, repr=False)
class Attempt:
    step: str
    address: str
    credential: Credential
    touch: bool
    read_only: bool
    field: str
    target: str = ""
    identity: Advertisement | None = None

    @property
    def key_digest(self) -> bytes:
        return sha256(self.credential.secret.encode()).digest()


class SesameFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1
    _address: str | None = None
    _advertisement: Advertisement | None = None
    _review_data: bytes | None = None
    _pending: Attempt | None = None
    _retry_error: dict[str, str]
    _expired_step: str | None = None
    _timer: asyncio.TimerHandle | None = None
    _removed = False
    _eligible = False
    _rejected: frozenset[bytes] = frozenset()
    _checking = False
    _last_upload: bytes | None = None

    @callback
    def _clear(self) -> None:
        self._pending = None
        self._eligible = False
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

    @callback
    def async_remove(self) -> None:
        self._removed = True
        self._last_upload = None
        self._rejected = frozenset()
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
            if not self._address:
                return self.async_abort(reason="pending")
            if entry.unique_id != self._address:
                return self.async_abort(reason="unique_id_mismatch")
            self.context["title_placeholders"] = {"address": self._address}
        if self._checking:
            return self._form(step, {"base": "busy"}, False)
        if user_input is None:
            if self._pending:
                return self._retry_form(self._pending)
            errors = {"base": "expired"} if self._expired_step else {}
            self._clear()
            return self._form(step, errors, False)
        self._checking = True
        try:
            return await self._submit(step, user_input, entry)
        finally:
            self._checking = False

    async def _submit(self, step, inputs, entry) -> ConfigFlowResult:
        held = self._pending
        expired = self._expired_step
        defer = inputs.get(DEFER) is True and step in ("manual", "share", "discovered")
        address = self._address or inputs.get("address", "").strip().upper()
        read_only = inputs.get(READ_ONLY, False)
        touch = (
            entry.data.get("model") in TOUCH_MODELS
            if entry
            else step == "manual" and inputs.get("touch") is True
        )
        value = inputs.get("secret", "")
        upload = inputs.get("qr_image")
        # A same-step HA form can resubmit the consumed upload ID. Never
        # open it twice, or confuse a different image with the held key.
        digest = sha256(upload.encode()).digest() if upload else None
        if digest and digest == self._last_upload:
            upload = None
        errors = {}
        if upload:
            self._clear()
            self._last_upload = digest
            decoded = await asyncio.shield(
                self.hass.async_add_executor_job(read_upload, self.hass, upload)
            )
            if value:
                errors["base"] = "choose_one"
            elif decoded is None:
                errors["qr_image"] = "invalid_image"
            else:
                value = decoded
        elif not value and not held:
            errors["base"] = "expired" if expired else "choose_one"
        field = "qr_image" if upload else "secret"
        if not errors:
            try:
                credential = parse_credential(value) if value else held.credential
            except CredentialError as err:
                error = str(err)
                if upload and error == "invalid_secret":
                    error = "invalid_share"
                errors[field] = error
            else:
                if (touch or step == "manual") and credential.identity:
                    errors[field] = "manual_secret"
                elif step == "share" and not credential.identity and not held:
                    errors[field] = "invalid_share"
                elif step == "share" and not credential.identity and not address:
                    # A bare replacement can't inherit the previous share's identity.
                    errors["address"] = "invalid_address"
                elif not value and held.touch != touch:
                    errors["base"] = "wrong_lock"
                elif defer and touch:
                    errors["touch"] = "verify_touch"
                elif defer and step == "share" and not credential.identity:
                    errors[field] = "invalid_share"
                else:
                    invalid_address = not (
                        ADDRESS.fullmatch(address)
                        or (not address and credential.identity)
                    )
                    # A share supplies its own model and UUID. A held raw key
                    # must stay bound to the observed peer unless re-entered.
                    same = (
                        held
                        and held.credential == credential
                        and held.touch == touch
                        and (
                            invalid_address
                            or address == held.address
                            or (not value and not credential.identity)
                        )
                    )
                    attempt = Attempt(
                        step,
                        address,
                        credential,
                        touch,
                        read_only,
                        field if value else held.field,
                        held.target if same else "",
                        held.identity if same else None,
                    )
                    if self._removed:
                        return self.async_abort(reason="expired")
                    if invalid_address:
                        if not same:
                            self._clear()
                        self._eligible = False
                        return self._retry(
                            replace(attempt, address=""),
                            "invalid_address",
                            field="address",
                        )
                    self._clear()
                    return await self._attempt(
                        attempt, retry=held is not None, defer=defer
                    )
        self._clear()
        if address and not ADDRESS.fullmatch(address):
            errors["address"] = "invalid_address"
        return self._form(step, errors, read_only, address, touch)

    def _form(
        self,
        step: str,
        errors: dict,
        read_only: bool,
        address: str = "",
        touch: bool = False,
    ) -> ConfigFlowResult:
        fields = {}
        if step in ("share", "manual") or self._eligible:
            fields[vol.Optional(DEFER, default=False)] = bool
        if not self._address:
            fields[vol.Optional("address")] = str
        fields[vol.Optional("secret")] = PASSWORD
        if step != "manual":
            fields[vol.Optional("qr_image")] = FileSelector(
                FileSelectorConfig(accept="image/png,image/jpeg")
            )
        if step == "manual":
            fields[vol.Optional("touch", default=touch)] = bool
        if step in ("manual", "share", "discovered"):
            fields[vol.Required(READ_ONLY, default=read_only)] = bool
        schema = vol.Schema(fields)
        if ADDRESS.fullmatch(address) and not self._address:
            schema = self.add_suggested_values_to_schema(schema, {"address": address})
        return self.async_show_form(
            step_id=step,
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "address": self._address or "AA:BB:CC:DD:EE:FF",
                "held": (
                    "Leave key inputs blank or unchanged to reuse the key for 10 minutes. "
                    if self._pending
                    else ""
                ),
            },
        )

    def _retry(
        self, attempt: Attempt, error: str, *, field: str = "base"
    ) -> ConfigFlowResult:
        self._pending = attempt
        self._retry_error = {field: error}
        if self._timer is None:
            self._timer = self.hass.loop.call_later(RETRY_SECONDS, self._expire)
        return self._retry_form(attempt)

    def _retry_form(self, attempt: Attempt) -> ConfigFlowResult:
        return self._form(
            attempt.step,
            self._retry_error,
            attempt.read_only,
            attempt.address,
            attempt.touch,
        )

    async def _attempt(
        self, attempt: Attempt, *, retry: bool, defer: bool
    ) -> ConfigFlowResult:
        if self._removed:
            return self.async_abort(reason="expired")
        address = attempt.address
        identity = attempt.credential.identity
        if defer and attempt.key_digest in self._rejected:
            return self._form(
                attempt.step, {"base": "invalid_auth"}, attempt.read_only, address
            )
        if not address:
            # Local scanners and active proxies may see the same address.
            found = matches(self.hass, identity)
            if len(found) > 1 or (not found and not defer):
                return self._retry(
                    attempt, "ambiguous" if found else "missing_advertisement"
                )
            address = found.pop() if found else attempt.target
        if attempt.target and address != attempt.target:
            return self._form(
                attempt.step,
                {"base": "wrong_lock"},
                attempt.read_only,
                attempt.address,
                attempt.touch,
            )
        entry = None
        if attempt.step == "reconfigure":
            entry = self._get_reconfigure_entry()
        elif attempt.step == "reauth_confirm":
            entry = self._get_reauth_entry()
        else:
            unique_id = address or f"share-{identity.model}-{identity.uuid.hex()}"
            await self.async_set_unique_id(unique_id, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            if claimed(
                self.hass,
                address,
                identity,
                secret=attempt.credential.secret if defer else None,
            ):
                return self.async_abort(reason="already_configured")
        if entry and (entry.unique_id != address or entry.data["address"] != address):
            return self.async_abort(reason="unique_id_mismatch")
        original = entry.data if entry else None
        data, errors = await self._validate(address, attempt, entry, retry, defer)
        if self._removed:
            return self.async_abort(reason="expired")
        if entry and (
            entry.data is not original
            or self.hass.config_entries.async_get_entry(entry.entry_id) is not entry
        ):
            return self.async_abort(reason="expired")
        if not entry:
            self._abort_if_unique_id_configured()
        if errors.get("base") == "invalid_auth":
            self._rejected |= {attempt.key_digest}
        if errors.get("base") == "cannot_connect" and data.get("observed"):
            # A mistyped address without a sighting isn't a lock binding.
            # A connected peer binds even if its advertisement is unavailable.
            identity = data["identity"]
            attempt = replace(attempt, identity=identity, target=address)
            self._eligible = (
                attempt.step == "discovered"
                and identity is not None
                and attempt.key_digest not in self._rejected
                and stable(self.hass, address, identity)
            )
        if errors.get("base") in ("cannot_connect", "missing_advertisement"):
            return self._retry(attempt, errors["base"])
        if errors:
            return self._form(
                attempt.step, errors, attempt.read_only, attempt.address, attempt.touch
            )
        if entry:
            updated = {**entry.data, **data}
            updated.pop(PENDING, None)
            updated.pop(REJECTED, None)
            if attempt.step == "reconfigure":
                # Core 2025.3 doesn't retire outstanding reauth on reload.
                for flow in list(entry.async_get_active_flows(self.hass, {"reauth"})):
                    self.hass.config_entries.flow.async_abort(flow["flow_id"])
                    ir.async_delete_issue(
                        self.hass,
                        "homeassistant",
                        f"config_entry_reauth_{DOMAIN}_{entry.entry_id}",
                    )
            return self.async_update_reload_and_abort(entry, data=updated)
        return self.async_create_entry(
            title=(
                f"Sesame {TOUCH_MODELS[data['model']]} UNTESTED {address[-5:]}"
                if attempt.touch
                else f"Sesame {address[-5:]}"
                if address
                else MODELS[data["model"]]
            ),
            data=data,
            options={READ_ONLY: attempt.touch or attempt.read_only},
        )

    async def _validate(
        self,
        address: str,
        attempt: Attempt,
        entry: SesameEntry | None,
        retry: bool,
        defer: bool,
    ) -> tuple[dict, dict]:
        info = (
            bluetooth.async_last_service_info(self.hass, address, connectable=True)
            if address
            else None
        )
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
        if not entry and adv and claimed(self.hass, address, adv):
            return {}, {"base": "wrong_lock"}
        if defer:
            expected = (
                attempt.credential.identity
                or attempt.identity
                or self._advertisement
                or adv
            )
            if info and (info.address.upper() != address or not adv):
                return {}, {"base": "wrong_lock"}
            if conflicts(self.hass, address, expected):
                return {}, {attempt.field: "wrong_lock"}
            if expected and (
                expected.uuid in (bytes(16), b"\xff" * 16) or (adv and adv != expected)
            ):
                return {}, {attempt.field: "wrong_lock"}
            if expected:
                found = matches(self.hass, expected)
                if len(found) > 1:
                    return {}, {"base": "ambiguous"}
                if found and found != {address}:
                    return {}, {attempt.field: "wrong_lock"}
            data = {
                "address": address,
                "secret": attempt.credential.secret,
                PENDING: None,
            }
            if expected:
                data.update({"model": expected.model, PENDING: expected.uuid.hex()})
            return data, {}
        if attempt.identity and adv != attempt.identity:
            return {}, {"base": "wrong_lock" if adv else "missing_advertisement"}
        if attempt.credential.identity:
            if not adv:
                return {}, {"base": "missing_advertisement"}
            if adv != attempt.credential.identity:
                return {}, {attempt.field: "wrong_lock"}
        secret = attempt.credential.secret
        data = {"address": address, "secret": secret}
        if model is not None:
            data["model"] = model
        pending = entry and PENDING in entry.data
        if pending:
            if not adv:
                return {}, {"base": "missing_advertisement"}
            if entry.data[PENDING] and adv.uuid.hex() != entry.data[PENDING]:
                return {}, {"base": "wrong_lock"}

        # A lock may have only one slot. Let the running session close fully
        # before probing, without unloading entities or interrupting a command.
        runtime = getattr(entry, "runtime_data", None)
        original = entry.data if entry else None
        if runtime and runtime.probe:
            runtime.probe.invalidate()
        if runtime and runtime.link:
            if runtime.link.command_pending:
                return {}, {"base": "busy"}
            runtime.link.invalidate()
        async with runtime.slot if runtime else nullcontext():
            if self._removed or (
                entry
                and (
                    entry.data is not original
                    or getattr(entry, "runtime_data", None) is not runtime
                )
            ):
                return {}, {"base": "busy"}
            link = Link(make_client(secret, model), lambda status: None)
            try:

                def check() -> bool:
                    if self._removed or (
                        entry
                        and (
                            entry.data is not original
                            or getattr(entry, "runtime_data", None) is not runtime
                        )
                    ):
                        return False
                    if pending:
                        return stable(self.hass, address, adv) and not claimed(
                            self.hass, address, adv, exclude=entry
                        )
                    if adv and info and 0x055A in info.manufacturer_data:
                        latest = bluetooth.async_last_service_info(
                            self.hass, address, connectable=True
                        )
                        return bool(
                            latest
                            and parse_advertisement(
                                latest.manufacturer_data.get(0x055A, b"")
                            )
                            == adv
                        )
                    return True

                await link.open(self.hass, address, check_target=check)
            except TRANSPORT_ERRORS:
                error = {
                    Failure.AUTH: "invalid_auth",
                    Failure.PROTOCOL: "protocol",
                }.get(link.failure, "cannot_connect")
                observed = (
                    adv is not None or info is not None or link.device is not None
                )
                return {"identity": adv, "observed": observed}, {"base": error}
            finally:
                await link.close()
        return data, {}
