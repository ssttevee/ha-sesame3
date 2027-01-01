"""Passive health: real Core registry, synthetic scanners and GATT."""

import asyncio
from datetime import UTC, datetime
from time import monotonic
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import test_ha
from homeassistant.components import bluetooth
from test_ble import ADDRESS, KEY, Peer


class Health(IsolatedAsyncioTestCase):
    asyncSetUp = test_ha.Runtime.asyncSetUp

    async def start(self):
        from custom_components.sesame_ble import Sesame, ble

        runtime = Sesame(ADDRESS, KEY.hex())
        self.phases = []
        runtime.health_listeners.add(lambda: self.phases.append(runtime.connection_state))
        peer = Peer()
        self.enterContext(patch.object(bluetooth, "async_ble_device_from_address"))
        self.enterContext(patch.object(ble, "establish_connection", peer.connect))
        task = asyncio.create_task(runtime.run(self.hass))
        self.addAsyncCleanup(self.stop, task)
        await asyncio.wait_for(peer.login.wait(), 1)
        return runtime, peer

    async def stop(self, task):
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def test_session(self):
        runtime, peer = await self.start()
        self.assertEqual(runtime.connection_state, "authenticating")
        self.assertEqual(self.phases, ["connecting", "authenticating"])
        peer.status(4)
        await asyncio.sleep(0)
        self.assertEqual(runtime.connection_state, "connected")
        peer.drop()
        await asyncio.sleep(0.01)
        self.assertEqual(runtime.connection_state, "retry")
        self.assertEqual(runtime.consecutive_failures, 1)
        self.assertAlmostEqual(
            (runtime.next_retry - datetime.now(UTC)).total_seconds(), 5, delta=0.5
        )
        self.assertEqual(len(peer.writes), 1)

    async def test_reply(self):
        runtime, peer = await self.start()
        peer.status(4)
        await asyncio.sleep(0)
        await runtime.link.report_contact(True)
        with patch("custom_components.sesame_ble.ble.monotonic", return_value=10) as clock:
            command = asyncio.create_task(runtime.command(True))
            await asyncio.sleep(0)
            peer.send(bytes([7, 90, 0]))
            self.assertIsNone(runtime.response_ms)
            clock.return_value = 10.125
            peer.send(bytes([7, 82, 0]))
            self.assertFalse(command.done())
            clock.return_value = 14
            peer.status(2)
            await command
            self.assertEqual(runtime.response_ms, 125)

    async def test_receivers(self):
        from custom_components.sesame_ble import diagnostics

        runtime, peer = await self.start()
        peer._connected_scanner = NS(source="private")
        peer.status(4)
        await asyncio.sleep(0)
        now = monotonic()

        def row(source, age, rssi):
            scanner = NS(source=source, discovered_device_timestamps={ADDRESS: now - age})
            return NS(scanner=scanner, advertisement=NS(rssi=rssi))

        rows = [row("other", 2, -80), row("other", 3, -40), row("old", 200, -30)]
        self.enterContext(patch.object(bluetooth, "async_scanner_devices_by_address", return_value=rows))
        subscribe = self.enterContext(patch.object(bluetooth, "async_register_callback"))
        entry = NS(runtime_data=runtime)
        self.addCleanup(runtime.radio.stop)
        runtime.radio.start(self.hass, ADDRESS)
        _, receive, matcher, mode = subscribe.call_args.args
        self.assertEqual(mode, bluetooth.BluetoothScanningMode.PASSIVE)
        self.assertEqual(matcher["address"], ADDRESS)
        receive(NS(source="private", time=now, rssi=-60), None)
        report = await diagnostics.async_get_config_entry_diagnostics(self.hass, entry)
        self.assertCountEqual(report["receivers"], [
            {"rssi_dbm": -60, "connected": True},
            {"rssi_dbm": -80, "connected": False},
        ])
        self.assertNotIn("private", str(report))
        self.assertEqual(runtime.radio.rssi, -60)
        with patch("custom_components.sesame_ble.radio.monotonic", return_value=now + 200):
            self.assertIsNone(runtime.radio.rssi)
            self.assertFalse(runtime.radio.fresh)
            self.assertIsNotNone(runtime.radio.last_advertisement)

    async def test_optional_health(self):
        import test_onboarding
        from homeassistant.helpers import entity_registry as er

        self.routes = lambda: test_onboarding.Onboarding.routes(self)
        entry = await test_onboarding.Onboarding.create(self, read_only=True)
        registry = er.async_get(self.hass)
        ids = {}
        for key in ("rssi", "last_advertisement", "visible_sources", "last_failure",
                    "consecutive_failures", "next_retry", "response_ms"):
            uid = f"{entry.entry_id}_{key}"
            ids[key] = registry.async_get_entity_id("sensor", test_ha.DOMAIN, uid)
            registry.async_update_entity(ids[key], disabled_by=None)
        await self.hass.config_entries.async_reload(entry.entry_id)
        await self.hass.async_block_till_done()
        receive = bluetooth.async_register_callback.call_args.args[1]

        def state(key):
            return self.hass.states.get(ids[key]).state

        for key in ("rssi", "last_advertisement", "last_failure", "next_retry", "response_ms"):
            self.assertEqual(state(key), "unknown")
        self.assertEqual(state("visible_sources"), "0")
        now = monotonic()
        receive(NS(source="adapter", time=now, rssi=-71), None)
        self.assertEqual(state("rssi"), "-71")
        self.assertEqual(state("visible_sources"), "1")
        self.assertEqual(self.hass.states.get(ids["rssi"]).attributes["unit_of_measurement"], "dBm")
        last = state("last_advertisement")
        self.assertIsNotNone(datetime.fromisoformat(last).tzinfo)
        receive(NS(source="adapter", time=monotonic(), rssi=-72), None)
        self.assertEqual(state("rssi"), "-71")  # Coalesced
        with patch("custom_components.sesame_ble.radio.monotonic", return_value=now + 121):
            entry.runtime_data.radio._flush()
        self.assertEqual(state("rssi"), "unknown")
        self.assertEqual(state("visible_sources"), "0")
        self.peers[-1].drop()
        await asyncio.sleep(0.01)
        self.assertEqual(state("last_failure"), "disconnected")
        self.assertEqual(state("consecutive_failures"), "1")
        self.assertIsNotNone(datetime.fromisoformat(state("next_retry")).tzinfo)
        self.assertTrue(all(len(peer.writes) == 1 for peer in self.peers))

    async def test_failure_allowlist(self):
        from custom_components.sesame_ble import Failure, diagnostics

        runtime, peer = await self.start()
        for _ in range(10):
            runtime._failure(Failure.TIMEOUT)
        entry = NS(runtime_data=runtime)
        report = await diagnostics.async_get_config_entry_diagnostics(self.hass, entry)
        self.assertEqual(report["recent_failures"], ["connection_timeout"] * 5)
        runtime.last_failure = "private backend error"
        runtime.recent_failures.append(runtime.last_failure)
        report = await diagnostics.async_get_config_entry_diagnostics(self.hass, entry)
        self.assertNotIn("private", str(report))
