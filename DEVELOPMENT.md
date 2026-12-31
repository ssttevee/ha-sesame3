# Developing Sesame BLE

For installation and operation, see the [user manual](README.md). This is a local-push Home Assistant integration, domain `sesame_ble`. The integration owns Bluetooth connections and Home Assistant policy. [pysesame-os3](https://github.com/ssttevee/pysesame-os3) implements the transport-independent OS3 protocol. An active proxy transports Bluetooth; it doesn't need the protocol or a copy of the lock key.

## Boundaries and invariants

### Discovery and credentials

- The manifest matches connectable advertisements for manufacturer `0x055A`, model bytes 5, 7 and 16. The fixed uppercase Bluetooth address identifies the entry across routes. Discovery is unauthenticated: neither a UUID nor the registration flag proves ownership. A reset unit can look new. Discovery review never claims a lock. A lost registration response could leave the owner without a usable key.
- `config_flow.py` and `credentials.py` separate identity matching from key verification. Match shares against advertised model and UUID, not RSSI. Reject unregistered advertisements. A manually entered secret still requires authenticated status. Reconfiguration takes exclusive access without interrupting a pending command and only replaces a verified key.
- Share URLs use standard Base64: preserve literal `+` and decode escapes once. Accept owner/manager levels 0 and 1, not guest level 2. A bare `sk` lacks the role marker. The 39-byte payload contains model (1), secret (16), public field (4), index (2) and UUID (16). See the [Android encoder](https://github.com/CANDY-HOUSE/SesameSDK_Android_with_DemoApp/blob/214b5c5bf449224efffc1c293b23ffde8dbf3eab/app/src/main/java/co/candyhouse/app/tabs/devices/ssm2/setting/KeyQrCodeFG.kt) and [iOS URL handling](https://github.com/CANDY-HOUSE/SesameSDK_iOS_with_DemoApp/blob/feea7d9d0063c1694c5afe931eac67cbff14f451/SesameUI/Shared/Extensions/URL%2BSesame2.swift). Synthetic fixtures in `tests/test_qr.py` don't certify current app exports.
- Core stages uploads. Consume submitted files with `process_uploaded_file` on the executor, including failures. Decode one at a time with Pillow. The reader targets single byte-mode QR versions 5–12, at least three pixels per module, 100–2048 pixels per side and at most 2 MiB. `qrcode` is test-only. Store the address, secret and available model, not the share URL, image, name or UUID. Treat config entries as secrets. Masking an input is not storage encryption.
- Keep setup, access policy, position capture and timer verification in native config/options flows. Do not expose Touch credential management: service inputs can reach events and traces. Accessory sessions only write login packets. Counts are aggregate pushes, not a credential inventory.

### Session and command semantics

- Resolve a connectable route per session. Select the matching FD81 write characteristic with the highest GATT handle. Allow 30 seconds for login and first status, five seconds for incomplete frames and 5–60 seconds for reconnect backoff. A disconnect invalidates live state until the next authenticated status.
- Check Bleak's local `is_connected` flag every ten seconds after login to catch missed callbacks. This is not a radio heartbeat. A silent notification stall or a backend that still reports connected can leave stale state. Do not infer the active route from sightings. **Connected Bluetooth source** depends on private scanner tracking and can expose an adapter address in history. **Reconnects** counts successful sessions after the first. It and **Last authenticated status** reset on reload.
- Serialize commands, reject overlap and never retry writes automatically. A motor command needs acceptance and fresh matching status in either order within 15 seconds, including the write. Show travel only for observed movement toward the requested calibrated endpoint inside the interval, with neither endpoint flag set. Suppress direction on stop, fault, conflicting evidence or changed settings. Position alone is not confirmation.
- `motor_critical` (`0x08`) faults a pending command even at the requested endpoint. `clutch_failed` (`0x01`) leaves it unconfirmed. A later clear cannot rescue that command. `low_battery` (`0x20`) is independent of estimated percentage. The [ESP32 status layout](https://github.com/CANDY-HOUSE/SesameSDK_ESP32_with_DemoApp/blob/3ee9ceb9a392bf1cfabdd9608034523d3cdf2ff8/main/sesame/ssm.h#L29-L40) doesn't establish a unique jam indication. Voltage is per cell; position uses signed device units.
- Auto-lock uses [app presets](https://github.com/CANDY-HOUSE/SesameSDK_Android_with_DemoApp/blob/cfb0426bdcf093255e9443fb8771a0012adacff4/sesameApp/src/main/java/co/candyhouse/app/ble/LockSettings.kt#L111-L115) and zero for off. Require recognized settings, acceptance and fresh matching readback. Clock sync sends whole UTC Unix seconds only on request. Acknowledgement is not RTC verification.
- Calibration reserves the connection for up to two minutes. Require fresh stopped, fault-free samples and explicit approval. Verify both endpoints in a new session. For a post-close delay write, verify five seconds and an unchanged ordinary timer on a fresh login before committing the sensor mapping. A cancelled flow cannot roll back a device write.
- Forward only real open/closed transitions. Ignore restored, unknown, unavailable, initial and attribute-only updates. While busy, only a still-current edge under one second old can be dispatched. Reopening supersedes an unsent close, never an issued write. Do not queue offline reports or forward if the delay no longer reads five seconds.
- Live events don't imply attribution. Don't fetch, upload or delete history. The [Android](https://github.com/CANDY-HOUSE/SesameSDK_Android_with_DemoApp/blob/cfb0426bdcf093255e9443fb8771a0012adacff4/sesameSdk/src/main/java/co/candyhouse/sesame/ble/os3/base/CHSesameOS3LockBase.kt#L148-L168) and [iOS](https://github.com/CANDY-HOUSE/SesameSDK_iOS_with_DemoApp/blob/73ab5c103531b2d09597396b77a9456cf76f8de2/Sources/SesameSDK/Ble/SesameOS3/CHSesameOS3LockBase.swift#L100-L126) sync paths explicitly delete after upload. They don't establish that reads alone leave another client's sync unaffected.

## Prepare a reproducible test environment

Use a workstation with Linux, Git history, CPython 3.14 and `uv`, not HAOS. Start in a clean integration checkout with a clean protocol checkout at `../sesame-protocol`. Use the same shell throughout. Dependency installation needs network access or a populated cache. The build inputs match [the workflow](.github/workflows/check.yml).

```sh
set -eu
test "$(git -C ../sesame-protocol rev-parse HEAD)" = 07dc9a4767901cace291631ae21837c1ef77868b
uv venv --python 3.14 .venv-build
uv pip install --python .venv-build/bin/python setuptools==84.2.1 build==1.6.1
SOURCE_DATE_EPOCH=1700000000 .venv-build/bin/python -m build --wheel --no-isolation ../sesame-protocol
export WHEEL="$PWD/../sesame-protocol/dist/pysesame_os3-0.6.0-py3-none-any.whl"
printf '%s  %s\n' 075f7be3a72a3fe492516e496b6e4bc8af1783ee8b54852b74d8a0b158b9d60a "$WHEEL" | sha256sum -c -
uv venv --python 3.14 .venv-lab
uv pip install --python .venv-lab/bin/python -r requirements-test.txt
uv pip check --python .venv-lab/bin/python
```

`requirements-test.txt` pins Core 2026.12.2 for reproducibility, not the branch's 2025.3.0 installer minimum. Leave the protocol **uninstalled** in `.venv-lab`. The manifest has no pip requirements. Core supplies Bluetooth dependencies and Pillow. For unbundled development, the interpreter needs the local protocol package on its import path. Copying the source directory alone isn't an installation.

## Test source and committed HEAD

```sh
PYTHONPATH="$WHEEL" .venv-lab/bin/python -B -m unittest discover -s tests -v
.venv-lab/bin/python -B tools/check_compat.py -v
```

The first command tests working files. The second bundles committed `HEAD` in memory twice with the trusted wheel, compares contents with the working tree and tests source and extraction separately. Commit component changes before that check. It does not update release pins or produce a release asset.

The suite uses real Core registries, config flows, services and temporary configs with synthetic Bluetooth advertisements, routes and GATT peers. It doesn't operate hardware or test authenticated installer screens. `tools/runtime.py` checks module origin, Core version and unique matching test inventories, rejects skips and expected failures, and restricts network and subprocess operations. `tests/test_operations.py` reads the first YAML block after **Core 2025.3.0 fallback** in the README. Preserve that marker and exercise the example when editing it.

## Reproduce the pinned 0.7.1 asset

`tools/build_lab.py` reads component files and LICENSE from `4a0d43b22712e0389a81d3493bbd48139ee62aca`, **not HEAD**. It checks the wheel digest, bundles the package and license under `_vendor/pysesame_os3`, rewrites protocol imports in the archive and writes a flat, deterministic ZIP. This builds locally without publishing.

```sh
export LAB_ZIP="$PWD/dist/sesame_ble.zip"
.venv-lab/bin/python tools/build_lab.py "$WHEEL" "$LAB_ZIP"
printf '%s  %s\n' 78134b7ae789e4bd8ac0b4cbf17033f324b5e0219e6fe08e38b261ed6ce162cd "$LAB_ZIP" | sha256sum -c -
```

`tools/test_lab.py` compares the pinned archive against the checkout, so running the full release test on a divergent branch fails by design. Use a separate clean tree with matching component files, tests and builder pins. The following creates one under `dist` using the same absolute wheel and ZIP paths:

```sh
export LAB_PYTHON="$PWD/.venv-lab/bin/python"
git worktree add --detach dist/check-071 978e90c43aa9ab2a7fd0349d9da64d7eb3627a41
(cd dist/check-071 && "$LAB_PYTHON" -B tools/test_lab.py -v)
git worktree remove dist/check-071
```

The release test compares two builds with the supplied ZIP, checks every member and rejects a modified wheel. For the optional restart/upgrade test, place the approved `dist/sesame-ble-haos-0.5.0-fd6a869.zip` in the matching checkout and run `tools/test_upgrade.py` with the lab interpreter there. It verifies the previous digest, replaces only the component and checks stored identities, options and login-only writes across Core processes.
