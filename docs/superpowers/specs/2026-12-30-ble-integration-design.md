# ABB ChargerSync Bluetooth integration — design

Date: 2026-12-30. Owner said "build it, public repo" and skipped the question round, so every choice below is the builder's call unless marked **owner**.

## Why

Some ABB / ChargeDot wallchargers (for example the OEM 7 kW unit sold with Omoda and Jaecoo cars) have Bluetooth only. The ChargerSync cloud shows them offline, so the existing Home Assistant integrations, which all use the cloud relay, cannot read or control them. The phone app talks to them over Bluetooth. This integration does the same from Home Assistant.

## Goal, check, stop

- **Goal (owner):** a public, open-source, HACS-installable Home Assistant integration that shows the charger's status and sets its current limit over Bluetooth.
- **Check:**
  1. `pytest` passes: wire-format vectors, a full session against a fake charger, cloud response parsing.
  2. hassfest and HACS validation pass in CI.
  3. On the owner's Home Assistant: the charger is added through the UI flow, status reads "idle", the current limit reads 32 A, setting 17 A reads back 17 A, and it is set back to 32 A.
  4. No device number, MAC address, account, key or token anywhere in the repository.
- **Stop:** v0.1.0 is public and running on the owner's Home Assistant.

## Non-goals (v0.1)

Start/stop charging, schedules, charge modes, RFID, firmware, network setup, clock sync, the legacy unencrypted mode, Bluetooth auto-discovery. None could be tested today (no car plugged in, one firmware). The command numbers are in `docs/protocol.md` for whoever adds them.

**Anti-goal:** sending anything to a charger that the decompiled app does not send. No guessing bytes.

## Approaches

1. **Custom integration on Home Assistant's Bluetooth stack, key fetched once at setup — chosen.** Works with any HA Bluetooth adapter or proxy, installs through HACS, and after setup needs no cloud and stores no password.
2. Shell script plus `command_line` sensors. Works for one house; nobody else can install it, and it needs the account password on every poll.
3. Add a Bluetooth transport to an existing cloud integration by pull request. Those are built around the cloud relay session; the change would be large and depends on their maintainers.

## How it works

Protocol facts are in `docs/protocol.md` (from static analysis of ChargerSync 3.6.0 and verified live on firmware 1.2.7, encrypted mode 1).

- **Setup (config flow):** email + password → ChargerSync cloud login → list chargers → pick one → fetch that charger's Bluetooth key (`POST api/v2/devices/{id}/cipher`). The entry stores device number, account user id, key and info. The password and tokens are not stored. The charger's Bluetooth address is found by advertised name = device number; if it is not in range, setup says so.
- **Polling:** every 5 minutes by default (option, 30 s – 1 h): connect, authenticate (3-step AES-GCM handshake), read system info, status and current limit, disconnect. The connection is dropped between polls because the charger accepts one Bluetooth client and the phone app must still work. While Home Assistant's Bluetooth does not see the charger (switched off, out of reach), the coordinator looks for it every 30 seconds instead, which is a lookup and not a connection. A charger that is out of reach at start-up does not stop the set-up: the entry loads, because Home Assistant's own set-up retry waits up to ten minutes. A reading that fails, a stored log that cannot be read, and an entry with polling switched off keep Home Assistant's retry. Without a reading, status, limit and live values are unavailable, while the sensors that come from the stored log (last session, this month, last month, their costs and lists) stay available and are recomputed at local midnight, so a month end is not missed even when nothing is read (charger off, key refused). The owner of the first charger switches it off at the breaker between charges, so this is the normal state of the card.
- **Setting the limit:** the number entity opens a session, writes the limit (6 A to the maximum the charger reports), reads it back.
- **Key rejected:** after two refusals in a row the entry asks for re-authentication, which fetches the key again.
- **Charging history (owner, added during the build: "history and a monthly summary, shown in Home Assistant is enough"):** each poll also reads the lifetime energy counter and the charger's list of finished sessions. Sessions are merged by sequence number into a log stored by Home Assistant, because the charger keeps only a few. Sensors: lifetime energy, last session energy (with the 20 newest sessions as an attribute), energy this month (with session count and a 12-month summary) and energy last month. No PDF, no e-mail.
- **Entities:** status; current limit (number); maximum current; while charging: voltage, current, power (V × I), session energy, session duration, per the app's parser. Firmware goes on the device.

## Parts

| File | Job |
| --- | --- |
| `protocol.py` | Pure: frames, AES-GCM envelope, handshake bodies, parsers. No I/O. |
| `client.py` | One Bluetooth session over a bleak client: handshake, reads, optional set. |
| `cloud.py` | Login, device list, key fetch. Used by the config flow only. |
| `coordinator.py` | Polling, one session at a time, error mapping. |
| `config_flow.py`, `sensor.py`, `number.py`, `__init__.py`, `const.py` | Home Assistant glue. |

Tests run without Home Assistant installed (same trick as `ha-carlinko/tests/conftest.py`), against `protocol.py`, `client.py` with a fake charger, and `cloud.py` parsing.

## Known limits, stated in the README

- Tested on one charger: firmware 1.2.7, idle. Charging-time values follow the app's parser and are untested.
- Whether a key expires is unknown; re-authentication covers it.
- While Home Assistant is connected (a few seconds per poll) the phone app cannot connect, and the other way round.
- Unofficial. Not affiliated with ABB or ChargeDot.

## Left to the builder

Entity naming and icons, translation text (English and Thai), CI details.

## Added after release: history and price from the cloud (owner, 2026-12-30)

- **Why:** the charger's own list holds only its latest sessions, so the month of installation was short, and the price the owner set in the app is not on the charger at all. The cloud has both.
- **What:** each sign-in (setup, re-authentication, "Reconfigure") also fetches every session and the average price, once. Sessions go into the stored log, keyed by start time so a session known from Bluetooth and the cloud counts once. The price becomes an option the owner can edit; cost sensors and the card show energy times that price in Home Assistant's currency.
- **Approaches considered:** (1) poll the cloud in the background: refused, because it needs a stored password or token and one sign-in ends another, which would fight the phone app; (2) import once at sign-in: chosen; (3) store a cost per session: left out, one price is what the owner asked for and a price change re-pricing the past is accepted.
- **Limits:** cloud times are read as Home Assistant's time zone; only the average price is used; a failed history fetch does not stop the sign-in and is reported.
