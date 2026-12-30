# ChargerSync local Bluetooth protocol

How the ChargerSync phone app (3.6.0) talks to a charger over Bluetooth LE, as far as this integration uses it. Layouts come from static analysis of the Android app. What was also checked against a real charger is marked "verified live".

## Verified live

One charger: ABB-branded 7 kW wallbox supplied with Omoda / Jaecoo cars (Bluetooth only), firmware 1.2.7, advertised encryption mode 1, idle with no car plugged in, on 2026-12-30.

| Exchange | Result |
| --- | --- |
| Encrypted authentication, steps 1 to 3 | Accepted |
| B1 system information | Firmware 1.2.7 |
| B5 status | 0, idle |
| E0 output current | Port 0, limit 32 A, maximum 32 A |
| C0 set output current | 32 A to 17 A and back to 32 A, each read back with E0 |
| B8 lifetime energy | A plausible kWh total, 5-byte body |
| B7 session history | 38-byte records behind a 4-byte header; a second and third session returned the same records |

The write capacity was 20 bytes. The three authentication notifications were 100, 68 and 68 bytes; the system reply spanned 100 and 13 bytes; status and current replies were 46 and 47 bytes. No pairing and no clock sync were needed. On one connection the first reply started with bytes that are not a frame marker; the cause is unknown, and the decoder skips to the next marker as the app's does.

## Evidence and limits

The following layouts come from static inspection of the ChargerSync 3.6.0 APK. SDK names below refer to com.chargedot.bluetooth.library, app names to com.abbemobility.chargersync. DEX instructions were checked for CDBleClient$11.onNotify, BleConnectWorker.write and the current slider because the partial Java output was incomplete. The research notes in [arjenbos/ha-abb-chargersync](https://github.com/arjenbos/ha-abb-chargersync) describe the cloud variant of the same frame format and list the cloud endpoints. The successful session verifies the encrypted path for this unit and firmware only. Legacy authentication, other firmware, charging states and all settings are code evidence only.

### Transport and mode

* AndroidManifest.xml metadata, CDSDKInitializer and CDBleConfig.parseUUID select service FFF0, characteristic FFF3 and the misleadingly named descriptor FFF4, which is the notify characteristic. CDBleClient requests MTU 256 and enables FFF4 notifications before identity authentication. No extra application initialization write was found. The 8a97f7c0 service is absent from this path. Its purpose is unknown.
* CDBleClient.writeAndResp calls writeNoRsp. BleWriteNoRspRequest.startWrite and BleConnectWorker.write send consecutive slices of at most negotiated MTU minus three, write type 1, without a fragment header. The worker waits for its local write callback for up to 100 ms per slice. Default writeDelayInMillis is zero. Bleak uses response=False and the characteristic's reported capacity.
* CDBleResponse.process(byte[]) accumulates notifications, looks for FE or AA, checks the declared size (maximum 1024) and XOR. CDBleClient$11.onNotify dispatches the body after the 16-byte logical prefix. This integration serializes requests, checks command and result and authenticates each reply with GCM.
* CDBleClient.getManufacturerData skips three length-prefixed advertising fields and reads the fourth without the AD type. isEncryptedDevice requires at least five bytes starting FE. updateDeviceInfoFromScanRecord uses byte 1 for supportedEncryptionMode. Bleak puts the first two bytes into its little-endian manufacturer ID. This integration reconstructs them and requires one matching FE field and mode 1. Bytes 3 and 4 each map 56 hex to zero, then form a signed little-endian short. Decimal digits are right-padded with zeros to at least three characters and split as major, minor, rest (StringUtils.paddingRight). There is no firmware threshold in this decision.
* BleConnectOptions.Builder defaults to automatic mode (-1), with insecure fallback enabled. Force 0 disables encryption and force 1 requires the advertisement. CDBleClient.autoIdentityAuth can fall back for missing credentials or certain authentication failures. AbbBluetoothClient records mode 2 with an unencrypted connection after success. DEX references to isBleEncryptionPack were in FirmwareDao_Impl and ChargerCapabilitiesUtils.getFirmwareInfo, outside this selection logic. This integration never downgrades. We did not establish whether this firmware would accept a legacy connection.

### Account and binding

BaseBluetoothFragment.connectViaBluetooth passes the MAC, device number and numeric device ID to AbbBluetoothClient.initBluetoothConnection. MainViewModel's constructor sets CDBleClient.setUserId from HawkManager.getCurrentUserId(). The numeric device ID selects the cipher. The signed-in user's decimal ID goes in the identity body. This integration uses the matching authenticated CipherResponse.userId and checks deviceNumber.

AbbBluetoothClient.loadCipher calls ChargerRepository.getCipherForChargerId (POST api/v2/devices/{id}/cipher, getCipherForCharger). CipherResponse contains deviceNumber, userId and cipher. SecureManager.encryptCipher/decryptCipher stores the two UTF-8 strings locally using an Android Keystore key per account and separate GCM IVs. AbbBluetoothClient.decodeHex converts secretKey and info to 16 bytes each. The SDK uses secretKey directly for AES and includes info in authentication requests. Those Android storage IVs are unrelated to BLE IVs. The app can reuse a cached cipher if fetching fails. Thus the demonstrated path needs provisioned credentials, but the BLE algorithm itself makes no cloud call. Offline reuse and credential lifetime were not tested.

EnterPinFragment and EnterPinViewModel.addCharger pass a serial and PIN to ChargerRepository.addCharger. The app also calls isDeviceBound. The API inventory lists addDevice (POST api/v2/devices/bind) and resetPinCode separately. Neither BLE identity format has a PIN or explicit binding action. That separation suggests ordinary session authentication. The app cannot establish what firmware persists for an arbitrary user ID. Neither zero nor a different account was tried, and their safety is unknown.

### Wire format

All byte literals below are hexadecimal, lengths and offsets decimal, multibyte integers little-endian. Concatenation uses ||. Both envelopes start with an eight-byte header.

```
marker || command || result || 00 || length:u16 || flag || xor
```

RequestBodyFactory.wrap and encryptedWrap set result to zero. The marker is FE except for commands BA and D9, which use AA. The XOR of every byte including the checksum is zero. A nonzero response result ends the session in this integration. The token starts as eight zeros. RequestBodyFactory.setToken updates it after authentication.

* Legacy uses flag 00 and length equal to body length. The wire payload is token[8] || body. Total size is 16 + length.
* Encrypted requests use flag A5 and length equal to the entire payload after the header. Total size is 8 + length. AESUtils uses AES-128-GCM, no padding, a fresh random 12-byte IV for every request and a 16-byte tag. AAD is the device number padded with zeros to 20 bytes followed by the two-byte firmware number obtained by removing dots and parsing decimal digits (ByteUtils.fromShort). On this unit 1.2.7 gives 7F 00. Use the advertisement until B1 replaces the firmware version. The SDK uses zero for a failed parse. This integration requires a valid version and alphanumeric serial.
* Encrypt token[8] || body with this AAD. For FE authentication requests the payload is ciphertext || AAD[22] || IV[12] || tag[16] || info[16]. For every other request it is ciphertext || IV[12] || tag[16]. The AAD is still authenticated when omitted on the wire.
* Successful encrypted replies follow CDBleResponse.process. FE carries ciphertext || AAD[22] || IV[12] || tag[16], without info. Other responses carry ciphertext || IV[12] || tag[16]. Authenticate with the locally constructed AAD, decrypt and separate the leading eight token bytes. For FE the SDK appends that token and the transmitted AAD to the parsed body for EncryptedIdentityAuthResponse.process. This integration keeps them separate. No native crypto was needed.

### Authentication (command FE, decimal 254)

The shared identity record is 48 bytes. Offsets 0–19 hold the device number without hyphens, zero padded. Bytes 20–21 are 02 01. Offsets 22–36 hold the decimal account ID as ASCII, zero padded. Bytes 37–47 are zero. See RequestBodyFactory.buildIdentityAuthenticationRequestBody and CDBleClient.autoIdentityAuth step 3.

**Encrypted, verified live.** RequestBodyFactory.buildEncryptedIdentityAuthenticationRequestBody, CDBleClient.autoIdentityAuth and its nested listeners, and EncryptedIdentityAuthResponse.process give the following bodies after removing the token.

| Step | Request | Successful response |
| --- | --- | --- |
| 1 | 01 then 16 fresh random client bytes | 01 00, echoed client nonce, 16-byte nonzero server nonce |
| 2 | 02 then that server nonce | 02 00 and the new token in the decrypted prefix |
| 3 | 03 then the 48-byte identity record, using the step 2 token | 03 00 |

Use the zero token through step 2. This integration checks the client echo, the server nonce and the authentication tags, and requires a successful acknowledgement for every step. It does not compare the AAD copy sent on the wire: the tag is checked against the locally built AAD, which covers the same bytes. A non-zero frame result, a non-zero byte after the step number, or a failed tag counts as "key not accepted"; a reply that verifies but has the wrong shape is treated as a glitch and retried. The SDK requests system information after step 3, then normally synchronizes time. All three reads here succeeded without time sync.

**Legacy, code only.** DES3Utils.encrypt uses single DES in ECB with PKCS5 padding, no IV, and the fixed eight-byte SDK constant assembled in RequestBodyFactory.buildIdentityAuthenticationRequestBody (lines 524–532 in the targeted decompilation). The 48-byte record gives 56 ciphertext bytes. Send 80 00 followed by the ciphertext padded with zeros to 128 bytes, a 130-byte body. IdentityAuthResponse.process and autoIdentityAuth require status zero at offset 0, hardware text at 1–20, reversed firmware triple at 21–23, communication version at 24–25 and an eight-byte session token at 26–33. The app normally follows with clock sync. This integration implements only encrypted authentication.

### Read and time commands

CMD, RequestBodyFactory and the named response classes provide the following formats. Offsets start at the decoded body, after the token.

| Command | Request body | Response |
| --- | --- | --- |
| B1 / 177 READ_SYS_INFO | Empty, buildQuerySysInfoRequestBody | QuerySysInfoResponse.process reads the number at 0–19, protocol at 26–27, firmware as patch, minor, major at 28–30, model at 31–50, rated current at 54, charge mode at 56, schedule at 57–60, voice at 61 and device time at 62–65 when present. |
| B5 / 181 READ_STATUS | 00, buildReadStatusRequestBody | ReadStatusResponse.process reads state at byte 0. State-specific data follows. |
| E0 / 224 QUERY_POWER_PERCENT | Empty, queryPowerPercent | QueryPowerControlResponse.process reads port at 0, max amps at 1 and unsigned little-endian output limit in the remaining bytes. This unit returned one byte for the limit. |
| B8 / 184 READ_TOTAL_CHARGE_CMD | Empty, buildQueryChargeQuantityRequestBody | QueryChargeQuantityResponse.process reads a u32 in 0.01 kWh at 0–3: the energy delivered over the charger's life. |
| B7 / 183 READ_HISTORY_CHARGE_RECORDER_CMD | 00, buildHistoryChargeRecordRequestBody | HistoryChargeRecordResponse.process: see "Session history" below. |
| E6 / 230 QUERY_CHARGE_MODE | Empty, queryChargeModeRequestBody | QueryChargeModeResponse.process reads mode at 0. Mode 0 clears the times. Mode 1 reads start hour, minute, end hour, minute at 1–4 and adjusts hours by the local UTC offset. |
| B0 / 176 SYNC_TIME | Unix seconds u32 followed by one byte equal to 12 plus the local UTC offset in whole hours, buildSyncTimeRequestBody and DateUtils.timeZone | SyncTimeResponse.process reads Unix seconds u32. This changes device time and was omitted. |

ReadStatusResponse maps 00 to idle, 01 connected without charging, 02 waiting, 03 reserved, 04 suspended by EVSE, 05 suspended by EV, 06 charging, 07 pausing, 08 finished with plug still connected, 0E unavailable (named out_of_service here, because "unavailable" is a reserved state in Home Assistant) and 0F fault. The last two have two diagnostic bytes. For charging, processCharging reads a phase flag u8, order u32, energy u16 / 100, voltage u32 / 100 and current u16 / 100. Nonzero phase adds two more voltage/current pairs. Duration u32 and rated current u8 follow when present. This integration reads the state and, while charging, energy, voltage, current and duration.

## Session history

**Verified live on 2026-12-30, read only.** The body starts with a 4-byte header: the body length including this header as u16, then the record count as u16. Each 38-byte record is

| Offset | Field |
| --- | --- |
| 0–3 | Sequence number, u32. The app's cloud upload uses it to drop duplicates |
| 4–5 | Energy, u16 in 0.01 kWh |
| 6–9 | Four mode bytes, not used here |
| 10–24 | User id, 15 bytes (RFID card or account). Not read by this integration |
| 25–28, 29–32 | Start and end, Unix seconds u32 |
| 33–36 | Duration in seconds, u32 |
| 37 | Stop reason, u8, not used here |

SessionSyncService reads the list once per connection (AbbBluetoothClient.readChargeSessions calls CDBleClient.historyChargeRecord) and uploads it; no acknowledge or delete command follows, and a second read returned the same records. How many sessions the charger keeps is unknown. The app refuses frames over 1024 bytes, which leaves room for about 25 records. This integration refuses a body that is not exactly the counted number of 38-byte records, skips records without a start and end or dated before 2020 (a clock that was never set), merges the rest into its own log by start time (the charger has one outlet, so no two sessions start in the same second; the sequence number restarts after a reset), and treats both reads as optional: if the charger refuses or does not answer, the session still returns status and the current limit.

## History and price in the cloud

Not Bluetooth, but the only source for two things the charger does not hold. Both are read once, with the token of the sign-in that fetches the key. Seen on one account; only `GET` was tried.

| Request | Reply |
| --- | --- |
| `GET api/v2/devices/{id}/price` | The "energy plan" set in the app: `averagePrice` (a decimal as text), `onPeakPrice`, `midPeakPrice`, `offPeakPrice` with their start and end times, `open`, `currencyType` (an internal number; `GET api/v2/currencies` maps it to a name and a symbol, not to an ISO code). The app has no Bluetooth command for a price: it lives in the cloud only |
| `GET api/v2/devices/{id}/sessions?page=0&per_page=100&startTime=…&endTime=…` | `data`: sessions, newest first, with `startTime` and `stopTime` (`YYYY-MM-DD HH:MM:SS`, no zone), `duration` in seconds, `energy` in Wh and `cost`. `meta.links.next` is empty on the last page |

- Both times are required, in the same format with the space sent as `%20`. Without them the reply is HTTP 400.
- The start time and duration of a session matched the charger's own Bluetooth record to the second, read in the local time zone. The sum of all sessions matched the lifetime counter (command B8) to within 0.2 kWh.
- The cloud held every session since the charger was first used. The charger's own list (command B7) held only a few of the same month.
- A new sign-in makes the previous token answer HTTP 401: one session per account.

## Setting the current limit

**Verified live in encrypted mode on 2026-12-30, charger idle, no car plugged in.** The limit was changed from 32 A to 17 A and back. Each session read the limit with E0 before and after the C0 write, and the charger returned result 0. Not tested: setting while charging, values below 6 A, the legacy form. There is no C0 read in this flow. The slider coroutine in LoadBalanceFragment.onViewCreated skips its initial event, calls PowerControl.setPort(0) and setOutputCurrent with the slider integer, then writePowerControl. AbbBluetoothClient.writePowerControl calls CDBleClient.powerControl and RequestBodyFactory.buildPowerControlRequestBody. The body is 00 || amps:u8, so 17 A is 00 11 and 32 A is 00 20. The UI also has a below-6 correction in powerControlListener. This integration does not perform it.

For encrypted mode, let C and T be the ciphertext and tag from AES-GCM over the session token followed by those two bytes, using the same 22-byte AAD and a fresh IV. The exact 46-byte frame layout is

```
FE C0 00 00 26 00 A5 XOR || C[10] || IV[12] || T[16]
```

XOR covers all other bytes. A fixed replay frame would be invalid because the token and IV are session-specific. The equivalent legacy layout is FE C0 00 00 02 00 00 XOR || token[8] || 00 || amps. This integration sends only the encrypted form, port 0, 6..32 A and never above the maximum the charger reports. After the write it reads E0 again and raises an error when the limit is not the requested one.
