"""Local Sesame 5 family locks."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from sesame_protocol import Client, Settings, Status

from .ble import TRANSPORT_ERRORS, Failure, Link, MechanicalError

DOMAIN = "sesame_ble"
PLATFORMS = [Platform.LOCK, Platform.SENSOR, Platform.BINARY_SENSOR]
RETRY = 5


class Sesame:
    def __init__(self, address: str, secret: str):
        self.address = address
        self.protocol = Client(bytes.fromhex(secret))
        self.status: Status | None = None
        self.listeners: set[Callable[[], None]] = set()
        self.link: Link | None = None
        self.session_start: datetime | None = None
        self.last_status: datetime | None = None
        self.reconnects = 0
        self.last_failure: Failure | None = None

    def publish(self, status: Status | Settings | None) -> None:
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

    async def run(self, hass: HomeAssistant) -> None:
        delay = RETRY
        while True:
            self.link = Link(self.protocol, self.publish)
            try:
                await self.link.open(hass, self.address)
                delay = RETRY
                await self.link.wait_closed()
            except TRANSPORT_ERRORS as err:
                self.link.invalidate(
                    Failure.TIMEOUT
                    if isinstance(err, TimeoutError)
                    else Failure.CONNECT
                )
            finally:
                await self.link.close()
                self.link = None
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)

    async def command(self, locked: bool) -> None:
        if not self.link:
            raise HomeAssistantError("Sesame unavailable")
        try:
            await self.link.command(locked)
        except MechanicalError as err:
            self.last_failure = err.reason
            raise HomeAssistantError(str(err)) from None
        except TRANSPORT_ERRORS:
            raise HomeAssistantError(
                "Sesame command unavailable or unconfirmed"
            ) from None


type SesameEntry = ConfigEntry[Sesame]


async def async_setup_entry(hass: HomeAssistant, entry: SesameEntry) -> bool:
    entry.runtime_data = Sesame(entry.data["address"], entry.data["secret"])
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_create_background_task(
        hass, entry.runtime_data.run(hass), "Sesame BLE link"
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SesameEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
