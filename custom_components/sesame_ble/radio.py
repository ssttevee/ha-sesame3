"""Passive observations only. Scanner cache membership alone is not freshness."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from time import monotonic

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant, callback

TTL = 120
COALESCE = 30


class Radio:
    def __init__(self) -> None:
        self.listeners: set[Callable[[], None]] = set()
        self._samples: dict[str, tuple[float, int | None]] = {}
        self._latest = 0.0
        self.last_advertisement: datetime | None = None
        self._timer: asyncio.TimerHandle | None = None
        self._unsubscribe: Callable[[], None] | None = None
        self._snapshot: Callable[[], None] | None = None
        self._published = float("-inf")
        self._dirty = False

    @property
    def fresh(self) -> dict[str, tuple[float, int | None]]:
        cutoff = monotonic() - TTL
        return {s: v for s, v in self._samples.items() if v[0] > cutoff}

    @property
    def rssi(self) -> int | None:
        return max(self.fresh.values(), key=lambda v: v[0], default=(0, None))[1]

    def start(self, hass: HomeAssistant, address: str) -> None:
        @callback
        def receive(info, change):
            self._record(info.source, info.time, info.rssi)
            self._flush()

        def snapshot():
            # Core updates its preferred source even when it suppresses callbacks.
            info = bluetooth.async_last_service_info(hass, address, connectable=False)
            if (stamp := getattr(info, "time", None)) is not None:
                self._record(info.source, stamp, info.rssi)
            for row in bluetooth.async_scanner_devices_by_address(
                hass, address, connectable=False
            ):
                scanner = row.scanner
                stamps = getattr(scanner, "discovered_device_timestamps", None)
                if stamps is None:  # Older remote scanners only.
                    stamps = getattr(scanner, "_discovered_device_timestamps", {})
                self._record(scanner.source, stamps.get(address), row.advertisement.rssi)

        self._snapshot = snapshot
        self._unsubscribe = bluetooth.async_register_callback(
            hass, receive, {"address": address, "connectable": False},
            bluetooth.BluetoothScanningMode.PASSIVE,
        )
        self._flush()

    def refresh(self) -> None:
        """Merge dated observations already in Core without publishing states."""
        if self._snapshot:
            self._snapshot()

    def _record(self, source, stamp, rssi) -> None:
        now = monotonic()
        if not isinstance(source, str) or not source or type(stamp) not in (float, int):
            return
        if not 0 <= now - stamp < TTL or stamp <= self._samples.get(source, (0,))[0]:
            return
        if type(rssi) is not int or not -127 < rssi <= 20:
            rssi = None
        self._samples[source] = (stamp, rssi)
        self._dirty = True
        if stamp > self._latest:
            self._latest = stamp
            self.last_advertisement = datetime.now(UTC) - timedelta(seconds=now - stamp)

    def _flush(self) -> None:
        if self._timer:
            self._timer.cancel()
            self._timer = None
        self.refresh()
        now = monotonic()
        fresh = self.fresh
        expired = len(fresh) != len(self._samples)
        self._samples = fresh
        if expired or (self._dirty and now >= self._published + COALESCE):
            self._dirty = False
            self._published = now
            for listener in tuple(self.listeners):
                listener()
        # Even after expiry, identical packets can resume without a callback.
        if self._snapshot:
            deadline = now + COALESCE
            if fresh:
                deadline = min(deadline, min(v[0] for v in fresh.values()) + TTL)
            if self._dirty:
                deadline = min(deadline, self._published + COALESCE)
            self._timer = asyncio.get_running_loop().call_later(deadline - now, self._flush)

    def stop(self) -> None:
        self._snapshot = None
        if self._unsubscribe:
            self._unsubscribe()
        if self._timer:
            self._timer.cancel()
