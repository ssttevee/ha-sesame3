"""Real Core config entries, flows, entities, services; simulated Bluetooth boundary."""

import asyncio
import json
from datetime import datetime, timedelta
from pathlib import Path
from struct import pack
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

try:
    from probatio import to_field_list
except ImportError:  # Core 2025.3
    from voluptuous_serialize import convert as to_field_list
from homeassistant import bootstrap, config_entries, loader
from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from test_ble import ADDRESS, KEY, SERVICE, Peer

DOMAIN = "sesame_ble"


class Runtime(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = self.enterContext(TemporaryDirectory(dir="."))
        (Path(directory) / "custom_components").symlink_to(
            Path("custom_components").resolve()
        )
        await Runtime.start_core(self, directory)

    async def start_core(self, directory):
        hass = self.hass = HomeAssistant(str(Path(directory).resolve()))
        hass.config.skip_pip = True
        loader.async_setup(hass)
        hass.config_entries = config_entries.ConfigEntries(hass, {})
        await loader.async_get_custom_components(hass)
        await bootstrap.async_load_base_functionality(hass)
        hass.config.components.add("bluetooth")
        self.enterContext(patch.object(bluetooth, "async_register_callback"))
        self.enterContext(patch.object(bluetooth, "async_scanner_devices_by_address", return_value=[]))
        hass.config.components.add("file_upload")
        self.enterContext(
            patch.object(bluetooth, "async_last_service_info", return_value=None)
        )
        self.flow = hass.config_entries.flow
        self.addAsyncCleanup(hass.async_stop, force=True)

    async def test_discover(self):
        from homeassistant.components.bluetooth.match import ble_device_matches

        matchers = [
            m
            for m in await loader.async_get_bluetooth(self.hass)
            if m["domain"] == DOMAIN
        ]
        for model in (5, 7, 16, 8):
            for active in (True, False):
                adv = NS(
                    connectable=active,
                    manufacturer_data={0x055A: bytes([model]) + bytes(18)},
                )
                self.assertEqual(
                    any(ble_device_matches(m, adv) for m in matchers),
                    active and model != 8,
                )
        info = NS(
            address=ADDRESS,
            connectable=True,
            manufacturer_data={0x055A: b"\x10\0\1" + bytes(range(16))},
        )
        result = await self.flow.async_init(
            DOMAIN, context={"source": "bluetooth"}, data=info
        )
        self.assertEqual(result["type"], "form")
        result = await self.flow.async_configure(result["flow_id"], {"secret": "12"})
        self.assertIn("secret", result["errors"])
        # Check what the frontend receives, not selector reprs with memory addresses.
        fields = to_field_list(
            result["data_schema"], custom_serializer=cv.custom_serializer
        )
        secret = next(field for field in fields if field["name"] == "secret")
        self.assertNotIn("default", secret)
        self.assertNotIn("suggested_value", secret)
        self.flow.async_abort(result["flow_id"])
        info.manufacturer_data = {0x055A: bytes(19)}
        result = await self.flow.async_init(
            DOMAIN, context={"source": "bluetooth"}, data=info
        )
        self.assertEqual(result["type"], "abort")

    async def test_manual_with_pending_discovery(self):
        from custom_components.sesame_ble import ble

        info = NS(
            address=ADDRESS,
            connectable=True,
            manufacturer_data={0x055A: b"\x05\0\1" + bytes(range(16))},
        )
        pending = await self.flow.async_init(
            DOMAIN, context={"source": "bluetooth"}, data=info
        )
        self.assertEqual(pending["type"], "form")
        peer = Peer()
        self.enterContext(patch.object(ble, "establish_connection", peer.connect))
        self.enterContext(patch.object(bluetooth, "async_ble_device_from_address"))
        self.enterContext(
            patch.object(self.hass.config_entries, "async_setup", return_value=True)
        )
        data = {"address": ADDRESS.lower(), "secret": KEY.hex()}
        write = peer.write_gatt_char

        async def login(*args, **kwargs):
            await write(*args, **kwargs)
            peer.status(2)

        peer.write_gatt_char = login
        result = await self.flow.async_init(
            DOMAIN, context={"source": "user"}, data=data
        )
        self.assertEqual(result["type"], "create_entry", result.get("reason"))
        self.assertEqual(result["result"].unique_id, ADDRESS)
        duplicate = await self.flow.async_init(
            DOMAIN, context={"source": "bluetooth"}, data=info
        )
        self.assertEqual(duplicate["reason"], "already_configured")
        self.assertEqual(len(self.hass.config_entries.async_entries(DOMAIN)), 1)

    async def test_invalid_auth(self):
        from custom_components.sesame_ble import ble

        peer = Peer()

        async def bad_login(*args, **kwargs):
            peer.send(bytes([7, 2, 0, 1, 2, 3, 4]))

        peer.write_gatt_char = bad_login
        self.enterContext(patch.object(ble, "establish_connection", peer.connect))
        self.enterContext(patch.object(bluetooth, "async_ble_device_from_address"))
        result = await self.flow.async_init(
            DOMAIN,
            context={"source": "user"},
            data={"address": ADDRESS, "secret": bytes(16).hex()},
        )
        self.assertEqual(result["errors"], {"base": "invalid_auth"})
        self.assertFalse(self.hass.config_entries.async_entries(DOMAIN))
        self.assertFalse(peer.is_connected)
        self.flow.async_abort(result["flow_id"])

    async def test_setup_eof(self):
        from custom_components.sesame_ble import ble

        peer = Peer()
        peer.start_notify = AsyncMock(side_effect=EOFError)
        self.enterContext(patch.object(ble, "establish_connection", peer.connect))
        self.enterContext(patch.object(bluetooth, "async_ble_device_from_address"))
        result = await self.flow.async_init(
            DOMAIN,
            context={"source": "user"},
            data={"address": ADDRESS, "secret": KEY.hex()},
        )
        self.assertEqual(result["errors"], {"base": "cannot_connect"})
        self.assertFalse(peer.is_connected)
        self.flow.async_abort(result["flow_id"])

    async def test_eof_recovery(self):
        from custom_components.sesame_ble import Sesame, ble

        broken, active, recovered = Peer(), Peer(b"NEXT"), Peer(b"LAST")
        broken.write_gatt_char = AsyncMock(side_effect=EOFError)
        active.disconnect = AsyncMock(side_effect=EOFError)
        peers = iter([broken, active, recovered])

        async def connect(*args, **kwargs):
            return await next(peers).connect(*args, **kwargs)

        self.enterContext(patch.object(ble, "establish_connection", connect))
        self.enterContext(patch.object(bluetooth, "async_ble_device_from_address"))
        self.enterContext(patch("custom_components.sesame_ble.RETRY", 0.01))
        lock = Sesame(ADDRESS, KEY.hex())
        async with asyncio.TaskGroup() as group:
            task = group.create_task(lock.run(self.hass))
            await asyncio.wait_for(active.login.wait(), 1)
            self.assertFalse(broken.is_connected)
            self.assertEqual(lock.last_failure, "connection_transport")
            active.status(4)
            await asyncio.sleep(0)
            self.assertFalse(lock.status.locked)
            active.write_gatt_char = AsyncMock(side_effect=EOFError)
            with self.assertRaises(HomeAssistantError):
                await lock.command(True)
            self.assertIsNone(lock.status)
            await asyncio.wait_for(recovered.login.wait(), 1)
            active.disconnect.assert_awaited_once()
            self.assertIsNone(lock.status)
            recovered.status(4)
            await asyncio.sleep(0)
            self.assertFalse(lock.status.locked)
            active.write_gatt_char.assert_awaited_once()
            self.assertEqual(len(recovered.writes), 1)
            task.cancel()

    async def test_download_privacy(self):
        from custom_components.sesame_ble import Sesame, ble

        integration = await loader.async_get_integration(self.hass, DOMAIN)
        self.assertTrue(integration.platforms_exists(["diagnostics"]))
        platform = await integration.async_get_platform("diagnostics")
        runtime = Sesame(ADDRESS, KEY.hex())
        entry = NS(
            runtime_data=runtime,
            title="private title",
            data={"secret": KEY.hex(), "address": ADDRESS},
        )

        async def download():
            report = await platform.async_get_config_entry_diagnostics(self.hass, entry)
            encoded = json.dumps(report)
            for private in (
                KEY.hex(),
                ADDRESS,
                entry.title,
                "proxy-private",
                "backend-private",
                "ABCD",
            ):
                self.assertNotIn(private, encoded)
            return report

        self.assertIsNone((await download())["last_failure"])
        peer = Peer()
        peer._connected_scanner = NS(source="proxy-private")
        self.enterContext(patch.object(ble, "establish_connection", peer.connect))
        self.enterContext(patch.object(bluetooth, "async_ble_device_from_address"))
        async with asyncio.TaskGroup() as group:
            task = group.create_task(runtime.run(self.hass))
            await asyncio.wait_for(peer.login.wait(), 1)
            peer.status(0x2A)
            await asyncio.sleep(0)
            self.assertEqual(
                await download(),
                {
                    "connected": True,
                    "attempts": 1,
                    "consecutive_failures": 0,
                    "recent_failures": [],
                    "connected_source_known": True,
                    "receivers": [],
                    "reconnects": 0,
                    "last_failure": None,
                    "cell_mv": 2800,
                    "low_battery": True,
                    "motor_fault": True,
                },
            )
            peer.write_gatt_char = AsyncMock(side_effect=EOFError("backend-private"))
            with self.assertRaises(HomeAssistantError):
                await runtime.command(False)
            self.assertEqual(
                await download(),
                {
                    "connected": False,
                    "attempts": 1,
                    "consecutive_failures": 1,
                    "recent_failures": ["command_transport"],
                    "connected_source_known": False,
                    "receivers": [],
                    "reconnects": 0,
                    "last_failure": "command_transport",
                    "cell_mv": None,
                    "low_battery": None,
                    "motor_fault": None,
                },
            )
            task.cancel()
        self.assertEqual(
            await platform.async_get_config_entry_diagnostics(self.hass, NS()),
            {"loaded": False},
        )

    async def test_optional_sensors(self):
        from custom_components.sesame_ble import ble

        hass = self.hass
        probe, initial, host, proxy = (
            Peer(),
            Peer(b"INIT"),
            Peer(b"HOST"),
            Peer(b"PROX"),
        )
        proxy._connected_scanner = NS(source="11:22:33:44:55:66")
        peers = iter([probe, initial, host, proxy])

        async def connect(*args, **kwargs):
            return await next(peers).connect(*args, **kwargs)

        self.enterContext(patch.object(ble, "establish_connection", connect))
        self.enterContext(
            patch.object(
                bluetooth,
                "async_ble_device_from_address",
                return_value=NS(source="not-the-route"),
            )
        )
        self.enterContext(patch("custom_components.sesame_ble.RETRY", 0.01))
        setup = asyncio.create_task(
            self.flow.async_init(
                DOMAIN,
                context={"source": "user"},
                data={"address": ADDRESS, "secret": KEY.hex()},
            )
        )
        await asyncio.wait_for(probe.login.wait(), 1)
        probe.status(2)
        entry = (await setup)["result"]
        await hass.async_block_till_done()
        await asyncio.wait_for(initial.login.wait(), 1)
        registry = er.async_get(hass)
        ids = {}
        for key in (
            "cell_voltage",
            "position",
            "session_uptime",
            "reconnects",
            "source",
            "last_status",
        ):
            entity_id = registry.async_get_entity_id(
                "sensor", DOMAIN, f"{ADDRESS}_{key}"
            )
            self.assertIsNotNone(entity_id, key)
            item = registry.async_get(entity_id)
            self.assertEqual(item.disabled_by, er.RegistryEntryDisabler.INTEGRATION)
            self.assertEqual(item.entity_category, "diagnostic")
            self.assertIsNone(hass.states.get(entity_id))
            ids[key] = entity_id
            registry.async_update_entity(entity_id, disabled_by=None)
        await hass.config_entries.async_reload(entry.entry_id)
        await asyncio.wait_for(host.login.wait(), 1)
        runtime = entry.runtime_data

        def state(key):
            return hass.states.get(ids[key]).state

        self.assertEqual(state("session_uptime"), "unavailable")
        host.send(pack("<BBHhhB", 8, 81, 2789, -32768, -123, 4))
        await asyncio.sleep(0)
        self.assertEqual(float(state("cell_voltage")), 2.789)
        self.assertEqual(
            hass.states.get(ids["cell_voltage"]).attributes["unit_of_measurement"], "V"
        )
        self.assertEqual(state("position"), "-123")
        self.assertFalse(hasattr(host, "_connected_scanner"))
        self.assertEqual(state("source"), "unknown")
        self.assertEqual(state("reconnects"), "0")
        started = state("session_uptime")
        self.assertIsNotNone(datetime.fromisoformat(started).tzinfo)
        host._connected_scanner = NS()  # wrapper exists but source is absent
        host.status(2)
        self.assertEqual(state("source"), "unknown")
        self.assertEqual(state("session_uptime"), started)
        self.assertEqual(state("position"), "0")
        last = state("last_status")
        self.assertIsNotNone(datetime.fromisoformat(last).tzinfo)
        host.drop()
        await asyncio.wait_for(proxy.login.wait(), 1)
        host.status(4)
        for key in ("position", "cell_voltage", "source", "session_uptime"):
            self.assertEqual(state(key), "unavailable")
        self.assertEqual(state("last_status"), last)
        self.assertEqual(state("reconnects"), "0")
        restart = datetime.fromisoformat(started) + timedelta(seconds=10)
        with patch("custom_components.sesame_ble.datetime") as clock:
            clock.now.return_value = restart
            proxy.status(2)
            await asyncio.sleep(0)
        self.assertEqual(datetime.fromisoformat(state("session_uptime")), restart)
        self.assertEqual(datetime.fromisoformat(state("last_status")), restart)
        self.assertEqual(state("source"), proxy._connected_scanner.source)
        self.assertEqual(runtime.last_failure, "disconnected")
        self.assertEqual(state("reconnects"), "1")
        self.assertEqual([len(peer.writes) for peer in (host, proxy)], [1, 1])
        self.assertTrue(await hass.config_entries.async_unload(entry.entry_id))
        self.assertFalse(runtime.listeners)
        self.assertFalse(proxy.is_connected)

    async def test_missing_disconnect(self):
        from custom_components.sesame_ble import ble

        probe, proxy, host, final = Peer(), Peer(b"PROX"), Peer(b"HOST"), Peer(b"LAST")

        async def connect(cls, device, *args, **kwargs):
            return await device.connect(cls, device, *args, **kwargs)

        self.enterContext(patch.object(ble, "establish_connection", connect))
        resolve = self.enterContext(
            patch.object(
                bluetooth,
                "async_ble_device_from_address",
                side_effect=[probe, proxy, None, host, final],
            )
        )
        self.enterContext(patch("custom_components.sesame_ble.RETRY", 0.01))
        self.enterContext(patch.object(ble, "LINK_CHECK_INTERVAL", 0.005))
        result = await self.flow.async_init(DOMAIN, context={"source": "user"})
        await self.flow.async_configure(result["flow_id"], {"next_step_id": "manual"})
        data = {"address": ADDRESS, "secret": KEY.hex()}
        setup = asyncio.create_task(self.flow.async_configure(result["flow_id"], data))
        await asyncio.wait_for(probe.login.wait(), 1)
        probe.status(2)
        entry = (await setup)["result"]
        await self.hass.async_block_till_done()
        await asyncio.wait_for(proxy.login.wait(), 1)
        proxy.status(2)
        await asyncio.sleep(0)
        runtime = entry.runtime_data
        (lock,) = self.hass.states.async_entity_ids("lock")
        last = runtime.last_status
        # Many accelerated check intervals; even a very old status is valid.
        runtime.last_status = last - timedelta(days=90)
        await asyncio.sleep(0.08)
        self.assertEqual(self.hass.states.get(lock).state, "locked")
        self.assertEqual(runtime.last_status, last - timedelta(days=90))
        self.assertEqual(resolve.call_count, 2)
        self.assertEqual(len(proxy.writes), 1)

        old = runtime.link
        proxy.is_connected = False  # no callback, no command or notification
        await asyncio.wait_for(old.closed.wait(), 1)
        self.assertEqual(runtime.last_failure, "disconnected")
        self.assertEqual(self.hass.states.get(lock).state, "unavailable")
        await asyncio.wait_for(host.login.wait(), 1)  # one missing route first
        self.assertEqual(self.hass.states.get(lock).state, "unavailable")
        host.status(4)
        await asyncio.sleep(0)
        proxy.status(2)
        proxy.drop()
        self.assertEqual(self.hass.states.get(lock).state, "unlocked")
        self.assertEqual(runtime.reconnects, 1)

        action = asyncio.create_task(runtime.command(True))
        await asyncio.sleep(0)
        self.assertEqual(len(host.writes), 2)
        host.is_connected = False
        with self.assertRaisesRegex(HomeAssistantError, "unconfirmed"):
            await asyncio.wait_for(action, 1)
        await asyncio.wait_for(final.login.wait(), 1)
        final.status(4)
        await asyncio.sleep(0.03)
        self.assertEqual(len(final.writes), 1)
        self.assertEqual(runtime.reconnects, 2)
        self.assertTrue(await self.hass.config_entries.async_unload(entry.entry_id))
        final.drop()
        await asyncio.sleep(0.03)
        self.assertIsNone(runtime.link)
        self.assertFalse(final.is_connected)
        self.assertEqual(resolve.call_count, 5)

    async def test_runtime(self):
        import bleak
        import bleak_retry_connector

        hass = self.hass
        probe, host, proxy = Peer(), Peer(b"HOST"), Peer(b"PROX", duplicate=True)
        # Exercise the opposite duplicate order from the transport tests.
        proxy.services.get_service(SERVICE).characteristics.reverse()
        routes = []

        def wrapper(device, disconnected_callback, **kwargs):
            routes.append(device)
            device.drop = lambda: disconnected_callback(device)
            device.connect = AsyncMock()
            return device

        # Run the real retry connector but never consult BlueZ or a radio.
        self.enterContext(
            patch.object(
                bleak_retry_connector, "get_connected_devices", return_value=[]
            )
        )
        self.enterContext(patch.object(bleak, "BleakClient", wrapper))
        resolve = self.enterContext(
            patch.object(
                bluetooth,
                "async_ble_device_from_address",
                side_effect=[probe, host, proxy],
            )
        )
        self.enterContext(
            patch("custom_components.sesame_ble.RETRY", 0.01, create=True)
        )
        result = await self.flow.async_init(DOMAIN, context={"source": "user"})
        await self.flow.async_configure(result["flow_id"], {"next_step_id": "manual"})
        data = {"address": ADDRESS.lower(), "secret": KEY.hex()}
        setup = asyncio.create_task(self.flow.async_configure(result["flow_id"], data))
        await asyncio.wait_for(probe.login.wait(), 1)
        self.assertFalse(setup.done())
        probe.status(2)
        result = await setup
        self.assertEqual(result["type"], "create_entry")
        entry = result["result"]
        self.assertEqual(entry.unique_id, ADDRESS)
        await hass.async_block_till_done()
        self.assertEqual(entry.state, config_entries.ConfigEntryState.LOADED)
        await asyncio.wait_for(host.login.wait(), 1)
        (lock,) = hass.states.async_entity_ids("lock")
        registry = er.async_get(hass)
        battery = registry.async_get_entity_id("sensor", DOMAIN, ADDRESS)
        health = registry.async_get_entity_id("sensor", DOMAIN, entry.entry_id + "_connection_state")
        self.assertCountEqual(hass.states.async_entity_ids("sensor"), [battery, health])
        self.assertEqual(hass.states.get(health).state, "authenticating")
        self.assertEqual(registry.async_get(health).entity_category, "diagnostic")
        self.assertTrue(registry.async_get(lock).device_id)
        self.assertEqual(
            registry.async_get(lock).device_id, registry.async_get(battery).device_id
        )

        for entity in (lock, battery):
            self.assertEqual(registry.async_get(entity).unique_id, ADDRESS)
        alerts = [
            registry.async_get_entity_id("binary_sensor", DOMAIN, f"{ADDRESS}_{key}")
            for key in ("low_battery", "motor_fault")
        ]
        for alert, kind in zip(alerts, ("battery", "problem"), strict=True):
            self.assertIsNotNone(alert)
            self.assertEqual(
                registry.async_get(alert).device_id, registry.async_get(lock).device_id
            )
            self.assertEqual(hass.states.get(alert).attributes["device_class"], kind)

        def states():
            return [hass.states.get(k).state for k in (lock, battery, *alerts)]

        offline = ["unavailable"] * 4
        self.assertEqual(states(), offline)
        host.status(2)
        await asyncio.sleep(0)
        self.assertEqual(states(), ["locked", "50", "off", "off"])
        self.assertEqual(hass.states.get(health).state, "connected")
        host.status(0x22)
        self.assertEqual(states(), ["locked", "50", "on", "off"])
        host.status(6)
        self.assertEqual(states(), ["unknown", "50", "off", "off"])
        host.status(4)
        self.assertEqual(states(), ["unlocked", "50", "off", "off"])
        result = await self.flow.async_init(
            DOMAIN, context={"source": "user"}, data=data
        )
        self.assertEqual(result["reason"], "already_configured")
        action = asyncio.create_task(
            hass.services.async_call("lock", "lock", {"entity_id": lock}, blocking=True)
        )
        async with asyncio.timeout(1):
            while len(host.writes) < 2:
                await asyncio.sleep(0)
        host.drop()
        self.assertEqual(states(), offline)
        self.assertEqual(hass.states.get(health).state, "retry")
        with self.assertRaisesRegex(HomeAssistantError, "unconfirmed"):
            await action
        await asyncio.wait_for(proxy.login.wait(), 1)
        host.status(2)
        host.drop()
        self.assertEqual(states(), offline)
        proxy.status(4)
        await asyncio.sleep(0)
        self.assertEqual(states(), ["unlocked", "50", "off", "off"])
        self.assertEqual(routes, [probe, host, proxy])
        for device in routes:
            device.connect.assert_awaited_once()
        self.assertEqual(len(proxy.writes), 1)
        self.assertTrue(
            all(call.kwargs["connectable"] for call in resolve.call_args_list)
        )
        action = asyncio.create_task(
            hass.services.async_call("lock", "lock", {"entity_id": lock}, blocking=True)
        )
        async with asyncio.timeout(1):
            while len(proxy.writes) < 2:
                await asyncio.sleep(0)
        proxy.send(bytes([7, 82, 0]))
        proxy.status(0x2A)
        with self.assertRaisesRegex(HomeAssistantError, "motor fault"):
            await action
        self.assertEqual(states(), ["locked", "50", "on", "on"])
        self.assertTrue(hass.states.get(lock).attributes["motor_critical"])
        self.assertEqual(entry.runtime_data.last_failure, "motor_fault")
        self.assertFalse(hass.states.get(lock).attributes["clutch_failed"])
        self.assertTrue(hass.states.get(battery).attributes["low_battery"])
        proxy.status(0x03)
        self.assertEqual(states(), ["locked", "50", "off", "off"])
        self.assertTrue(hass.states.get(lock).attributes["clutch_failed"])
        self.assertFalse(hass.states.get(lock).attributes["motor_critical"])
        self.assertFalse(hass.states.get(battery).attributes["low_battery"])
        self.assertEqual(len(proxy.writes), 2)
        self.assertTrue(await hass.config_entries.async_unload(entry.entry_id))
        proxy.status(2)
        await asyncio.sleep(0.03)
        self.assertFalse(proxy.is_connected)
        self.assertEqual(resolve.call_count, 3)
        self.assertEqual(states(), offline)
