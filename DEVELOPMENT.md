# Developing Sesame BLE

For installation and operation, see the [user manual](README.md). This is a local-push Home Assistant integration, domain `sesame_ble`. The integration owns Bluetooth connections and Home Assistant policy. [pysesame-os3](https://github.com/ssttevee/pysesame-os3) implements the transport-independent OS3 protocol. An active proxy transports Bluetooth; it doesn't need the protocol or a copy of the lock key.

## Boundaries and invariants

### Discovery and credentials

- The manifest matches connectable advertisements for manufacturer `0x055A`, model bytes 5, 7 and 16. The fixed uppercase Bluetooth address identifies the entry across routes. Discovery is unauthenticated: neither a UUID nor the registration flag proves ownership. A reset unit can look new. Discovery review never claims a lock. A lost registration response could leave the owner without a usable key.
- `config_flow.py` and `credentials.py` separate identity matching from key verification. Match shares against advertised model and UUID, not RSSI. Reject unregistered advertisements. A manually entered secret still requires authenticated status. Reconfiguration takes exclusive access without interrupting a pending command and only replaces a verified key.
- Share URLs use standard Base64: preserve literal `+` and decode escapes once. Accept owner/manager levels 0 and 1, not guest level 2. A bare `sk` lacks the role marker. The 39-byte payload contains model (1), secret (16), public field (4), index (2) and UUID (16). See the [Android encoder](https://github.com/CANDY-HOUSE/SesameSDK_Android_with_DemoApp/blob/214b5c5bf449224efffc1c293b23ffde8dbf3eab/app/src/main/java/co/candyhouse/app/tabs/devices/ssm2/setting/KeyQrCodeFG.kt) and [iOS URL handling](https://github.com/CANDY-HOUSE/SesameSDK_iOS_with_DemoApp/blob/feea7d9d0063c1694c5afe931eac67cbff14f451/SesameUI/Shared/Extensions/URL%2BSesame2.swift). Synthetic fixtures in `tests/test_qr.py` don't certify current app exports.
- Core stages uploads. Consume submitted files with `process_uploaded_file` on the executor, including failures. Decode one at a time with Pillow. The reader targets one upright byte-mode QR (versions 3–12, at least three pixels per module). PNG and JPEG inputs are limited to 5 MiB, 100–4096 pixels per side and 6 million pixels. Strip metadata before decoding, bound chunk/scan and finder work and reject extra finder patterns. Protected 10-minute shares are unsupported; never resolve them remotely. `qrcode` is test-only. Keep the parsed key in the flow for up to ten minutes after a transient error or malformed address. Address validation must not extend an existing deadline. Pin a held manual key to an observed peer, not an unresolved address. Recheck the share identity after address edits. Track rejected key digests only within the flow. Never put it in form defaults. Recognize a repeated file selector value by digest rather than reopening a consumed upload. Store no share URL, image or name. Treat config entries as secrets. Masking an input is not storage encryption.
- Explicit offline opt-in stores `pending_uuid` (wire bytes as hex, or null for a manual MAC without a sighting). An addressless share uses a temporary model/UUID identifier until one registered address matches. Resolve before registering the device or any non-health entities. A pending entry raises a Repair. Require the same unique advertisement before connecting, before login and at first status. Keep the probe separate from the writable link; promote it only after authenticated status, removing the temporary identity constraint. Reconfigure and reauth use the same exclusive slot and cannot defer replacement. Two consecutive login authentication failures persist `verification_rejected` for pending keys and pause BLE for HA reauth. A timeout or silent disconnect is not a key verdict. Successful correction clears both markers without replacing the entry.
- Keep setup, access policy, position capture and timer verification in native config/options flows. Do not expose Touch credential management: service inputs can reach events and traces. Accessory sessions only write login packets. Counts are aggregate pushes, not a credential inventory.

### Passive connection diagnostics

- `sensor.Health` uses `<entry_id>_<key>` so an addressless entry can register diagnostics without a Bluetooth device. The resolution reload attaches those same entities to the real device. Existing IDs stay address-based. Health listeners write changed values only, independently of status and settings. Connection state is the only new sensor enabled by default.
- `Link.open` reports connecting after route resolution and authenticating before notifications. Only publishing a fresh authenticated status (after promotion for a pending probe) sets connected and clears the failure streak. Link invalidation records the first terminal cause; deliberate closes do not increment failures. The UTC retry timestamp uses the worker's actual backoff delay, clears when sleep ends and is omitted for suspended authentication. Discovery checks aren't scheduled BLE retries.
- `radio.Radio` registers an address-specific **PASSIVE** callback, including non-connectable observations. Core can suppress callbacks for unchanged payloads. At setup, on callbacks, before expiry and on download, merge `async_last_service_info` for Core’s preferred source with dated scanner rows by source. Older remote scanners may supply `_discovered_device_timestamps`. Never date an undated row at read time; this can undercount receivers. Treat the -127 RSSI sentinel as unknown without dropping the observation.
- The 30-second coalescing timer rechecks only Core’s in-memory caches, even after all samples expire, so identical packets can reappear without a callback. Each sample expires after 120 monotonic seconds. Downloads do not trigger entity writes. No device or proxy requests are made. Unload cancels the subscription and timer.
- Command timing starts immediately before `_execute` writes and ends at the protocol's matching `Reply`, including refusal. It excludes login, calibration, contact reports, position confirmation and settings readback. Never interpret a timing sample as success. The download allowlist excludes timestamps, commands, position, addresses and exception text. Receiver rows use only signal and a nullable match against the actual connected scanner. Failure history is a five-item in-memory deque of fixed categories.

### Why QR errors are conditional

The [vendor API documentation](https://github.com/CANDY-HOUSE/API_document/blob/22f77e7f9ecfe3e6185dd3b8bc80d94e409bf5f8/docs/en/SesameOS3/bizapi_members.md#L1098-L1136) defines `isSecure` on the generation request, not as a field in the returned URL. The [app generator](https://github.com/CANDY-HOUSE/biz.candyhouse.co/blob/881d7e981be37d292da07bc8c9d28b0d146548ac/src/components/MobileDeviceShareQRCode.js#L52-L96) renders the server's `qrToken` for either setting. The [scanner](https://github.com/CANDY-HOUSE/biz.candyhouse.co/blob/881d7e981be37d292da07bc8c9d28b0d146548ac/src/components/AppHomeRuntime.js#L183-L207) checks `t=sk` and a nonempty `sk` before redemption. Those also occur in ordinary shares. None documents a distinct encrypted marker.

In two observed pairs, the 10-minute links had only `t=sk` and a nonempty `sk` after `ssm://UI?`, unlike the local shares. Use that exact shape (either order, no duplicate or extra fields, including `l` or `n`) only to select an error. Check URL syntax, not the opaque payload. Reject before key decoding, clear any held attempt and never try BLE or deferred setup. A truncated local URL could match, and future protected URLs could differ. Neither QR version, token length, screenshot controls nor a decode failure establishes encryption. Keep [local import guidance](README.md#why-turn-off-qr-encryption) in the form description; errors are plain text.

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

## Reproduce the pinned 0.8.4 asset

`tools/build_lab.py` reads component files and LICENSE from `9fe9d830a6852d3a5bbc0a71131679811f76c79e`, **not HEAD**. It checks the wheel digest, bundles the package and license under `_vendor/pysesame_os3`, rewrites protocol imports in the archive and writes a flat, deterministic ZIP. This builds locally without publishing.

```sh
export LAB_ZIP="$PWD/dist/sesame_ble.zip"
.venv-lab/bin/python tools/build_lab.py "$WHEEL" "$LAB_ZIP"
printf '%s  %s\n' 3c5b022d5056dbd28feaa7bac8f3d9d0451e29686ddb533206394f30f3362f58 "$LAB_ZIP" | sha256sum -c -
```

`tools/test_lab.py` compares the pinned archive against the checkout. Run the release test from a clean checkout of the `0.8.4` tag with the wheel and ZIP paths exported above:

```sh
.venv-lab/bin/python -B tools/test_lab.py -v
```

The release test compares two builds with the supplied ZIP, checks every member and rejects a modified wheel. For the optional restart/upgrade test, place the approved `dist/sesame-ble-haos-0.5.0-fd6a869.zip` in the matching checkout and run `tools/test_upgrade.py` with the lab interpreter there. It verifies the previous digest, replaces only the component and checks stored identities, options and login-only writes across Core processes.
