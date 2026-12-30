"""Shared identity and push subscription."""

from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity import Entity

from . import DOMAIN, TOUCH_MODELS, SesameEntry
from .credentials import MODELS


class SesameEntity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry: SesameEntry, key: str | None = None):
        self.sesame = entry.runtime_data
        address = self.sesame.address
        self._attr_unique_id = f"{address}_{key}" if key else address
        if key:
            self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, address)},
            connections={(CONNECTION_BLUETOOTH, address)},
            name=entry.title,
            manufacturer="CANDY HOUSE",
            model=(MODELS | TOUCH_MODELS).get(
                entry.data.get("model"), "Sesame 5 family"
            ),
        )

    async def async_added_to_hass(self) -> None:
        self.sesame.listeners.add(self.async_write_ha_state)
        self.async_on_remove(
            lambda: self.sesame.listeners.discard(self.async_write_ha_state)
        )

    @property
    def available(self) -> bool:
        return self.sesame.status is not None
