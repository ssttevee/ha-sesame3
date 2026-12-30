"""Authenticated synthetic pushes through Link and Core's LockEntity."""

import asyncio
from struct import pack
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from homeassistant.components import bluetooth
from homeassistant.exceptions import HomeAssistantError
from test_ble import ADDRESS, KEY, Peer


class Motion(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from custom_components.sesame_ble import Sesame, ble
        from custom_components.sesame_ble.lock import SesameLock

        self.peer = Peer()
        self.enterContext(patch.object(ble, "establish_connection", self.peer.connect))
        self.enterContext(patch.object(bluetooth, "async_ble_device_from_address"))
        runtime = self.runtime = Sesame(ADDRESS, KEY.hex())
        self.lock = SesameLock(
            SimpleNamespace(runtime_data=runtime, title="Test", data={})
        )
        self.states = []
        runtime.listeners.add(lambda: self.states.append(self.lock.state))
        runtime.link = ble.Link(runtime.protocol, runtime.publish)
        self.addAsyncCleanup(runtime.link.close)
        opening = asyncio.create_task(runtime.link.open(None, ADDRESS))
        await asyncio.wait_for(self.peer.login.wait(), 1)
        self.push(-50, -32768, 0x14)
        await opening

    def settings(self, locked=100, unlocked=-50):
        self.peer.send(pack("<BBhhh", 8, 80, locked, unlocked, 0))

    def push(self, position, target, flags=0):
        self.peer.send(pack("<BBHhhB", 8, 81, 2800, target, position, flags))

    async def start(self, locked=True):
        task = asyncio.create_task(self.runtime.command(locked))
        await asyncio.sleep(0)
        return task

    async def test_motion_never_confirms(self):
        self.settings()
        task = await self.start()
        self.peer.send(bytes([7, 82, 0]))
        self.assertEqual(self.states, ["unlocked"])
        self.push(0, 100)
        self.assertEqual(self.states[-1], "locking")
        await asyncio.sleep(0)
        self.assertFalse(task.done())
        self.push(100, 100, 0x12)
        await task
        self.assertEqual(self.states[-1], "locked")

        task = await self.start(False)
        self.push(70, -50)
        self.assertEqual(self.states[-1], "unlocking")
        self.push(-50, -50, 0x14)
        await asyncio.sleep(0)
        self.assertFalse(task.done())
        self.peer.send(bytes([7, 83, 0]))
        await task
        self.assertEqual(self.states[-1], "unlocked")

    async def test_manual_with_retained_target(self):
        self.settings()
        self.push(0, 100)
        self.push(40, 100)
        self.push(100, 100, 2)
        self.push(30, 100)
        self.push(-50, 100, 4)
        self.assertEqual(
            self.states, ["unlocked", None, None, "locked", None, "unlocked"]
        )

    async def test_ambiguous_progress(self):
        task = await self.start()
        self.push(-30, 100)  # Missing calibration.
        self.assertIsNone(self.lock.state)
        self.settings()
        for position, target, flags in (
            (-20, -32768, 0),
            (-10, -50, 0),
            (0, 99, 0),
            (0, 100, 0),
            (-5, 100, 0),
            (10, 100, 6),
            (20, 100, 16),
            (110, 100, 0),
        ):
            self.push(position, target, flags)
            self.assertIsNone(self.lock.state)
        self.push(100, 100, 2)
        self.peer.send(bytes([7, 82, 0]))
        await task

    async def test_single_range_flags_override_interior_travel(self):
        self.settings()
        task = await self.start()
        for position, flag, expected in ((0, 0x02, "locked"), (30, 0x04, "unlocked")):
            with self.subTest(flag=flag):
                self.push(position, 100, flag)
                self.assertIsNone(self.runtime.link.moving_to_locked)
                self.assertEqual(self.lock.state, expected)
        self.push(100, 100, 2)
        self.peer.send(bytes([7, 82, 0]))
        await task

    async def test_reversed_calibration_and_disconnect(self):
        self.settings(-100, -50)
        task = await self.start()
        self.push(-60, -100)
        self.assertEqual(self.states[-1], "locking")
        self.peer.drop()
        self.push(-70, -100)
        with self.assertRaises(HomeAssistantError):
            await task
        self.assertFalse(self.lock.available)
        self.assertIsNone(self.states[-1])

    async def test_fault_does_not_diagnose_jam(self):
        self.settings()
        for flag in (8, 1):
            task = await self.start()
            self.peer.send(bytes([7, 82, 0]))
            self.push(0, 100, flag)
            self.assertIsNone(self.lock.state)
            self.push(20, 100)
            self.assertIsNone(self.lock.state)
            self.push(100, 100, flag | 2)
            with self.assertRaises(HomeAssistantError):
                await task
            self.assertEqual(self.lock.state, "locked")
            self.push(-50, -50, 4)

    async def test_timeout_is_not_jam(self):
        self.settings()
        with patch("custom_components.sesame_ble.ble.COMMAND_TIMEOUT", 0.05):
            task = await self.start()
            self.push(10, 100)
            self.assertEqual(self.lock.state, "locking")
            with self.assertRaises(HomeAssistantError):
                await task
        self.assertFalse(self.lock.available)
        self.assertIsNone(self.states[-1])

    async def test_calibration_change_invalidates_direction_not_status(self):
        self.settings()
        task = await self.start()
        self.push(0, 100)
        self.assertEqual(self.states[-1], "locking")
        stamp = self.runtime.last_status
        self.settings(200, -50)
        state = self.states[-1]
        self.peer.drop()
        with self.assertRaises(HomeAssistantError):
            await task
        self.assertIsNone(state)
        self.assertEqual(self.runtime.last_status, stamp)
