# Sesame BLE for Home Assistant

Lock or unlock your Sesame, see manual turns and battery warnings, and automate on confirmed commands. Home Assistant talks directly to the lock over Bluetooth. Daily control needs neither a Sesame hub nor a cloud connection.

## Install from Marketplace

Sesame BLE 0.8.5 requires **Home Assistant Core 2025.3.0 or newer**. Use [standalone HACS](#older-installers) before Core 2026.11. On newer versions, sign in as an administrator and open **Settings → Marketplace → Add from link**. Paste this repository into **GitHub link**:

```text
https://github.com/ssttevee/ha-sesame3
```

1. Select **Add**. If prompted, connect GitHub by approving the code on GitHub. Choose **Integration** if asked for a type. [Marketplace][8] needs GitHub for custom repositories and their updates, not for ordinary catalog installs or lock control. Never enter a Sesame key on GitHub.
2. Open **Sesame BLE → Install**, check the version and confirm **Install**. Restart Home Assistant before setup. If upgrading, keep your existing entry.
3. Go to **Settings → Devices & services**. Open the discovered lock or select **Add integration → Sesame BLE**. Installing the files alone doesn't connect a lock.

## Connect a lock

- **Models:** Sesame 5 US (hardware tested), 5 and 5 Pro (simulated tests only). Use manufacturer setup first. A new or reset lock's discovery card is for review only. It cannot register the lock. After a reset use the new key, not an old backup.
- **Bluetooth:** Enable Home Assistant Bluetooth. Allow one continuous connection slot per device on a local adapter or an **active** ESPHome Bluetooth proxy in range. A scanner that only hears advertisements isn't enough. The proxy needs no Sesame software or keys.
- **Safety:** Keep a physical way in, open the door and keep the bolt clear. Choose **Read-only monitoring** to try status first.

### Choose one credential

**App share:** Choose **Owner** or **Manager** in the Sesame app, not a guest key or the printed device QR. Paste the complete `ssm://UI` share link or its URL-decoded Base64 `sk` value, or leave the text empty and use **Upload QR code**. The share must match the advertised model and device ID.

1. For local QR import, turn off **Encrypt QR code, scannable for 10 min**. [Why?](#why-turn-off-qr-encryption)
2. Capture one upright share QR. Turn the switch back on immediately. **Treat the screenshot like a key** and keep it out of photo sync.
3. Upload the full screenshot or a crop (PNG or JPEG, up to 5 MiB, 6 megapixels and 4096 pixels per side). If it fails, check the switch and role, then try cropping around the complete code with a white margin or paste the share text instead. Delete the screenshot after use.

**Local key:** If you already have the lock's local secret, enter its 32 hexadecimal digits, not a PIN or API key. Use the fixed Bluetooth address (six colon-separated pairs), not a rotating address.

### Why turn off QR encryption?

[CANDY HOUSE moved QR decoding to its servers on August 18, 2026](https://jp.candyhouse.co/pages/changelog). The 10-minute limit controls how long someone can redeem a share. The switch only changes the share, not Bluetooth security. Sesame BLE imports the key locally without sending the QR to CANDY HOUSE, so it cannot redeem an encrypted share. An unreadable code alone doesn't tell us whether it was encrypted.

**Privacy:** When a share is redeemed through CANDY HOUSE’s servers, the service could observe when and how often a lock’s shares are redeemed and, if the request is tied to an account, who redeemed them. This describes what the service could learn, not a claim that it logs or tracks sharing. Sesame BLE imports the key locally, so this import sends no redemption request to CANDY HOUSE. Creating or sending a share in the vendor app is a separate step.

Turn the switch back on immediately after capture. This does **not** revoke the reusable key in the screenshot. Avoid photo sync, delete all copies (including trash) after import, and protect Home Assistant backups.

### Connect in Home Assistant

Discovery goes straight to credentials. For manual setup choose **Import share (text or QR)** and leave the address blank to match one nearby registered lock, or **Enter local key** and supply the address. If several match, check the lock and enter its known address.

If Bluetooth fails, stay on the form. Move closer, close other Bluetooth clients, then select **Submit** again. You can edit the form directly. For 10 minutes after a connection failure, unchanged or blank key fields reuse the parsed key for the same lock. Correct a mistyped address or clear it to match a share automatically. No second upload is needed. If Home Assistant already saw a lock at the old address, re-enter a manual key to change locks. A new credential replaces the temporary one. Closing a discovery or reauthentication card can leave the flow open until the key expires.

**Lock out of range?** Select **Add without verifying** and **Submit** on the first form or when retrying. For a QR image or share text, the Bluetooth address is optional. For a local key, enter the fixed address. Home Assistant saves the key even if it has never seen the lock and checks it automatically when one matching lock is in range, including after a restart. Without an address, only connection diagnostics appear until a match. Leave the box unchecked to verify before saving. You can't defer a rejected key, Touch setup or key replacement.

Until the lock returns authenticated status, it stays unavailable. Commands aren't queued. Check **Settings → System → Repairs**. If a lock silently disconnects, check range and the current key; use **Reconfigure** to correct it. Two consecutive authentication failures pause attempts and request reauthentication. Remove the entry to stop verification. Once connected, turn the thumbturn by hand and confirm that the lock entity follows it before trying controls. Your read-only choice still applies.

**Protect the key.** Use a trusted connection to Home Assistant, never an online QR reader. Delete screenshots and clear the clipboard. The local key lives in the Home Assistant config entry even in read-only mode. Keep an independent owner key and encrypted backups with the recovery kit stored separately. Removing the entry doesn't revoke a copied key. For exposure or interrupted registration, contact the owner or manufacturer before resetting anything.

## Control and monitor

Open the lock's device page. Use **Lock** or **Unlock**. The lock state reports bolt position, not whether the door is closed. Between endpoints the state can be unknown. Wait for one command to finish before sending another. **A timeout can mean the bolt moved.** Check it physically before trying again. Commands aren't replayed.

- **Low battery:** Replace the batteries when flagged, even if the percentage looks fine. **Motor fault:** Check the mechanism and position before operating again. This isn't a jam detector.
- **Auto-lock delay (seconds)** changes the lock's own timer. **Off** disables that timer. Check the value after reconnect if a change isn't confirmed.
- **Sync clock** sends Home Assistant's time once. Check the host clock first.
- **Read-only monitoring** blocks new motor, timer, clock and calibration commands and pauses door reports. Login and status updates continue. It doesn't stop device timers or undo commands. Change it under **Configure → Access** and save separately. Turning it off resumes forwarding future changes.

## Calibrate positions by hand

Remove any door sensor mapping first. Turn off read-only, disable auto-lock, pause automations and keep other controllers idle. Keep the door open and bolt clear. Calibration writes settings, not motor commands. The redesigned wizard has been tested with a simulated lock.

Select **Configure → Calibrate positions**. To check the saved positions, connection, access or sensor, open **Configure → Device information**.

1. Turn fully to **locked** by hand. If already there, move away and back. Stop and submit within 20 seconds.
2. Turn fully to **unlocked**, stop and submit within 20 seconds. Leave it unlocked.
3. Check the two positions in order. Approve within 20 seconds of movement and finish within two minutes total. Cancel before approval to avoid writing.

Leave the dialog open for reconnect and verification. Closing after approval cannot undo the write. If verification fails, don't repeat it blindly. Check both positions manually with the door open before restoring automations.

## Use a door contact for auto-lock

**Optional, off by default. Not a safety interlock.** A missed open or reopen can extend the bolt with the door open. A missed close can leave it unlocked indefinitely. Only a simulated contact on a detached 5 US has been tested.

1. In **Developer Tools → States**, check this door's `binary_sensor` through a full cycle: `on` must mean open and `off` closed. Avoid stale or delayed sensors. Check competing controllers and ordinary auto-lock separately. Keep the door open and bolt clear.
2. With read-only off, open **Configure → Door sensor**. Select the contact. Check both timers before approving a **persistent 5-second post-close delay**. Ordinary auto-lock is unchanged and can compete.
3. Turn by hand, stop and confirm within 20 seconds of a fault-free reading. If already at 5 seconds, approval saves the mapping without a device write. Otherwise Home Assistant writes once on confirmation. Leave the dialog open for automatic verification (up to five minutes).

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

## Check the Bluetooth connection

**Connection state** is on by default. Look under **Settings → Devices & services → Entities** for a pending share without a device page. **Waiting for discovery** means there is no usable match or route. **Connecting** and **Authenticating** become **Connected** only after a fresh authenticated reading. **Retry scheduled** means the link ended or an attempt failed. For **Authentication failed**, check the key and Repairs.

Seven more diagnostics are off by default. Enable only those you need. They remain available during disconnects, but values can be unknown until observed. History and counters reset on reload.

| Sensor | What it tells you |
| --- | --- |
| Last advertisement RSSI | Signal in dBm from the newest observed advertisement, not the live connection. Less negative is stronger. Unknown if the receiver supplied no signal or the observation is two minutes old. |
| Last advertisement | Time of the last observation, retained even when the signal expires. |
| Visible Bluetooth sources | Distinct receivers seen in the last two minutes. Unknown without an address. Zero does not mean disconnected. |
| Last failure category | Most recent failure type, not necessarily an ongoing problem. |
| Consecutive failures | Failed links since the last successful login and fresh status. |
| Next retry | Scheduled retry time. Unknown when no retry is scheduled, including while awaiting a replacement key. |
| Command response time | Milliseconds to the last matching command reply, including a rejection. Not motor travel time or proof the bolt moved. Read-only devices may never report it. |

Sesame BLE checks Home Assistant’s cached observations every 30 seconds and when you download diagnostics. This picks up repeated advertisements without contacting the lock. Receivers without timestamps can be missed, and some locks stop advertising while connected.

**Connected Bluetooth source** is a separate, optional lock sensor; it may be unknown or show an adapter address. **Download diagnostics** lists anonymous receiver signals, whether a known route matches, connection counts and up to five recent failure categories. It omits keys, addresses and activity history.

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

**Standalone HACS (before Core 2026.11):** In **HACS → ⋮ → Custom repositories**, paste the repository URL above, select **Integration → Add**, then **Sesame BLE → Download**. Choose 0.8.5 or a later compatible release. Restart and add the integration as above.

**Manual ZIP fallback:** Back up first. Download **`sesame_ble.zip`** from a [compatible release][21], not GitHub's source archives. Verify its SHA-256 against the release asset. Extract into an empty `sesame_ble` directory with `manifest.json` and `_vendor` directly inside. Move any old folder outside `custom_components`, then place the new one at `/config/custom_components/sesame_ble`. Restart and add the integration. No pip step. To roll back, restore the old folder and restart or restore your backup.

[1]: https://github.com/ssttevee/ha-sesame3
[2]: https://github.com/kanshurichard/ha-sesame5-ble
[3]: https://github.com/thematrixdev/home-assistant-sesame-lock-jp
[4]: https://github.com/ssttevee/esphome-sesame
[5]: https://github.com/homy-newfs8/esphome-sesame3
[7]: https://www.home-assistant.io/integrations/sesame/
[8]: https://www.home-assistant.io/integrations/marketplace/
[9]: https://www.home-assistant.io/integrations/matter/
[21]: https://github.com/ssttevee/ha-sesame3/releases
