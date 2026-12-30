"""Run inside the temporary extracted HAOS config only."""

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


if __name__ == "__main__":
    sys.addaudithook(offline)
    core = version("homeassistant")
    if core != "2026.12.2":
        raise SystemExit(f"Unexpected Core {core}")
    try:
        version("sesame-protocol")
    except PackageNotFoundError:
        pass
    else:
        raise SystemExit("Protocol distribution installed")
    if find_spec("sesame_protocol") is not None:
        raise SystemExit("Top-level protocol importable")
    print(f"Core {core}, no top-level protocol", flush=True)
    suite = unittest.defaultTestLoader.loadTestsFromNames(
        ["test_ble", "test_ha", "test_operations"]
    )
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.wasSuccessful() or result.skipped or result.testsRun != 22:
        raise SystemExit("Expected all 22 tests to pass")
    module = sys.modules["custom_components.sesame_ble._vendor.sesame_protocol"]
    expected = Path("custom_components/sesame_ble/_vendor/sesame_protocol/__init__.py")
    if not expected.samefile(module.__file__) or "sesame_protocol" in sys.modules:
        raise SystemExit("Unexpected protocol origin")
