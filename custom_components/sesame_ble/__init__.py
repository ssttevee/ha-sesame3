"""Local Sesame 5 family locks."""

import asyncio
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from time import time

from homeassistant.config_entries import SOURCE_BLUETOOTH, SOURCE_IGNORE, ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from pysesame_os3 import (
    AUTO_LOCK_SECONDS,
    Advertisement,
    Client,
    Settings,
    Status,
    TouchClient,
    TouchStatus,
)

from .ble import TRANSPORT_ERRORS, Failure, Link, MechanicalError
from .radio import Radio
from .target import PENDING, advertised, claimed, matches, stable

DOMAIN = "sesame_ble"
READ_ONLY = "read_only"
REJECTED = "verification_rejected"
PLATFORMS = [
    Platform.LOCK,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.EVENT,
    Platform.SELECT,
    Platform.BUTTON,
]
RETRY = 5
TOUCH_MODELS = {9: "Touch Pro", 10: "Touch", 25: "Touch 2", 26: "Touch 2 Pro"}


def make_client(secret: str, model: int | None) -> Client | TouchClient:
    if model in TOUCH_MODELS:
        return TouchClient(bytes.fromhex(secret), model=model)
    return Client(bytes.fromhex(secret))


def platforms(entry: ConfigEntry) -> list[Platform]:
    if not entry.runtime_data.address:
        return [Platform.SENSOR]
    return [Platform.SENSOR] if entry.data.get("model") in TOUCH_MODELS else PLATFORMS


class Sesame:
    def __init__(self, address: str, secret: str, entry: ConfigEntry | None = None):
        self.entry = entry
        self.slot = asyncio.Lock()
        self.address = address
        self.protocol = make_client(secret, entry.data.get("model") if entry else None)
        self.status: Status | TouchStatus | None = None
        self.listeners: set[Callable[[], None]] = set()
        self.settings_listeners: set[Callable[[], None]] = set()
        self.command_listeners: set[Callable[[bool], None]] = set()
        self.link: Link | None = None
        self.probe: Link | None = None
        self.session_start: datetime | None = None
        self.last_status: datetime | None = None
        self.reconnects = 0
        self.last_failure: Failure | None = None
        self.radio = Radio()
        self.health_listeners: set[Callable[[], None]] = set()
        self.connection_state = "waiting_for_discovery"
        self.consecutive_failures = 0
        self.recent_failures: deque[Failure] = deque(maxlen=5)
        self.next_retry: datetime | None = None
        self.response_ms: int | None = None
        self.attempts = 0
        if entry and entry.data.get(REJECTED):
            self.connection_state = "authentication_failed"
            self.last_failure = Failure.AUTH

    def _phase(self, state: str) -> None:
        self.connection_state = state
        for listener in tuple(self.health_listeners):
            listener()

    def _response(self, milliseconds: int) -> None:
        self.response_ms = milliseconds
        self._phase(self.connection_state)

    def _failure(self, reason: Failure) -> None:
        self.last_failure = reason
        self.recent_failures.append(reason)

    def _lost(self, link: Link) -> None:
        if link.failure:
            self._failure(link.failure)
            self.consecutive_failures += 1
        if link.failure is Failure.AUTH:
            self._phase("authentication_failed")
        elif link.failure is Failure.NO_ROUTE:
            self._phase("waiting_for_discovery")
        else:
            self._phase("retry")

    def publish(self, status: Status | TouchStatus | Settings | None) -> None:
        if isinstance(status, Settings):
            # Recompute motion without advancing the last status timestamp.
            self._notify()
            return
        if status is None:
            self.session_start = None
            self.status = None
            if self.link:
                self._lost(self.link)
        else:
            now = datetime.now(UTC)
            if self.session_start is None:
                if self.last_status is not None:
                    self.reconnects += 1
                self.session_start = now
            self.last_status = now
        self.status = status
        if status is not None and self.connection_state != "connected":
            self.consecutive_failures = 0
            self._phase("connected")
        self._notify()

    def _notify(self) -> None:
        for listener in tuple(self.listeners):
            listener()

    def _notify_settings(self) -> None:
        for listener in tuple(self.settings_listeners):
            listener()

    async def run(self, hass: HomeAssistant) -> None:
        delay = RETRY
        auth_errors = failures = 0
        entry = self.entry
        original = entry.data if entry else {}
        if not self.address and PENDING in original:
            # Do not register devices or entities with a placeholder MAC.
            identity = Advertisement(
                original["model"], True, bytes.fromhex(original[PENDING])
            )
            while entry.data is original and not entry.disabled_by:
                found = matches(hass, identity)
                if len(found) == 1:
                    address = found.pop()
                    if stable(hass, address, identity) and not claimed(
                        hass, address, identity, exclude=entry
                    ):
                        entries = hass.config_entries
                        existing = entries.async_entry_for_domain_unique_id(
                            DOMAIN, address
                        )
                        if existing and existing.source == SOURCE_IGNORE:
                            # Unlike a user flow, an in-place update doesn't
                            # retire ignored discoveries. Recheck after removal.
                            await entries.async_remove(existing.entry_id)
                            continue
                        entries.async_update_entry(
                            entry,
                            unique_id=address,
                            data={**original, "address": address},
                        )
                        # Updating in place skips Core's flow cleanup. Ignore on
                        # a stale discovery card would replace the saved lock.
                        for flow in entries.flow.async_progress_by_handler(
                            DOMAIN,
                            include_uninitialized=True,
                            match_context={
                                "source": SOURCE_BLUETOOTH,
                                "unique_id": address,
                            },
                        ):
                            entries.flow.async_abort(flow["flow_id"])
                        entries.async_schedule_reload(entry.entry_id)
                        return
                await asyncio.sleep(RETRY)
            return
        while True:
            if original.get(REJECTED):
                # Core suppresses reauth while Reconfigure is open. Keep the
                # rejection across reloads and retry the flow, not the key.
                if entry.data is not original:
                    return
                entry.async_start_reauth(hass)
                if any(entry.async_get_active_flows(hass, {"reauth"})):
                    clear_issue(hass, entry)
                await asyncio.sleep(60)
                continue
            if entry and any(entry.async_get_active_flows(hass, {"reauth"})):
                await asyncio.sleep(60)
                continue
            async with self.slot:
                if entry and entry.data is not original:
                    return  # A foreground correction won the slot; reload owns it.
                pending = PENDING in original
                check = None
                if pending:
                    identity = (
                        Advertisement(
                            original["model"], True, bytes.fromhex(original[PENDING])
                        )
                        if original[PENDING]
                        else advertised(hass, self.address)
                    )

                    def check(original=original, identity=identity):
                        return (
                            entry.data is original
                            and entry.runtime_data is self
                            and entry.unique_id == self.address
                            and not entry.disabled_by
                            and stable(hass, self.address, identity)
                            and not claimed(hass, self.address, identity, exclude=entry)
                        )

                    # Keep the login session out of all entity and write paths.
                    def probe_status(status):
                        if status is None and self.probe:
                            self._lost(self.probe)

                    link = self.probe = Link(self.protocol, probe_status, self._notify_settings)
                else:
                    link = self.link = Link(
                        self.protocol, self.publish, self._notify_settings
                    )
                link.phase = self._phase
                link.response = self._response
                self.attempts += 1
                try:
                    await link.open(hass, self.address, check_target=check)
                    if pending:
                        data = {**original, "model": identity.model}
                        del data[PENDING]
                        hass.config_entries.async_update_entry(entry, data=data)
                        original = entry.data
                        self.probe = None
                        self.link = link
                        link.publish = self.publish
                        self.publish(self.protocol.status)
                    delay = RETRY
                    auth_errors = failures = 0
                    if self.entry:
                        clear_issue(hass, self.entry)
                    await link.wait_closed()
                except TRANSPORT_ERRORS as err:
                    link.invalidate(
                        Failure.TIMEOUT
                        if isinstance(err, TimeoutError)
                        else Failure.CONNECT
                    )
                    if link.failure is Failure.AUTH:
                        auth_errors += 1
                        failures = 0
                    elif link.failure:
                        auth_errors = 0
                        failures += 1
                finally:
                    await link.close()
                    self.probe = None
                    self.link = None
            if self.entry:
                if auth_errors >= 2:
                    if PENDING in original:
                        if entry.data is not original:
                            return
                        hass.config_entries.async_update_entry(
                            entry, data={**original, REJECTED: True}
                        )
                        original = entry.data
                    else:
                        clear_issue(hass, self.entry)
                    self.entry.async_start_reauth(hass)
                elif failures == 3 and PENDING not in original:
                    ir.async_create_issue(
                        hass,
                        DOMAIN,
                        "connection_" + self.entry.entry_id,
                        is_fixable=False,
                        severity=ir.IssueSeverity.WARNING,
                        translation_key="protocol"
                        if self.last_failure is Failure.PROTOCOL
                        else "connection",
                        translation_placeholders={"name": self.entry.title},
                    )
            if not (entry and auth_errors >= 2):
                self.next_retry = datetime.now(UTC) + timedelta(seconds=delay)
                self._phase(self.connection_state)
            try:
                await asyncio.sleep(delay)
            finally:
                self.next_retry = None
                self._phase(self.connection_state)
            delay = min(delay * 2, 60)

    def _writable_link(self) -> Link:
        # Read the current policy at dispatch, without waiting for a reload.
        if isinstance(self.protocol, TouchClient) or (
            self.entry and self.entry.options.get(READ_ONLY, False)
        ):
            raise HomeAssistantError("Sesame is in read-only mode")
        if not self.link:
            raise HomeAssistantError("Sesame unavailable")
        return self.link

    async def set_auto_lock(self, seconds: int) -> None:
        link = self._writable_link()
        settings = self.protocol.settings
        if settings is None or settings.auto_lock_seconds not in AUTO_LOCK_SECONDS:
            raise HomeAssistantError("Unknown Sesame auto-lock setting")
        try:
            await link.set_auto_lock(seconds)
        except TRANSPORT_ERRORS:
            raise HomeAssistantError("Sesame auto-lock change unconfirmed") from None

    async def sync_clock(self) -> None:
        link = self._writable_link()
        epoch = int(time())
        if not 0 <= epoch < 2**32:
            raise HomeAssistantError("Host time outside Sesame clock range")
        try:
            await link.set_time(epoch)
        except TRANSPORT_ERRORS:
            raise HomeAssistantError("Sesame clock sync unconfirmed") from None

    async def command(self, locked: bool) -> None:
        try:
            await self._writable_link().command(locked)
        except MechanicalError as err:
            self._failure(err.reason)
            self._phase(self.connection_state)
            raise HomeAssistantError(str(err)) from None
        except TRANSPORT_ERRORS:
            raise HomeAssistantError(
                "Sesame command unavailable or unconfirmed"
            ) from None
        for listener in tuple(self.command_listeners):
            listener(locked)


type SesameEntry = ConfigEntry[Sesame]


def clear_issue(hass: HomeAssistant, entry: ConfigEntry) -> None:
    ir.async_delete_issue(hass, DOMAIN, "connection_" + entry.entry_id)


async def async_setup_entry(hass: HomeAssistant, entry: SesameEntry) -> bool:
    from . import contact

    entry.runtime_data = Sesame(entry.data["address"], entry.data["secret"], entry)
    await hass.config_entries.async_forward_entry_setups(entry, platforms(entry))
    if entry.runtime_data.address:
        entry.async_on_unload(entry.runtime_data.radio.stop)
        entry.runtime_data.radio.start(hass, entry.runtime_data.address)
        contact.setup(hass, entry)
    if PENDING in entry.data:
        ir.async_create_issue(
            hass,
            DOMAIN,
            "connection_" + entry.entry_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="pending",
            translation_placeholders={"name": entry.title},
        )
    entry.async_create_background_task(
        hass, entry.runtime_data.run(hass), "Sesame BLE link"
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SesameEntry) -> bool:
    if not await hass.config_entries.async_unload_platforms(entry, platforms(entry)):
        return False
    clear_issue(hass, entry)
    return True
