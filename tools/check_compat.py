"""Offline CI on committed HEAD and a trusted local wheel, never a release ZIP."""

import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

import build_lab
import test_lab
from test_parity import Parity  # noqa: F401 - discovered by unittest


class Compatibility(unittest.TestCase):
    def test_candidate(self):
        revision = build_lab.git("rev-parse", "HEAD").decode().strip()
        wheel = test_lab.WHEEL.read_bytes()
        archive = build_lab._bundle(revision, wheel)
        self.assertEqual(archive, build_lab._bundle(revision, wheel))
        with TemporaryDirectory(dir=".") as tmp:
            test_lab.Lab().check_bundle(BytesIO(archive), Path(tmp))


if __name__ == "__main__":
    unittest.main()
