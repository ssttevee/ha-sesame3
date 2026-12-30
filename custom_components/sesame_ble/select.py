"""Device-native auto-lock delay, in seconds."""

from typing import ClassVar

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from sesame_protocol import AUTO_LOCK_SECONDS

from . import SesameEntry
from .entity import SesameEntity

PARALLEL_UPDATES = 0
DELAYS = {seconds: str(seconds) if seconds else "off" for seconds in AUTO_LOCK_SECONDS}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SesameEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([AutoLock(entry, "auto_lock")])


class AutoLock(SesameEntity, SelectEntity):
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options: ClassVar[list[str]] = list(DELAYS.values())

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.sesame.settings_listeners.add(self.async_write_ha_state)
        self.async_on_remove(
            lambda: self.sesame.settings_listeners.discard(self.async_write_ha_state)
        )

    @property
    def current_option(self) -> str | None:
        settings = self.sesame.protocol.settings
        return DELAYS.get(settings.auto_lock_seconds) if settings else None

    async def async_select_option(self, option: str) -> None:
        await self.sesame.set_auto_lock(0 if option == "off" else int(option))
