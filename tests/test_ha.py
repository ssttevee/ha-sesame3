"""Real Core config entries, flows, entities, services; simulated Bluetooth boundary."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from homeassistant import bootstrap, config_entries, loader
from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from test_ble import ADDRESS, KEY, Peer

DOMAIN = "sesame_ble"


class Runtime(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = self.enterContext(TemporaryDirectory(dir="."))
        (Path(directory) / "custom_components").symlink_to(
            Path("custom_components").resolve()
        )
        hass = self.hass = HomeAssistant(str(Path(directory).resolve()))
        hass.config.skip_pip = True
        loader.async_setup(hass)
        hass.config_entries = config_entries.ConfigEntries(hass, {})
        await loader.async_get_custom_components(hass)
        await bootstrap.async_load_base_functionality(hass)
        hass.config.components.add("bluetooth")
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
        self.assertNotIn("12", str(result["data_schema"]))
        self.flow.async_abort(result["flow_id"])
        info.manufacturer_data = {0x055A: bytes(19)}
        result = await self.flow.async_init(
            DOMAIN, context={"source": "bluetooth"}, data=info
        )
        self.assertEqual(result["type"], "abort")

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

    async def test_runtime(self):
        from unittest.mock import AsyncMock

        import bleak
        import bleak_retry_connector
        from homeassistant.exceptions import HomeAssistantError

        hass = self.hass
        probe, host, proxy = Peer(), Peer(b"HOST"), Peer(b"PROX", duplicate=True)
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
        (battery,) = hass.states.async_entity_ids("sensor")
        registry = er.async_get(hass)
        self.assertTrue(registry.async_get(lock).device_id)
        self.assertEqual(
            registry.async_get(lock).device_id, registry.async_get(battery).device_id
        )

        def states():
            return [hass.states.get(k).state for k in (lock, battery)]

        offline = ["unavailable"] * 2
        self.assertEqual(states(), offline)
        host.status(2)
        await asyncio.sleep(0)
        self.assertEqual(states(), ["locked", "50"])
        host.status(6)
        self.assertEqual(states(), ["unknown", "50"])
        host.status(4)
        self.assertEqual(states(), ["unlocked", "50"])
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
        with self.assertRaises(HomeAssistantError):
            await action
        await asyncio.wait_for(proxy.login.wait(), 1)
        host.status(2)
        host.drop()
        self.assertEqual(states(), offline)
        proxy.status(4)
        await asyncio.sleep(0)
        self.assertEqual(states(), ["unlocked", "50"])
        self.assertEqual(routes, [probe, host, proxy])
        for device in routes:
            device.connect.assert_awaited_once()
        self.assertEqual(len(proxy.writes), 1)
        self.assertTrue(
            all(call.kwargs["connectable"] for call in resolve.call_args_list)
        )
        self.assertTrue(await hass.config_entries.async_unload(entry.entry_id))
        proxy.status(2)
        await asyncio.sleep(0.03)
        self.assertFalse(proxy.is_connected)
        self.assertEqual(resolve.call_count, 3)
        self.assertEqual(states(), offline)
