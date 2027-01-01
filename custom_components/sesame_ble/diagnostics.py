"""Allowlist only health data; never serialize entry, route or exception text."""

from homeassistant.core import HomeAssistant
from pysesame_os3 import Status

from . import SesameEntry
from .ble import Failure


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: SesameEntry
) -> dict[str, object]:
    if (runtime := getattr(entry, "runtime_data", None)) is None:
        return {"loaded": False}
    runtime.radio.refresh()
    status = runtime.status
    device = runtime.link.device if status and runtime.link else None
    route = getattr(getattr(device, "_connected_scanner", None), "source", None)
    known = isinstance(route, str) and bool(route)
    return {
        "connected": status is not None,
        "attempts": runtime.attempts,
        "consecutive_failures": runtime.consecutive_failures,
        "recent_failures": [f.value for f in runtime.recent_failures if isinstance(f, Failure)],
        "connected_source_known": known,
        "receivers": [
            {"rssi_dbm": sample[1], "connected": source == route if known else None}
            for source, sample in runtime.radio.fresh.items()
        ],
        "reconnects": runtime.reconnects,
        "last_failure": runtime.last_failure.value if isinstance(runtime.last_failure, Failure) else None,
        "cell_mv": status.battery_mv if status else None,
        "low_battery": status.low_battery if isinstance(status, Status) else None,
        "motor_fault": status.motor_critical if isinstance(status, Status) else None,
    }
