# ABB ChargerSync Bluetooth for Home Assistant

Read an ABB / ChargeDot wallcharger, set its charging current limit and keep its charging history and cost in Home Assistant, over Bluetooth. For chargers that have **Bluetooth only**: no Wi-Fi, no Ethernet, shown as offline in the ChargerSync cloud, and so out of reach of the cloud-based integrations.

Unofficial. Not affiliated with, endorsed by or supported by ABB or ChargeDot. Use at your own risk.

## What you get

| Entity | Notes |
| --- | --- |
| Status | Idle, plugged in, charging, finished, fault and so on |
| Current limit | A slider from 6 A up to the charger's maximum |
| Maximum current | What the charger is rated or configured for |
| Voltage, current, power, session energy, session duration | Only while a car is charging |
| Lifetime energy | The charger's own kWh counter. It has the right type for the Energy dashboard; whether it moves during a charge or only at the end has not been observed yet |
| Last session energy | Carries a list of the 20 most recent sessions (start, end, kWh, minutes) |
| Energy this month, Energy last month | "This month" also carries the session count and a 12-month summary |
| Cost this month, Cost last month, Last session cost | Energy times the price per kWh in the options; unknown without a price |

## Tested on

| Charger | Firmware | What was tested |
| --- | --- | --- |
| ABB-branded 7 kW wallbox supplied with Omoda / Jaecoo cars in Thailand (Bluetooth only) | 1.2.7 | Status while idle, reading the limit, setting 32 A to 17 A and back, lifetime energy, session history |

Not tested yet: any value while a car is charging (these follow the phone app's own parser), three-phase chargers (voltage and current show phase 1, power is the sum), other models and firmware. If you try it on something else, please open an issue with the model, firmware and what worked.

## What you need

- Home Assistant 2025.8 or newer (tested on 2026.12) with a working [Bluetooth](https://www.home-assistant.io/integrations/bluetooth/) adapter or an ESPHome Bluetooth proxy in range of the charger. It must allow active connections.
- The charger already added to your account in the ChargerSync phone app.
- Your ChargerSync e-mail and password, typed during setup. They are used only while you sign in and are not stored.

## Install

With [HACS](https://hacs.xyz): HACS → three-dot menu → Custom repositories → add `https://github.com/thititongumpun/ha-abb-chargersync-ble` as an Integration, install it, restart Home Assistant.

By hand: copy `custom_components/abb_chargersync_ble` into your `config/custom_components` folder and restart Home Assistant.

## Set up

1. Close the ChargerSync app on your phone. The charger accepts one Bluetooth connection at a time.
2. Settings → Devices & services → Add integration → **ABB ChargerSync Bluetooth**.
3. Sign in with your ChargerSync e-mail and password. If the account has several chargers, pick one.

Under the integration's **Configure** button you can change how often it reads the charger (default every 5 minutes, 30 seconds to 1 hour) and the price per kWh used for the cost sensors.

## Charging history and monthly summary

The charger keeps only its most recent sessions. Every reading copies the finished ones into a log that Home Assistant stores (up to 1000 sessions). Months are counted by the day a session ended, in Home Assistant's time zone. Removing the integration deletes the log.

**History from before you installed this.** The ChargerSync cloud holds every session the phone app has uploaded. When you sign in during setup, the integration fetches that list once and puts it into the same log, so the monthly figures are complete from the first day. If the list cannot be fetched, setup still finishes and a warning is written to the log. A session known from both Bluetooth and the cloud counts once. To fetch it again later, or to fetch it for a charger you set up with an older version, open the integration's entry, choose **⋮ → Reconfigure** and sign in again.

- The cloud is contacted only while you sign in. There is no background connection to it.
- The cloud gives session times without a time zone. They are read as Home Assistant's time zone. If that is not the charger's, or for a session that starts in the repeated hour when summer time ends, the imported session can be an hour off and count a second time next to its Bluetooth copy.
- ChargerSync allows one sign-in per account at a time, so the phone app may ask you to sign in again afterwards.

**Cost.** The same sign-in reads the price per kWh you set in the phone app and stores it as an option, which you can change under **Configure**. With a price, three more sensors work: cost this month, cost last month and cost of the last session, in Home Assistant's currency (the app's number is taken as it is, not converted). Cost is energy times that one price, for every session: changing the price re-prices past months too, and peak or off-peak prices from the app are not used.

Session times come from the charger's own clock. This integration does not set that clock; the phone app does when it connects. Sessions dated before 2020 or more than a day in the future are left out.

## Dashboard card

<img src="docs/card.png" width="720" alt="abb-charger-card while charging, idle, and in Thai (invented data)">

The integration ships its own card and loads it for you. Edit a dashboard, add a card, search for **ABB charger**, or type:

```yaml
type: custom:abb-charger-card
```

It finds the charger by itself and shows the status, a slider for the current limit, live values while a car is charging, this month and last month, a bar per month and the latest sessions, each with its cost when a price is set. The bars run from the month of the first logged session to the current month, twelve at most; a month without charging shows 0. Power, current and voltage appear only while a car is charging. Text is English or Thai, following the language of the signed-in Home Assistant user.

| Option | Use |
| --- | --- |
| `device_id` or `entity` | Pick a charger when you have more than one. `entity` is any entity of that charger |
| `title` | Another name than the device's |
| `language` | `en` or `th`, to fix the language |

If the card type is unknown right after an update, reload the browser page once. To see the card with invented data outside Home Assistant, serve this repository (`python3 -m http.server`) and open `/docs/card-demo.html`.

## How it works, and what it stores

The charger only talks to a client that holds its Bluetooth key. The ChargerSync cloud hands that key to the account that owns the charger; the phone app fetches it the same way. During setup this integration signs in, fetches the key for the charger you picked, the list of past charging sessions and the price per kWh, and stores in Home Assistant: the charger's number, its Bluetooth address, your numeric account id, the key, the price, and the log of charging sessions (start, end, duration and energy of each; nothing else from the cloud's records). **Your password and login tokens are not stored.** After that nothing is sent to the cloud, until you choose to sign in again.

Each reading is one short Bluetooth connection: connect, authenticate, read, disconnect. Between readings the charger is free for the phone app. While the phone app is connected, Home Assistant cannot read the charger: status, limit and the live values become unavailable until the next successful reading, while the history and cost stay.

If the charger refuses the stored key twice in a row (each reading tries a second time before giving up), Home Assistant asks you to sign in again to fetch a new one. This path is covered by tests against a fake charger only; no real key change has been seen yet.

The integration only ever sends: the authentication handshake, five read requests (system information, status, current limit, lifetime energy, session history), and the "set current limit" command with a value from 6 A to the charger's maximum. After a set it reads the limit back and reports an error if the charger did not take it. See [docs/protocol.md](docs/protocol.md) for the wire format.

## Not included

Start and stop charging, schedules, charge modes, RFID cards, firmware updates, network setup, clock sync, and chargers that use the older unencrypted Bluetooth mode. If your charger has Wi-Fi or Ethernet and is online in the ChargerSync app, a cloud integration such as [arjenbos/ha-abb-chargersync](https://github.com/arjenbos/ha-abb-chargersync) or [Dviros/ha-abb-terra-ac](https://github.com/Dviros/ha-abb-terra-ac) does more.

## Troubleshooting

- **"Home Assistant cannot see the charger over Bluetooth"** during setup: close the phone app, check that the charger appears under Settings → Devices & services → Bluetooth → advertisement monitor, and move the adapter or proxy closer.
- **Status and live values unavailable now and then:** the phone app was connected, or the signal is weak. The next reading retries.
- **Charger switched off, or out of reach for a while:** status, the current limit and the live values are unavailable, also across a restart of Home Assistant. The history, monthly summary and cost stay, because they come from the log Home Assistant keeps. Home Assistant looks for the charger every 30 seconds and reads it when it is seen again, so there is nothing to reload. (With polling switched off for the entry, Home Assistant's own set-up retry applies instead, up to ten minutes apart, and nothing is shown until it succeeds.)
- **Asked to sign in again:** the key was refused twice in a row. Signing in fetches it again.
- **History sensors empty:** the charger has no finished session yet, its clock is wrong, or its firmware does not answer the history read. Status and the current limit still work. Once read, they do not need the charger: they keep their values while it is switched off. A session that ended just before the charger was switched off is added at the next reading, when the charger is on again.

## Development

```
pip install pytest cryptography aiohttp      # wire format, session, cloud client, history log
pytest

pip install 'pytest-homeassistant[bluetooth]'   # adds the tests that run inside Home Assistant
pytest

node --test tests/js/*.test.mjs                 # the dashboard card (Node 22.7 or newer)
```

No charger is needed: a fake one answers in the tests. The encrypted frames are checked by a round trip through that fake charger, not against bytes captured from a real one.

## Credits

The cloud research in [arjenbos/ha-abb-chargersync](https://github.com/arjenbos/ha-abb-chargersync) showed that Bluetooth and the cloud relay share one frame format, which is what made this possible.

## Licence

[MIT](LICENSE)
