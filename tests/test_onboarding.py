"""Exercise HA entry management against synthetic, single-slot BLE peers."""

import asyncio
from base64 import b64encode
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch
from urllib.parse import quote

import test_ha
from homeassistant.components import bluetooth
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from test_ble import ADDRESS, KEY, Peer
from test_ha import DOMAIN

UUID = bytes(range(240, 256))
QR = b64encode(bytes([7]) + KEY + bytes(6) + UUID).decode()
URL = "ssm://UI?t=sk&sk=" + quote(QR, safe="") + "&l=1&n=private-name"
ADV = NS(
    address=ADDRESS,
    connectable=True,
    manufacturer_data={0x055A: bytes([7, 0, 1]) + UUID},
)


class Onboarding(IsolatedAsyncioTestCase):
    asyncSetUp = test_ha.Runtime.asyncSetUp

    def routes(self):
        from custom_components.sesame_ble import ble

        self.peers = []
        self.enterContext(
            patch.object(bluetooth, "async_discovered_service_info", return_value=[ADV])
        )
        self.ad = self.enterContext(
            patch.object(bluetooth, "async_last_service_info", return_value=ADV)
        )
        self.route = self.enterContext(
            patch.object(bluetooth, "async_ble_device_from_address")
        )

        async def connect(*args, **kwargs):
            assert not any(p.is_connected for p in self.peers)
            peer = Peer(len(self.peers).to_bytes(4))
            self.peers.append(peer)
            write = peer.write_gatt_char

            async def login(*args, **kwargs):
                await write(*args, **kwargs)
                peer.status(2)

            peer.write_gatt_char = login
            return await peer.connect(*args, **kwargs)

        self.enterContext(patch.object(ble, "establish_connection", connect))

    async def create(self, **values):
        self.routes()
        result = await self.flow.async_init(
            DOMAIN,
            context={"source": "user"},
            data={"address": ADDRESS, "secret": KEY.hex(), **values},
        )
        self.assertEqual(result["type"], "create_entry", result.get("errors"))
        entry = result["result"]
        self.addAsyncCleanup(self.hass.config_entries.async_unload, entry.entry_id)
        await self.hass.async_block_till_done()
        self.lock = er.async_get(self.hass).async_get_entity_id("lock", DOMAIN, ADDRESS)
        self.assertEqual(self.hass.states.get(self.lock).state, "locked")
        return entry

    async def test_share_url(self):
        with self.assertLogs(level="DEBUG") as captured:
            entry = await self.create(secret=URL)
        for private in (URL, QR, KEY.hex(), "private-name"):
            self.assertNotIn(private, str(captured.output))
        self.assertEqual(
            dict(entry.data), {"address": ADDRESS, "secret": KEY.hex(), "model": 7}
        )
        device = dr.async_get(self.hass).async_get(
            er.async_get(self.hass).async_get(self.lock).device_id
        )
        self.assertEqual(device.model, "Sesame 5 Pro")
        self.assertNotIn("private-name", entry.title)
        duplicate = await self.flow.async_init(
            DOMAIN, context={"source": "bluetooth"}, data=ADV
        )
        self.assertEqual(duplicate["reason"], "already_configured")
        self.assertEqual(len(self.peers), 2)

    async def test_discovery_screening(self):
        self.routes()
        for data, reason in (
            (bytes([7, 1, 0]) + UUID, "registration"),
            (bytes([7, 0, 2]) + UUID, "registration"),
            (bytes([7, 0, 1]) + UUID[:-1], "not_supported"),
            (bytes([8, 0, 1]) + UUID, "not_supported"),
        ):
            info = NS(
                address=ADDRESS, connectable=True, manufacturer_data={0x055A: data}
            )
            result = await self.flow.async_init(
                DOMAIN, context={"source": "bluetooth"}, data=info
            )
            if reason == "registration":
                self.assertEqual(result["step_id"], reason)
                self.flow.async_abort(result["flow_id"])
            else:
                self.assertEqual(result.get("reason"), reason)
        self.assertFalse(self.peers)

    async def test_recheck_identity_before_login(self):
        self.routes()
        form = await self.flow.async_init(
            DOMAIN, context={"source": "bluetooth"}, data=ADV
        )
        for data, error in (
            (bytes([7, 0, 0]) + UUID, "needs_setup"),
            (bytes([7, 0, 1]) + UUID[::-1], "wrong_lock"),
            (bytes([5, 0, 1]) + UUID, "wrong_lock"),
            (b"", "unsupported_model"),
        ):
            self.ad.return_value = NS(manufacturer_data={0x055A: data})
            result = await self.flow.async_configure(
                form["flow_id"], {"secret": KEY.hex()}
            )
            self.assertEqual(result.get("errors"), {"base": error})
        self.assertFalse(self.peers)
        self.flow.async_abort(form["flow_id"])

    async def test_discovered_qr(self):
        self.routes()
        form = await self.flow.async_init(
            DOMAIN, context={"source": "bluetooth"}, data=ADV
        )
        for value in [
            URL.replace("l=1", "l=2"),
            URL + "&sk=" + QR,
            "https://example.invalid/?sk=" + QR,
            QR[:-1],
            "b" * 5000,
            b64encode(bytes(39)).decode(),
            b64encode(bytes([7]) + KEY + bytes(22)).decode(),
        ]:
            result = await self.flow.async_configure(form["flow_id"], {"secret": value})
            self.assertIn("secret", result["errors"])
            for private in (value, "private-name", QR, KEY.hex()):
                self.assertNotIn(private, str(result))
        self.assertFalse(self.peers)
        self.ad.return_value = NS(manufacturer_data={})
        result = await self.flow.async_configure(form["flow_id"], {"secret": QR})
        entry = result["result"]
        await self.hass.async_block_till_done()
        self.assertEqual(entry.unique_id, ADDRESS)
        self.assertEqual(entry.data["secret"], KEY.hex())
        await self.hass.config_entries.async_unload(entry.entry_id)

    async def test_manual_retry_keeps_monitor_policy(self):
        await self.check_manual_retry(None)

    async def test_manual_without_manufacturer_data(self):
        await self.check_manual_retry(NS(manufacturer_data={}))

    async def check_manual_retry(self, info):
        self.routes()
        self.ad.return_value = info
        form = await self.flow.async_init(DOMAIN, context={"source": "user"})
        form = await self.flow.async_configure(form["flow_id"], {"next_step_id": "share"})
        form = await self.flow.async_configure(
            form["flow_id"], {"address": ADDRESS, "secret": URL, "read_only": True}
        )
        self.assertEqual(form["errors"], {"base": "missing_advertisement"})
        self.assertEqual(form["step_id"], "share")
        self.assertNotIn(URL, str(form))
        self.assertFalse(self.peers)
        submission = {"address": ADDRESS, "secret": KEY.hex()}
        self.assertTrue(form["data_schema"](submission)["read_only"])
        result = await self.flow.async_configure(form["flow_id"], submission)
        await self.hass.async_block_till_done()
        entry = result["result"]
        self.assertTrue(entry.options["read_only"])
        await self.hass.config_entries.async_unload(entry.entry_id)

    async def test_command_not_interrupted(self):
        entry = await self.create()
        form = await self.flow.async_init(
            DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
        )
        peer = self.peers[-1]
        task = asyncio.create_task(entry.runtime_data.command(True))
        await asyncio.sleep(0)
        result = await self.flow.async_configure(form["flow_id"], {"secret": URL})
        self.assertEqual(result["errors"], {"base": "busy"})
        self.assertTrue(peer.is_connected)
        peer.send(bytes([7, 82, 0]))
        await asyncio.wait_for(task, 1)
        self.flow.async_abort(form["flow_id"])

    async def test_protocol_failure_is_not_a_credential_error(self):
        self.routes()

        async def malformed(peer, char, callback):
            callback(char, bytearray(b"bad"))

        with patch.object(Peer, "start_notify", malformed):
            form = await self.flow.async_init(
                DOMAIN,
                context={"source": "user"},
                data={"address": ADDRESS, "secret": URL},
            )
        self.assertEqual(form["errors"], {"base": "protocol"})
        self.assertFalse(self.peers[0].is_connected)
        self.flow.async_abort(form["flow_id"])

    def identity(self, entry):
        return (
            entry.entry_id,
            entry.unique_id,
            entry.title,
            dict(entry.options),
            {
                (e.entity_id, e.unique_id, e.device_id, e.id)
                for e in er.async_entries_for_config_entry(
                    er.async_get(self.hass), entry.entry_id
                )
            },
        )

    async def test_reconfigure(self):
        entry = await self.create(read_only=True)
        original = self.identity(entry)
        form = await self.flow.async_init(
            DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
        )
        self.assertNotIn("address", form["data_schema"].schema)
        self.assertNotIn(KEY.hex(), str(form))
        self.route.side_effect = EOFError("private-backend")
        result = await self.flow.async_configure(form["flow_id"], {"secret": "ab" * 16})
        self.assertEqual(result["errors"], {"base": "cannot_connect"})
        self.assertNotIn("private-backend", str(result))
        self.assertEqual(entry.data["secret"], KEY.hex())
        self.assertEqual(original, self.identity(entry))
        self.route.side_effect = None
        self.assertNotIn("add_without_verifying", result["data_schema"].schema)
        result = await self.flow.async_configure(form["flow_id"], {"secret": URL})
        self.assertEqual(result["reason"], "reconfigure_successful")
        await self.hass.async_block_till_done()
        self.assertEqual(original, self.identity(entry))
        self.assertEqual(self.hass.states.get(self.lock).state, "locked")

    async def test_reauth(self):
        await self.check_reauth(bytes([7, 2, 0, 1, 2, 3, 4]))

    async def test_reauth_short_rejection(self):
        await self.check_reauth(bytes([7, 2, 5]))

    async def check_reauth(self, reply):
        entry = await self.create(read_only=True)
        original = self.identity(entry)
        self.hass.config_entries.async_update_entry(
            entry, data={**entry.data, "secret": "ab" * 16}
        )

        async def bad_login(peer, *args, **kwargs):
            peer.send(reply)

        with (
            patch.object(Peer, "write_gatt_char", bad_login),
            patch("custom_components.sesame_ble.RETRY", 0.01),
        ):
            await self.hass.config_entries.async_reload(entry.entry_id)
            async with asyncio.timeout(2):
                while not self.flow.async_progress_by_handler(DOMAIN):
                    await asyncio.sleep(0.01)
            await self.hass.async_block_till_done()
            flows = self.flow.async_progress_by_handler(DOMAIN)
            self.assertEqual(len(flows), 1)
            self.assertEqual(flows[0]["context"]["source"], "reauth")
            self.assertNotIn("ab" * 16, str(flows))
            issue_id = f"config_entry_reauth_{DOMAIN}_{entry.entry_id}"
            registry = ir.async_get(self.hass)
            self.assertIsNotNone(registry.async_get_issue("homeassistant", issue_id))
            fid = flows[0]["flow_id"]
            result = await self.flow.async_configure(fid, {"secret": "cd" * 16})
            self.assertEqual(result["errors"], {"base": "invalid_auth"})
            self.assertNotIn("cd" * 16, str(result))
            self.assertEqual(entry.data["secret"], "ab" * 16)
        self.ad.return_value = NS(manufacturer_data={})
        result = await self.flow.async_configure(fid, {"secret": KEY.hex()})
        self.assertEqual(result["reason"], "reauth_successful")
        await self.hass.async_block_till_done()
        self.assertIsNone(registry.async_get_issue("homeassistant", issue_id))
        self.assertEqual(entry.data["secret"], KEY.hex())
        self.assertEqual(original, self.identity(entry))
        self.assertEqual(self.hass.states.get(self.lock).state, "locked")

    async def test_route_repair(self):
        entry = await self.create()
        self.route.return_value = None
        registry = ir.async_get(self.hass)
        issue_id = "connection_" + entry.entry_id
        with patch("custom_components.sesame_ble.RETRY", 0.01):
            await self.hass.config_entries.async_reload(entry.entry_id)
            async with asyncio.timeout(2):
                while not registry.async_get_issue(DOMAIN, issue_id):
                    await asyncio.sleep(0.01)
            self.assertFalse(self.flow.async_progress_by_handler(DOMAIN))
            self.assertIsNotNone(registry.async_get_issue(DOMAIN, issue_id))
            self.route.return_value = ADV
            async with asyncio.timeout(2):
                while registry.async_get_issue(DOMAIN, issue_id):
                    await asyncio.sleep(0.01)
            self.assertIsNone(registry.async_get_issue(DOMAIN, issue_id))
            self.assertEqual(self.hass.states.get(self.lock).state, "locked")

    async def test_monitor_only(self):
        entry = await self.create(read_only=True)
        peer = self.peers[-1]
        for service in ("lock", "unlock"):
            with self.assertRaisesRegex(HomeAssistantError, "read-only"):
                await asyncio.wait_for(
                    self.hass.services.async_call(
                        "lock", service, {"entity_id": self.lock}, blocking=True
                    ),
                    1,
                )
        self.assertEqual(len(peer.writes), 1)
        peer.status(4)
        self.assertEqual(self.hass.states.get(self.lock).state, "unlocked")
        options = self.hass.config_entries.options
        form = await options.async_init(entry.entry_id)
        form = await options.async_configure(form["flow_id"], {"next_step_id": "access"})
        self.assertTrue(form["data_schema"]({})["read_only"])
        await options.async_configure(form["flow_id"], {"read_only": False})
        self.assertFalse(entry.options["read_only"])
        action = asyncio.create_task(entry.runtime_data.command(True))
        await asyncio.sleep(0)
        self.assertEqual(len(peer.writes), 2)
        peer.send(bytes([7, 82, 0]))
        peer.status(2)
        await asyncio.wait_for(action, 1)
