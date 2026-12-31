"""Real options flow, runtime and encrypted BLE boundary."""

import asyncio
from struct import pack
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import test_onboarding
from cryptography.hazmat.primitives.ciphers.aead import AESCCM
from homeassistant.exceptions import HomeAssistantError
from test_ble import Peer


class Calibration(IsolatedAsyncioTestCase):
    asyncSetUp = test_onboarding.Onboarding.asyncSetUp
    routes = test_onboarding.Onboarding.routes
    create = test_onboarding.Onboarding.create

    async def begin(self, previous=(0, 0), read_only=False, *, initial_position=None):
        self.readback = (-90, 12)
        self.response = 0
        self.commands = []
        original = Peer.write_gatt_char

        async def write(peer, char, data, response):
            await original(peer, char, data, response)
            if len(peer.writes) == 1:
                settings = previous if len(self.peers) <= 2 else self.readback
                if settings is not None:
                    peer.send(pack("<BBhhh", 8, 80, *settings, 30))
                return
            self.commands.append(
                AESCCM(peer.key, tag_length=4).decrypt(
                    bytes(9) + peer.token, data[1:], b"\0"
                )
            )
            if self.response is not None:
                peer.send(bytes([7, 80, self.response]))

        self.enterContext(patch.object(Peer, "write_gatt_char", write))
        self.enterContext(patch("custom_components.sesame_ble.RETRY", 0.01))
        self.entry = await self.create(read_only=read_only)
        self.peer = self.peers[-1]
        if initial_position is not None:
            self.sample(initial_position)
        self.options = self.hass.config_entries.options
        form = await self.options.async_init(self.entry.entry_id)
        self.fid = form["flow_id"]
        self.assertEqual(form["menu_options"], ["calibrate", "contact", "access", "info"])
        return await self.submit(next_step_id="calibrate")

    async def submit(self, **data):
        result = await self.options.async_configure(self.fid, data)
        if result["type"] == "progress":
            return await self.finish()
        return result

    async def finish(self):
        # Like the frontend: wait for Core's task callback, then refresh, no input.
        flow = self.options._progress[self.fid]
        async with asyncio.timeout(2):
            while flow.cur_step["type"] == "progress":
                await asyncio.sleep(0.005)
        self.assertEqual(flow.cur_step["type"], "progress_done")
        return await self.options.async_configure(self.fid)

    async def test_cancel_uncertain_write(self):
        await self.begin()
        await self.capture()
        self.response = None
        for data in ({"confirm": True}, {"confirm": True}, None):
            result = await self.options.async_configure(self.fid, data)
            self.assertEqual(result["progress_action"], "saving")
        async with asyncio.timeout(1):
            while not self.commands:
                await asyncio.sleep(0)
        self.options.async_abort(self.fid)
        await asyncio.sleep(0.05)
        menu = await self.options.async_init(self.entry.entry_id)
        info = await self.options.async_configure(menu["flow_id"], {"next_step_id": "info"})
        self.assertEqual(info["description_placeholders"]["address"], self.entry.unique_id)
        self.assertNotIn(self.entry.data["secret"], str(info))
        self.options.async_abort(menu["flow_id"])
        self.assertEqual(len(self.commands), 1)

    def sample(self, position, flags=16):
        self.peer.send(pack("<BBHhhB", 8, 81, 2800, -32768, position, flags))

    async def capture(self):
        self.sample(self.readback[0])
        self.assertEqual((await self.submit())["step_id"], "capture_unlocked")
        self.sample(self.readback[1])
        review = await self.submit()
        self.assertEqual(review["step_id"], "confirm_calibration")
        self.assertEqual(
            review["description_placeholders"]["locked"], str(self.readback[0])
        )
        self.assertEqual(
            review["description_placeholders"]["unlocked"], str(self.readback[1])
        )
        self.assertFalse(review["data_schema"]({})["confirm"])
        self.assertFalse(self.commands)

    async def test_capture_blocks_settings_and_clock(self):
        await self.begin()
        runtime = self.entry.runtime_data
        with self.assertRaises(HomeAssistantError):
            await runtime.set_auto_lock(60)
        with self.assertRaises(HomeAssistantError):
            await runtime.sync_clock()
        await self.capture()
        self.peer.send(pack("<BBhhh", 8, 80, 0, 0, 60))
        result = await self.submit(confirm=True)
        self.assertEqual(result["reason"], "calibration_expired")
        self.assertFalse(self.commands)

    async def test_first_calibration(self):
        self.assertEqual((await self.begin())["step_id"], "capture_locked")
        with self.assertRaises(HomeAssistantError):
            await self.entry.runtime_data.command(True)
        await self.capture()
        result = await self.submit(confirm=True)
        self.assertEqual(result["reason"], "calibrated")
        self.assertEqual(self.commands, [bytes.fromhex("50a6ff0c00")])
        self.assertEqual(len(self.peers), 3)
        self.assertFalse(self.peer.is_connected)

    async def test_reverse_recalibration(self):
        await self.begin(previous=(-25, 60))
        self.readback = (112, -12)
        await self.capture()
        self.assertEqual((await self.submit(confirm=True))["reason"], "calibrated")
        self.assertEqual(self.commands, [pack("<Bhh", 80, 112, -12)])

    async def test_each_capture_requires_a_new_push(self):
        await self.begin(initial_position=90)
        stale = await self.submit()
        self.assertEqual(stale["step_id"], "capture_locked")
        self.assertEqual(stale["errors"]["base"], "invalid_sample")
        self.sample(90)
        self.assertEqual((await self.submit())["step_id"], "capture_unlocked")
        reused = await self.submit()
        self.assertEqual(reused["step_id"], "capture_unlocked")
        self.assertEqual(reused["errors"]["base"], "invalid_sample")
        self.options.async_abort(self.fid)
        self.assertFalse(self.commands)

    async def test_invalid_samples_and_cancel(self):
        await self.begin()
        self.assertEqual((await self.submit())["errors"]["base"], "invalid_sample")
        for pos, flags in ((-32768, 16), (90, 0), (90, 24), (90, 17)):
            self.sample(pos, flags)
            self.assertEqual((await self.submit())["errors"]["base"], "invalid_sample")
        self.sample(90)
        self.entry.runtime_data.link.sample_time -= 30
        self.assertEqual((await self.submit())["errors"]["base"], "invalid_sample")
        self.sample(90)
        self.assertEqual((await self.submit())["step_id"], "capture_unlocked")
        self.sample(90)
        self.assertEqual((await self.submit())["errors"]["base"], "invalid_sample")
        self.options.async_abort(self.fid)
        self.assertIsNone(self.entry.runtime_data.link.calibration)
        self.assertFalse(self.commands)

    async def test_form_refresh_not_consent(self):
        await self.begin()
        await self.capture()
        result = await self.options.async_configure(self.fid, None)
        self.assertEqual(result["step_id"], "confirm_calibration")
        self.assertEqual((await self.submit())["reason"], "calibration_cancelled")
        self.assertFalse(self.commands)

    async def test_disconnect(self):
        await self.begin()
        await self.capture()
        self.peer.drop()
        self.assertEqual(
            (await self.submit(confirm=True))["reason"], "calibration_expired"
        )
        self.assertFalse(self.commands)

    async def test_changed_position(self):
        await self.begin()
        await self.capture()
        self.sample(50)
        self.assertEqual(
            (await self.submit(confirm=True))["reason"], "calibration_expired"
        )
        self.assertFalse(self.commands)

    async def test_read_only(self):
        result = await self.begin(read_only=True)
        self.assertEqual(result["reason"], "calibration_read_only")
        self.assertTrue(self.entry.options["read_only"])
        self.assertFalse(self.commands)

    async def test_policy_changed(self):
        await self.begin()
        await self.capture()
        self.hass.config_entries.async_update_entry(
            self.entry, options={"read_only": True}
        )
        self.assertEqual(
            (await self.submit(confirm=True))["reason"], "calibration_read_only"
        )
        self.assertFalse(self.commands)

    async def test_rejection(self):
        await self.begin()
        await self.capture()
        self.response = 7
        self.assertEqual(
            (await self.submit(confirm=True))["reason"], "calibration_rejected"
        )
        self.assertEqual(len(self.commands), 1)

    async def test_no_ack(self):
        await self.begin()
        await self.capture()
        self.response = None
        with patch("custom_components.sesame_ble.ble.COMMAND_TIMEOUT", 0.02):
            result = await self.submit(confirm=True)
        self.assertEqual(result["reason"], "calibration_unverified")
        self.assertEqual(len(self.commands), 1)

    async def test_missing_readback_despite_cached_match(self):
        await self.begin(previous=(-90, 12))
        await self.capture()
        self.readback = None
        with patch("custom_components.sesame_ble.calibration.READBACK_TIMEOUT", 0.1):
            result = await self.submit(confirm=True)
        self.assertEqual(result["reason"], "calibration_unverified")
        self.assertEqual(len(self.commands), 1)

    async def test_late_settings(self):
        await self.begin(previous=None)
        await self.capture()
        self.readback = None
        online = asyncio.Event()
        runtime = self.entry.runtime_data
        writing_link = runtime.link

        def reconnected():
            if runtime.link is not writing_link and runtime.status:
                online.set()

        runtime.listeners.add(reconnected)
        self.addCleanup(runtime.listeners.discard, reconnected)
        task = asyncio.create_task(self.submit(confirm=True))
        await asyncio.wait_for(online.wait(), 2)
        self.assertFalse(task.done())
        self.peers[-1].send(pack("<BBhhh", 8, 80, -90, 12, 30))
        self.assertEqual((await asyncio.wait_for(task, 2))["reason"], "calibrated")

    async def test_mismatch(self):
        await self.begin()
        await self.capture()
        self.readback = (12, -90)
        self.assertEqual(
            (await self.submit(confirm=True))["reason"], "calibration_unverified"
        )
        self.assertEqual(len(self.commands), 1)
