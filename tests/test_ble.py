import asyncio
from struct import pack
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from cryptography.hazmat.primitives.ciphers.aead import AESCCM
from cryptography.hazmat.primitives.ciphers.algorithms import AES
from cryptography.hazmat.primitives.cmac import CMAC
from homeassistant.components import bluetooth
from pysesame_os3 import Client

KEY = bytes(range(16))
ADDRESS = "AA:BB:CC:DD:EE:FF"
SERVICE = "0000fd81-0000-1000-8000-00805f9b34fb"
WRITE = "16860002-a5ae-9856-b6d3-dbb4c676993e"
NOTIFY = "16860003-a5ae-9856-b6d3-dbb4c676993e"


class Peer:
    def __init__(self, token=b"ABCD", duplicate=False):
        self.token = token
        mac = CMAC(AES(KEY))
        mac.update(token)
        self.key = mac.finalize()
        self.count = 0
        self.tx = NS(uuid=WRITE, handle=0x0D)
        self.rx = NS(uuid=NOTIFY, handle=0x0F)
        chars = [self.rx, self.tx]
        if duplicate:
            # BlueZ can enumerate the dead lower handle last.
            chars.append(NS(uuid=WRITE, handle=0x0B))
        self.services = NS(get_service={SERVICE: NS(characteristics=chars)}.get)
        self.writes = []
        self.is_connected = True
        self.login = asyncio.Event()

    async def connect(self, cls, device, name, disconnected_callback, **kwargs):
        self.drop = lambda: disconnected_callback(self)
        return self

    async def disconnect(self):
        self.is_connected = False
        self.drop()

    async def start_notify(self, char, callback):
        assert char is self.rx
        self.notify = lambda frame: callback(char, bytearray(frame))
        self.notify(b"\x03\x08\x0e" + self.token)

    async def write_gatt_char(self, char, data, response):
        assert char is self.tx and response is False
        self.writes.append(data)
        if len(self.writes) == 1:
            assert data == b"\x03\x02" + self.key[:4]
            self.send(bytes([7, 2, 0, 1, 2, 3, 4]))
            self.login.set()

    def send(self, message):
        nonce = self.count.to_bytes(9, "little") + self.token
        self.count += 1
        self.notify(
            b"\x05" + AESCCM(self.key, tag_length=4).encrypt(nonce, message, b"\0")
        )

    def status(self, flags):
        self.send(pack("<BBHhhB", 8, 81, 2800, -32768, 0, flags))


class Transport(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from custom_components.sesame_ble import ble

        self.ble = ble
        self.peer = Peer(duplicate=True)
        self.enterContext(patch.object(ble, "establish_connection", self.peer.connect))
        self.resolve = self.enterContext(
            patch.object(bluetooth, "async_ble_device_from_address")
        )
        self.changes = []
        self.link = ble.Link(Client(KEY), self.changes.append)
        self.addAsyncCleanup(self.link.close)
        self.open = asyncio.create_task(self.link.open(None, ADDRESS))
        await asyncio.wait_for(self.peer.login.wait(), 1)

    async def test_late_contact_reply(self):
        self.peer.status(2)
        await self.open
        await self.link.report_contact(True)
        self.peer.status(4)
        await self.link.report_contact(False)
        task = asyncio.create_task(self.link.command(True))
        await asyncio.sleep(0)
        self.peer.send(bytes([7, 90, 0]))
        self.peer.send(bytes([7, 91, 2]))
        self.peer.status(2)
        await asyncio.sleep(0)
        self.assertFalse(task.done())
        self.peer.send(bytes([7, 82, 0]))
        await task
        self.assertEqual(len(self.peer.writes), 4)

    async def test_push(self):
        self.resolve.assert_called_once_with(None, ADDRESS, connectable=True)
        self.assertFalse(self.open.done())
        self.assertFalse(self.changes)
        self.peer.status(2)
        await self.open
        self.assertTrue(self.changes[-1].locked)
        self.peer.status(6)
        self.assertIsNone(self.changes[-1].locked)
        self.peer.status(4)
        self.assertFalse(self.changes[-1].locked)
        self.peer.drop()
        self.assertIsNone(self.changes[-1])
        self.peer.status(2)
        self.assertIsNone(self.changes[-1])

    async def start_command(self):
        self.peer.status(2)
        await self.open
        task = asyncio.create_task(self.link.command(True))
        await asyncio.sleep(0)
        self.assertEqual(len(self.peer.writes), 2)
        return task

    async def test_command_after_silent_disconnect(self):
        self.peer.status(4)
        await self.open
        self.peer.is_connected = False  # No disconnect callback.
        with self.assertRaises(ConnectionError):
            await self.link.command(True)
        self.assertTrue(self.link.closed.is_set())
        self.assertEqual(self.link.failure, self.ble.Failure.COMMAND_TRANSPORT)
        self.assertIsNone(self.changes[-1])
        self.assertEqual(len(self.peer.writes), 1)  # Login only.

    async def test_ack_not_cached_state(self):
        task = await self.start_command()
        self.peer.send(bytes([7, 82, 0]))
        await asyncio.sleep(0)
        self.assertFalse(task.done())
        with self.assertRaises(ConnectionError):
            await self.link.command(False)
        self.peer.status(0)
        self.assertFalse(task.done())
        self.peer.status(2)
        await task
        second = asyncio.create_task(self.link.command(False))
        await asyncio.sleep(0)
        self.peer.status(4)
        await asyncio.sleep(0)
        self.assertFalse(second.done())
        self.peer.send(bytes([7, 83, 0]))
        await second

    async def test_clutch_failure_after_ack(self):
        task = await self.start_command()
        self.peer.send(bytes([7, 82, 0]))
        self.peer.status(0x03)
        with self.assertRaisesRegex(ConnectionError, "unconfirmed.*clutch"):
            await task
        self.assertTrue(self.changes[-1].locked)
        self.assertTrue(self.changes[-1].clutch_failed)
        self.assertEqual(len(self.peer.writes), 2)

    async def test_critical_before_ack_survives_coalesced_clear(self):
        task = await self.start_command()
        self.peer.status(0x0A)
        self.peer.status(2)
        self.peer.send(bytes([7, 82, 0]))
        with self.assertRaisesRegex(ConnectionError, "motor fault"):
            await task
        self.assertEqual(len(self.peer.writes), 2)

    async def test_fault_without_ack_is_not_a_transport_timeout(self):
        task = await self.start_command()
        self.peer.status(0x0C)
        with self.assertRaisesRegex(ConnectionError, "motor fault"):
            await asyncio.wait_for(task, 0.2)
        self.assertTrue(self.link.closed.is_set())
        self.assertEqual(len(self.peer.writes), 2)

    async def test_independent_links_and_fresh_unlock(self):
        other = Peer(b"NEXT")
        changes = []
        link = self.ble.Link(Client(KEY), changes.append)
        self.addAsyncCleanup(link.close)
        with patch.object(self.ble, "establish_connection", other.connect):
            opening = asyncio.create_task(link.open(None, ADDRESS))
            await asyncio.wait_for(other.login.wait(), 1)
            other.status(0x0A)
            await opening
        first = await self.start_command()
        second = asyncio.create_task(link.command(False))
        await asyncio.sleep(0)
        self.peer.send(bytes([7, 82, 0]))
        self.peer.status(0x0A)
        other.send(bytes([7, 83, 0]))
        other.status(6)
        with self.assertRaisesRegex(self.ble.MechanicalError, "motor fault"):
            await first
        self.assertFalse(second.done())
        other.status(4)
        await asyncio.wait_for(second, 1)
        self.assertFalse(changes[-1].locked)
        self.assertTrue(self.changes[-1].locked)
        self.assertEqual(len(other.writes), 2)

    async def test_low_battery_not_a_fault(self):
        task = await self.start_command()
        self.peer.status(0x22)
        self.peer.send(bytes([7, 82, 0]))
        await task
        self.assertTrue(self.changes[-1].low_battery)

    async def test_disconnect_during_write(self):
        self.peer.status(4)
        await self.open
        started = asyncio.Event()

        async def stall(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()

        self.peer.write_gatt_char = stall
        task = asyncio.create_task(self.link.command(True))
        await asyncio.wait_for(started.wait(), 1)
        self.peer.drop()
        with self.assertRaises(ConnectionError):
            await asyncio.wait_for(task, 0.1)

    async def test_fragment_deadline(self):
        self.peer.status(2)
        await self.open
        with patch.object(self.ble, "FRAGMENT_TIMEOUT", 0.01):
            self.peer.notify(b"\x01x")
            await asyncio.wait_for(self.link.closed.wait(), 1)
        self.assertEqual(self.link.failure, "fragment_timeout")
        self.assertIsNone(self.changes[-1])

    async def test_rejected(self):
        task = await self.start_command()
        self.peer.status(2)
        self.peer.send(bytes([7, 82, 1]))
        self.assertEqual(self.link.failure, "command_rejected")
        with self.assertRaises(ConnectionError):
            await task
        self.assertIsNone(self.changes[-1])

    async def test_timeout(self):
        with patch.object(self.ble, "COMMAND_TIMEOUT", 0.025):
            task = await self.start_command()
            self.peer.send(bytes([7, 82, 0]))
            with self.assertRaises(TimeoutError):
                await task
        self.assertEqual(self.link.failure, "command_timeout")
        self.assertIsNone(self.changes[-1])
        self.assertEqual(len(self.peer.writes), 2)

    async def test_disconnect_pending(self):
        task = await self.start_command()
        self.peer.drop()
        with self.assertRaises(ConnectionError):
            await task
        self.assertIsNone(self.changes[-1])
