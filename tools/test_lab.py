"""Run from the repository root with the approved wheel, without installing it."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

WHEEL = Path(
    os.environ.get(
        "WHEEL", "../sesame-protocol/dist/sesame_protocol-0.2.0-py3-none-any.whl"
    )
)
ROOT = "custom_components/sesame_ble/"


class Lab(unittest.TestCase):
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
        output = tmp / "lab.zip"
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
                if path.suffix in {".py", ".json"}:
                    files[path.as_posix()] = path.read_bytes().replace(
                        b"from sesame_protocol import ",
                        b"from ._vendor.sesame_protocol import ",
                    )
            for name in ("__init__.py", "py.typed", "LICENSE"):
                src = (
                    "sesame_protocol-0.2.0.dist-info/licenses/"
                    if name == "LICENSE"
                    else "sesame_protocol/"
                )
                files[ROOT + "_vendor/sesame_protocol/" + name] = wheel.read(src + name)
            self.assertCountEqual(bundle.namelist(), files.keys())
            for name, data in files.items():
                self.assertEqual(bundle.read(name), data, name)
            self.assertEqual(
                json.loads(bundle.read(ROOT + "manifest.json"))["requirements"], []
            )
            bundle.extractall(tmp)

        inventory = (tmp / "source.json").resolve()
        python = [sys.executable, "-I", "-B"]
        subprocess.run(
            [*python, "tools/runtime.py", inventory, WHEEL], check=True
        )
        # Change only the fixture import, never the extracted integration.
        for path in Path("tests").glob("test_*.py"):
            data = path.read_text()
            (tmp / path.name).write_text(
                data.replace(
                    "from sesame_protocol import ",
                    "from custom_components.sesame_ble._vendor.sesame_protocol import ",
                )
            )
        (tmp / "runtime.py").write_bytes(Path("tools/runtime.py").read_bytes())
        subprocess.run([*python, "runtime.py", inventory], cwd=tmp, check=True)


if __name__ == "__main__":
    unittest.main()
