"""Native event automation with real Core and synthetic authenticated pushes."""

import asyncio
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import test_ha
from homeassistant.components import bluetooth
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from test_ble import ADDRESS, KEY, Peer


class Operations(IsolatedAsyncioTestCase):
    asyncSetUp = test_ha.Runtime.asyncSetUp

    async def setup_events(self, key, types):
        from custom_components.sesame_ble import ble

        hass = self.hass
        probe, host, _, _ = peers = [
            Peer(token) for token in (b"TEST", b"HOST", b"PROX", b"LAST")
        ]
        routes = iter(peers)

        async def connect(*args, **kwargs):
            return await next(routes).connect(*args, **kwargs)

        self.enterContext(patch.object(ble, "establish_connection", connect))
        self.enterContext(patch.object(bluetooth, "async_ble_device_from_address"))
        self.enterContext(patch("custom_components.sesame_ble.RETRY", 0.01))
        setup = asyncio.create_task(
            self.flow.async_init(
                "sesame_ble",
                context={"source": "user"},
                data={"address": ADDRESS, "secret": KEY.hex()},
            )
        )
        await asyncio.wait_for(probe.login.wait(), 1)
        probe.status(2)
        entry = (await setup)["result"]
        await hass.async_block_till_done()
        await asyncio.wait_for(host.login.wait(), 1)
        registry = er.async_get(hass)
        entity = registry.async_get_entity_id("event", "sesame_ble", f"{ADDRESS}_{key}")
        self.assertIsNotNone(entity)
        self.assertEqual(hass.states.get(entity).state, "unknown")
        received = []
        self.addCleanup(
            hass.bus.async_listen(
                "p6_received", lambda ev: received.append(ev.data["kind"])
            )
        )
        self.assertTrue(
            await async_setup_component(
                hass,
                "automation",
                {
                    "automation": [
                        {
                            "alias": "Observe event",
                            "triggers": [
                                {
                                    "trigger": "event.received",
                                    "target": {"entity_id": entity},
                                    "options": {"event_type": types},
                                }
                            ],
                            "actions": [
                                {
                                    "event": "p6_received",
                                    "event_data": {
                                        "kind": "{{ trigger.to_state.attributes.event_type }}"
                                    },
                                }
                            ],
                            "mode": "queued",
                        }
                    ]
                },
            )
        )
        await hass.async_start()
        return entry, peers, entity, received

    async def test_endpoint_events(self):
        hass = self.hass
        entry, peers, entity, received = await self.setup_events(
            "endpoint", ["locked", "unlocked"]
        )
        _, host, proxy, reload = peers
        host.status(0)
        await asyncio.sleep(0)
        for flags in (2, 0x22, 6, 2, 0, 4, 4):
            host.status(flags)
        await hass.async_block_till_done()
        self.assertEqual(received, ["unlocked"])
        last = hass.states.get(entity)
        self.assertEqual(
            set(last.attributes), {"event_types", "event_type", "friendly_name"}
        )
        host.drop()
        await asyncio.wait_for(proxy.login.wait(), 1)
        host.status(2)
        proxy.status(2)
        await asyncio.sleep(0)
        proxy.status(2)
        self.assertEqual(hass.states.get(entity).state, last.state)
        await hass.config_entries.async_reload(entry.entry_id)
        await asyncio.wait_for(reload.login.wait(), 1)
        reload.status(4)
        await asyncio.sleep(0)
        reload.status(4)
        await hass.async_block_till_done()
        self.assertEqual(received, ["unlocked"])
        reload.status(2)
        await hass.async_block_till_done()
        self.assertEqual(received, ["unlocked", "locked"])
        self.assertEqual([len(peer.writes) for peer in peers], [1, 1, 1, 1])
        self.assertTrue(await hass.config_entries.async_unload(entry.entry_id))

    async def test_home_assistant_confirmations(self):
        hass = self.hass
        entry, peers, entity, received = await self.setup_events(
            "ha_command", ["lock_confirmed", "unlock_confirmed"]
        )
        _, host, proxy, _ = peers
        (lock,) = hass.states.async_entity_ids("lock")
        host.status(4)
        await asyncio.sleep(0)
        host.status(2)
        host.status(4)

        async def dispatch(service):
            before = len(host.writes)
            task = asyncio.create_task(
                hass.services.async_call(
                    "lock", service, {"entity_id": lock}, blocking=True
                )
            )
            async with asyncio.timeout(1):
                while len(host.writes) == before:
                    await asyncio.sleep(0)
            return task

        action = await dispatch("lock")
        host.status(2)
        self.assertEqual(hass.states.get(entity).state, "unknown")
        host.send(bytes([7, 82, 0]))
        await action
        host.status(2)
        action = await dispatch("unlock")
        host.send(bytes([7, 83, 0]))
        host.status(4)
        host.status(4)
        await action
        action = await dispatch("lock")
        host.send(bytes([7, 82, 0]))
        host.status(0x0A)
        with self.assertRaises(HomeAssistantError):
            await action
        action = await dispatch("unlock")
        host.drop()
        with self.assertRaises(HomeAssistantError):
            await action
        await asyncio.wait_for(proxy.login.wait(), 1)
        proxy.status(4)
        await hass.async_block_till_done()
        self.assertEqual(received, ["lock_confirmed", "unlock_confirmed"])
        self.assertEqual(
            set(hass.states.get(entity).attributes),
            {"event_types", "event_type", "friendly_name"},
        )
        self.assertEqual([len(peer.writes) for peer in peers], [1, 5, 1, 0])
        runtime = entry.runtime_data
        self.assertTrue(await hass.config_entries.async_unload(entry.entry_id))
        self.assertFalse(runtime.listeners)
        self.assertFalse(runtime.command_listeners)
