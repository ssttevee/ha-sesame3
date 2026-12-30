"""Local Sesame 5 family locks."""

import asyncio
from collections.abc import Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from sesame_protocol import Client, Status

from .ble import TRANSPORT_ERRORS, Link, MechanicalError

DOMAIN = "sesame_ble"
PLATFORMS = [Platform.LOCK, Platform.SENSOR]
RETRY = 5


class Sesame:
    def __init__(self, address: str, secret: str):
        self.address = address
        self.protocol = Client(bytes.fromhex(secret))
        self.status: Status | None = None
        self.listeners: set[Callable[[], None]] = set()
        self.link: Link | None = None

    def publish(self, status: Status | None) -> None:
        self.status = status
        for listener in tuple(self.listeners):
            listener()

    async def run(self, hass: HomeAssistant) -> None:
        delay = RETRY
        while True:
            self.link = Link(self.protocol, self.publish)
            try:
                await self.link.open(hass, self.address)
                delay = RETRY
                await self.link.closed.wait()
            except TRANSPORT_ERRORS:
                pass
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
