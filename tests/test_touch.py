"""Native read-only accessory setup against a synthetic GATT peer."""

from struct import pack
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import test_ha
from homeassistant.components import bluetooth
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from test_ble import ADDRESS, KEY, Peer
from test_ha import DOMAIN


class Accessory(IsolatedAsyncioTestCase):
    asyncSetUp = test_ha.Runtime.asyncSetUp

    async def test_manual_only(self):
        from custom_components.sesame_ble import ble, diagnostics

        advertisement = NS(
            address=ADDRESS,
            connectable=True,
            manufacturer_data={0x055A: bytes([9, 0, 1]) + bytes(range(16))},
        )
        peers = []

        async def connect(*args, **kwargs):
            peer = Peer(len(peers).to_bytes(4))
            peers.append(peer)
            write = peer.write_gatt_char

            async def login(*args, **kwargs):
                await write(*args, **kwargs)
                peer.send(pack("<BBHhhhB", 8, 81, 2880, 2, 4, 6, 0))

            peer.write_gatt_char = login
            return await peer.connect(*args, **kwargs)

        self.enterContext(patch.object(ble, "establish_connection", connect))
        self.enterContext(patch.object(bluetooth, "async_ble_device_from_address"))
        ad = self.enterContext(
            patch.object(
                bluetooth, "async_last_service_info", return_value=advertisement
            )
        )
        form = await self.flow.async_init(DOMAIN, context={"source": "user"})
        form = await self.flow.async_configure(form["flow_id"], {"next_step_id": "manual"})
        data = {"address": ADDRESS, "secret": KEY.hex()}
        self.assertFalse(form["data_schema"](data)["touch"])
        result = await self.flow.async_configure(form["flow_id"], data)
        self.assertIn("base", result["errors"])
        ad.return_value = None
        result = await self.flow.async_configure(
            form["flow_id"], {**data, "touch": True}
        )
        self.assertIn("base", result["errors"])
        self.assertFalse(peers)
        ad.return_value = advertisement
        result = await self.flow.async_configure(
            form["flow_id"], {**data, "touch": True}
        )
        entry = result["result"]
        self.addAsyncCleanup(self.hass.config_entries.async_unload, entry.entry_id)
        await self.hass.async_block_till_done()
        self.assertIn("UNTESTED", entry.title)
        self.assertTrue(entry.options["read_only"])
        registry = er.async_get(self.hass)
        entities = er.async_entries_for_config_entry(registry, entry.entry_id)
        self.assertTrue(all(e.domain == "sensor" for e in entities))
        sensor = registry.async_get_entity_id("sensor", DOMAIN, ADDRESS + "_passcodes")
        self.assertEqual(self.hass.states.get(sensor).state, "6")
        events = []
        self.hass.bus.async_listen("*", events.append)
        with self.assertNoLogs("custom_components.sesame_ble", level="DEBUG"):
            peers[-1].send(b"\x08\x7e\x00\x05\x09\x08\x07\x06\x05\x0598765")
            peers[-1].send(pack("<BBHhhhB", 8, 81, 2880, 2, 4, 7, 0))
            await self.hass.async_block_till_done()
        report = await diagnostics.async_get_config_entry_diagnostics(self.hass, entry)
        self.assertNotIn(
            "98765",
            repr((events, report, self.hass.states.async_all(), entry.data)),
        )
        self.assertEqual(self.hass.states.get(sensor).state, "7")
        options = await self.hass.config_entries.options.async_init(entry.entry_id)
        self.assertEqual(options["type"], "abort")
        self.hass.config_entries.async_update_entry(entry, options={"read_only": False})
        with self.assertRaises(HomeAssistantError):
            await entry.runtime_data.command(True)
        with self.assertRaises(HomeAssistantError):
            await entry.runtime_data.sync_clock()
        with self.assertRaises(HomeAssistantError):
            await entry.runtime_data.set_auto_lock(30)
        with self.assertRaises(ConnectionError):
            await entry.runtime_data.link.command(True)
        with self.assertRaises(ConnectionError):
            await entry.runtime_data.link.set_time(1)
        self.assertEqual([len(p.writes) for p in peers], [1, 1])
        peers[-1].drop()
        self.assertEqual(self.hass.states.get(sensor).state, "unavailable")
