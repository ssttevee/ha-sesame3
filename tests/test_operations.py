"""Native event automation with real Core and synthetic authenticated pushes."""

import asyncio
from pathlib import Path
from struct import pack
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import test_ha
import yaml
from homeassistant.components import bluetooth
from homeassistant.const import MAJOR_VERSION
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from test_ble import ADDRESS, KEY, Peer


class Operations(IsolatedAsyncioTestCase):
    asyncSetUp = test_ha.Runtime.asyncSetUp

    async def setup_events(self, key, types, *, example=False):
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
        if example or MAJOR_VERSION == 2025:
            section = Path("README.md").read_text().split("**Core 2025.3.0 fallback**")[1]
            snippet = section.split("```yaml\n", 1)[1].split("```", 1)[0]
            observer = yaml.safe_load(
                snippet.replace("event.front_door_home_assistant_command", entity)
            )
            if not example:
                # Core 2025.3 predates event.received. Apply the same event
                # filter to the documented state-trigger fallback.
                guard = observer["conditions"][0]
                guard["value_template"] = guard["value_template"].replace(
                    "== 'unlock_confirmed'", f"in {types!r}"
                )
        else:
            observer = {
                "triggers": [
                    {
                        "trigger": "event.received",
                        "target": {"entity_id": entity},
                        "options": {"event_type": types},
                    }
                ]
            }
        self.assertTrue(
            await async_setup_component(
                hass,
                "automation",
                {
                    "automation": [
                        {
                            "alias": "Observe event",
                            **observer,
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

    async def test_monitor_and_missed_disconnect(self):
        self.enterContext(
            patch("custom_components.sesame_ble.ble.LINK_CHECK_INTERVAL", 0.01)
        )
        entry, peers, _, received = await self.setup_events(
            "endpoint", ["locked", "unlocked"]
        )
        hass = self.hass
        _, host, proxy, _ = peers
        (lock,) = hass.states.async_entity_ids("lock")
        command = er.async_get(hass).async_get_entity_id(
            "event", "sesame_ble", f"{ADDRESS}_ha_command"
        )
        host.status(4)
        await asyncio.sleep(0)
        hass.config_entries.async_update_entry(entry, options={"read_only": True})
        for service in ("lock", "unlock"):
            with self.assertRaisesRegex(HomeAssistantError, "read-only"):
                await hass.services.async_call(
                    "lock", service, {"entity_id": lock}, blocking=True
                )
        host.status(2)
        host.status(2)
        await hass.async_block_till_done()
        self.assertEqual(received, ["locked"])
        self.assertEqual(len(host.writes), 1)
        hass.config_entries.async_update_entry(entry, options={"read_only": False})
        host.send(pack("<BBhhh", 8, 80, 0, 100, 0))
        action = asyncio.create_task(
            hass.services.async_call(
                "lock", "unlock", {"entity_id": lock}, blocking=True
            )
        )
        async with asyncio.timeout(1):
            while len(host.writes) == 1:
                await asyncio.sleep(0)
        host.send(bytes([7, 83, 0]))
        host.send(pack("<BBHhhB", 8, 81, 2800, 100, 30, 0))
        self.assertEqual(hass.states.get(lock).state, "unlocking")
        host.send(pack("<BBhhh", 8, 80, 0, 150, 0))
        self.assertEqual(hass.states.get(lock).state, "unknown")
        host.is_connected = False
        with self.assertRaises(HomeAssistantError):
            await asyncio.wait_for(action, 1)
        await asyncio.wait_for(proxy.login.wait(), 1)
        self.assertEqual(hass.states.get(lock).state, "unavailable")
        proxy.status(4)
        await asyncio.sleep(0)
        proxy.status(4)
        await hass.async_block_till_done()
        self.assertEqual(received, ["locked"])
        self.assertEqual(hass.states.get(command).state, "unknown")
        proxy.status(2)
        await hass.async_block_till_done()
        self.assertEqual(received, ["locked", "locked"])
        self.assertEqual([len(p.writes) for p in peers], [1, 2, 1, 0])
        self.assertTrue(await hass.config_entries.async_unload(entry.entry_id))

    async def test_restore_event_after_core_restart(self):
        entry, peers, entity, _ = await self.setup_events(
            "endpoint", ["locked", "unlocked"]
        )
        _, host, proxy, _ = peers
        host.status(4)
        await asyncio.sleep(0)
        host.status(2)
        await self.hass.async_block_till_done()
        last = self.hass.states.get(entity)
        self.assertEqual(last.attributes["event_type"], "locked")
        directory = self.hass.config.config_dir
        await self.hass.async_stop()
        await test_ha.Runtime.start_core(self, directory)
        hass = self.hass
        await hass.config_entries.async_initialize()
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_start()
        await asyncio.wait_for(proxy.login.wait(), 1)
        self.assertEqual(hass.states.get(entity).state, last.state)
        proxy.status(4)
        await asyncio.sleep(0)
        proxy.status(4)
        self.assertEqual(hass.states.get(entity).state, last.state)
        proxy.status(2)
        self.assertNotEqual(hass.states.get(entity).state, last.state)
        self.assertTrue(await hass.config_entries.async_unload(entry.entry_id))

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

    async def dispatch(self, host, service):
        (lock,) = self.hass.states.async_entity_ids("lock")
        before = len(host.writes)
        task = asyncio.create_task(
            self.hass.services.async_call(
                "lock", service, {"entity_id": lock}, blocking=True
            )
        )
        async with asyncio.timeout(1):
            while len(host.writes) == before:
                await asyncio.sleep(0)
        return task

    async def test_state_example(self):
        hass = self.hass
        entry, peers, entity, received = await self.setup_events(
            "ha_command", None, example=True
        )
        host = peers[1]
        host.status(2)
        await hass.async_block_till_done()
        attrs = {"event_type": "unlock_confirmed"}
        old = "2025-01-01T00:00:00.000+00:00"
        hass.states.async_remove(entity)
        hass.states.async_set(entity, old, attrs)
        hass.states.async_set(entity, "unavailable", attrs)
        hass.states.async_set(entity, old, attrs)
        hass.states.async_set(entity, "unknown")
        hass.states.async_set(entity, old, {**attrs, "restored": True})
        hass.states.async_set(entity, old, attrs)
        hass.states.async_set(entity, "unknown")
        await hass.async_block_till_done()
        self.assertEqual(received, [])

        commands = [("unlock", 83, 4), ("unlock", 83, 4), ("lock", 82, 2)]
        for service, opcode, status in commands:
            await asyncio.sleep(0.01)  # Event timestamps have millisecond precision.
            task = await self.dispatch(host, service)
            host.send(bytes([7, opcode, 0]))
            host.status(status)
            await task
            await hass.async_block_till_done()
        self.assertEqual(received, ["unlock_confirmed", "unlock_confirmed"])
        self.assertTrue(await hass.config_entries.async_unload(entry.entry_id))

    async def test_home_assistant_confirmations(self):
        hass = self.hass
        entry, peers, entity, received = await self.setup_events(
            "ha_command", ["lock_confirmed", "unlock_confirmed"]
        )
        _, host, proxy, _ = peers
        host.status(4)
        await asyncio.sleep(0)
        host.status(2)
        host.status(4)

        action = await self.dispatch(host, "lock")
        host.status(2)
        self.assertEqual(hass.states.get(entity).state, "unknown")
        host.send(bytes([7, 82, 0]))
        await action
        host.status(2)
        action = await self.dispatch(host, "unlock")
        host.send(bytes([7, 83, 0]))
        host.status(4)
        host.status(4)
        await action
        action = await self.dispatch(host, "lock")
        host.send(bytes([7, 82, 0]))
        host.status(0x0A)
        with self.assertRaises(HomeAssistantError):
            await action
        action = await self.dispatch(host, "unlock")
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
