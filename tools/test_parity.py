"""Guard against empty, partial, duplicated or silently changed suites."""

import unittest

from runtime import check_ids


class Parity(unittest.TestCase):
    def test_inventory(self):
        ids = [
            "test_registration.Registration.test_restart_does_not_resume_or_save_review",
            "test_calibration.Calibration.test_first_calibration",
            "test_calibration.Calibration.test_read_only",
            "test_calibration.Calibration.test_capture_blocks_settings_and_clock",
            "test_touch.Accessory.test_manual_only",
            "test_extras.Extras.test_readback",
            "test_qr.Upload.test_upload",
            "test_ble.Transport.test_push",
            "test_ble.Transport.test_late_contact_reply",
            "test_contact.Contact.test_missed_edges",
            "test_contact.Contact.test_reversal",
            "test_contact.Contact.test_reload",
            "test_contact.Contact.test_setting",
            "test_ha.Runtime.test_discover",
            "test_ha.Runtime.test_optional_sensors",
            "test_onboarding.Onboarding.test_reauth",
            "test_operations.Operations.test_endpoint_events",
            "test_motion.Motion.test_timeout_is_not_jam",
        ]
        check_ids(ids, list(reversed(ids)))
        extra = ids + ["test_new.Extra.test_new"]
        check_ids(extra, extra)
        for actual, expected in (
            ([], []),
            (ids[:-1], ids[:-1]),
            (extra, ids),
            (ids, extra),
            (ids + ids, ids + ids),
            (ids, ids[:-1] + ["test_motion.Motion.test_other"]),
        ):
            with self.assertRaises(SystemExit):
                check_ids(actual, expected)


if __name__ == "__main__":
    unittest.main()
