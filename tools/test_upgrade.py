"""Install the previous lab package, then replace it across real Core restarts."""

import json
import shutil
import subprocess
import sys
import unittest
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile


def upgrade():
    from build_lab import build
    from test_lab import ROOT, WHEEL

    previous = Path("dist/sesame-ble-haos-0.5.0-fd6a869.zip").read_bytes()
    if (
        sha256(previous).hexdigest()
        != "a508fbd15bcb74b527e7996bece0190f495151c072ef3fe59de1cb7a29a98333"
    ):
        raise SystemExit("Unexpected previous ZIP")
    current = build(WHEEL.read_bytes())
    with TemporaryDirectory(dir=".") as directory:
        tmp = Path(directory)
        shutil.copy("tools/runtime.py", tmp)
        for package, archive, target in (
            ("sesame_protocol", previous, tmp),
            ("pysesame_os3", current, tmp / ROOT),
        ):
            with ZipFile(BytesIO(archive)) as bundle:
                bundle.extractall(target)
            for name in ("test_ble.py", "test_ha.py", "test_onboarding.py"):
                (tmp / name).write_text(
                    Path("tests", name)
                    .read_text()
                    .replace(
                        "from pysesame_os3 import ",
                        f"from custom_components.sesame_ble._vendor.{package} import ",
                    )
                )
            subprocess.run(
                [sys.executable, "-I", "-B", Path(__file__).resolve(), package],
                cwd=tmp,
                check=True,
            )
            shutil.rmtree(tmp / ROOT)


def boot(package):
    sys.path.insert(0, str(Path.cwd()))
    import runtime

    sys.addaudithook(runtime.offline)
    import test_onboarding as t

    class Restart(unittest.IsolatedAsyncioTestCase):
        routes = t.Onboarding.routes
        create = t.Onboarding.create

        async def test_identity(self):
            for module in ("sesame_protocol", "pysesame_os3"):
                self.assertIsNone(runtime.find_spec(module))
            await t.test_ha.Runtime.start_core(self, ".")
            entries = self.hass.config_entries
            await entries.async_initialize()
            baseline = Path("identity.json")
            if package == "sesame_protocol":
                self.assertFalse(entries.async_entries(t.DOMAIN))
                entry = await self.create(read_only=True)
            else:
                self.routes()
                (entry,) = entries.async_entries(t.DOMAIN)
                self.assertTrue(await entries.async_setup(entry.entry_id))
                self.addAsyncCleanup(entries.async_unload, entry.entry_id)
                await self.hass.async_block_till_done()
            self.assertIn(
                f"custom_components.sesame_ble._vendor.{package}", sys.modules
            )
            self.assertTrue(entry.options["read_only"])
            self.assertEqual(entry.data["secret"], t.KEY.hex())
            self.assertEqual(entry.unique_id, t.ADDRESS)
            registry = t.er.async_get(self.hass)
            lock = registry.async_get_entity_id("lock", t.DOMAIN, t.ADDRESS)
            self.assertEqual(self.hass.states.get(lock).state, "locked")
            device = t.dr.async_get(self.hass).async_get(
                registry.async_get(lock).device_id
            )
            entities = t.er.async_entries_for_config_entry(registry, entry.entry_id)
            self.assertTrue(entities)
            snapshot = json.dumps(
                [
                    entry.entry_id,
                    entry.title,
                    entry.unique_id,
                    dict(entry.data),
                    dict(entry.options),
                    device.id,
                    sorted(device.identifiers),
                    sorted(
                        (e.id, e.entity_id, e.unique_id, e.device_id) for e in entities
                    ),
                ],
                sort_keys=True,
            )
            if package == "sesame_protocol":
                baseline.write_text(snapshot)
            else:
                self.assertEqual(snapshot, baseline.read_text())
            self.assertTrue(self.peers and all(len(p.writes) == 1 for p in self.peers))

    result = unittest.TextTestRunner().run(Restart("test_identity"))
    if not result.wasSuccessful():
        raise SystemExit(1)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        upgrade()
    elif len(sys.argv) == 2 and sys.argv[1] in ("sesame_protocol", "pysesame_os3"):
        boot(sys.argv[1])
    else:
        raise SystemExit("Usage: python tools/test_upgrade.py")
