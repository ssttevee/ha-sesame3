"""Run from the repository root with the approved wheel, without installing it."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from PIL import Image

WHEEL = Path(
    os.environ.get(
        "WHEEL", "../sesame-protocol/dist/pysesame_os3-0.6.0-py3-none-any.whl"
    )
)
ROOT = "custom_components/sesame_ble/"


class Lab(unittest.TestCase):
    def test_repository(self):
        config = json.loads(Path("hacs.json").read_text())
        manifest = json.loads(Path(ROOT, "manifest.json").read_text())
        self.assertEqual(config["name"], manifest["name"])
        self.assertEqual(config["homeassistant"], "2025.3.0")
        self.assertIs(config["zip_release"], True)
        self.assertEqual(config["filename"], "sesame_ble.zip")
        self.assertEqual(manifest["domain"], "sesame_ble")
        self.assertEqual(manifest["version"], "0.8.1")
        repo = "https://github.com/ssttevee/ha-sesame3"
        for key, url in (("documentation", repo), ("issue_tracker", repo + "/issues")):
            with self.subTest(key=key):
                self.assertEqual(manifest.get(key), url)
        with self.subTest(key="hide_default_branch"):
            self.assertIs(config.get("hide_default_branch"), True)
        for name, size in (("icon.png", 256), ("icon@2x.png", 512)):
            with self.subTest(icon=name):
                path = Path(ROOT, "brand", name)
                self.assertTrue(path.is_file())
                with Image.open(path) as icon:
                    self.assertEqual(icon.format, "PNG")
                    self.assertEqual(icon.size, (size, size))
                    icon.verify()

    def test_reject_modified_wheel(self):
        tmp = Path(self.enterContext(TemporaryDirectory(dir=".")))
        modified = tmp / WHEEL.name
        modified.write_bytes(WHEEL.read_bytes() + b"changed")
        output = tmp / "lab.zip"
        result = subprocess.run(
            [sys.executable, "tools/build_lab.py", modified, output],
            check=False,
            capture_output=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"SHA256", result.stderr)
        self.assertFalse(output.exists())

    def test_bundle(self):
        tmp = Path(self.enterContext(TemporaryDirectory(dir=".")))
        output = tmp / "sesame_ble.zip"
        command = [sys.executable, "tools/build_lab.py", WHEEL, output]

        def build():
            result = subprocess.run(command, check=False, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            return output.read_bytes()

        self.assertEqual(build(), build())
        if artifact := os.environ.get("LAB_ZIP"):
            self.assertEqual(Path(artifact).read_bytes(), output.read_bytes())
            output = Path(artifact)
        self.check_bundle(output, tmp)

    def check_bundle(self, output, tmp):
        with ZipFile(output) as bundle, ZipFile(WHEEL) as wheel:
            files = {ROOT + "LICENSE": Path("LICENSE").read_bytes()}
            for path in Path(ROOT).rglob("*"):
                if path.suffix in {".json", ".png"}:
                    files[path.as_posix()] = path.read_bytes()
                elif path.suffix == ".py":
                    files[path.as_posix()] = path.read_bytes().replace(
                        b"from pysesame_os3 import ",
                        b"from ._vendor.pysesame_os3 import ",
                    )
            for name in ("__init__.py", "registration.py", "py.typed", "LICENSE"):
                src = (
                    "pysesame_os3-0.6.0.dist-info/licenses/"
                    if name == "LICENSE"
                    else "pysesame_os3/"
                )
                files[ROOT + "_vendor/pysesame_os3/" + name] = wheel.read(src + name)
            files = {name.removeprefix(ROOT): data for name, data in files.items()}
            self.assertCountEqual(bundle.namelist(), files.keys())
            for name, data in files.items():
                self.assertEqual(bundle.read(name), data, name)
            self.assertEqual(
                json.loads(bundle.read("manifest.json"))["requirements"], []
            )
            bundle.extractall(tmp / ROOT)

        inventory = (tmp / "source.json").resolve()
        python = [sys.executable, "-I", "-B"]
        subprocess.run([*python, "tools/runtime.py", inventory, WHEEL], check=True)
        # Change only the fixture import, never the extracted integration.
        (tmp / "README.md").write_bytes(Path("README.md").read_bytes())
        for path in Path("tests").glob("test_*.py"):
            data = path.read_text()
            (tmp / path.name).write_text(
                data.replace(
                    "from pysesame_os3 import ",
                    "from custom_components.sesame_ble._vendor.pysesame_os3 import ",
                )
            )
        (tmp / "runtime.py").write_bytes(Path("tools/runtime.py").read_bytes())
        subprocess.run([*python, "runtime.py", inventory], cwd=tmp, check=True)


if __name__ == "__main__":
    unittest.main()
