# Sesame BLE for Home Assistant

Lock or unlock your Sesame, see manual turns and battery warnings, and automate on confirmed commands. Home Assistant talks directly to the lock over Bluetooth. Daily control needs neither a Sesame hub nor a cloud connection.

## Install from Marketplace

Marketplace replaces standalone HACS in Home Assistant **2026.11 and newer**. For **Sesame BLE 0.7.1**, use **Core 2026.12.2 or newer**. As an administrator, open **Settings → Marketplace → Add from link**. Paste this repository into **GitHub link**:

```text
https://github.com/ssttevee/ha-sesame3
```

1. Select **Add**. If prompted, connect GitHub by approving the code on GitHub. Choose **Integration** if asked for a type. [Marketplace][8] needs GitHub for custom repositories and their updates, not for ordinary catalog installs or lock control. Never enter a Sesame key on GitHub.
2. Open **Sesame BLE → Install**, check the version and confirm **Install**. Restart Home Assistant before setup. If upgrading, keep your existing entry.
3. Go to **Settings → Devices & services**. Open the discovered lock or select **Add integration → Sesame BLE**. Installing the files alone doesn't connect a lock.

**Which screens will I see?** Marketplace installs the published [0.7.1 release][19] with its [release minimum][12], not the **unreleased branch**. The branch targets **Core 2025.3.0** and has different menus despite the same manifest version. If your Core is too old, upgrade or wait for a compatible release. See [older installers](#older-installers) below.

## Connect a lock

- **Models:** Sesame 5 US (hardware tested), 5 and 5 Pro (simulated tests only). Use manufacturer setup first. A new or reset lock's discovery card is for review only. It cannot register the lock. After a reset use the new key, not an old backup.
- **Bluetooth:** Enable Home Assistant Bluetooth. Allow one continuous connection slot per device on a local adapter or an **active** ESPHome Bluetooth proxy in range. A scanner that only hears advertisements isn't enough. The proxy needs no Sesame software or keys.
- **Safety:** Keep a physical way in, open the door and keep the bolt clear. Choose **Read-only monitoring** to try status first.

### Choose one credential

**App share:** Use an owner or manager share from the Sesame app, not a guest key or the printed device QR. Paste the complete `ssm://UI` share link or its URL-decoded Base64 `sk` value. Alternatively, leave the text empty and upload a tightly cropped PNG screenshot of one upright share QR (up to 2 MiB). A renamed JPEG won't work. The share must match the advertised model and device ID.

**Local key:** If you already have the lock's local secret, enter its 32 hexadecimal digits, not a PIN or API key. Use the fixed Bluetooth address (six colon-separated pairs), not a rotating address.

### Match the setup screen

- **0.7.1:** In **Connect an existing Sesame device**, discovery supplies the address. For manual setup enter it even for a share. Use **Local secret or share text** or the upload field, then submit.
- **Unreleased branch:** Discovery goes straight to credentials. For manual setup choose **Import share (text or QR)** and leave the address blank to match one nearby registered lock, or **Enter local key** and supply the address. If several match, check the lock and enter its known address. **Retry** or **Edit** can reuse a held key for 10 minutes; leave the credential fields empty to reuse it. Keep manual setup open. **Finish later in this dialog**, when offered, pauses verification. Nothing retries in the background.

Home Assistant saves the entry only after receiving authenticated status. Turn the thumbturn by hand and check that the lock entity follows it before trying controls.

**Protect the key.** Use a trusted connection to Home Assistant, never an online QR reader. Delete screenshots and clear the clipboard. The local key lives in the Home Assistant config entry even in read-only mode. Keep an independent owner key and encrypted backups with the recovery kit stored separately. Removing the entry doesn't revoke a copied key. For exposure or interrupted registration, contact the owner or manufacturer before resetting anything.

## Control and monitor

Open the lock's device page. Use **Lock** or **Unlock**. The lock state reports bolt position, not whether the door is closed. Between endpoints the state can be unknown. Wait for one command to finish before sending another. **A timeout can mean the bolt moved.** Check it physically before trying again. Commands aren't replayed.

- **Low battery:** Replace the batteries when flagged, even if the percentage looks fine. **Motor fault:** Check the mechanism and position before operating again. This isn't a jam detector.
- **Auto-lock delay (seconds)** changes the lock's own timer. **Off** disables that timer. Check the value after reconnect if a change isn't confirmed.
- **Sync clock** sends Home Assistant's time once. Check the host clock first.
- **Read-only monitoring** blocks new motor, timer, clock and calibration commands and pauses door reports. Login and status updates continue. It doesn't stop device timers or undo commands. Change it under **Configure** (branch: **Configure → Access**) and save separately. Turning it off resumes forwarding future changes.

## Calibrate positions by hand

Remove any door sensor mapping first. Turn off read-only, disable auto-lock, pause automations and keep other controllers idle. Keep the door open and bolt clear. Calibration writes settings, not motor commands. Hardware verification is pending.

In **Configure**, select **Calibrate or replace lock positions** and submit. On the branch, use **Calibrate positions**. **Device information** on the branch shows connection, access, sensor and stored positions.

1. Turn fully to **locked** by hand. If already there, move away and back. Stop and submit within 20 seconds.
2. Turn fully to **unlocked**, stop and submit within 20 seconds. Leave it unlocked.
3. Check the two positions in order. Approve within 20 seconds of movement and finish within two minutes total. Cancel before approval to avoid writing.

Leave the dialog open for reconnect and verification. Closing after approval cannot undo the write. If verification fails, don't repeat it blindly. Check both positions manually with the door open before restoring automations.

## Use a door contact for auto-lock

**Optional, off by default. Not a safety interlock.** A missed open or reopen can extend the bolt with the door open. A missed close can leave it unlocked indefinitely. Only a simulated contact on a detached 5 US has been tested.

1. In **Developer Tools → States**, check this door's `binary_sensor` through a full cycle: `on` must mean open and `off` closed. Avoid stale or delayed sensors. Check competing controllers and ordinary auto-lock separately. Keep the door open and bolt clear.
2. With read-only off, open **Configure → Set up or remove a virtual Open Sensor** and submit (branch: **Door sensor**). Select the contact. Check both timers before approving a **persistent 5-second post-close delay**. Ordinary auto-lock is unchanged and can compete.
3. If already at 5 seconds, approval saves the mapping without a device write. Otherwise Home Assistant writes once on confirmation. Follow your version:
   - **0.7.1:** Confirm, wait for reconnect, then submit **Check the delay and save** within five minutes of acceptance. If the screen returns, wait and submit that check again. It won't repeat the write.
   - **Unreleased branch:** Turn by hand, stop and confirm within 20 seconds of a fault-free reading. Leave the dialog open for automatic verification (up to five minutes).

Saving requires verified timers. Closing or failure can leave the delay changed without saving the mapping. Check both settings independently before trying setup again. To stop forwarding, **clear the sensor field and submit**. Neither removal nor read-only restores the delay, clears a previous open report or cancels a countdown.

The lock runs the countdown after a reported close. Home Assistant forwards fresh changes, not the initial state, reconnect snapshots or missed events. Forwarding stops if the lock no longer reports a five-second delay. After any gap, keep clear of delayed motion, inspect the door and bolt, and secure it manually when safe. Don't simulate a close or assume reconnect fixed it.

## Automate notifications

Choose **one** event entity per notification. **Lock position change** (`locked`, `unlocked`) reports a change between known endpoints in one session, not the first reading. **Home Assistant command** (`lock_confirmed`, `unlock_confirmed`) requires acceptance and matching fresh status, even if already there. Neither identifies a person. Event times can reveal occupancy; there's no backfill.

Replace the example entity ID and add your actions. Use **Event received** from Core 2026.7 (2026.4–2026.6 with new triggers and conditions enabled in Labs):

```yaml
triggers:
  - trigger: event.received
    target:
      entity_id: event.front_door_home_assistant_command
    options:
      event_type: [unlock_confirmed]
```

**Core 2025.3.0 fallback** — watch the timestamp so two consecutive unlocks both count. The guard skips restored and stale events and may miss notifications during recovery or clock changes.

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

## Troubleshoot

- **Not found or unavailable:** Check power, range and free active slots. Close other Bluetooth clients. Wait for a fresh login. Quiet or stalled links can show stale state; check the bolt yourself if unsure.
- **Share rejected:** Check the address, role and lock model. Use a clean PNG or paste the share text. Current app exports aren't guaranteed to decode.
- **Key changed:** Use **Reconfigure** on the existing entry. Monitoring pauses briefly. Failed verification leaves the stored key intact. Check **Settings → System → Repairs** for repeated failures.
- **Still stuck:** Enable **Reconnects** and **Last authenticated status** on the device page. Review **Download diagnostics** before sharing. Never post share links, keys, backups, packet logs or `.storage`.

## Monitor a Touch accessory

**Experimental, hardware untested.** Add manually using the accessory's own address and hex key, then check Touch monitoring. Touch, Touch Pro, Touch 2 and Touch 2 Pro report card and fingerprint counts; Pro models also report passcode counts. These are read-only totals, not access events. Manage credentials in the manufacturer app.

## Which integration should I use?

- **Sesame BLE (this project):** Choose this for local 5-family control, calibration and contact forwarding in Home Assistant. The key stays in Home Assistant rather than in proxy firmware.
- **Already have a Sesame 5 and Hub 3?** Try Home Assistant's [Matter][9] integration for local control through the hub. Pair the bridge rather than importing a Sesame key. [Home Assistant's Sesame guide][7] directs this combination to Matter.
- **Original Sesame Lock:** The built-in [Sesame Smart Lock][7] uses cloud access, a standalone Wi-Fi Access Point and an account API key in Home Assistant YAML. It is for the original model only.
- **Other Home Assistant integrations:** [kanshurichard/ha-sesame5-ble][2] also takes the key in Home Assistant and supports local BLE and proxies. Consider it for its listed Bike and keypad models. For a compatible Japanese lock with a Wi-Fi module, [thematrixdev/home-assistant-sesame-lock-jp][3] uses the Sesame web API with a device UUID, API key and lock secret in Home Assistant YAML.
- **Run Sesame on an ESP32 instead:** These ESPHome components put lock secrets in the build configuration and firmware. Protect both. Choose [ssttevee/esphome-sesame][4] for its QR setup tool and multi-lock configuration, or [homy-newfs8/esphome-sesame3][5] for its documented Sesame 3, 4, Bot and Bike support on a dedicated ESP32. Unlike a standard proxy, the ESP32 itself speaks Sesame.

For protocol design, compatibility checks and builds, see [DEVELOPMENT.md](DEVELOPMENT.md) in the [repository][1].

## Older installers

**Standalone HACS (before Core 2026.11):** Only use a release compatible with your Core. In **HACS → ⋮ → Custom repositories**, paste the repository URL above, select **Integration → Add**, then **Sesame BLE → Download**. Restart and add the integration as above. The 0.7.1 minimum rules it out on these versions.

**Manual ZIP fallback:** Back up first. Download **`sesame_ble.zip`** from a [compatible release][21], not GitHub's source archives. Verify its SHA-256 against the release asset. Extract into an empty `sesame_ble` directory with `manifest.json` and `_vendor` directly inside. Move any old folder outside `custom_components`, then place the new one at `/config/custom_components/sesame_ble`. Restart and add the integration. No pip step. To roll back, restore the old folder and restart or restore your backup.

[1]: https://github.com/ssttevee/ha-sesame3
[2]: https://github.com/kanshurichard/ha-sesame5-ble
[3]: https://github.com/thematrixdev/home-assistant-sesame-lock-jp
[4]: https://github.com/ssttevee/esphome-sesame
[5]: https://github.com/homy-newfs8/esphome-sesame3
[7]: https://www.home-assistant.io/integrations/sesame/
[8]: https://www.home-assistant.io/integrations/marketplace/
[9]: https://www.home-assistant.io/integrations/matter/
[12]: https://raw.githubusercontent.com/ssttevee/ha-sesame3/0.7.1/hacs.json
[19]: https://github.com/ssttevee/ha-sesame3/releases/tag/0.7.1
[21]: https://github.com/ssttevee/ha-sesame3/releases
