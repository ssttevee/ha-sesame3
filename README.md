# ha-sesame3 · Sesame BLE for Home Assistant

Control a Sesame 5, 5 Pro or 5 US locally using Home Assistant Bluetooth or an active ESPHome Bluetooth proxy. Lock and battery updates arrive over Bluetooth without polling. No hub or cloud account is needed for daily use.

## Install Sesame BLE

**Minimum: Home Assistant Core 2025.3.0.** Use a current supported patch. The published **0.7.1** tag still requires Core **2026.12.2** in `hacs.json`. Until a new release includes the lower minimum, use the [manual ZIP instructions](#build-the-hacs-release-asset-sesame-ble-071) on older Core. Only the release asset **`sesame_ble.zip`** bundles `pysesame-os3`; no pip step is needed. Do not use GitHub source archives.

1. Add `https://github.com/ssttevee/ha-sesame3` as an **Integration** using the installer for your Core version:
   - **2026.11 and later:** Open **Settings → [Marketplace](https://www.home-assistant.io/integrations/marketplace/) → Add from link**. Connect GitHub if prompted, paste the URL and choose **Add**. Core blocks standalone HACS.
   - **2025.3 through 2026.10:** Set up a [standalone HACS](https://www.hacs.xyz/docs/use/download/download/) version compatible with your Core. Open **HACS → ⋮ → Custom repositories**, paste the URL, choose **Integration** and select **Add**.
2. Open **Sesame BLE**, install the release, then restart Home Assistant. Keep existing entries when upgrading.
3. Open **Settings → Devices & services → Add integration → Sesame BLE** or use the Bluetooth discovery card. Enter the local secret or [import an owner or manager share](#configuration) from the Sesame app. The printed device QR is not a key.
4. Keep the door open and the bolt clear while checking lock state and operation. Use read-only monitoring if you only want status.

| Core | Compatibility checks (synthetic BLE) |
| --- | --- |
| Before 2025.3.0 | Unsupported; 2025.2.5 lacks a required entity platform API |
| 2025.3.0 | Extracted ZIP and standalone HACS 2.0.5 with candidate metadata; use the [state trigger](#automation-events) |
| 2026.7.0 and 2026.10.4 | ZIP runtime and native event trigger verified |
| 2026.12.2 (Python 3.14) | Modern test pin for source and extracted package, not the runtime minimum |
| Later releases | Not yet verified |

These are test points, not a guarantee for every Core/HACS pairing. Installer checks did not cover the authenticated UI or built-in Marketplace.

## Scope

Requires a provisioned OS3 lock and an existing local credential. The **Sesame 5 US** was tested on hardware. Sesame 5 and 5 Pro have simulated coverage only. First-time registration and guest keys are not supported. The [Python protocol library](https://github.com/ssttevee/pysesame-os3) is bundled in the release.

## Virtual Open Sensor (optional, off by default)

**Not a safety interlock.** A missed open or reopen can let the bolt extend while the door is open. A missed close can leave it unlocked indefinitely. Keep a physical way in. Do not rely on this feature to secure a door or prevent motor movement.

1. With the mechanism clear, check the contact in Developer Tools → States. Use a reliable `binary_sensor` for this door only: `on` must mean open and `off` closed. Do not use an inverted, stale or unrelated sensor. Check for competing automations, accessories and ordinary auto-lock. Change the ordinary timer separately if appropriate; this feature never does that.
2. Choose **Configure → Door sensor**, then select the entity. Review the ordinary timer and raw post-close setting (65535 was the original raw value on one test lock, not a recommended delay). Confirm only if you want a persistent **5-second** device delay. If the current login already shows 5, confirmation saves the mapping without writing to the lock.
3. Otherwise, with the door open and bolt clear, turn by hand and approve within **20 seconds** of a fresh, stopped, fault-free reading. HA writes once. Leave the dialog open: reconnect and verification are automatic for up to **5 minutes**. HA saves only after a fresh authenticated login shows 5 and the same ordinary timer. Closing, expiry or failure leaves the mapping unchanged but **does not undo the write**. Inspect the lock and verify both settings before reopening setup. Do not repeat a write to resolve an uncertain result.
4. To change the source, repeat setup. To remove it, **clear the field and submit**. Read-only pauses an existing mapping; turning read-only off resumes it for future changes only. Neither action restores the previous device delay, clears a prior open report nor cancels a running timer. Verify settings independently in the manufacturer app. Remove the mapping before calibration.

HA forwards transitions, not lock commands. The lock owns the countdown. A snapshot is not a transition: startup, reload, reconnect, sensor selection, attribute changes and transitions into or out of restored, unknown or unavailable states do not send a report. While the link is busy, only a still-current edge less than one second old may be dispatched. A reopening supersedes an unsent close, but cannot retract a write. Offline, expired, superseded or uncertain reports are never replayed. Forwarding also stops if the lock no longer reports a 5-second setting. Sensor-side delays or incorrect readings may be indistinguishable from real changes.

**After a gap or when offline:** inspect the actual door and bolt. Keep clear of possible delayed motion. If safe, close and secure the door manually and verify it physically. Check the sensor, connection, device timers and other controllers before relying on future changes. Do not toggle a helper to manufacture a close or assume reconnect repaired the state.

**Bench evidence (0.7.0):** A Pi running HA mapped a temporary REST `binary_sensor` to one detached Sesame 5 US, not a physical door contact. Setup timed out at 55 seconds and the lock was still unavailable 53 seconds into the next observation. A later authenticated login showed ordinary 0 and post-close 5, with no mapping saved. Reopening setup saved it without a second write.

With a repeated `off` 2 seconds after close, HA reported locked 6.572 seconds after the original close. Reopening after 3 seconds left it unlocked for the 9-second observation; the next close produced a locked report after 6.429 seconds. Unavailable → `off` and a reload with a closed snapshot each left it unlocked for 9 seconds of observation. After reload, a fresh open/close produced a locked report after 6.434 seconds. Cleanup restored the original timers (0/65535), verified on login.

**0.7.1:** On the same hardware, the HA API accepted a read-only check at 62 seconds after reconnecting at about 28 seconds. Fresh closes produced locked reports after 6.37–6.44 seconds. Reopening cancelled the observed countdown. After a separate 71.5-second reload gap the lock reported unlocked. These are status timings, not proof of contact receipt or physical security. There was no visibility during disconnects. A physical door sensor and frontend rendering were not tested.

## Experimental Touch monitoring · hardware UNTESTED

With Bluetooth enabled, choose Add Integration → Sesame BLE → **Enter local key**. Enter the accessory's own fixed MAC and existing 32-digit hex local secret (not a PIN or lock key). Check **Touch monitoring** and submit. Requires a matching connectable advertisement and authenticated status. No auto-discovery, share import, registration or pairing for Touch. Disable or remove the entry to stop monitoring; this never deletes device credentials.

Touch (10), Touch Pro (9), Touch 2 (25) and Touch 2 Pro (26) expose card and fingerprint counts, plus optional reported voltage. Only Pro models expose a passcode count. These are aggregate status pushes, not verified inventory or live access events. HA may record counts and their timing. No lock controls, credential lists, names, PINs or biometric records. A connection slot is required. Only login writes are sent, even after reconnect or options changes.

Use the manufacturer app for credential changes. The protocol's experimental Pro add/delete operations are deliberately **not** exposed: HA service inputs can reach events and automation traces, and a masked form does not guarantee redaction. No PIN input, action, panel or credential synchronization. Hardware and firmware variants are unverified; see the protocol README for wire references and assumptions.

## Offline compatibility check (development HEAD)

Use the matching pysesame-os3 sibling checkout. From the integration root with committed integration changes, a populated uv cache and the clean `.venv-lab` described below, run:

```sh
(cd ../sesame-protocol && SOURCE_DATE_EPOCH=1700000000 uv build --offline --wheel --out-dir dist/candidate)
WHEEL=../sesame-protocol/dist/candidate/pysesame_os3-0.6.0-py3-none-any.whl .venv-lab/bin/python -B tools/check_compat.py -v
```

Use only a trusted local build. The candidate check runs pinned Core against source with that wheel and a temporary extraction of HEAD without a top-level protocol. It requires identical unique test IDs and no skips or expected failures. It does not update release pins or write a deployable archive.

For existing keys, discovery and credential checks reject unregistered advertisements without connecting. Setup checks the model and UUID again when a newer advertisement is available. Manual hex entry without advertising data still requires a verified login. Neither discovery nor reauthentication claims a device.

## New or physically reset locks

**Review only, not app-free registration.** Open the Bluetooth discovery card with the lock in your possession, isolated from similar units. Check the model and address independently. A printed label, QR identifier or Bluetooth advertisement is not a credential or proof that you own a lock. Only confirm if authorized. This checks the latest discovery data again; it does not connect, save a key, claim, reset, calibrate or move the lock. Cancel if uncertain. The manufacturer registration flag cannot distinguish a factory-new unit from a reset one.

The SDKs return the lock public key **after** the registration request. A lost reply could leave the lock registered with no recoverable owner key. Saving a client key before sending isn't enough. See `sesame-protocol/REGISTRATION.md` in the sibling project for source links and the safety requirements. This integration has no automatic retry or resume for registration.

- Use manufacturer setup first. Keep a physical way in, the door open and the mechanism clear. Import the current local key (Reconfigure for the same device). After verified login, use Configure for manual calibration below. Nothing starts automatically.
- If registration was interrupted elsewhere, do not retry or reset based on discovery. Check with the owner or manufacturer support. If you own the lock and cannot recover a current key, follow the manufacturer's physical reset and setup instructions for your model. Do not rely on old keys or backups afterward. Recalibrate and make a new encrypted backup.
- Keep the original owner credential in a password manager. HA has no key export here. The config entry contains the local secret; protect the host and never share `.storage`, share links, packet logs or backup files. After verified import or key changes, make an **encrypted** Home Assistant backup under Settings → System → Backups. Keep a separate offline copy of the emergency kit (including its encryption key) away from the backup. Verify recovery in isolation with Bluetooth and automations disabled. Restore only a trusted backup matching the current registration.
- Removing the integration, deleting a backup or changing HA access does not revoke copies of the lock credential. For lost or exposed keys use the manufacturer's ownership and revocation procedure. Account for other users, old backups, physical access and recalibration before considering a physical reset.

## Manual calibration

After authentication, **Configure → Device information** shows the model, address, connection, access, door sensor and available stored positions. If you intend to allow control, first turn off read-only under **Configure → Access** and save separately. This resumes any configured door forwarding. Remove the mapping, keep the door open, disable device auto-lock and pause automations before opening **Configure → Calibrate positions**. Calibration doesn't operate the motor or change the timer. Other controllers and the device itself can still move the lock.

1. **Locked position:** turn by hand to fully locked and submit when stopped. Move away and back if already there.
2. **Unlocked position:** turn fully to unlocked, stop and submit. Each capture needs a new stopped, fault-free reading within 20 seconds.
3. **Save:** review both signed positions (either direction is valid), leave the lock unlocked and explicitly approve within 20 seconds of movement. Close before approval to cancel. Capture reserves this connection against HA motor, timer and clock commands for up to two minutes; disconnect or expiry invalidates the samples.

Confirmation sends one settings write. Leave the dialog open: HA reconnects and checks both positions automatically in a fresh authenticated session. Closing cannot undo a write. A timeout, disconnect or mismatch can leave the outcome unknown; don't assume the previous settings survived or blindly repeat the write. Verify manually with the door open before restoring automations. No hardware validation yet.

## Build the HACS release asset (Sesame BLE 0.7.1)

Build on the workstation, **not** on HAOS. Use a Git checkout with `4a0d43b22712e0389a81d3493bbd48139ee62aca` in its history, Python 3.14 and the exact local wheel below. The builder reads integration files and LICENSE from that commit, not the working tree. It verifies the wheel SHA256 before opening it, copies its package and license under `_vendor/pysesame_os3`, and rewrites only the integration's protocol imports in the ZIP. Core and its Bluetooth integration supply the other dependencies. For a future authorized release, the tag must match the manifest version and its release asset must be named exactly as in `hacs.json`. The build does not publish anything.

```sh
set -eu
export WHEEL=${WHEEL:-../sesame-protocol/dist/pysesame_os3-0.6.0-py3-none-any.whl}
export LAB_ZIP=dist/sesame_ble.zip
python3 tools/build_lab.py "$WHEEL" "$LAB_ZIP"
printf '%s  %s\n' 78134b7ae789e4bd8ac0b4cbf17033f324b5e0219e6fe08e38b261ed6ce162cd "$LAB_ZIP" | sha256sum -c -
```

To test the ZIP, use a **fresh**, separate environment without the protocol wheel. The offline commands require a populated uv cache for `requirements-test.txt` and an installed Python 3.14. Run in the same shell:

```sh
uv venv --offline --python 3.14 .venv-lab
uv pip install --offline --python .venv-lab/bin/python -r requirements-test.txt
uv pip check --offline --python .venv-lab/bin/python
.venv-lab/bin/python tools/test_lab.py -v
```

The test compares two builds and the supplied ZIP, checks every member and rejects a modified wheel. It runs the existing synthetic BLE suite in a temporary extraction, redirecting only the test fixture's protocol import. The child interpreter checks the Core version and module origin and rejects top-level protocol installs, Python socket connections and subprocess launches except local `/sbin/ldconfig -p` and `uname -p` probes.

With the previous approved `dist/sesame-ble-haos-0.5.0-fd6a869.zip` available, run `.venv-lab/bin/python -B tools/test_upgrade.py`. This checks the previous hash, installs it into an empty temporary Core config, creates a synthetic read-only entry and replaces only the component with the rebuilt asset. A separate Core process checks stored entry, device and entity identities, options and login-only writes.

**Manual install or upgrade:** Back up HA and keep any prior `sesame_ble` directory outside `custom_components`. Verify the ZIP hash after transfer. Unlike the previous lab ZIP, this archive is **flat**. Extract into an empty staging folder named `sesame_ble`, then move the whole folder, including `_vendor`, to `/config/custom_components/sesame_ble`. Do not merge versions or replace other integrations. Check that `manifest.json` is directly inside `sesame_ble`. Restart Core, confirm Bluetooth is enabled and follow Configuration below. No pip step is needed on HAOS.

**Rollback:** Disable the lab entry (remove it in the UI before deleting files if uninstalling). Move the lab directory out of `custom_components`, restore the previous directory if present and restart Core. Re-enable any previous entry once its integration is restored. If Core cannot start normally, restore the pre-install backup. Protect backups like credentials.

## Reproduce locally (unbundled source)

Use Linux, CPython 3.14 (tested 3.14.9) and `uv`. Build pysesame-os3 in a clean checkout of `../sesame-protocol` at `07dc9a4767901cace291631ae21837c1ef77868b` using setuptools 84.2.1, build 1.6.1 and `SOURCE_DATE_EPOCH=1700000000 python -m build --wheel --no-isolation`. Set `WHEEL` if stored elsewhere. Ordinary HA dependencies come from the Python index; the protocol package does not.

```sh
set -eu
WHEEL=${WHEEL:-../sesame-protocol/dist/pysesame_os3-0.6.0-py3-none-any.whl}
printf '%s  %s\n' 075f7be3a72a3fe492516e496b6e4bc8af1783ee8b54852b74d8a0b158b9d60a "$WHEEL" | sha256sum -c -
uv venv --python 3.14 .venv-test
uv pip install --python .venv-test/bin/python -r requirements-test.txt "$WHEEL"
uv pip check --python .venv-test/bin/python
.venv-test/bin/python -m unittest discover -s tests -v
```

Tests start real Core registries, load the custom manifest and exercise the discovery matcher, config flows, platforms, state machine, lock service and unload in temporary config directories. Bluetooth discovery input, route selection and GATT peers are synthetic; no scanner or live adapter is started. Core's standard custom-integration warning is expected.

## Local development setup

For a separate disposable Core development instance, install the verified wheel in **the interpreter running Core** (`uv pip install --python /path/to/core/bin/python "$WHEEL"`), place `custom_components/sesame_ble` under that instance's `config/custom_components/` and restart Core. The manifest intentionally leaves `requirements` empty: Bluetooth supplies Bleak and bleak-retry-connector, and Core must not try to fetch a similarly named protocol package. Reinstall the local wheel if the environment is replaced. Copying the folder alone is insufficient; this is not an HAOS installation method.

## Automation events

Prefer **Event received** (`event.received`) with one of the lock's two event entities. It's available by default from Core **2026.7.0**. On **2026.4–2026.6** it requires the new triggers and conditions feature in Labs. On earlier versions or without Labs, use the state example below.

- **Lock position change** (`locked`, `unlocked`) reports a change between distinct, unambiguous endpoints in one authenticated session. The first known endpoint after setup, reload or reconnect sets a baseline. Both/neither flags, repeated reports and battery changes don't trigger it. A reported position is not a successful command or evidence of who moved the lock, even during a fault.
- **Home Assistant command** (`lock_confirmed`, `unlock_confirmed`) reports a request through this integration only after acceptance and fresh matching status. It can confirm an already-reached position. It does not identify a person or prove the command caused movement. One request can produce both kinds of event; use only one for a single notification.

Example trigger (replace the target with your entity ID):

```yaml
triggers:
  - trigger: event.received
    target:
      entity_id: event.front_door_home_assistant_command
    options:
      event_type: [unlock_confirmed]
```

**Core 2025.3.0 fallback** — replace the entity ID and add your actions. Watch the event timestamp, not the `event_type` attribute: two confirmed unlocks can have the same type. The condition accepts the first event from `unknown` but rejects entity creation, availability recovery and old or restored timestamps.

```yaml
triggers:
  - trigger: state
    entity_id: event.front_door_home_assistant_command
    not_from: unavailable
    not_to: [unknown, unavailable]
conditions:
  - condition: template
    value_template: >-
      {{ trigger.from_state is not none and trigger.to_state is not none
         and not trigger.from_state.attributes.get('restored', false)
         and not trigger.to_state.attributes.get('restored', false)
         and trigger.to_state.attributes.get('event_type') == 'unlock_confirmed'
         and as_timestamp(trigger.to_state.state, 0) > as_timestamp(trigger.from_state.last_changed) }}
```

This guard favors skipping a notification over replaying one. It can miss events during recovery, after a backward clock adjustment or within the same timestamp millisecond. Use `mode: queued` if your actions can overlap.

The last event timestamp stays visible offline. HA can record event times, types and normal entity metadata; these may reveal occupancy. No actor, tag, key, packet or scanner data is added. Observing is passive after login, including when no commands are issued. There is no backfill.

**Why not read history?** The [Android OS3 SDK](https://github.com/CANDY-HOUSE/SesameSDK_Android_with_DemoApp/blob/cfb0426bdcf093255e9443fb8771a0012adacff4/sesameSdk/src/main/java/co/candyhouse/sesame/ble/os3/base/CHSesameOS3LockBase.kt#L148-L168) and [iOS OS3 SDK](https://github.com/CANDY-HOUSE/SesameSDK_iOS_with_DemoApp/blob/73ab5c103531b2d09597396b77a9456cf76f8de2/Sources/SesameSDK/Ble/SesameOS3/CHSesameOS3LockBase.swift#L100-L126) request history with `01`, conditionally upload it and issue a separate delete using the first four bytes as record ID after upload succeeds. This shows explicit deletion in the sync path, not that a read alone leaves firmware queue state or another client's sync unaffected. The integration neither requests nor deletes or uploads history. Live status cannot distinguish a manual turn from app, accessory or automatic operation.

## Bench diagnostics

**Low battery** and **Motor fault** are enabled binary sensors. Use their `on` state to notify: replace the batteries for a low-battery flag; inspect the mechanism and verify position before another command for a motor fault. They mirror authenticated flags, not latched alarms. A clear status clears them. The existing lock and percentage entities keep their unique IDs and attributes.

Enable individual diagnostic sensors on the device page as needed. None polls the lock.

- **Battery cell voltage** converts reported per-cell mV to V (2789 → 2.789 V), not pack voltage. **Mechanical position** is signed device units, not degrees.
- **Session uptime** is the first authenticated status time of this connection, shown as a relative timestamp. A timestamp avoids Core's uptime drift filter hiding quick reconnects. **Connected Bluetooth source** uses only the connected client's tracked scanner (`HaBleakClientWrapper._connected_scanner.source`, private to the tested stack). Missing tracking means unknown, never a nearby advertiser. Enabling it may store an adapter or proxy address in HA history. These four sensors become unavailable on disconnect.
- **Reconnects** counts successful sessions after the first, not attempts. **Last authenticated status** records HA receipt time in UTC. Both survive a drop but reset on entry reload or restart.

Use **Download diagnostics** on the integration entry. The integration reports session readiness, reconnect count, current cell mV and warning flags (null offline), and the last link or command failure category since load, retained after recovery. Check Bluetooth coverage and slots for connection failures; check model and credentials for authentication/protocol failures. A timeout is not proof of a motor fault. The report omits identifiers, entry data, position, timestamps, packets and backend messages. Review HA's own system metadata before sharing.

## Device configuration (locks only)

These controls use pysesame-os3 0.6.0. To test from this checkout with Core dependencies already installed, use `PYTHONPATH=../sesame-protocol/src python -B -m unittest discover -s tests`.

- **Auto-lock delay (seconds)** changes the lock itself, not an HA timer. `off` sends zero. The other choices are the [Sesame 5 app presets](https://github.com/CANDY-HOUSE/SesameSDK_Android_with_DemoApp/blob/cfb0426bdcf093255e9443fb8771a0012adacff4/sesameApp/src/main/java/co/candyhouse/app/ble/LockSettings.kt#L111-L115) from 3 through 3600 seconds. The select shows authenticated mechanical settings only. Missing or unrecognized values stay unknown and block changes. Success requires both acceptance and a new matching settings report, in either order. Firmware that only reports settings on login may apply a change but leave it unconfirmed: check the value after reconnect before acting again.
- **Sync clock** is a one-shot button. Check HA's host clock first. Pressing sends whole UTC Unix seconds; success means the lock acknowledged the command, not independent verification of its RTC. The [OS3 SDK](https://github.com/CANDY-HOUSE/SesameSDK_Android_with_DemoApp/blob/cfb0426bdcf093255e9443fb8771a0012adacff4/sesameSdk/src/main/java/co/candyhouse/sesame/ble/os3/base/CHSesameOS3LockBase.kt#L119-L124) corrects drift over three seconds on login. The [Hub 3 client login](https://github.com/CANDY-HOUSE/SesameSDK_Android_with_DemoApp/blob/cfb0426bdcf093255e9443fb8771a0012adacff4/sesameSdk/src/main/java/co/candyhouse/sesame/ble/os3/hub3/CHHub3Device.kt#L55-L70) does not establish a Hub-to-lock sync schedule. HA does not assume one: no automatic correction at login, heartbeat or periodic writes.

Read-only blocks both controls. Configuration and motor commands share one slot; overlapping requests fail rather than queue. Loss or cancellation never schedules a retry. Tested against synthetic BLE only.

## Configuration

With HA Bluetooth enabled, the discovery card goes straight to credentials for the selected address. Otherwise use **Add Integration → Sesame BLE** and choose **Enter local key** for a 32-digit hexadecimal secret and fixed Bluetooth MAC (colon separated), or **Import share (text or QR)** for an app share. For automatic matching, **leave the address blank**. HA checks local adapters and active Bluetooth proxies for one registered, connectable Sesame with the share's model and UUID. It never picks the strongest signal. The uppercase address identifies the entry across adapters; rotating addresses are unsupported. Setup verifies an authenticated status before saving. Protect HA config entry storage and backups; masking the form does not encrypt storage. Never share keys or packet traces.

If there is no match or no verified status, move the adapter or active proxy closer, close other Bluetooth clients and choose **Retry**. For multiple matches, check the physical lock and wait for stale sightings to clear or **Edit** to supply its known address. Leave both credential fields blank to reuse the key, or enter or upload a replacement. Both paths check Bluetooth and verify the key again.

After a matched new share times out, **Finish later in this dialog** pauses verification. Submit within 10 minutes of the failed attempt. Keep manual setup open. Closing a discovery or reauthentication card does not cancel the flow: you can reopen it before the same deadline. Cancelling the flow, expiry or restart discards the temporary key. There is no saved pending entry, background retry or control before verification. Existing keys are never replaced without verification.

**Import instead of typing (locks only):** Use an existing owner or manager share from the Sesame app, not a device label or guest QR. Choose one input:

- Paste `ssm://UI?t=sk&sk=…&l=…&n=…` or its URL-decoded Base64 `sk` into the password field. Bare `sk` has no role marker; use only a known owner or manager export.
- Or leave the password blank and upload a PNG screenshot cropped to one upright black-on-white QR with no surrounding text. Use a trusted connection to HA. The image must encode the complete share URL, not a raw key. The local reader supports single byte-mode QR versions 5–12, at least three pixels per module, 100–2048 pixels per side and 2 MiB maximum. Some central icons can be recovered; photos, damaged codes, JPEG exports and other layouts may fail. The pinned Android share action can write JPEG bytes under a .png name; that export is rejected. Retry with a fresh cropped PNG screenshot or copy the text with a trusted offline reader. Never open the link or use online QR tools.

Core's file selector stages the file before submission. The integration consumes submitted uploads through `process_uploaded_file` on an executor, including failed attempts. Unsubmitted files remain under Core's cleanup policy. Only one decode runs at a time. No external lookup, native barcode package or pip install on HAOS: the decoder uses Core's Pillow. `qrcode` is for tests only. Delete screenshots and clear the clipboard afterwards. Only the address, local secret and available model number are saved as entry data, never the image, link, shared name or UUID.

**Evidence and limits:** CANDY HOUSE's [Android encoder](https://github.com/CANDY-HOUSE/SesameSDK_Android_with_DemoApp/blob/214b5c5bf449224efffc1c293b23ffde8dbf3eab/app/src/main/java/co/candyhouse/app/tabs/devices/ssm2/setting/KeyQrCodeFG.kt) uses `Uri.Builder`; the [iOS encoder and parser](https://github.com/CANDY-HOUSE/SesameSDK_iOS_with_DemoApp/blob/feea7d9d0063c1694c5afe931eac67cbff14f451/SesameUI/Shared/Extensions/URL%2BSesame2.swift) use URL query items and standard Base64. Preserve literal `+` and decode escapes once. Accept levels 0/1, not guest level 2. For these models the 39 bytes are model (1), secret (16), public field (4), index (2), UUID (16). The model and UUID must match the selected lock’s Bluetooth advertisement before login. Without an advertisement, bring the lock in range or use the hexadecimal secret. The link is not proof of authority: setup still requires authenticated status. The device page shows Sesame 5, 5 Pro or 5 US when identified; older entries without metadata show the family until reconfigured.

These are historical public app sources and independent synthetic fixtures (`tests/test_qr.py`), **not a verified current app export**. Actual app image styling, encoding and compatibility remain untested.

**Read-only monitoring** is optional at setup and under Configure. It blocks calibration and new lock, unlock, auto-lock and clock commands from the UI, services and automations before any command packet is made. Authentication still writes login packets; push updates continue. Changing the option takes effect without reconnecting and cannot undo a command already sent. This is an HA policy, not a limited-privilege key.

**Changing keys and repairs:** Use Reconfigure on the existing entry. Verification briefly interrupts monitoring, waits for exclusive access to the connection slot and refuses to interrupt a command. Failed checks leave the stored key untouched. A successful change reloads the same entry and preserves device, entity IDs and options. Two consecutive login authentication failures start HA reauthentication and pause retries during repair. A disconnect or timeout alone cannot prove a wrong key. Three consecutive non-authentication setup failures raise Bluetooth or protocol guidance in Repairs, cleared on recovery. If a changed key causes only silent disconnects, use Reconfigure directly.

Each lock holds a connection slot on the host or an active Bluetooth proxy. HA resolves a connectable device on every new link, with reconnect backoff (5–60 seconds). Login and first state have a 30-second deadline; incomplete frames expire after 5 seconds. On reconnect the lock, battery and warning entities stay unavailable until fresh authenticated status. A manual turn updates the lock and battery estimate; both/neither range flags mean unknown lock state. A disconnect callback immediately invalidates state.

If the callback is lost, the existing session task checks Bleak's local `is_connected` flag every 10 seconds after login. A false flag takes the same recovery path, including up to 5 seconds for cleanup before backoff. Detection time starts when the backend notices loss, not when a proxy or adapter disappears. Each check costs a host timer wakeup, not a GATT read, write, scan or radio heartbeat. A status request or periodic login would add lock traffic and battery cost.

A quiet lock can stay connected indefinitely. Last authenticated status is evidence of past activity, not an expiry time. HA scanner registration, advertisements and preferred routes do not prove whether the current GATT connection survived. If the adapter or proxy vanishes but Bleak still reports connected, or notifications stall silently, the displayed state can remain stale until the backend reports loss or a command fails. Verify physical state independently if in doubt.

During a pending HA command, **locking** or **unlocking** requires a fresh authenticated status outside both ranges, a target equal to the requested calibrated endpoint, and a position change strictly toward it within the calibrated interval. Either installation direction works. A stopped indication, motor or clutch fault, conflicting ranges or missing evidence suppresses direction. A settings push clears the indication until new status. Manual and external motion without HA intent stays unknown between endpoints, even with a retained target. Direction describes observed travel, not proof of what drove it or confirmation of success.

No verified Sesame 5 status bit uniquely identifies a **jam**. The [ESP32 SDK status layout](https://github.com/CANDY-HOUSE/SesameSDK_ESP32_with_DemoApp/blob/3ee9ceb9a392bf1cfabdd9608034523d3cdf2ff8/main/sesame/ssm.h#L29-L40) distinguishes unchanged angle from motor timeout; neither establishes obstruction. HA therefore leaves jam detection unsupported and reports the separate Motor fault sensor instead.

Only one command can be in flight; overlaps fail rather than queue. Acceptance and a fresh matching physical status in either order are required within 15 seconds, including the write. An unconfirmed command **may have moved the lock**. Check physical state before issuing another command; the integration never resends one. Each connection uses the matching FD81 write characteristic object with the highest GATT handle, including on older duplicate layouts.

The lock state reports position, not command success. During a command, `motor_critical` (0x08) raises a motor fault even at the requested endpoint. `clutch_failed` (0x01) leaves the command unconfirmed because the ESP32 SDK marks this bit unused. Both are lock attributes; a later clear updates the attributes but cannot rescue that command. If the reply is still outstanding, the link resets. A host timeout or disconnect alone does not imply a jam. The battery sensor's `low_battery` (0x20) attribute is independent of estimated percentage and does not prevent confirmation. See the protocol README for SDK and core references.
