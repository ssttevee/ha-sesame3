"""Build only the reviewed integration, ignoring local edits and untracked files."""

import subprocess
from argparse import ArgumentParser
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZipInfo

REV = "90ce207db467896735fd0075d06f91dbc6b655d9"
ROOT = "custom_components/sesame_ble/"
VENDOR = ROOT + "_vendor/pysesame_os3/"


def git(*args):
    return subprocess.check_output(
        ["git", "--no-replace-objects", *args], cwd=Path(__file__).resolve().parents[1]
    )


def build(wheel):
    if (
        sha256(wheel).hexdigest()
        != "075f7be3a72a3fe492516e496b6e4bc8af1783ee8b54852b74d8a0b158b9d60a"
    ):
        raise SystemExit("Unapproved protocol wheel: SHA256 mismatch")
    return _bundle(REV, wheel)


def _bundle(revision, wheel):
    files = {ROOT + "LICENSE": git("show", revision + ":LICENSE")}
    paths = git("ls-tree", "-r", "--name-only", revision, ROOT)
    for path in paths.decode().splitlines():
        data = git("show", revision + ":" + path)
        if path.endswith(".py"):
            data = data.replace(
                b"from pysesame_os3 import ",
                b"from ._vendor.pysesame_os3 import ",
            )
        files[path] = data

    with ZipFile(BytesIO(wheel)) as source:
        for name in ("__init__.py", "registration.py", "py.typed"):
            files[VENDOR + name] = source.read("pysesame_os3/" + name)
        files[VENDOR + "LICENSE"] = source.read(
            "pysesame_os3-0.6.0.dist-info/licenses/LICENSE"
        )

    result = BytesIO()
    with ZipFile(result, "w") as bundle:
        for path, data in sorted(files.items()):
            # Fixed DOS epoch, Unix regular files, no compressor version dependency.
            # HACS extracts directly into custom_components/sesame_ble.
            info = ZipInfo(path.removeprefix(ROOT))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            bundle.writestr(info, data)
    return result.getvalue()


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    payload = build(args.wheel.read_bytes())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(payload)
    print(sha256(payload).hexdigest(), args.output)
