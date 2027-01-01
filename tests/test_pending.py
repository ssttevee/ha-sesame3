"""Unverified entries are inert until the bound peer authenticates."""

import asyncio
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import test_ha
import test_qr
import test_share_setup
from homeassistant.config_entries import signal_discovered_config_entry_removed
from homeassistant.core import CoreState, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import discovery_flow
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from test_ble import ADDRESS, KEY, Peer
from test_ha import DOMAIN
from test_onboarding import ADV, URL, UUID

OTHER = "11:22:33:44:55:66"
DEFER = "add_without_verifying"
DISCOVERY_KEY = discovery_flow.DiscoveryKey(domain="bluetooth", key=ADDRESS, version=1)


class Pending(IsolatedAsyncioTestCase):
    async def test_health_resolution(self):
        from homeassistant.helpers import entity_registry as er

        entry = await self.offline(secret=URL)
        registry = er.async_get(self.hass)
        uid = entry.entry_id + "_connection_state"
        sensor = registry.async_get_entity_id("sensor", DOMAIN, uid)
        self.assertIsNotNone(sensor)
        self.assertIsNone(registry.async_get(sensor).device_id)
        self.assertIn("Connection state", self.hass.states.get(sensor).name)
        self.assertEqual(self.hass.states.get(sensor).state, "waiting_for_discovery")
        await self.resolve_share(entry)
        self.assertEqual(registry.async_get_entity_id("sensor", DOMAIN, uid), sensor)
        self.assertIsNotNone(registry.async_get(sensor).device_id)
        self.assertEqual(self.hass.states.get(sensor).state, "connected")
        for key in ("rssi", "last_advertisement", "last_failure", "consecutive_failures",
                    "next_retry", "response_ms", "visible_sources"):
            item = registry.async_get_entity_id("sensor", DOMAIN, entry.entry_id + "_" + key)
            self.assertEqual(registry.async_get(item).disabled_by, "integration")
            self.assertEqual(registry.async_get(item).entity_category, "diagnostic")

    asyncSetUp = test_share_setup.ShareSetup.asyncSetUp
    submit = test_share_setup.ShareSetup.submit
    routes = test_share_setup.ShareSetup.routes
    manual = test_share_setup.ShareSetup.manual

    async def offline(self, **values):
        self.scan.return_value = []
        self.ad.return_value = None
        self.enterContext(patch("custom_components.sesame_ble.RETRY", 0.02))
        result = await self.submit(**values, add_without_verifying=True, read_only=True)
        self.assertEqual(result["type"], "create_entry", result.get("errors"))
        entry = result["result"]
        self.addAsyncCleanup(self.unload, entry.entry_id)
        await self.hass.async_block_till_done()
        self.route.assert_not_called()
        self.assertIn("pending_uuid", entry.data)
        self.assertTrue(entry.options["read_only"])
        return entry

    async def ignore_discovery(self):
        result = await self.flow.async_init(
            DOMAIN,
            context={"source": "ignore", "discovery_key": DISCOVERY_KEY},
            data={"unique_id": ADDRESS, "title": "Ignored lock"},
        )
        self.assertEqual(result["type"], "create_entry")
        await self.hass.async_block_till_done()

    def assert_owner(self, entry):
        entries = self.hass.config_entries
        self.assertEqual(entries.async_entries(DOMAIN), [entry])
        self.assertIs(entries.async_entry_for_domain_unique_id(DOMAIN, ADDRESS), entry)

    async def test_ignored_share(self):
        await self.ignore_discovery()
        result = await self.submit(secret=URL, read_only=True)
        await test_share_setup.ShareSetup.saved(self, result)
        self.assert_owner(result["result"])

    async def test_ignored_manual(self):
        await self.ignore_discovery()
        await self.manual()
        result = await self.submit(address=ADDRESS, secret=KEY.hex(), read_only=True)
        await test_share_setup.ShareSetup.saved(self, result)
        self.assert_owner(result["result"])

    async def test_ignored_offline_manual(self):
        await self.ignore_discovery()
        await self.manual()
        self.assert_owner(await self.offline(address=ADDRESS, secret=KEY.hex()))

    async def test_ignored_offline_share(self):
        await self.ignore_discovery()
        await self.resolve_share(await self.offline(secret=URL))

    async def resolve_share(self, entry, expected_cards=()):
        self.ad.return_value = self.route.return_value = ADV
        self.scan.return_value = [ADV]
        await self.until(
            lambda: getattr(entry, "runtime_data", None) and entry.runtime_data.status
        )
        await self.hass.async_block_till_done()
        self.assert_owner(entry)
        self.assertEqual(entry.data["secret"], KEY.hex())
        self.assertNotIn("pending_uuid", entry.data)
        self.assertEqual(
            [
                f["context"]["unique_id"]
                for f in self.flow.async_progress_by_handler(DOMAIN)
            ],
            list(expected_cards),
        )

    async def open_discovery_card(self, address):
        result = await self.flow.async_init(
            DOMAIN,
            context={
                "source": "bluetooth",
                "discovery_key": discovery_flow.DiscoveryKey(
                    domain="bluetooth", key=address, version=1
                ),
            },
            data=NS(**{**vars(ADV), "address": address}),
        )
        self.assertEqual(result["type"], "form")

    async def test_discovery_card_on_first_sighting(self):
        entry = await self.offline(secret=URL)
        await self.open_discovery_card(OTHER)
        await self.open_discovery_card(ADDRESS)
        await self.resolve_share(entry, [OTHER])
        late = await self.flow.async_init(
            DOMAIN, context={"source": "bluetooth"}, data=ADV
        )
        self.assertEqual(late["reason"], "already_configured")

    async def test_discovery_card_on_retiring_ignore(self):
        await self.ignore_discovery()
        entry = await self.offline(secret=URL)
        await self.open_discovery_card(OTHER)
        self.hass.set_state(CoreState.running)
        rediscovered = []

        @callback
        def rediscover(removed):
            # Bluetooth rediscovers the address when Core removes the ignore.
            for key in removed.discovery_keys["bluetooth"]:
                rediscovered.append(key)
                discovery_flow.async_create_flow(
                    self.hass, DOMAIN, {"source": "bluetooth"}, ADV, discovery_key=key
                )

        self.addCleanup(
            async_dispatcher_connect(
                self.hass, signal_discovered_config_entry_removed("bluetooth"), rediscover
            )
        )
        await self.resolve_share(entry, [OTHER])
        self.assertEqual(rediscovered, [DISCOVERY_KEY])

    async def test_offline_share_restart_and_resolve(self):
        entry = await self.offline(secret=URL)
        duplicate = await self.flow.async_init(
            DOMAIN,
            context={"source": "user"},
            data={"secret": URL, DEFER: True, "address": OTHER},
        )
        self.assertEqual(duplicate["reason"], "already_configured")
        directory = self.hass.config.config_dir
        await self.hass.async_start()
        await self.hass.async_stop()
        await test_ha.Runtime.start_core(self, directory)
        self.routes()
        self.scan = test_ha.bluetooth.async_discovered_service_info
        self.scan.return_value = []
        await self.hass.config_entries.async_initialize()
        await self.hass.config_entries.async_setup(entry.entry_id)
        restored = self.hass.config_entries.async_get_entry(entry.entry_id)
        self.assertEqual(dict(restored.data), dict(entry.data))
        self.ad.return_value = self.route.return_value = ADV
        self.scan.return_value = [ADV, NS(**{**vars(ADV), "address": OTHER})]
        await asyncio.sleep(0.1)
        self.route.assert_not_called()
        self.scan.return_value = [ADV]
        await self.until(
            lambda: (
                getattr(restored, "runtime_data", None) and restored.runtime_data.status
            )
        )
        self.assertEqual(restored.unique_id, ADDRESS)
        self.assertNotIn("pending_uuid", restored.data)
        with self.assertRaises(HomeAssistantError):
            await restored.runtime_data.command(True)
        self.assertEqual(len(self.peers[0].writes), 1)

    async def test_offline_duplicate_legacy_key(self):
        await self.manual()
        result = await self.submit(address=ADDRESS, secret=KEY.hex())
        entry = result["result"]
        self.addAsyncCleanup(self.unload, entry.entry_id)
        await self.hass.async_block_till_done()
        self.scan.return_value = []
        self.ad.return_value = None
        result = await self.flow.async_init(
            DOMAIN, context={"source": "user"}, data={"secret": URL, DEFER: True}
        )
        self.assertEqual(result["type"], "abort")
        self.assertEqual(result["reason"], "already_configured")
        self.assertTrue(entry.runtime_data.status)

    async def test_offline_model_conflict(self):
        self.scan.return_value = [
            NS(
                address=ADDRESS,
                connectable=True,
                manufacturer_data={0x055A: bytes([5, 0, 1]) + UUID},
            )
        ]
        result = await self.submit(secret=URL, add_without_verifying=True)
        self.assertEqual(result["type"], "form")
        self.assertEqual(result["errors"], {"secret": "wrong_lock"})
        self.route.assert_not_called()

    async def test_offline_manual(self):
        await self.manual()
        entry = await self.offline(address=ADDRESS.lower(), secret=KEY.hex())
        self.assertEqual(entry.unique_id, ADDRESS)
        self.ad.return_value = self.route.return_value = ADV
        self.scan.return_value = [ADV]
        await self.until(lambda: entry.runtime_data.status)
        self.assertEqual(entry.data["model"], 7)

    async def test_offline_upload_constrained(self):
        token = test_qr.Upload.upload(self, test_qr.png(URL))
        entry = await self.offline(address=ADDRESS, qr_image=token)
        self.scan.return_value = [NS(**{**vars(ADV), "address": OTHER})]
        self.ad.return_value = self.route.return_value = ADV
        await asyncio.sleep(0.1)
        self.route.assert_not_called()
        self.scan.return_value = [ADV]
        await self.until(lambda: entry.runtime_data.status)

    async def test_first_submit_no_foreground_probe(self):
        result = await self.submit(secret=URL, add_without_verifying=True)
        self.assertEqual(result["type"], "create_entry")
        entry = result["result"]
        self.addAsyncCleanup(self.unload, entry.entry_id)
        await self.hass.async_block_till_done()
        await self.until(lambda: entry.runtime_data.status)
        self.assertEqual(len(self.peers), 1)

    async def test_offline_touch_forbidden(self):
        await self.manual()
        result = await self.submit(
            address=ADDRESS, secret=KEY.hex(), touch=True, add_without_verifying=True
        )
        self.assertIn("touch", result["errors"])
        self.route.assert_not_called()

    async def pending(self, **values):
        self.route.return_value = None
        self.enterContext(patch("custom_components.sesame_ble.RETRY", 0.02))
        form = await self.submit(**(values or {"secret": URL}))
        self.assertEqual(form["step_id"], "share" if not values else "manual")
        self.assertFalse(form["data_schema"]({})[DEFER])
        result = await self.submit(add_without_verifying=True, **values)
        entry = result["result"]
        await self.hass.async_block_till_done()
        self.addAsyncCleanup(self.unload, entry.entry_id)
        self.assertEqual(entry.data["pending_uuid"], UUID.hex())
        self.assertIsNone(entry.runtime_data.status)
        return entry

    async def unload(self, entry_id):
        if self.hass.config_entries.async_get_entry(entry_id):
            await self.hass.config_entries.async_unload(entry_id)

    async def test_restart_then_remove(self):
        entry = await self.pending()
        directory = self.hass.config.config_dir
        await self.hass.async_start()
        await self.hass.async_stop()
        await test_ha.Runtime.start_core(self, directory)
        await self.hass.config_entries.async_initialize()
        await self.hass.config_entries.async_setup(entry.entry_id)
        restored = self.hass.config_entries.async_get_entry(entry.entry_id)
        self.assertEqual(dict(restored.data), dict(entry.data))
        self.assertIsNone(restored.runtime_data.status)
        await self.hass.config_entries.async_remove(entry.entry_id)
        self.route.return_value = ADV
        await asyncio.sleep(0.08)
        self.assertFalse(self.peers)
        self.assertIsNone(
            ir.async_get(self.hass).async_get_issue(
                DOMAIN, "connection_" + entry.entry_id
            )
        )

    async def test_disconnect_then_reconfigure(self):
        await self.manual()
        entry = await self.pending(address=ADDRESS, secret="ab" * 16)

        async def silent(peer, *args, **kwargs):
            peer.drop()

        with patch.object(Peer, "write_gatt_char", silent):
            self.route.return_value = ADV
            await self.until(lambda: len(self.peers) >= 3)
            self.assertFalse(self.flow.async_progress_by_handler(DOMAIN))
            self.assertIsNotNone(
                ir.async_get(self.hass).async_get_issue(
                    DOMAIN, "connection_" + entry.entry_id
                )
            )
            form = await self.flow.async_init(
                DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
            )
            self.fid = form["flow_id"]
            form = await self.submit(secret=URL)
            self.assertNotIn(DEFER, form["data_schema"].schema)
            self.assertEqual(entry.data["secret"], "ab" * 16)
        self.assertEqual((await self.submit())["reason"], "reconfigure_successful")
        await self.hass.async_block_till_done()
        self.assertTrue(entry.runtime_data.status)
        self.assertEqual(entry.data["secret"], KEY.hex())
        self.assertNotIn("pending_uuid", entry.data)

    async def test_identity_changes_during_connect(self):
        entry = await self.pending()
        notify = Peer.start_notify

        async def changed(peer, *args):
            await notify(peer, *args)
            self.ad.return_value = None

        with patch.object(Peer, "start_notify", changed):
            self.route.return_value = ADV
            await self.until(lambda: self.peers and not self.peers[0].is_connected)
        self.assertFalse(self.peers[0].writes)
        self.assertIn("pending_uuid", entry.data)

    async def test_replayed_expired_upload(self):
        token = test_qr.Upload.upload(self, test_qr.png(test_qr.URL))
        self.route.return_value = None
        await self.submit(qr_image=token)
        self.flow._progress[self.fid]._expire()
        with patch(
            "custom_components.sesame_ble.config_flow.read_upload", return_value=None
        ) as read:
            form = await self.submit(qr_image=token, add_without_verifying=True)
            read.assert_not_called()
        self.assertEqual(form["errors"], {"base": "expired"})
        self.flow.async_abort(self.fid)

    async def test_manual_changed_address_or_kind(self):
        await self.manual()
        self.route.return_value = None
        for values in ({"address": OTHER}, {"address": ADDRESS, "touch": True}):
            await self.submit(address=ADDRESS, secret=KEY.hex())
            before = self.route.call_count
            form = await self.submit(**values, add_without_verifying=True)
            self.assertEqual(form["errors"], {"base": "wrong_lock"})
            self.assertEqual(before, self.route.call_count)
        self.flow.async_abort(self.fid)

    async def test_manual_connected_without_advertisement_cannot_retarget(self):
        await self.manual()
        self.ad.return_value = None
        with (
            patch.object(Peer, "status"),
            patch("custom_components.sesame_ble.ble.LOGIN_TIMEOUT", 0.05),
        ):
            form = await self.submit(address=ADDRESS, secret=KEY.hex())
        self.assertEqual(form["errors"], {"base": "cannot_connect"})
        self.assertTrue(self.peers[0].writes)
        self.route.reset_mock()
        self.route.return_value = None
        form = await self.submit(address=OTHER)
        self.assertEqual(form["errors"], {"base": "wrong_lock"})
        self.route.assert_not_called()
        self.flow.async_abort(self.fid)

    async def test_invalid_address_does_not_release_binding(self):
        await self.manual()
        self.route.return_value = None
        await self.submit(address=ADDRESS, secret=KEY.hex())
        self.route.reset_mock()
        form = await self.submit(address="AA:BB", add_without_verifying=True)
        self.assertEqual(form["errors"], {"address": "invalid_address"})
        self.assertFalse(form["data_schema"]({})[DEFER])
        form = await self.submit(address=OTHER)
        self.assertEqual(form["errors"], {"base": "wrong_lock"})
        self.route.assert_not_called()
        self.flow.async_abort(self.fid)

    async def test_rejected_then_timeout(self):
        await self.manual()
        values = {"address": ADDRESS, "secret": "ab" * 16}

        async def reject(peer, *args, **kwargs):
            peer.send(bytes([7, 2, 5]))

        with patch.object(Peer, "write_gatt_char", reject):
            form = await self.submit(**values)
            self.assertEqual(form["errors"], {"base": "invalid_auth"})
        self.route.return_value = None
        form = await self.submit(**values)
        self.assertFalse(form["data_schema"]({})[DEFER])
        form = await self.submit(address=ADDRESS, secret=KEY.hex())
        self.assertFalse(form["data_schema"]({})[DEFER])
        form = await self.submit(**values, add_without_verifying=True)
        self.assertEqual(form["errors"], {"base": "invalid_auth"})
        self.assertFalse(self.hass.config_entries.async_entries(DOMAIN))
        self.flow.async_abort(self.fid)

    async def correction_without_advertisement(self, source):
        await self.manual()
        entry = await self.pending(address=ADDRESS, secret="ab" * 16)
        form = await self.flow.async_init(
            DOMAIN,
            context={"source": source, "entry_id": entry.entry_id},
            data=entry.data if source == "reauth" else None,
        )
        self.fid = form["flow_id"]
        self.ad.return_value = None
        form = await self.submit(secret=KEY.hex())
        self.assertEqual(form["errors"], {"base": "missing_advertisement"})
        self.assertNotIn(DEFER, form["data_schema"].schema)
        self.assertEqual(entry.data["secret"], "ab" * 16)
        self.ad.return_value = self.route.return_value = ADV
        self.assertEqual((await self.submit())["reason"], source + "_successful")
        await self.hass.async_block_till_done()
        self.assertEqual(entry.data["secret"], KEY.hex())
        self.assertNotIn("pending_uuid", entry.data)

    async def test_pending_reconfigure_without_advertisement(self):
        await self.correction_without_advertisement("reconfigure")

    async def test_pending_reauth_without_advertisement(self):
        await self.correction_without_advertisement("reauth")

    async def test_correction_in_flight_when_rejected(self):
        await self.manual()
        entry = await self.pending(address=ADDRESS, secret="ab" * 16)
        form = await self.flow.async_init(
            DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
        )

        async def reject(peer, *args, **kwargs):
            peer.send(bytes([7, 2, 5]))

        with patch.object(Peer, "write_gatt_char", reject):
            self.route.return_value = ADV
            await self.until(lambda: len(self.peers) >= 2)
            await asyncio.sleep(0.15)
            self.assertEqual(len(self.peers), 2)
            self.flow.async_abort(form["flow_id"])
            await self.hass.config_entries.async_reload(entry.entry_id)
            await self.until(lambda: self.flow.async_progress_by_handler(DOMAIN))
            self.assertEqual(len(self.peers), 2)
            self.assertEqual(
                self.flow.async_progress_by_handler(DOMAIN)[0]["context"]["source"],
                "reauth",
            )

    async def until(self, condition):
        async with asyncio.timeout(3):
            while not condition():
                await asyncio.sleep(0.01)

    async def test_reload_identity_and_recovery(self):
        entry = await self.pending()
        issue = "connection_" + entry.entry_id
        registry = ir.async_get(self.hass)
        self.assertIsNotNone(registry.async_get_issue(DOMAIN, issue))
        self.assertEqual(
            (await self.hass.config_entries.options.async_init(entry.entry_id))[
                "reason"
            ],
            "pending",
        )
        for op in (
            entry.runtime_data.command(True),
            entry.runtime_data.sync_clock(),
            entry.runtime_data.set_auto_lock(5),
        ):
            with self.assertRaises(HomeAssistantError):
                await op
        self.route.return_value = ADV
        for raw in (
            bytes([7, 0, 0]) + UUID,
            bytes([7, 0, 1]) + UUID[::-1],
            bytes([5, 0, 1]) + UUID,
            bytes([9, 0, 1]) + UUID,
        ):
            self.ad.return_value = NS(
                address=ADDRESS, connectable=True, manufacturer_data={0x055A: raw}
            )
            await self.hass.config_entries.async_reload(entry.entry_id)
            await self.hass.async_block_till_done()
            self.assertFalse(self.peers)
        self.scan.return_value = [ADV, NS(**{**vars(ADV), "address": OTHER})]
        self.ad.return_value = ADV
        await self.hass.config_entries.async_reload(entry.entry_id)
        await asyncio.sleep(0.05)
        self.assertFalse(self.peers)
        self.scan.return_value = [ADV]
        await self.until(lambda: entry.runtime_data.status)
        self.assertNotIn("pending_uuid", entry.data)
        self.assertIsNone(registry.async_get_issue(DOMAIN, issue))
        self.assertEqual(len(self.peers[0].writes), 1)

    async def test_old_key_reauth(self):
        await self.manual()
        entry = await self.pending(address=ADDRESS, secret="ab" * 16, read_only=True)

        async def reject(peer, *args, **kwargs):
            peer.send(bytes([7, 2, 5]))

        with patch.object(Peer, "write_gatt_char", reject):
            self.route.return_value = ADV
            await self.until(lambda: self.flow.async_progress_by_handler(DOMAIN))
            await asyncio.sleep(0.13)
            self.assertEqual(entry.runtime_data.connection_state, "authentication_failed")
            self.assertIsNone(entry.runtime_data.next_retry)
            self.assertEqual(len(self.peers), 2)
            self.assertIsNone(entry.runtime_data.status)
            self.fid = self.flow.async_progress_by_handler(DOMAIN)[0]["flow_id"]
            form = await self.submit(secret="ab" * 16)
            self.assertEqual(form["errors"], {"base": "invalid_auth"})
            self.assertNotIn(DEFER, form["data_schema"].schema)
        self.assertEqual((await self.submit(secret=URL))["reason"], "reauth_successful")
        await self.hass.async_block_till_done()
        self.assertNotIn("pending_uuid", entry.data)
        self.assertTrue(entry.runtime_data.status)
        self.assertTrue(entry.options["read_only"])

    async def test_cancel_during_login(self):
        from homeassistant.data_entry_flow import UnknownFlow

        notify = Peer.start_notify

        async def cancel(peer, char, callback):
            self.flow.async_abort(self.fid)
            await notify(peer, char, callback)

        with patch.object(Peer, "start_notify", cancel):
            try:
                await self.submit(secret=URL)
            except UnknownFlow:
                pass
        self.assertFalse(self.peers[0].writes)
        self.assertFalse(self.peers[0].is_connected)
        self.assertFalse(self.hass.config_entries.async_entries(DOMAIN))

    async def test_missing_retry_and_ambiguous_refusal(self):
        self.route.return_value = None
        for sightings in ([], [ADV, NS(**{**vars(ADV), "address": OTHER})]):
            self.scan.return_value = sightings
            form = await self.submit(secret=URL)
            self.assertFalse(form["data_schema"]({})[DEFER])
        self.assertFalse(self.route.called)
        form = await self.submit(address=ADDRESS, add_without_verifying=True)
        self.assertEqual(form["errors"], {"base": "ambiguous"})
        self.assertFalse(self.route.called)
        self.flow.async_abort(self.fid)

    async def test_replace_and_duplicate(self):
        self.route.return_value = None
        await self.submit(secret=URL)
        form = await self.submit(secret="malformed", add_without_verifying=True)
        self.assertIn("secret", form["errors"])
        self.assertFalse(form["data_schema"]({})[DEFER])
        self.assertEqual((await self.submit())["errors"], {"base": "choose_one"})
        entry = await self.pending()
        result = await self.flow.async_init(
            DOMAIN, context={"source": "user"}, data={"secret": URL}
        )
        self.assertEqual(result["reason"], "already_configured")
        self.assertEqual(self.hass.config_entries.async_entries(DOMAIN), [entry])

    async def test_reconfigure_clears_active_reauth(self):
        await self.manual()
        entry = await self.pending(address=ADDRESS, secret="ab" * 16)

        async def reject(peer, *args, **kwargs):
            peer.send(bytes([7, 2, 5]))

        with patch.object(Peer, "write_gatt_char", reject):
            self.route.return_value = ADV
            await self.until(lambda: self.flow.async_progress_by_handler(DOMAIN))
        form = await self.flow.async_init(
            DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
        )
        self.fid = form["flow_id"]
        self.assertEqual(
            (await self.submit(secret=URL))["reason"], "reconfigure_successful"
        )
        await self.hass.async_block_till_done()
        self.assertFalse(self.flow.async_progress_by_handler(DOMAIN))
        self.assertIsNone(
            ir.async_get(self.hass).async_get_issue(
                "homeassistant", f"config_entry_reauth_{DOMAIN}_{entry.entry_id}"
            )
        )
        self.assertTrue(entry.runtime_data.status)

    async def test_edited_share_address_rechecks_identity_before_contact(self):
        self.route.return_value = None
        await self.submit(secret=URL)
        self.ad.return_value = NS(
            address=OTHER,
            connectable=True,
            manufacturer_data={0x055A: bytes([7, 0, 1]) + UUID[::-1]},
        )
        self.route.reset_mock()
        form = await self.submit(address=OTHER, add_without_verifying=True)
        self.assertEqual(form["errors"], {"secret": "wrong_lock"})
        self.route.assert_not_called()
        self.assertFalse(self.hass.config_entries.async_entries(DOMAIN))
        self.flow.async_abort(self.fid)

    async def test_no_retarget(self):
        self.route.return_value = None
        await self.submit(secret=URL)
        self.scan.return_value = [NS(**{**vars(ADV), "address": OTHER})]
        form = await self.submit(add_without_verifying=True)
        self.assertEqual(form["errors"], {"base": "wrong_lock"})
        self.assertFalse(self.hass.config_entries.async_entries(DOMAIN))
        self.assertEqual(self.route.call_count, 1)
        self.flow.async_abort(self.fid)
