"""Offline Core runner for source and extracted integrations."""

import json
import sys
import unittest
from importlib.metadata import PackageNotFoundError, version
from importlib.util import find_spec
from pathlib import Path


def offline(event, args):
    # Local ctypes and platform probes during Core startup.
    if event == "subprocess.Popen" and args[1] in (
        ["/sbin/ldconfig", "-p"],
        ["uname", "-p"],
    ):
        return
    if event in {
        "socket.connect",
        "socket.getaddrinfo",
        "socket.sendto",
        "subprocess.Popen",
    }:
        raise AssertionError(f"Offline test attempted {event}")


def test_ids(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from test_ids(test)
        else:
            yield test.id()


def check_ids(ids, expected):
    required = {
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
        "test_registration.Registration.test_restart_does_not_resume_or_save_review",
        "test_calibration.Calibration.test_first_calibration",
        "test_calibration.Calibration.test_read_only",
        "test_calibration.Calibration.test_capture_blocks_settings_and_clock",
        "test_touch.Accessory.test_manual_only",
        "test_extras.Extras.test_readback",
        "test_qr.Upload.test_upload",
    }
    if missing := required.difference(ids):
        raise SystemExit(f"Missing coverage: {sorted(missing)}")
    if len(set(ids)) != len(ids) or sorted(ids) != sorted(expected):
        raise SystemExit("Duplicate tests or source/extraction mismatch")


if __name__ == "__main__":
    sys.addaudithook(offline)
    core = version("homeassistant")
    if core != "2026.12.2":
        raise SystemExit(f"Unexpected Core {core}")
    sys.path.insert(0, str(Path.cwd()))
    for package in ("sesame_protocol", "pysesame_os3"):
        if find_spec(package) is not None:
            raise SystemExit(f"Top-level {package} importable")
        try:
            version(package)
        except PackageNotFoundError:
            continue
        raise SystemExit(f"Protocol distribution installed: {package}")
    inventory = Path(sys.argv[1])
    source = len(sys.argv) == 3
    if source:
        wheel = Path(sys.argv[2]).resolve()
        sys.path.insert(0, str(wheel))
    print(f"Core {core}, {'source' if source else 'extracted'}", flush=True)
    suite = unittest.defaultTestLoader.discover("tests" if source else ".")
    ids = list(test_ids(suite))
    check_ids(ids, ids if source else json.loads(inventory.read_text()))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if (
        not result.wasSuccessful()
        or result.skipped
        or result.expectedFailures
        or result.testsRun != len(ids)
    ):
        raise SystemExit("Expected every discovered test to pass")
    if source:
        expected = wheel / "pysesame_os3/__init__.py"
        if Path(sys.modules["pysesame_os3"].__file__) != expected:
            raise SystemExit("Unexpected source protocol origin")
        inventory.write_text(json.dumps(ids))
        sys.exit(0)
    module = sys.modules["custom_components.sesame_ble._vendor.pysesame_os3"]
    expected = Path("custom_components/sesame_ble/_vendor/pysesame_os3/__init__.py")
    if not expected.samefile(module.__file__) or "pysesame_os3" in sys.modules:
        raise SystemExit("Unexpected protocol origin")
