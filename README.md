# Sesame BLE for Home Assistant

Local MIT custom integration for Core **2026.12.2**, Sesame 5, 5 Pro and 5 US (OS3). Requires an already provisioned lock with an existing 16-byte local secret. No cloud, guest keys, provisioning, custom firmware, separate scanner or state polling. Tested with simulated BLE only, not a physical lock.

## HAOS lab ZIP (Core 2026.12.2)

Build on the workstation, **not** on HAOS. Use a Git checkout with the approved commit in its history, Python 3.14 and the exact local wheel below. The builder reads integration files and LICENSE from `2bb8e925532adb5c5d41d85ab4876f8ba6d2496b`, not the working tree. It checks the wheel SHA256 before opening it, copies its package and license under `_vendor/sesame_protocol`, and rewrites only the integration's protocol imports in the ZIP. It does not install anything. Core and its Bluetooth integration supply the other dependencies.

```sh
set -eu
export WHEEL=${WHEEL:-../sesame-protocol/dist/sesame_protocol-0.2.0-py3-none-any.whl}
export LAB_ZIP=dist/sesame-ble-haos-2bb8e92.zip
python3 tools/build_lab.py "$WHEEL" "$LAB_ZIP"
printf '%s  %s\n' b27de5d0f62853fbb004f70e143818f79c6cb03b330802c2ded341648042c433 "$LAB_ZIP" | sha256sum -c -
```

To test the ZIP, use a **fresh**, separate environment without the protocol wheel. The offline commands require a populated uv cache for `requirements-test.txt` and an installed Python 3.14. Run in the same shell:

```sh
uv venv --offline --python 3.14 .venv-lab
uv pip install --offline --python .venv-lab/bin/python -r requirements-test.txt
uv pip check --offline --python .venv-lab/bin/python
.venv-lab/bin/python tools/test_lab.py -v
```

The test compares two builds and the supplied ZIP, checks every member and rejects a modified wheel. It runs the existing synthetic BLE suite in a temporary extraction, redirecting only the test fixture's protocol import. The child interpreter checks the Core version and module origin and rejects top-level protocol installs, Python socket connections and subprocess launches except local `/sbin/ldconfig -p` and `uname -p` probes.

**Install:** Back up HA and keep any prior `sesame_ble` directory outside `custom_components`. Verify the ZIP hash after transfer. Extract to staging and replace only `/config/custom_components/sesame_ble` with the complete extracted `custom_components/sesame_ble` directory, including `_vendor`. Do not merge versions or replace other integrations. Check that `manifest.json` is directly inside `sesame_ble`. Restart Core, confirm Bluetooth is enabled and follow Configuration below. No pip step is needed on HAOS.

**Rollback:** Disable the lab entry (remove it in the UI before deleting files if uninstalling). Move the lab directory out of `custom_components`, restore the previous directory if present and restart Core. Re-enable any previous entry once its integration is restored. If Core cannot start normally, restore the pre-install backup. Protect backups like credentials.

## Reproduce locally (unbundled source)

Use Linux, CPython 3.14 (tested 3.14.9) and `uv` from this checkout. Obtain the **submitted wheel**, not a rebuild, from the local `sesame-protocol` project at commit `cd2b04eb8290ae3647f87a27042b767cee39489d`. Set `WHEEL` if stored elsewhere. Ordinary HA dependencies come from the Python index; the protocol package does not.

```sh
set -eu
WHEEL=${WHEEL:-../sesame-protocol/dist/sesame_protocol-0.2.0-py3-none-any.whl}
printf '%s  %s\n' facfc72d6b805b2a63c8c6ff99a6437c1060fd6a2ff2c5cab5092db5fd05e83d "$WHEEL" | sha256sum -c -
uv venv --python 3.14 .venv-test
uv pip install --python .venv-test/bin/python -r requirements-test.txt "$WHEEL"
uv pip check --python .venv-test/bin/python
.venv-test/bin/python -m unittest discover -s tests -v
```

Tests start real Core registries, load the custom manifest and exercise the discovery matcher, config flows, platforms, state machine, lock service and unload in temporary config directories. Bluetooth discovery input, route selection and GATT peers are synthetic; no scanner or live adapter is started. Core's standard custom-integration warning is expected.

## Local development setup

For a separate disposable Core development instance, install the verified wheel in **the interpreter running Core** (`uv pip install --python /path/to/core/bin/python "$WHEEL"`), place `custom_components/sesame_ble` under that instance's `config/custom_components/` and restart Core. The manifest intentionally leaves `requirements` empty: Bluetooth supplies Bleak and bleak-retry-connector, and Core must not try to fetch a similarly named protocol package. Reinstall the local wheel if the environment is replaced. Copying the folder alone is insufficient; this is not an HAOS installation method.

## Configuration

With HA Bluetooth enabled, use the discovered Sesame BLE card or Add Integration → Sesame BLE and enter the fixed Bluetooth MAC (colon separated). Both use the uppercase address, independent of adapter, for duplicate prevention and registry identity. Rotating addresses are not supported. Discovery matches connectable CANDY HOUSE manufacturer 0x055A advertisements, model byte 5, 7 or 16; manual setup still needs a connectable route in HA. Enter the 32 hexadecimal digits of the local secret in the password field. Setup verifies an authenticated status before saving. Protect HA config entry storage and backups; masking the form does not encrypt storage. Never share keys or packet traces.

Each lock holds a connection slot on the host or an active Bluetooth proxy. HA resolves a connectable device on every new link, with reconnect backoff (5–60 seconds). Login and first state have a 30-second deadline; incomplete frames expire after 5 seconds. On reconnect both entities stay unavailable until fresh authenticated status. A manual turn updates the lock and battery estimate; both/neither range flags mean unknown lock state. There is no heartbeat: silence alone cannot distinguish an idle lock from undetected radio loss. A disconnect callback immediately invalidates state.

Only one command can be in flight; overlaps fail rather than queue. Acceptance and a fresh matching physical status in either order are required within 15 seconds, including the write. An unconfirmed command **may have moved the lock**. Check physical state before issuing another command; the integration never resends one. Each connection uses the matching FD81 write characteristic object with the highest GATT handle, including on older duplicate layouts.

The lock state reports position, not command success. During a command, `motor_critical` (0x08) raises a motor fault even at the requested endpoint. `clutch_failed` (0x01) leaves the command unconfirmed because the ESP32 SDK marks this bit unused. Both are lock attributes; a later clear updates the attributes but cannot rescue that command. If the reply is still outstanding, the link resets. A host timeout or disconnect alone does not imply a jam. The battery sensor's `low_battery` (0x20) attribute is independent of estimated percentage and does not prevent confirmation. See the protocol README for SDK and core references.
