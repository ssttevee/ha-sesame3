"""Build only the reviewed integration, ignoring local edits and untracked files."""

import subprocess
from argparse import ArgumentParser
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZipInfo

REV = "a44572e9f5693126447183158a2499e8738a04e6"
ROOT = "custom_components/sesame_ble/"
VENDOR = ROOT + "_vendor/sesame_protocol/"


def git(*args):
    return subprocess.check_output(
        ["git", "--no-replace-objects", *args], cwd=Path(__file__).resolve().parents[1]
    )


def build(wheel):
    if (
        sha256(wheel).hexdigest()
        != "e3c18b2348c8e534c927a41eb632c34fcf6e9cdd813bca28f20d3cd6b32a4192"
    ):
        raise SystemExit("Unapproved protocol wheel: SHA256 mismatch")
    files = {ROOT + "LICENSE": git("show", REV + ":LICENSE")}
    for path in git("ls-tree", "-r", "--name-only", REV, ROOT).decode().splitlines():
        data = git("show", REV + ":" + path)
        if path.endswith(".py"):
            data = data.replace(
                b"from sesame_protocol import ",
                b"from ._vendor.sesame_protocol import ",
            )
        files[path] = data

    with ZipFile(BytesIO(wheel)) as source:
        for name in ("__init__.py", "py.typed"):
            files[VENDOR + name] = source.read("sesame_protocol/" + name)
        files[VENDOR + "LICENSE"] = source.read(
            "sesame_protocol-0.1.0.dist-info/licenses/LICENSE"
        )

    result = BytesIO()
    with ZipFile(result, "w") as bundle:
        for path, data in sorted(files.items()):
            # Fixed DOS epoch, Unix regular files, no compressor version dependency.
            info = ZipInfo(path)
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
