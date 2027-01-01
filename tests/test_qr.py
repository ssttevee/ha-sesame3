"""Synthetic shares only. Never use a real lock export as a fixture."""

import logging
from io import BytesIO
from pathlib import Path
from struct import pack
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch
from uuid import uuid4

import qrcode
import test_onboarding
from homeassistant.components import file_upload
from PIL import Image, ImageDraw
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


SHORT = "ssm://UI?t=sk&sk=Opaque%2Bsynthetic/token=="


def screenshot(fmt="PNG", size=(864, 1939), *, second=False, text=URL, **kwargs):
    screen = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(screen)
    draw.text((80, 160), "Share key", fill="black", font_size=45)
    draw.text(
        (90, size[1] - 300), "Manager    Encrypt QR code", fill="black", font_size=28
    )
    draw.rounded_rectangle((90, size[1] - 200, 180, size[1] - 150), 20, "gray")
    options = (
        {"error_correction": qrcode.constants.ERROR_CORRECT_H}
        if text == URL
        else {"version": 3, "error_correction": qrcode.constants.ERROR_CORRECT_L}
    )
    code = Image.open(BytesIO(png(text, border=0, **options)))
    side = 662 if size[0] == 864 else size[0] * 2 // 3
    code = code.resize((side, side), Image.Resampling.BICUBIC)
    mid, r = side // 2, side // 11
    icon = ImageDraw.Draw(code)
    icon.ellipse((mid - r, mid - r, mid + r, mid + r), 255, 0, width=6)
    icon.text((mid - 20, mid - 20), "S", fill=0, font_size=38)
    screen.paste(code, (100, 373 if size[0] == 864 else 560))
    if second:
        screen.paste(Image.open(BytesIO(png("other"))), (300, 1200))
    output = BytesIO()
    screen.save(output, fmt, **kwargs)
    return output.getvalue()


class Upload(IsolatedAsyncioTestCase):
    async def test_small_codes(self):
        from custom_components.sesame_ble.qr import _decode, _pixels

        def check():
            for fmt in ("JPEG", "PNG"):
                with self.subTest(fmt=fmt):
                    square = _pixels(screenshot(fmt, text=SHORT))
                    self.assertEqual(square.size, (662, 662))
                    self.assertEqual(_decode(square), SHORT)
                    square.putpixel((650, 650), 1 - square.getpixel((650, 650)))
                    with self.assertRaises(ValueError):
                        _decode(square)
            for version in (3, 4):
                with self.subTest(version=version):
                    raw = png(
                        SHORT,
                        version=version,
                        border=0,
                        error_correction=qrcode.constants.ERROR_CORRECT_L,
                    )
                    square = _pixels(raw)
                    self.assertEqual(square.width, 5 * (17 + 4 * version))
                    self.assertEqual(_decode(square), SHORT)
                    mid = square.width // 2
                    box = (mid - 14, mid - 14, mid + 14, mid + 14)
                    ImageDraw.Draw(square).ellipse(box, 0)
                    self.assertEqual(_decode(square), SHORT)
            with self.assertRaises(ValueError):
                _pixels(screenshot(text=SHORT, second=True))

        await self.hass.async_add_executor_job(check)

    async def test_screenshots(self):
        from custom_components.sesame_ble.qr import _decode, _pixels

        def check():
            crop = Image.open(BytesIO(png(URL, border=0)))
            jpeg_crop = BytesIO()
            crop.resize((243, 243), Image.Resampling.BICUBIC).save(jpeg_crop, "JPEG")
            for raw in (
                jpeg_crop.getvalue(),
                png(URL, logo=True, error_correction=qrcode.constants.ERROR_CORRECT_H),
                screenshot(),
                screenshot("JPEG"),
                screenshot("JPEG", (1440, 3200), progressive=True),
                screenshot(size=(1440, 3200)),
            ):
                self.assertEqual(_decode(_pixels(raw)), URL)
            jpeg = screenshot("JPEG")
            for bad in (
                jpeg[:-2],
                jpeg + jpeg,
                screenshot(second=True),
                screenshot("BMP"),
            ):
                with self.assertRaises(ValueError):
                    _decode(_pixels(bad))

        await self.hass.async_add_executor_job(check)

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

    async def test_short_discovery(self):
        self.routes()
        form = await self.flow.async_init(
            DOMAIN, context={"source": "bluetooth"}, data=test_onboarding.ADV
        )
        token = self.upload(screenshot(text=SHORT))
        with self.assertLogs(level="DEBUG") as logs:
            logging.getLogger(__name__).debug("Begin short share test")
            for field, value in (("qr_image", token), ("secret", SHORT)):
                form = await self.flow.async_configure(form["flow_id"], {field: value})
                self.assertEqual(form["errors"], {field: "short_share"})
                self.assertNotIn("Opaque", str(form))
        for private in ("Opaque", token, "private.png"):
            self.assertNotIn(private, str(logs.output))
        self.assertFalse(self.peers)
        self.flow.async_abort(form["flow_id"])

    async def test_samsung_trailer(self):
        self.routes()
        self.ad.return_value = None
        name = b"Samsung_Capture_Info"
        marker = "PrivateTrailerMarker"
        record = pack("<HHI", 0, 0xC51, len(name)) + name + marker.encode()
        index = b"SEFH" + pack("<IIHHII", 107, 1, 0, 0xC51, len(record), len(record))
        trailer = record + index + pack("<I", len(index)) + b"SEFT"
        for fmt in ("PNG", "JPEG"):
            raw = await self.hass.async_add_executor_job(screenshot, fmt)
            form = await self.flow.async_init(DOMAIN, context={"source": "user"})
            flow_id = form["flow_id"]
            await self.flow.async_configure(flow_id, {"next_step_id": "share"})
            with (
                self.assertLogs(level="DEBUG") as logs,
                patch.object(Image, "open", wraps=Image.open) as opened,
            ):
                # assertLogs requires a record even when the decoder is silent.
                logging.getLogger(__name__).debug("Begin upload")
                for content, error in (
                    (raw[:-2] + trailer, "invalid_image"),
                    (raw + trailer[:-1], "invalid_image"),
                    (raw + bytes(5 * 1024 * 1024) + trailer, "invalid_image"),
                    (raw + trailer, "missing_advertisement"),
                ):
                    token = self.upload(content)
                    form = await self.flow.async_configure(
                        flow_id, {"address": ADDRESS, "qr_image": token}
                    )
                    self.assertIn(error, form["errors"].values())
                    self.assertNotIn(marker, str(form))
            self.assertNotIn(marker, str(logs.output))
            opened.assert_called_once()
            self.assertNotIn(marker.encode(), opened.call_args.args[0].getvalue())
            self.flow.async_abort(flow_id)

    async def test_upload(self):
        self.routes()
        form = await self.flow.async_init(DOMAIN, context={"source": "user"})
        form = await self.flow.async_configure(
            form["flow_id"], {"next_step_id": "share"}
        )
        self.assertIn("qr_image", form["data_schema"].schema)
        self.assertEqual(
            form["data_schema"].schema["qr_image"].config["accept"],
            "image/png,image/jpeg",
        )
        jpeg = await self.hass.async_add_executor_job(screenshot, "JPEG")
        token = self.upload(jpeg[:2] + b"\xff\xfe\x00\x09Private" + jpeg[2:])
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

        form = await self.flow.async_configure(
            form["flow_id"], {"next_step_id": "share"}
        )
        self.assertNotIn("touch", form["data_schema"].schema)

        def image(size):
            output = BytesIO()
            Image.new("1", size).save(output, "PNG")
            return output.getvalue()

        for content, error in [
            (b"junk", "invalid_image"),
            (b"x" * (5 * 1024 * 1024 + 1), "invalid_image"),
            (image((4097, 100)), "invalid_image"),
            (image((3000, 2001)), "invalid_image"),
            (png("ssm://UI?t=sk&sk=unsupported&l=1", version=6), "invalid_share"),
            (image((200, 200)), "invalid_image"),
            (png("ssm://UI?t=sk&sk=x&l=2", version=3), "invalid_share"),
            (png("ssm://UI?t=sk&sk=x&n=name", version=3), "invalid_share"),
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
            for version in range(3, 13):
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
