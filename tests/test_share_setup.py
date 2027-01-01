"""Real HA flows with synthetic advertisements, shares and peers."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import test_onboarding
import test_qr
from homeassistant.components import bluetooth
from homeassistant.helpers import config_validation as cv
from test_ble import ADDRESS, KEY, Peer
from test_ha import DOMAIN, to_field_list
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
        self.assertEqual(form["menu_options"], ["share", "manual"])
        share = await self.submit(next_step_id="share")
        self.assertFalse(share["data_schema"]({})["add_without_verifying"])
        self.assertEqual(list(share["data_schema"].schema)[-1], "add_without_verifying")
        self.assertNotIn("touch", share["data_schema"].schema)

    async def manual(self):
        self.flow.async_abort(self.fid)
        menu = await self.flow.async_init(DOMAIN, context={"source": "user"})
        self.fid = menu["flow_id"]
        form = await self.submit(next_step_id="manual")
        self.assertFalse(form["data_schema"]({})["add_without_verifying"])
        self.assertEqual(list(form["data_schema"].schema)[-1], "add_without_verifying")
        self.assertNotIn("qr_image", form["data_schema"].schema)

    async def submit(self, **data):
        return await self.flow.async_configure(self.fid, data)

    async def saved(self, result):
        self.assertEqual(result["type"], "create_entry", result.get("errors"))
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
        form = await self.submit()
        self.assertEqual(form["errors"], {"base": "ambiguous"})
        self.assertFalse(self.peers)
        self.scan.return_value = [ADV]
        await self.saved(await self.submit())

    async def test_timeout(self):
        await self.manual()
        with (
            patch.object(Peer, "status"),
            patch("custom_components.sesame_ble.ble.LOGIN_TIMEOUT", 0.05),
        ):
            form = await self.submit(address=ADDRESS, secret=KEY.hex(), read_only=True)
        self.assertEqual(form["step_id"], "manual")
        self.assertFalse(form["data_schema"]({})["add_without_verifying"])
        self.assertFalse(self.peers[0].is_connected)
        self.assertNotIn(KEY.hex(), str(form))
        await self.saved(await self.submit(address=ADDRESS))

    async def test_correct_unseen_manual_address(self):
        await self.manual()
        self.ad.return_value = self.route.return_value = None
        form = await self.submit(
            address="11:22:33:44:55:66", secret=KEY.hex(), read_only=True
        )
        self.assertEqual(form["errors"], {"base": "cannot_connect"})
        self.ad.return_value = self.route.return_value = ADV
        await self.saved(await self.submit(address=ADDRESS))

    async def test_explicit_key_after_address_edit(self):
        await self.manual()
        self.route.return_value = None
        await self.submit(address="11:22:33:44:55:66", secret=KEY.hex(), read_only=True)
        self.route.return_value = ADV
        await self.saved(await self.submit(address=ADDRESS, secret=KEY.hex()))

    async def test_malformed_address_preserves_upload_and_deadline(self):
        token = self.upload(test_qr.png(test_qr.URL))
        self.route.return_value = None
        await self.submit(qr_image=token, read_only=True)
        flow = self.flow._progress[self.fid]
        timer = flow._timer
        form = await self.submit(address="AA:BB", qr_image=token)
        self.assertEqual(form["errors"], {"address": "invalid_address"})
        self.assertIs(flow._timer, timer)
        self.assertFalse(timer.cancelled())
        self.route.return_value = ADV
        await self.saved(await self.submit(address=ADDRESS))

    async def test_malformed_address_on_first_upload(self):
        token = self.upload(test_qr.png(test_qr.URL))
        form = await self.submit(address="AA:BB", qr_image=token, read_only=True)
        self.assertEqual(form["errors"], {"address": "invalid_address"})
        with patch("custom_components.sesame_ble.config_flow.read_upload") as read:
            await self.saved(await self.submit(address=ADDRESS, qr_image=token))
            read.assert_not_called()

    async def test_correct_share_address(self):
        self.ad.return_value = None
        form = await self.submit(
            address="11:22:33:44:55:66", secret=URL, read_only=True
        )
        self.assertEqual(form["errors"], {"base": "missing_advertisement"})
        self.ad.return_value = ADV
        await self.saved(await self.submit(address=ADDRESS))

    async def test_clear_qr_address_after_typo(self):
        token = self.upload(test_qr.png(test_qr.URL))
        self.ad.return_value = None
        await self.submit(address="11:22:33:44:55:66", qr_image=token, read_only=True)
        self.ad.return_value = ADV
        with patch("custom_components.sesame_ble.config_flow.read_upload") as read:
            await self.saved(await self.submit(qr_image=token))
            read.assert_not_called()

    async def test_inline_upload(self):
        token = self.upload(test_qr.png(test_qr.URL))
        self.route.side_effect = TimeoutError
        with self.assertNoLogs("custom_components.sesame_ble", level="DEBUG"):
            form = await self.submit(qr_image=token, read_only=True)
        self.assertEqual(form["step_id"], "share")
        fields = to_field_list(
            form["data_schema"], custom_serializer=cv.custom_serializer
        )
        self.assertEqual(fields[-1]["name"], "add_without_verifying")
        for private in (token, KEY.hex(), test_qr.URL, test_qr.SK):
            self.assertNotIn(private, str((form, fields, self.flow.async_progress())))
        self.assertFalse(self.hass.config_entries.async_entries(DOMAIN))
        self.assertFalse(self.peers)
        self.route.side_effect = None
        with patch("custom_components.sesame_ble.config_flow.read_upload") as read:
            await self.saved(await self.submit(qr_image=token))
            read.assert_not_called()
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
        form = await self.submit()
        self.assertEqual(form.get("errors"), {"base": "missing_advertisement"})
        self.ad.return_value = NS(
            manufacturer_data={0x055A: bytes([7, 0, 1]) + UUID[::-1]}
        )
        form = await self.submit()
        self.assertEqual(form["errors"], {"base": "wrong_lock"})
        self.assertFalse(self.peers)
        self.flow.async_abort(self.fid)

    async def test_manual_requires_address(self):
        await self.manual()
        form = await self.submit(secret=KEY.hex())
        self.assertEqual(form["errors"], {"address": "invalid_address"})
        self.scan.assert_not_called()
        self.flow.async_abort(self.fid)

    async def test_expire(self):
        self.scan.return_value = []
        with patch("custom_components.sesame_ble.config_flow.RETRY_SECONDS", 0):
            await self.submit(secret=URL)
        await asyncio.sleep(0.01)
        self.assertEqual((await self.submit())["errors"], {"base": "expired"})
        self.assertFalse(self.peers)

    async def check_reopen(self, step):
        self.route.side_effect = TimeoutError
        retry = await self.submit(secret=URL)
        flow = self.flow._progress[self.fid]
        timer = flow._timer
        calls = self.route.call_count
        reopened = await self.flow.async_configure(self.fid)
        self.assertEqual(reopened.get("step_id"), step)
        self.assertEqual(reopened["errors"], retry["errors"])
        self.assertIs(flow._timer, timer)
        self.assertEqual(self.route.call_count, calls)
        flow._expire()
        expired = await self.flow.async_configure(self.fid)
        self.assertEqual(expired["step_id"], step)
        self.assertEqual(expired["errors"], {"base": "expired"})
        self.assertIsNone(flow._pending)
        self.assertEqual((await self.submit())["errors"], {"base": "choose_one"})
        self.flow.async_abort(self.fid)

    async def test_discovery_reopen(self):
        self.flow.async_abort(self.fid)
        form = await self.flow.async_init(
            DOMAIN, context={"source": "bluetooth"}, data=ADV
        )
        self.fid = form["flow_id"]
        self.assertNotIn("address", form["data_schema"].schema)
        await self.check_reopen("discovered")

    async def test_reauth_reopen(self):
        result = await self.submit(secret=URL, read_only=True)
        await self.saved(result)
        entry = result["result"]
        form = await self.flow.async_init(
            DOMAIN,
            context={"source": "reauth", "entry_id": entry.entry_id},
            data=entry.data,
        )
        self.fid = form["flow_id"]
        await self.check_reopen("reauth_confirm")

    async def edit_upload(self, **settings):
        token = self.upload(test_qr.png(test_qr.URL))
        self.route.side_effect = TimeoutError
        await self.submit(qr_image=token, **settings)
        flow = self.flow._progress[self.fid]
        timer = flow._timer
        form = await self.flow.async_configure(self.fid)
        self.assertIs(flow._timer, timer)
        self.assertIn("leave", str(form["description_placeholders"]).lower())
        for private in (token, KEY.hex(), test_qr.URL, test_qr.SK):
            self.assertNotIn(private, str(form))
        self.route.side_effect = None
        return flow

    async def test_edit_address(self):
        other = NS(**{**vars(ADV), "address": "11:22:33:44:55:66"})
        self.scan.return_value = [ADV, other]
        flow = await self.edit_upload(read_only=True)
        await self.saved(await self.submit(address=ADDRESS))
        self.assertIsNone(flow._pending)

    async def test_edit_read_only(self):
        await self.edit_upload()
        await self.saved(await self.submit(read_only=True))

    async def test_edit_replace(self):
        flow = await self.edit_upload()
        result = await self.submit(secret=KEY.hex())
        self.assertEqual(result["errors"], {"address": "invalid_address"})
        self.assertIsNone(flow._pending)
        self.flow.async_abort(self.fid)

    async def test_edit_expire(self):
        flow = await self.edit_upload()
        flow._expire()
        self.assertEqual((await self.submit())["errors"], {"base": "expired"})
        self.assertFalse(self.peers)
        self.flow.async_abort(self.fid)

    async def test_labels(self):
        path = Path("custom_components/sesame_ble/translations/en.json")
        steps = json.loads(path.read_text())["config"]["step"]
        for step in ("share", "discovered", "reauth_confirm", "reconfigure"):
            self.assertEqual(steps[step]["data"]["qr_image"], "Upload QR code")
            instructions = steps[step]["description"]
            for phrase in (
                "Owner",
                "Manager",
                "Encrypt QR code, scannable for 10 min",
                "like a key",
                "back on",
            ):
                self.assertIn(phrase, instructions)

    async def test_share_help(self):
        path = Path("custom_components/sesame_ble/translations/en.json")
        config = json.loads(path.read_text())["config"]
        why = (
            "[Why?](https://github.com/ssttevee/ha-sesame3/blob/main/"
            "README.md#why-turn-off-qr-encryption)"
        )
        self.assertIn("### Why turn off QR encryption?", Path("README.md").read_text())
        for step in ("manual", "share", "discovered", "reauth_confirm", "reconfigure"):
            self.assertIn(why, config["step"][step]["description"])
        for key, text in config["error"].items():
            if key == "short_share":
                self.assertIn("turn off “Encrypt QR code, scannable for 10 min”", text)
                self.assertIn("create a new share", text)
                self.assertIn("turn encryption back on", text)
                self.assertNotIn("above", text)
                continue
            self.assertNotIn("turn off", text.lower())
            self.assertNotIn("encryption is off", text.lower())

    async def test_short_replacement(self):
        for field in ("secret", "qr_image"):
            flow = await self.edit_upload()
            value = test_qr.SHORT
            if field == "qr_image":
                value = self.upload(test_qr.png(value, version=6))
            result = await self.submit(**{field: value}, add_without_verifying=True)
            self.assertEqual(result["errors"], {field: "short_share"})
            self.assertNotIn(value, str(result))
            self.assertIsNone(flow._pending)
            self.assertFalse(flow._eligible)
            self.assertEqual((await self.submit())["errors"], {"base": "choose_one"})
            self.assertFalse(self.peers)
            self.assertFalse(self.hass.config_entries.async_entries(DOMAIN))
        await self.saved(await self.submit(secret=URL, read_only=True))

    async def test_short_correction(self):
        result = await self.submit(secret=URL, read_only=True)
        await self.saved(result)
        entry = result["result"]
        before = dict(entry.data)
        peers = len(self.peers)
        for source in ("reauth", "reconfigure"):
            form = await self.flow.async_init(
                DOMAIN,
                context={"source": source, "entry_id": entry.entry_id},
                data=entry.data if source == "reauth" else None,
            )
            self.fid = form["flow_id"]
            for field, value in (
                ("secret", test_qr.SHORT),
                ("qr_image", self.upload(test_qr.screenshot("JPEG", text=test_qr.SHORT))),
            ):
                result = await self.submit(**{field: value})
                self.assertEqual(result["errors"], {field: "short_share"})
                self.assertEqual(result["step_id"], form["step_id"])
                self.assertEqual(entry.data, before)
                self.assertEqual(len(self.peers), peers)
            self.flow.async_abort(self.fid)

    async def test_short_shape(self):
        for query in (
            "t=sk&sk=", "t=sk", "sk=x", "t=sk&sk=x&", "t=sk&sk=x#frag",
            "t=sk&sk=x&n=", "t=sk&sk=x&l=", "t=sk&sk=x&l=2", "t=sk&sk=x&extra=y",
            "t=sk&sk=x&sk=y", "t=sk&sk=x&t=sk", "t=SK&sk=x", "t=sk&sk=%xx",
            "t=sk&sk=a b", "t=sk&sk=%20", "t=sk&sk=x;l=2", "t=sk&sk=x%00",
        ):
            with self.subTest(query=query):
                form = await self.submit(secret="ssm://UI?" + query)
                self.assertEqual(form["errors"], {"secret": "invalid_share"})
        with patch("custom_components.sesame_ble.credentials.b64decode") as decode:
            for query in ("sk=x&t=sk", "t=sk&sk=" + test_qr.SK):
                form = await self.submit(secret="ssm://UI?" + query)
                self.assertEqual(form["errors"], {"secret": "short_share"})
            decode.assert_not_called()
        self.flow.async_abort(self.fid)

    async def test_unrecognized_replacement(self):
        flow = await self.edit_upload()
        token = self.upload(test_qr.png("https://example.invalid/" + test_qr.SK))
        result = await self.submit(qr_image=token, add_without_verifying=True)
        self.assertEqual(result["errors"], {"qr_image": "invalid_image"})
        self.assertEqual(result["step_id"], "share")
        self.assertNotIn(token, str(result))
        self.assertIsNone(flow._pending)
        self.assertFalse(flow._eligible)
        self.assertEqual((await self.submit())["errors"], {"base": "choose_one"})
        self.flow.async_abort(self.fid)
