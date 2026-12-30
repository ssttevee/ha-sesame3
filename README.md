# Sesame BLE for Home Assistant

Local MIT custom integration for Core **2026.12.2**, Sesame 5, 5 Pro and 5 US (OS3). Requires an already provisioned lock with an existing 16-byte local secret. No cloud, guest keys, provisioning, custom firmware, separate scanner or state polling. Tested with simulated BLE only, not a physical lock.

## Reproduce locally

Use Linux, CPython 3.14 (tested 3.14.9) and `uv` from this checkout. Obtain the **submitted wheel**, not a rebuild, from the local `sesame-protocol` project at commit `cd468a2058bd6076572685d0819e988f6d088e88`. Set `WHEEL` if stored elsewhere. Ordinary HA dependencies come from the Python index; the protocol package does not.

```sh
set -eu
WHEEL=${WHEEL:-../sesame-protocol/dist/sesame_protocol-0.1.0-py3-none-any.whl}
printf '%s  %s\n' e3c18b2348c8e534c927a41eb632c34fcf6e9cdd813bca28f20d3cd6b32a4192 "$WHEEL" | sha256sum -c -
uv venv --python 3.14 .venv-test
uv pip install --python .venv-test/bin/python -r requirements-test.txt "$WHEEL"
uv pip check --python .venv-test/bin/python
.venv-test/bin/python -m unittest discover -s tests -v
```

Tests start real Core registries, load the custom manifest and exercise the discovery matcher, config flows, platforms, state machine, lock service and unload in temporary config directories. Bluetooth discovery input, route selection and GATT peers are synthetic; no scanner or live adapter is started. Core's standard custom-integration warning is expected.

## Local development setup

For a separate disposable Core development instance, install the verified wheel in **the interpreter running Core** (`uv pip install --python /path/to/core/bin/python "$WHEEL"`), place `custom_components/sesame_ble` under that instance's `config/custom_components/` and restart Core. The manifest intentionally leaves `requirements` empty: Bluetooth supplies Bleak and bleak-retry-connector, and Core must not try to fetch a similarly named protocol package. Reinstall the local wheel if the environment is replaced. Copying the folder alone is insufficient; this is not an HAOS installation method.

With HA Bluetooth enabled, use the discovered Sesame BLE card or Add Integration → Sesame BLE and enter the fixed Bluetooth MAC (colon separated). Both use the uppercase address, independent of adapter, for duplicate prevention and registry identity. Rotating addresses are not supported. Discovery matches connectable CANDY HOUSE manufacturer 0x055A advertisements, model byte 5, 7 or 16; manual setup still needs a connectable route in HA. Enter the 32 hexadecimal digits of the local secret in the password field. Setup verifies an authenticated status before saving. Protect HA config entry storage and backups; masking the form does not encrypt storage. Never share keys or packet traces.

Each lock holds a connection slot on the host or an active Bluetooth proxy. HA resolves a connectable device on every new link, with reconnect backoff (5–60 seconds). Login and first state have a 30-second deadline; incomplete frames expire after 5 seconds. On reconnect both entities stay unavailable until fresh authenticated status. A manual turn updates the lock and battery estimate; both/neither range flags mean unknown lock state. There is no heartbeat: silence alone cannot distinguish an idle lock from undetected radio loss. A disconnect callback immediately invalidates state.

Only one command can be in flight; overlaps fail rather than queue. Acceptance and a fresh matching physical status in either order are required within 15 seconds, including the write. An unconfirmed command **may have moved the lock**. Check physical state before issuing another command; the integration never resends one. Each connection uses the matching FD81 write characteristic object with the highest GATT handle, including on older duplicate layouts.
