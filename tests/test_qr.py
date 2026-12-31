"""Synthetic shares only. Never use a real lock export as a fixture."""

from io import BytesIO
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch
from uuid import uuid4

import qrcode
import test_onboarding
from homeassistant.components import file_upload
from PIL import Image
from test_ble import ADDRESS, KEY, Peer
from test_ha import DOMAIN

# Fixed independent vector (printf binary | base64): model 07, secret 00..0f,
# public field deadbeef, index 0001, UUID f0..ff. Android Uri.Builder escaping.
SK = "BwABAgMEBQYHCAkKCwwNDg/erb7vAAHw8fLz9PX29/j5+vv8/f7/"
URL = "ssm://UI?t=sk&sk=BwABAgMEBQYHCAkKCwwNDg%2Ferb7vAAHw8fLz9PX29%2Fj5%2Bvv8%2Ff7%2F&l=0&n=Private%20Door"


def png(text, *, logo=False, **kwargs):
    code = qrcode.QRCode(box_size=5, **kwargs)
    code.add_data(text, optimize=0)
    image = code.make_image().convert("L")
    if logo:
        mid = image.width // 2
        image.paste(255, (mid - 24, mid - 24, mid + 24, mid + 24))
    output = BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


class Upload(IsolatedAsyncioTestCase):
    asyncSetUp = test_onboarding.Onboarding.asyncSetUp
    routes = test_onboarding.Onboarding.routes

    def upload(self, content):
        data = self.hass.data.setdefault(
            file_upload.DOMAIN,
            file_upload.FileUploadData(Path(self.hass.config.config_dir), {}),
        )
        token = uuid4().hex
        data.files[token] = "private.png"
        data.file_dir(token).mkdir()
        data.file_path(token).write_bytes(content)
        self.addCleanup(lambda: self.assertFalse(data.file_dir(token).exists()))
        self.addCleanup(lambda: self.assertNotIn(token, data.files))
        return token

    async def test_upload(self):
        self.routes()
        form = await self.flow.async_init(DOMAIN, context={"source": "user"})
        form = await self.flow.async_configure(form["flow_id"], {"next_step_id": "share"})
        self.assertIn("qr_image", form["data_schema"].schema)
        token = self.upload(
            png(URL, logo=True, error_correction=qrcode.constants.ERROR_CORRECT_H)
        )
        with self.assertLogs(level="DEBUG") as logs:
            result = await self.flow.async_configure(
                form["flow_id"],
                {"address": ADDRESS, "qr_image": token, "read_only": True},
            )
            self.assertEqual(result["type"], "create_entry", result.get("errors"))
            entry = result["result"]
            self.addAsyncCleanup(self.hass.config_entries.async_unload, entry.entry_id)
            await self.hass.async_block_till_done()
        self.assertEqual(
            dict(entry.data), {"address": ADDRESS, "model": 7, "secret": KEY.hex()}
        )
        self.assertTrue(entry.options["read_only"])
        for private in (URL, SK, "Private", token, "private.png", KEY.hex()):
            self.assertNotIn(private, str(logs.output))

    async def test_failures(self):
        self.routes()
        form = await self.flow.async_init(DOMAIN, context={"source": "user"})

        form = await self.flow.async_configure(form["flow_id"], {"next_step_id": "share"})
        self.assertNotIn("touch", form["data_schema"].schema)

        def image(size):
            output = BytesIO()
            Image.new("1", size).save(output, "PNG")
            return output.getvalue()

        for content, error in [
            (b"junk", "invalid_image"),
            (b"x" * (2 * 1024 * 1024 + 1), "invalid_image"),
            (image((2049, 100)), "invalid_image"),
            (image((200, 200)), "invalid_image"),
            (png("https://example.invalid/" + SK), "invalid_image"),
            (png(test_onboarding.UUID.hex(), version=6), "invalid_image"),
            (png(KEY.hex(), version=6), "invalid_image"),
            (png(SK, version=6), "invalid_image"),
            (png(URL)[:-1], "invalid_image"),
            (png(URL + "&sk=" + SK), "invalid_share"),
            (png(URL.replace("l=0", "l=2")), "invalid_share"),
            (png(URL.replace("BwAB", "BQAB")), "wrong_lock"),
            (png(URL.replace("f7%2F", "f7A")), "wrong_lock"),
        ]:
            token = self.upload(content)
            form = await self.flow.async_configure(
                form["flow_id"], {"address": ADDRESS, "qr_image": token}
            )
            self.assertEqual(form["errors"], {"qr_image": error})
            for private in (token, SK, "Private", KEY.hex()):
                self.assertNotIn(private, str(form))
        self.ad.return_value = None
        for inputs, error in [
            ({}, "choose_one"),
            ({"qr_image": self.upload(png(URL))}, "missing_advertisement"),
            ({}, "missing_advertisement"),  # Edit reuses the consumed upload's key.
            ({"secret": KEY.hex(), "qr_image": self.upload(png(URL))}, "choose_one"),
            ({"qr_image": uuid4().hex}, "invalid_image"),
            ({"address": "bad", "qr_image": self.upload(png(URL))}, "invalid_address"),
        ]:
            form = await self.flow.async_configure(
                form["flow_id"], {"address": ADDRESS, **inputs}
            )
            self.assertIn(error, form["errors"].values())
            if error == "missing_advertisement":
                form = await self.flow.async_configure(
                    form["flow_id"], {"action": "edit"}
                )
        self.assertFalse(self.peers)
        self.flow.async_abort(form["flow_id"])

    async def test_ios_literal_plus(self):
        entry = await test_onboarding.Onboarding.create(
            self, secret="ssm://UI?t=sk&sk=" + SK + "&l=1&n=Door"
        )
        self.assertEqual(entry.data["secret"], KEY.hex())

    async def test_ble_failure(self):
        self.routes()
        form = await self.flow.async_init(
            DOMAIN, context={"source": "bluetooth"}, data=test_onboarding.ADV
        )

        async def bad_login(peer, *args, **kwargs):
            peer.send(bytes([7, 2, 0, 1, 2, 3, 4]))

        # Change only the key (first secret byte 00 -> 01), not the identity.
        token = self.upload(png(URL.replace("BwAB", "BwEB")))
        # Do not append the automatic authenticated status from routes().
        with (
            patch.object(Peer, "write_gatt_char", bad_login),
            patch.object(Peer, "status"),
        ):
            result = await self.flow.async_configure(
                form["flow_id"], {"qr_image": token}
            )
        self.assertEqual(result["errors"], {"base": "invalid_auth"})
        self.assertFalse(self.peers[0].is_connected)
        self.assertFalse(self.hass.config_entries.async_entries(DOMAIN))
        self.flow.async_abort(form["flow_id"])

    async def test_layouts(self):
        from custom_components.sesame_ble.qr import _decode, _pixels

        def check():
            for version in range(5, 13):
                for level in range(4):
                    with self.subTest(version=version, level=level):
                        image = png(
                            "ssm://UI?t=sk",
                            version=version,
                            error_correction=level,
                            mask_pattern=version % 8,
                        )
                        self.assertEqual(_decode(_pixels(image)), "ssm://UI?t=sk")

        await self.hass.async_add_executor_job(check)
