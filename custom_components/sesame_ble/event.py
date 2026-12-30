"""Live observations only; never infer who moved the lock."""

from typing import ClassVar

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SesameEntry
from .entity import SesameEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SesameEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([Endpoint(entry, "endpoint"), HACommand(entry, "ha_command")])


class OperationEvent(SesameEntity, EventEntity):
    @property
    def available(self) -> bool:
        # This timestamp records a past event, not current connectivity.
        return True


class HACommand(OperationEvent):
    """The command came from HA; it need not have caused a position change."""

    _attr_event_types: ClassVar[list[str]] = ["lock_confirmed", "unlock_confirmed"]

    async def async_added_to_hass(self) -> None:
        self.sesame.command_listeners.add(self._confirmed)
        self.async_on_remove(
            lambda: self.sesame.command_listeners.discard(self._confirmed)
        )

    @callback
    def _confirmed(self, locked: bool) -> None:
        self._trigger_event("lock_confirmed" if locked else "unlock_confirmed")
        self.async_write_ha_state()


class Endpoint(OperationEvent):
    _attr_event_types: ClassVar[list[str]] = ["locked", "unlocked"]
    _previous: bool | None = None

    async def async_added_to_hass(self) -> None:
        self.sesame.listeners.add(self._observe)
        self.async_on_remove(lambda: self.sesame.listeners.discard(self._observe))

    @callback
    def _observe(self) -> None:
        status = self.sesame.status
        if status is None:
            self._previous = None
            return
        if (locked := status.locked) is None:
            return
        previous, self._previous = self._previous, locked
        if previous is not None and previous != locked:
            self._trigger_event("locked" if locked else "unlocked")
            self.async_write_ha_state()
