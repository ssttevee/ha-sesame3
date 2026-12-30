"""Allowlist only health data; never serialize entry, route or exception text."""

from homeassistant.core import HomeAssistant
from sesame_protocol import Status

from . import SesameEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: SesameEntry
) -> dict[str, bool | int | str | None]:
    if (runtime := getattr(entry, "runtime_data", None)) is None:
        return {"loaded": False}
    status = runtime.status
    return {
        "connected": status is not None,
        "reconnects": runtime.reconnects,
        "last_failure": runtime.last_failure,
        "cell_mv": status.battery_mv if status else None,
        "low_battery": status.low_battery if isinstance(status, Status) else None,
        "motor_fault": status.motor_critical if isinstance(status, Status) else None,
    }
