"""Push-only physical lock state."""

from typing import Any

from homeassistant.components.lock import LockEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SesameEntry
from .entity import SesameEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SesameEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([SesameLock(entry)])


class SesameLock(SesameEntity, LockEntity):
    _attr_name = None

    @property
    def extra_state_attributes(self) -> dict[str, bool] | None:
        status = self.sesame.status
        if status is None:
            return None
        return {
            "motor_critical": status.motor_critical,
            "clutch_failed": status.clutch_failed,
        }

    @property
    def is_locked(self) -> bool | None:
        status = self.sesame.status
        return status.locked if status else None

    @property
    def is_locking(self) -> bool:
        link = self.sesame.link
        return link is not None and link.moving_to_locked is True

    @property
    def is_unlocking(self) -> bool:
        link = self.sesame.link
        return link is not None and link.moving_to_locked is False

    async def async_lock(self, **kwargs: Any) -> None:
        await self.sesame.command(True)

    async def async_unlock(self, **kwargs: Any) -> None:
        await self.sesame.command(False)
