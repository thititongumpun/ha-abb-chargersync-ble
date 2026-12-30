# ABB ChargerSync Bluetooth for Home Assistant

Read an ABB / ChargeDot wallcharger and set its charging current limit from Home Assistant over Bluetooth. For chargers that have **Bluetooth only**: no Wi-Fi, no Ethernet, shown as offline in the ChargerSync cloud, and so out of reach of the cloud-based integrations.

Unofficial. Not affiliated with, endorsed by or supported by ABB or ChargeDot. Use at your own risk.

## What you get

| Entity | Notes |
| --- | --- |
| Status | Idle, plugged in, charging, finished, fault and so on |
| Current limit | A slider from 6 A up to the charger's maximum |
| Maximum current | What the charger is rated or configured for |
| Voltage, current, power, session energy, session duration | Only while a car is charging |

## Tested on

| Charger | Firmware | What was tested |
| --- | --- | --- |
| ABB-branded 7 kW wallbox supplied with Omoda / Jaecoo cars in Thailand (Bluetooth only) | 1.2.7 | Status while idle, reading the limit, setting 32 A to 17 A and back |

Not tested yet: any value while a car is charging (these follow the phone app's own parser), three-phase chargers (voltage and current show phase 1, power is the sum), other models and firmware. If you try it on something else, please open an issue with the model, firmware and what worked.

## What you need

- Home Assistant 2025.1 or newer (tested on 2026.12) with a working [Bluetooth](https://www.home-assistant.io/integrations/bluetooth/) adapter or an ESPHome Bluetooth proxy in range of the charger. It must allow active connections.
- The charger already added to your account in the ChargerSync phone app.
- Your ChargerSync e-mail and password, typed once during setup.

## Install

With [HACS](https://hacs.xyz): HACS → three-dot menu → Custom repositories → add `https://github.com/thititongumpun/ha-abb-chargersync-ble` as an Integration, install it, restart Home Assistant.

By hand: copy `custom_components/abb_chargersync_ble` into your `config/custom_components` folder and restart Home Assistant.

## Set up

1. Close the ChargerSync app on your phone. The charger accepts one Bluetooth connection at a time.
2. Settings → Devices & services → Add integration → **ABB ChargerSync Bluetooth**.
3. Sign in with your ChargerSync e-mail and password. If the account has several chargers, pick one.

Under the integration's **Configure** button you can change how often it reads the charger (default every 5 minutes, 30 seconds to 1 hour).

## How it works, and what it stores

The charger only talks to a client that holds its Bluetooth key. The ChargerSync cloud hands that key to the account that owns the charger; the phone app fetches it the same way. During setup this integration signs in, fetches the key for the charger you picked, and stores in Home Assistant: the charger's number, its Bluetooth address, your numeric account id, and the key. **Your password and login tokens are not stored.** After setup nothing is sent to the cloud.

Each reading is one short Bluetooth connection: connect, authenticate, read, disconnect. Between readings the charger is free for the phone app. While the phone app is connected, Home Assistant cannot read the charger and the entities become unavailable until the next successful reading.

If the charger stops accepting the stored key, Home Assistant asks you to sign in again to fetch a new one.

The integration only ever sends: the authentication handshake, three read requests (system information, status, current limit), and the "set current limit" command with a value from 6 A to the charger's maximum. See [docs/protocol.md](docs/protocol.md) for the wire format.

## Not included

Start and stop charging, schedules, charge modes, RFID cards, firmware updates, network setup, clock sync, and chargers that use the older unencrypted Bluetooth mode. If your charger has Wi-Fi or Ethernet and is online in the ChargerSync app, a cloud integration such as [arjenbos/ha-abb-chargersync](https://github.com/arjenbos/ha-abb-chargersync) or [Dviros/ha-abb-terra-ac](https://github.com/Dviros/ha-abb-terra-ac) does more.

## Troubleshooting

- **"Home Assistant cannot see the charger over Bluetooth"** during setup: close the phone app, check that the charger appears under Settings → Devices & services → Bluetooth → advertisement monitor, and move the adapter or proxy closer.
- **Entities unavailable now and then:** the phone app was connected, or the signal is weak. The next reading retries.
- **Asked to sign in again:** the key was refused. Signing in fetches it again.

## Development

```
pip install pytest cryptography aiohttp
pytest
```

The tests run without Home Assistant installed and without a charger: the wire format against fixed vectors, and a full session against a fake charger.

## Credits

The cloud research in [arjenbos/ha-abb-chargersync](https://github.com/arjenbos/ha-abb-chargersync) showed that Bluetooth and the cloud relay share one frame format, which is what made this possible.

## Licence

[MIT](LICENSE)
