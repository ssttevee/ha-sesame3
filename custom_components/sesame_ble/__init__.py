"""Local Sesame 5 family locks."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from time import time

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from pysesame_os3 import (
    AUTO_LOCK_SECONDS,
    Client,
    Settings,
    Status,
    TouchClient,
    TouchStatus,
)

from .ble import TRANSPORT_ERRORS, Failure, Link, MechanicalError

DOMAIN = "sesame_ble"
READ_ONLY = "read_only"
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
        self.session_start: datetime | None = None
        self.last_status: datetime | None = None
        self.reconnects = 0
        self.last_failure: Failure | None = None

    def publish(self, status: Status | TouchStatus | Settings | None) -> None:
        if isinstance(status, Settings):
            # Recompute motion without advancing the last status timestamp.
            self._notify()
            return
        if status is None:
            self.session_start = None
            if self.link and self.link.failure:
                self.last_failure = self.link.failure
        else:
            now = datetime.now(UTC)
            if self.session_start is None:
                if self.last_status is not None:
                    self.reconnects += 1
                self.session_start = now
            self.last_status = now
        self.status = status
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
        while True:
            async with self.slot:
                self.link = Link(self.protocol, self.publish, self._notify_settings)
                try:
                    await self.link.open(hass, self.address)
                    delay = RETRY
                    auth_errors = failures = 0
                    if self.entry:
                        clear_issue(hass, self.entry)
                    await self.link.wait_closed()
                except TRANSPORT_ERRORS as err:
                    self.link.invalidate(
                        Failure.TIMEOUT
                        if isinstance(err, TimeoutError)
                        else Failure.CONNECT
                    )
                    if self.link.failure is Failure.AUTH:
                        auth_errors += 1
                        failures = 0
                    elif self.link.failure:
                        auth_errors = 0
                        failures += 1
                finally:
                    await self.link.close()
                    self.link = None
            if self.entry:
                if auth_errors >= 2:
                    clear_issue(hass, self.entry)
                    self.entry.async_start_reauth(hass)
                elif failures == 3:
                    ir.async_create_issue(
                        hass,
                        DOMAIN,
                        "connection_" + self.entry.entry_id,
                        config_entry_id=self.entry.entry_id,
                        is_fixable=False,
                        severity=ir.IssueSeverity.WARNING,
                        translation_key="protocol"
                        if self.last_failure is Failure.PROTOCOL
                        else "connection",
                        translation_placeholders={"name": self.entry.title},
                    )
            await asyncio.sleep(delay)
            while self.entry and any(
                self.entry.async_get_active_flows(hass, {"reauth"})
            ):
                # Don't keep presenting a rejected key while HA awaits repair.
                await asyncio.sleep(60)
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
            self.last_failure = err.reason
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
    contact.setup(hass, entry)
    entry.async_create_background_task(
        hass, entry.runtime_data.run(hass), "Sesame BLE link"
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SesameEntry) -> bool:
    if not await hass.config_entries.async_unload_platforms(entry, platforms(entry)):
        return False
    clear_issue(hass, entry)
    return True
