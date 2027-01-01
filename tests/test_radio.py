"""Exercise duplicate suppression in Core, not just the integration callback."""

import asyncio
from time import monotonic
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import MagicMock, patch

import habluetooth
from homeassistant.components.bluetooth import api
from homeassistant.components.bluetooth.manager import HomeAssistantBluetoothManager
from test_ble import ADDRESS

from custom_components.sesame_ble import Sesame, radio
from custom_components.sesame_ble.diagnostics import async_get_config_entry_diagnostics


class RadioCache(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        matcher = MagicMock()
        matcher.match_domains.return_value = set()
        self.hass = MagicMock()
        manager = HomeAssistantBluetoothManager(
            self.hass, matcher, MagicMock(), MagicMock(), MagicMock()
        )
        manager._loop = asyncio.get_running_loop()
        try:
            previous = habluetooth.get_manager()
        except RuntimeError:
            previous = None
        self.addCleanup(habluetooth.set_manager, previous)
        habluetooth.set_manager(manager)
        self.enterContext(patch.object(api, "_get_manager", return_value=manager))
        self.scanners = []
        for name in ("proxy-a", "proxy-b"):
            scanner = habluetooth.BaseHaRemoteScanner(name, name, None, True)
            manager._sources[name] = scanner
            manager._connectable_scanners.add(scanner)
            self.scanners.append(scanner)
        self.clock = self.enterContext(patch.object(radio, "monotonic", return_value=monotonic()))
        self.runtime = Sesame(ADDRESS, "00" * 16)
        self.radio = self.runtime.radio
        self.addCleanup(self.radio.stop)
        self.radio.start(self.hass, ADDRESS)

    def send(self, index, rssi):
        self.clock.return_value += 0.01
        self.scanners[index]._async_on_advertisement(
            ADDRESS, rssi, "Sesame", [], {}, {0x055A: bytes(range(19))},
            None, {}, self.clock.return_value,
        )

    async def test_unchanged_payload(self):
        self.send(0, -60)
        first = self.radio.last_advertisement
        for active in (2, 1, 0, 2):
            for _ in range(5):
                self.clock.return_value += radio.COALESCE
                for index in range(active):
                    self.send(index, -61 - index)
                self.assertIsNotNone(self.radio._timer)
                self.radio._flush()
            self.assertEqual(len(self.radio.fresh), active)
            self.assertEqual(self.radio.rssi, -60 - active if active else None)
            self.assertNotEqual(first, self.radio.last_advertisement)

    async def test_download_between_updates(self):
        self.send(0, -60)
        self.send(1, -70)
        report = await async_get_config_entry_diagnostics(
            self.hass, SimpleNamespace(runtime_data=self.runtime)
        )
        self.assertCountEqual([r["rssi_dbm"] for r in report["receivers"]], [-60, -70])

    async def test_missing_signal(self):
        self.send(0, -127)
        self.assertEqual(len(self.radio.fresh), 1)
        self.assertIsNone(self.radio.rssi)
