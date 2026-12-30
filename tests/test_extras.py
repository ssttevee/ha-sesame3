"""Real Core configuration entities, simulated BLE only."""

import asyncio
from struct import pack
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import test_ha
import test_onboarding
from cryptography.hazmat.primitives.ciphers.aead import AESCCM
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from test_ble import ADDRESS


class Extras(IsolatedAsyncioTestCase):
    routes = test_onboarding.Onboarding.routes
    create = test_onboarding.Onboarding.create

    async def asyncSetUp(self):
        await test_ha.Runtime.asyncSetUp(self)
        self.enterContext(patch("custom_components.sesame_ble.RETRY", 0.01))
        self.entry = await self.create()
        self.peer = self.peers[-1]
        lookup = er.async_get(self.hass).async_get_entity_id
        self.delay = lookup("select", "sesame_ble", ADDRESS + "_auto_lock")
        self.clock = lookup("button", "sesame_ble", ADDRESS + "_sync_clock")
        self.assertIsNotNone(self.delay)
        self.assertIsNotNone(self.clock)

    def settings(self, seconds):
        self.peer.send(pack("<BBhhh", 8, 80, 20, 40, seconds))

    def select(self, value):
        return self.hass.services.async_call(
            "select",
            "select_option",
            {"entity_id": self.delay, "option": value},
            blocking=True,
        )

    def sync(self):
        return self.hass.services.async_call(
            "button", "press", {"entity_id": self.clock}, blocking=True
        )

    async def start(self, operation, expected):
        i = len(self.peer.writes)
        task = asyncio.create_task(operation)
        async with asyncio.timeout(1):
            while not task.done() and len(self.peer.writes) == i:
                await asyncio.sleep(0)
        if task.done():
            await task
            self.fail("completed without confirmation")
        nonce = (i - 1).to_bytes(9, "little") + self.peer.token
        self.assertEqual(
            AESCCM(self.peer.key, tag_length=4).decrypt(
                nonce, self.peer.writes[i][1:], b"\0"
            ),
            expected,
        )
        return task

    async def test_readback(self):
        for value in (None, -1, 4, 3601):
            if value is not None:
                self.settings(value)
            self.assertEqual(self.hass.states.get(self.delay).state, "unknown")
            with self.assertRaises(HomeAssistantError):
                await self.select("off")
        self.settings(3600)
        self.assertEqual(self.hass.states.get(self.delay).state, "3600")
        self.assertEqual(len(self.peer.writes), 1)
        task = await self.start(self.select("off"), b"\x0b\0\0")
        self.peer.send(bytes([7, 11, 0]))
        self.settings(30)
        await asyncio.sleep(0)
        self.assertFalse(task.done())
        self.assertEqual(self.hass.states.get(self.delay).state, "30")
        with self.assertRaises(HomeAssistantError):
            await self.sync()
        with self.assertRaises(HomeAssistantError):
            await self.entry.runtime_data.command(False)
        self.settings(0)
        await task
        self.assertEqual(self.hass.states.get(self.delay).state, "off")
        task = await self.start(self.select("3"), b"\x0b\x03\0")
        self.settings(3)
        self.peer.send(bytes([7, 11, 0]))
        await task

    async def test_clock_and_policy(self):
        self.settings(0)
        self.hass.config_entries.async_update_entry(
            self.entry, options={"read_only": True}
        )
        for action in (self.sync, lambda: self.select("3")):
            with self.assertRaises(HomeAssistantError):
                await action()
        self.assertEqual([len(p.writes) for p in self.peers], [1, 1])
        self.hass.config_entries.async_update_entry(
            self.entry, options={"read_only": False}
        )
        with patch("custom_components.sesame_ble.time", return_value=0x6789ABCD + 0.9):
            task = await self.start(self.sync(), b"\x08\xcd\xab\x89\x67")
        with self.assertRaises(HomeAssistantError):
            await self.select("3")
        self.peer.send(bytes([7, 8, 0]))
        await task
        self.assertEqual(len(self.peer.writes), 2)

    async def test_loss(self):
        for mode in (
            "reject",
            "drop",
            "timeout",
            "cancel",
            "clock_reject",
            "clock_drop",
        ):
            self.settings(30)
            with patch("custom_components.sesame_ble.ble.COMMAND_TIMEOUT", 0.1):
                if mode.startswith("clock_"):
                    with patch(
                        "custom_components.sesame_ble.time", return_value=0x6789ABCD
                    ):
                        task = await self.start(self.sync(), b"\x08\xcd\xab\x89\x67")
                else:
                    task = await self.start(self.select("30"), b"\x0b\x1e\0")
                if mode == "clock_reject":
                    self.peer.send(bytes([7, 8, 3]))
                elif mode == "reject":
                    self.peer.send(bytes([7, 11, 3]))
                elif mode in ("drop", "clock_drop"):
                    self.peer.drop()
                elif mode == "timeout":
                    self.peer.send(bytes([7, 11, 0]))  # cached 30 cannot confirm
                else:
                    task.cancel()
                with self.assertRaises(
                    asyncio.CancelledError if mode == "cancel" else HomeAssistantError
                ):
                    await task
            async with asyncio.timeout(1):
                while (
                    self.peers[-1] is self.peer
                    or self.entry.runtime_data.status is None
                ):
                    await asyncio.sleep(0.005)
            self.settings(30)  # stale callback
            self.peer = self.peers[-1]
            self.assertEqual(len(self.peer.writes), 1)
            self.assertEqual(self.hass.states.get(self.delay).state, "unknown")
