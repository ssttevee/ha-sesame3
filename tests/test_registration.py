"""Real Core enrollment preflight, synthetic advertisements only."""

from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import test_ha
from homeassistant.components import bluetooth
from test_ble import ADDRESS, KEY
from test_ha import DOMAIN


def advert(model=5, flags=0, uuid=bytes(range(16))):
    return SimpleNamespace(
        address=ADDRESS,
        connectable=True,
        manufacturer_data={0x055A: bytes([model, 0, flags]) + uuid},
    )


class Registration(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await test_ha.Runtime.asyncSetUp(self)
        self.info = self.enterContext(
            patch.object(bluetooth, "async_last_service_info", return_value=advert())
        )
        self.route = self.enterContext(
            patch.object(bluetooth, "async_ble_device_from_address")
        )

    async def asyncTearDown(self):
        self.route.assert_not_called()
        self.assertFalse(self.hass.config_entries.async_entries(DOMAIN))

    async def discover(self, info):
        return await self.flow.async_init(
            DOMAIN, context={"source": "bluetooth"}, data=info
        )

    async def test_review_only(self):
        for model in (5, 7, 16):
            self.info.return_value = advert(model, flags=2)
            form = await self.discover(self.info.return_value)
            self.assertEqual(form["step_id"], "registration")
            self.assertNotIn("secret", str(form["data_schema"]))
            flow_id = form["flow_id"]
            again = await self.flow.async_configure(flow_id, {"possession": False})
            self.assertEqual(again["errors"], {"possession": "confirm_possession"})
            result = await self.flow.async_configure(flow_id, {"possession": True})
            self.assertEqual(result["reason"], "registration_unavailable")

    async def test_cancel_and_changed_identity(self):
        form = await self.discover(advert())
        self.flow.async_abort(form["flow_id"])
        for latest in (
            None,
            advert(7),
            advert(flags=1),
            advert(uuid=bytes(range(1, 17))),
        ):
            form = await self.discover(advert())
            self.info.return_value = latest
            result = await self.flow.async_configure(
                form["flow_id"], {"possession": True}
            )
            self.assertEqual(result["reason"], "registration_changed")

    async def test_manual_never_probes_unregistered(self):
        result = await self.flow.async_init(
            DOMAIN,
            context={"source": "user"},
            data={"address": ADDRESS, "secret": KEY.hex()},
        )
        self.assertEqual(result["errors"], {"base": "needs_setup"})
        self.assertNotIn(KEY.hex(), str(result))
        self.flow.async_abort(result["flow_id"])

    async def test_restart_does_not_resume_or_save_review(self):
        form = await self.discover(advert())
        self.assertEqual(form["step_id"], "registration")
        directory = self.hass.config.config_dir
        await self.hass.async_stop()
        await test_ha.Runtime.start_core(self, directory)
        await self.hass.config_entries.async_initialize()
        self.assertFalse(self.flow.async_progress_by_handler(DOMAIN))
        self.assertEqual((await self.discover(advert()))["step_id"], "registration")

    async def test_placeholder_identity(self):
        for uuid in (bytes(16), b"\xff" * 16):
            result = await self.discover(advert(uuid=uuid))
            self.assertEqual(result["reason"], "not_supported")
