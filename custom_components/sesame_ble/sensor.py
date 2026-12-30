"""Battery estimate and opt-in BLE diagnostics."""

from datetime import datetime

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfElectricPotential
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import TOUCH_MODELS, SesameEntry
from .entity import SesameEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SesameEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    if (model := entry.data.get("model")) in TOUCH_MODELS:
        sensors = [
            CellVoltage(entry, "cell_voltage"),
            TouchCount(entry, "cards"),
            TouchCount(entry, "fingerprints"),
        ]
        if model in (9, 26):
            sensors.append(TouchCount(entry, "passcodes"))
        async_add_entities(sensors)
        return
    async_add_entities(
        [
            Battery(entry),
            CellVoltage(entry, "cell_voltage"),
            Position(entry, "position"),
            SessionUptime(entry, "session_uptime"),
            Source(entry, "source"),
            Reconnects(entry, "reconnects"),
            LastStatus(entry, "last_status"),
        ]
    )


class TouchCount(SesameEntity, SensorEntity):
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> int | None:
        status = self.sesame.status
        return getattr(status, self._attr_translation_key) if status else None


class Battery(SesameEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def extra_state_attributes(self) -> dict[str, bool] | None:
        status = self.sesame.status
        return {"low_battery": status.low_battery} if status else None

    @property
    def native_value(self) -> int | None:
        status = self.sesame.status
        return status.battery_percent if status else None


class Diagnostic(SesameEntity, SensorEntity):
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False


class CellVoltage(Diagnostic):
    _attr_device_class = SensorDeviceClass.VOLTAGE
    _attr_native_unit_of_measurement = UnitOfElectricPotential.VOLT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 3

    @property
    def native_value(self) -> float | None:
        status = self.sesame.status
        return status.battery_mv / 1000 if status else None


class Position(Diagnostic):
    @property
    def native_value(self) -> int | None:
        status = self.sesame.status
        return status.position if status else None


class SessionUptime(Diagnostic):
    # UPTIME suppresses real reconnects within its drift tolerance.
    # A timestamp gives relative uptime without a timer or polling.
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self) -> datetime | None:
        return self.sesame.session_start


class Source(Diagnostic):
    @property
    def native_value(self) -> str | None:
        # Core 2026.12.2: HaBleakClientWrapper._track records the actual
        # connected scanner. Never substitute a discovery or resolver source.
        link = self.sesame.link
        scanner = getattr(link.device, "_connected_scanner", None) if link else None
        source = getattr(scanner, "source", None)
        return source if isinstance(source, str) and source else None


class History(Diagnostic):
    """Entry-local history remains useful during backoff."""

    @property
    def available(self) -> bool:
        return True


class Reconnects(History):
    @property
    def native_value(self) -> int:
        return self.sesame.reconnects


class LastStatus(History):
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self) -> datetime | None:
        return self.sesame.last_status
