"""Real HA flows with synthetic advertisements, shares and peers."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import probatio
import test_onboarding
import test_qr
from homeassistant.components import bluetooth
from homeassistant.helpers import config_validation as cv
from test_ble import ADDRESS, KEY, Peer
from test_ha import DOMAIN
from test_onboarding import ADV, QR, URL, UUID


class ShareSetup(IsolatedAsyncioTestCase):
    routes = test_onboarding.Onboarding.routes
    upload = test_qr.Upload.upload

    async def asyncSetUp(self):
        await test_onboarding.Onboarding.asyncSetUp(self)
        self.routes()
        self.scan = self.enterContext(
            patch.object(bluetooth, "async_discovered_service_info", return_value=[ADV])
        )
        form = await self.flow.async_init(DOMAIN, context={"source": "user"})
        self.fid = form["flow_id"]

    async def submit(self, **data):
        return await self.flow.async_configure(self.fid, data)

    async def saved(self, result):
        entry = result["result"]
        self.addAsyncCleanup(self.hass.config_entries.async_unload, entry.entry_id)
        await self.hass.async_block_till_done()
        self.assertEqual(entry.unique_id, ADDRESS)
        self.assertTrue(entry.options["read_only"])
        self.assertEqual(
            dict(entry.data), {"address": ADDRESS, "secret": KEY.hex(), "model": 7}
        )

    async def test_match(self):
        other = NS(address="11:22:33:44:55:66", connectable=True, rssi=-1)
        other.manufacturer_data = {0x055A: bytes([7, 0, 1]) + UUID[::-1]}
        self.scan.return_value = [other, ADV, NS(**vars(ADV), source="proxy")]
        await self.saved(await self.submit(secret=URL, read_only=True))
        self.scan.assert_called_with(self.hass, connectable=True)
        duplicate = await self.flow.async_init(
            DOMAIN, context={"source": "user"}, data={"secret": QR}
        )
        self.assertEqual(duplicate["reason"], "already_configured")
        self.assertEqual(len(self.peers), 2)

    async def test_resolution_retry(self):
        other = NS(
            address="11:22:33:44:55:66",
            connectable=False,
            manufacturer_data=ADV.manufacturer_data,
        )
        self.scan.return_value = [
            other,
            NS(**{**vars(ADV), "manufacturer_data": {0x055A: bytes([7, 0, 0]) + UUID}}),
        ]
        form = await self.submit(secret=QR, read_only=True)
        self.assertEqual(form["errors"], {"base": "missing_advertisement"})
        other.connectable = True
        self.scan.return_value = [ADV, other]
        form = await self.submit(action="retry")
        self.assertEqual(form["errors"], {"base": "ambiguous"})
        self.assertFalse(self.peers)
        self.scan.return_value = [ADV]
        await self.saved(await self.submit(action="retry"))

    async def test_timeout(self):
        with (
            patch.object(Peer, "status"),
            patch("custom_components.sesame_ble.ble.LOGIN_TIMEOUT", 0.05),
        ):
            form = await self.submit(address=ADDRESS, secret=KEY.hex(), read_only=True)
        self.assertEqual(form["step_id"], "retry")
        self.assertFalse(self.peers[0].is_connected)
        self.assertNotIn(KEY.hex(), str(form))
        await self.saved(await self.submit(action="retry"))

    async def test_pause_upload(self):
        token = self.upload(test_qr.png(test_qr.URL))
        self.route.side_effect = TimeoutError
        with self.assertNoLogs("custom_components.sesame_ble", level="DEBUG"):
            form = await self.submit(qr_image=token, read_only=True)
        self.assertEqual(form["step_id"], "retry")
        fields = probatio.to_field_list(
            form["data_schema"], custom_serializer=cv.custom_serializer
        )
        self.assertIn("Retry", str(fields))
        self.assertIn("Edit", str(fields))
        for private in (token, KEY.hex(), test_qr.URL, test_qr.SK):
            self.assertNotIn(private, str((form, fields, self.flow.async_progress())))
        form = await self.submit(action="later")
        self.assertEqual(form["step_id"], "paused")
        self.assertFalse(self.hass.config_entries.async_entries(DOMAIN))
        self.assertFalse(self.peers)
        self.route.side_effect = None
        await self.saved(await self.submit())
        self.assertGreaterEqual(self.scan.call_count, 2)

    async def test_cancel(self):
        self.scan.return_value = []
        await self.submit(secret=URL)
        flow = self.flow._progress[self.fid]
        self.assertIsNotNone(flow._pending)
        self.flow.async_abort(self.fid)
        self.assertIsNone(flow._pending)

    async def test_retry_rechecks_discovery(self):
        self.flow.async_abort(self.fid)
        form = await self.flow.async_init(
            DOMAIN, context={"source": "bluetooth"}, data=ADV
        )
        self.fid = form["flow_id"]
        self.route.return_value = None
        await self.submit(secret=URL)
        self.ad.return_value = None
        self.route.return_value = ADV
        form = await self.submit(action="retry")
        self.assertEqual(form.get("errors"), {"base": "missing_advertisement"})
        self.ad.return_value = NS(
            manufacturer_data={0x055A: bytes([7, 0, 1]) + UUID[::-1]}
        )
        form = await self.submit(action="retry")
        self.assertEqual(form["errors"], {"base": "wrong_lock"})
        self.assertFalse(self.peers)
        self.flow.async_abort(self.fid)

    async def test_manual_requires_address(self):
        form = await self.submit(secret=KEY.hex())
        self.assertEqual(form["errors"], {"address": "invalid_address"})
        self.scan.assert_not_called()
        self.flow.async_abort(self.fid)

    async def test_expire(self):
        self.scan.return_value = []
        with patch("custom_components.sesame_ble.config_flow.RETRY_SECONDS", 0):
            await self.submit(secret=URL)
        await asyncio.sleep(0.01)
        self.assertEqual((await self.submit(action="retry"))["reason"], "expired")
        self.assertFalse(self.peers)

    async def test_labels(self):
        path = Path("custom_components/sesame_ble/translations/en.json")
        steps = json.loads(path.read_text())["config"]["step"]
        for step in ("user", "reauth_confirm", "reconfigure"):
            self.assertEqual(steps[step]["data"]["qr_image"], "Upload QR code")
