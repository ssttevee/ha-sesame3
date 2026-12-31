"""Options, Core events and encrypted transport, without real devices."""

import asyncio
from struct import pack
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import test_onboarding
from cryptography.hazmat.primitives.ciphers.aead import AESCCM
from homeassistant.core import CoreState
from test_ble import Peer

DOOR = "binary_sensor.door"
OTHER = "binary_sensor.other"


class Contact(IsolatedAsyncioTestCase):
    asyncSetUp = test_onboarding.Onboarding.asyncSetUp
    routes = test_onboarding.Onboarding.routes
    create = test_onboarding.Onboarding.create

    async def begin(self, delay=5, read_only=False):
        self.delay = delay
        self.commands = []
        self.reject = False
        self.hold = False
        self.gate = asyncio.Event()
        original = Peer.write_gatt_char

        async def write(peer, char, data, response):
            await original(peer, char, data, response)
            if len(peer.writes) == 1:
                peer.send(pack("<BBhhh", 8, 80, -90, 30, 15))
                if self.delay is not None:
                    peer.send(pack("<BBH", 8, 92, self.delay))
                return
            nonce = (len(peer.writes) - 2).to_bytes(9, "little") + peer.token
            body = AESCCM(peer.key, tag_length=4).decrypt(nonce, data[1:], b"\0")
            self.commands.append(body)
            if body[0] == 92:
                peer.send(bytes([7, 92, self.reject]))
            elif body[0] in (90, 91) and self.hold:
                await self.gate.wait()

        self.enterContext(patch.object(Peer, "write_gatt_char", write))
        self.enterContext(patch("custom_components.sesame_ble.RETRY", 0.01))
        self.entry = await self.create(read_only=read_only)
        self.options = self.hass.config_entries.options
        self.hass.set_state(CoreState.running)
        self.set_state = self.hass.states.async_set

    async def form(self):
        form = await self.options.async_init(self.entry.entry_id)
        self.fid = form["flow_id"]
        return await self.submit(read_only=False, configure_contact=True)

    async def submit(self, **values):
        return await self.options.async_configure(self.fid, values)

    async def bind(self, entity=DOOR):
        self.assertEqual((await self.form())["step_id"], "contact")
        if entity:
            review = await self.submit(contact_sensor=entity)
            self.assertEqual(review["step_id"], "confirm_contact")
            result = await self.submit(confirm=True)
        else:
            result = await self.submit()
        self.assertEqual(result["type"], "create_entry", result)
        await self.hass.async_block_till_done()

    async def change(self, value, entity=DOOR, **attrs):
        self.set_state(entity, value, attrs)
        await self.hass.async_block_till_done()

    async def test_edges(self):
        await self.begin()
        await self.change("on")
        await self.change("off")
        await self.bind()
        await self.change("off", battery=80)
        self.assertFalse(self.commands)
        await self.change("on")
        await self.change("on", battery=70)
        await self.change("off")
        self.assertEqual(self.commands, [b"Z", b"["])

    async def test_forced_repeat_preserves_pending_edge(self):
        await self.begin()
        await self.bind()
        await self.change("off")
        for busy in (False, True):
            for state, report in (("on", 90), ("off", 91)):
                with self.subTest(busy=busy, state=state):
                    self.commands.clear()
                    if busy:
                        task = asyncio.create_task(self.entry.runtime_data.sync_clock())
                        await asyncio.sleep(0)
                    self.set_state(DOOR, state)
                    if busy:
                        await asyncio.sleep(0.02)
                    self.set_state(DOOR, state, force_update=True)
                    if busy:
                        self.peers[-1].send(bytes([7, 8, 0]))
                        await task
                    await self.hass.async_block_till_done()
                    expected = [8, report] if busy else [report]
                    self.assertEqual([body[0] for body in self.commands], expected)

    async def test_setting(self):
        await self.begin(65535)
        await self.form()
        await self.submit(contact_sensor=DOOR)
        self.assertFalse(self.commands)
        self.delay = 5
        result = await self.submit(confirm=True)
        self.assertEqual(result["type"], "create_entry", result)
        self.assertEqual(self.commands, [bytes([92, 5, 0])])
        self.assertEqual(
            self.entry.runtime_data.protocol.settings.auto_lock_seconds, 15
        )
        self.assertEqual(len(self.peers), 3)

    async def test_missed_edges(self):
        await self.begin()
        await self.bind()
        await self.change("off")
        await self.change("unknown")
        await self.change("on")
        await self.change("unavailable")
        await self.change("off")
        await self.change("on", restored=True)
        await self.change("off")
        await self.change("on")
        self.assertEqual(self.commands, [b"Z"])
        self.peers[-1].drop()
        self.set_state(DOOR, "off")
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.peers), 3)
        await self.change("off", battery=10)
        self.assertEqual(self.commands, [b"Z"])
        await self.change("on")
        self.assertEqual(self.commands, [b"Z", b"Z"])

    async def test_reversal(self):
        await self.begin()
        await self.bind()
        await self.change("off")
        self.hold = True
        self.set_state(DOOR, "on")
        await asyncio.sleep(0.01)
        self.set_state(DOOR, "off")
        self.set_state(DOOR, "on")
        self.gate.set()
        await self.hass.async_block_till_done()
        self.assertNotIn(b"[", self.commands)
        self.assertIn(b"Z", self.commands)
        self.gate.clear()
        self.set_state(DOOR, "off")
        await asyncio.sleep(0.01)
        self.assertEqual(self.commands[-1], b"[")
        self.set_state(DOOR, "on")
        await asyncio.sleep(0.01)
        self.assertEqual(self.commands[-1], b"[")
        self.gate.set()
        await self.hass.async_block_till_done()
        self.assertEqual(self.commands[-2:], [b"[", b"Z"])

    async def test_reload(self):
        await self.begin()
        await self.bind()
        await self.change("on")
        entries = self.hass.config_entries
        await entries.async_unload(self.entry.entry_id)
        await self.change("off")
        await entries.async_setup(self.entry.entry_id)
        await self.hass.async_block_till_done()
        self.assertFalse(self.commands)
        await self.change("on")
        self.assertEqual(self.commands, [b"Z"])

    async def test_busy(self):
        await self.begin()
        await self.bind()
        await self.change("on")
        task = asyncio.create_task(self.entry.runtime_data.sync_clock())
        await asyncio.sleep(0)
        with patch("custom_components.sesame_ble.contact.MAX_AGE", 0.05):
            await self.change("off")
        self.peers[-1].send(bytes([7, 8, 0]))
        await task
        self.assertEqual([body[0] for body in self.commands], [8])
        await self.change("on")
        self.assertEqual(self.commands[-1], b"Z")

    async def test_lost_write(self):
        await self.begin()
        await self.bind()
        await self.change("on")
        self.hold = True
        self.set_state(DOOR, "off")
        await asyncio.sleep(0.01)
        self.peers[-1].drop()
        await self.hass.async_block_till_done()
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.peers), 3)
        self.assertEqual(self.commands, [b"["])

    async def test_cancel_and_expire(self):
        await self.begin(65535)
        await self.form()
        await self.submit(contact_sensor=DOOR)
        self.assertEqual((await self.submit())["reason"], "contact_cancelled")
        await self.form()
        await self.submit(contact_sensor=DOOR)
        self.peers[-1].drop()
        self.assertEqual(
            (await self.submit(confirm=True))["reason"], "contact_unavailable"
        )
        self.assertFalse(self.commands)

    async def test_policy(self):
        await self.begin()
        await self.bind()
        await self.change("off")
        await self.change("on", OTHER)
        await self.bind(OTHER)
        await self.change("on")
        self.assertFalse(self.commands)
        await self.change("off", OTHER)
        await self.bind(None)
        await self.change("on", OTHER)
        self.assertNotIn("contact_sensor", self.entry.options)
        await self.bind()
        form = await self.options.async_init(self.entry.entry_id)
        await self.options.async_configure(form["flow_id"], {"read_only": True})
        await self.change("off")
        self.assertEqual(self.commands, [b"["])
        await self.form()
        self.assertEqual((await self.submit(contact_sensor=DOOR))["type"], "abort")

    async def test_rejected(self):
        await self.begin(65535)
        await self.form()
        await self.submit(contact_sensor=DOOR)
        self.reject = True
        self.assertEqual(
            (await self.submit(confirm=True))["reason"], "contact_unverified"
        )
        self.assertNotIn("contact_sensor", self.entry.options)
        self.assertEqual(self.commands, [bytes([92, 5, 0])])

    async def test_mismatch(self):
        await self.begin(65535)
        await self.form()
        await self.submit(contact_sensor=DOOR)
        self.assertEqual(
            (await self.submit(confirm=True))["reason"], "contact_unverified"
        )
        self.assertNotIn("contact_sensor", self.entry.options)
        self.assertEqual(self.commands, [bytes([92, 5, 0])])
