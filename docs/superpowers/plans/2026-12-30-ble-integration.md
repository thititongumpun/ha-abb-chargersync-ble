# ABB ChargerSync Bluetooth Integration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A HACS-installable Home Assistant integration that reads a Bluetooth-only ABB/ChargeDot wallcharger and sets its current limit.

**Architecture:** A pure wire-format module, a transport-agnostic session function, and a tiny cloud client used only at setup to fetch the charger's key. Home Assistant glue (coordinator, config flow, sensor, number) connects through HA's Bluetooth stack, one short connection per poll.

**Tech Stack:** Python 3.14, Home Assistant 2026.12, `bleak` / `bleak-retry-connector` and `cryptography` (all shipped with HA), `aiohttp`, `pytest`.

**Spec:** `docs/superpowers/specs/2026-12-30-ble-integration-design.md`. Wire facts: `docs/protocol.md`.

## Global Constraints

- Domain `abb_chargersync_ble`; package `custom_components/abb_chargersync_ble`.
- Only these commands may ever be built: `0xFE` auth steps 1–3, the reads `0xB1`, `0xB5` (body `00`), `0xE0`, `0xB8`, `0xB7` (body `00`), and `0xC0` with body `00 || amps`, 6 ≤ amps ≤ 32. Anything else raises. (`0xB8` and `0xB7` were added with the charging-history request, after a read-only live check.)
- Never downgrade to the unencrypted mode. Advertised mode must be 1.
- No password or OAuth token in the config entry. Entry data: `address`, `device_number`, `user_id`, `key`, `info` (hex), `name`.
- Never log device number, address, key, info, user id, or raw frames.
- Nothing identifying the owner's charger or account in the repository. Tests use synthetic values.
- `protocol.py`, `client.py`, `cloud.py`, `sessions.py` import nothing from `homeassistant` (tests run without HA).
- No code copied from other integrations (the reference repo has no licence). Facts only.

## Review Focus

1. Charger out of range or busy with the phone app → entities go unavailable, next poll retries, no stuck connection.
2. A notification split at any byte boundary, or two frames in one notification → decoded correctly.
3. Key no longer accepted (bad tag or non-zero auth result, twice in a row) → re-authentication is requested, not an endless silent failure. One odd reply must not stop polling.
4. Setting a limit above the charger's reported maximum or below 6 A → refused before any write.
5. A poll and a "set limit" at the same moment → one session at a time, never two connections.

---

### Task 1: Wire format (`protocol.py`)

**Files:** Create `custom_components/abb_chargersync_ble/protocol.py`, `tests/conftest.py`, `tests/test_protocol.py`, `pytest.ini`.

**Produces:**
- `class ProtocolError(Exception)`
- `AUTH, SYS, STATUS, POWER, SET = 0xFE, 0xB1, 0xB5, 0xE0, 0xC0`; `STATES: dict[int, str]`
- `identity(number: str, user_id: int) -> bytes` (48 bytes)
- `associated(number: str, version: int) -> bytes` (22 bytes, the GCM AAD)
- `advertised(manufacturer_data: dict[int, bytes]) -> tuple[int, int]` → `(mode, version)`
- `request(cmd: int, body: bytes, token: bytes, key: bytes, aad: bytes, iv: bytes, info: bytes) -> bytes`
- `class Frames` with `feed(chunk: bytes) -> Iterator[tuple[int, int, bytes]]` → `(cmd, result, payload)`
- `reply(cmd: int, payload: bytes, key: bytes, aad: bytes) -> tuple[bytes, bytes]` → `(token, body)`; raises `cryptography.exceptions.InvalidTag`
- `parse_system(body: bytes, number: str) -> dict` → `{"firmware": "1.2.7", "model": str | None}`
- `parse_status(body: bytes) -> dict` → `{"state": "idle", ...}`; when charging adds `energy` (kWh), `voltage`, `current`, `power`, `duration` (s); three-phase adds `voltage_l2/l3`, `current_l2/l3`
- `parse_power(body: bytes) -> dict` → `{"max_current": int, "limit": int}`

- [ ] Tests first (`tests/test_protocol.py`): legacy vector `feb500000100004a000000000000000000` decodes with `Frames(encrypted=False)`; encrypted auth-3 request is 131 bytes, flag `A5`, XOR 0, round-trips through `reply`; `request(SET, b"\0\x11", …)` is 46 bytes starting `fe c0 00 00 26 00 a5`; SET with amps 5, 33, port 1, or empty body raises; unknown command raises; a doubled frame fed in chunks of 1, 7, 20, 253 bytes yields two equal frames; leading noise and `AA` marker accepted; flipped byte → `ProtocolError`; wrong AAD → `InvalidTag`; `advertised({0x01FE: bytes([0, 0x7F, 0])}) == (1, 127)`; `parse_status(b"\0") == {"state": "idle"}`; single-phase charging body `b"\6" + pack("<BIHIHIB", 0, 42, 125, 23000, 1600, 3600, 32)` → energy 1.25, voltage 230.0, current 16.0, power 3680.0, duration 3600; three-phase body sums power over phases; truncated charging body → `ProtocolError`; `parse_power(b"\0\x20\x11") == {"max_current": 32, "limit": 17}`.
- [ ] Run: `uv run --with pytest --with cryptography --with aiohttp pytest -q` → fails (module missing).
- [ ] Implement from `abb_ble.py` in the research notes (same logic, `ProtocolError` instead of `Stop`).
- [ ] Run again → pass. Commit.

### Task 2: Session (`client.py`)

**Files:** Create `custom_components/abb_chargersync_ble/client.py`, `tests/test_client.py`.

**Consumes:** Task 1.

**Produces:**
- `class AuthFailed(ProtocolError)`; `class Rejected(ProtocolError)` with `.result`
- `@dataclass(frozen=True) class Credentials: device_number: str; user_id: int; key: bytes; info: bytes`
- `async def run(write: Callable[[bytes], Awaitable[None]], inbox: asyncio.Queue[bytes], chunk: int, creds: Credentials, version: int, amps: int | None = None, timeout: float = 12) -> dict` → merged `parse_system | parse_status | parse_power`. With `amps`, writes the limit only if it differs, then re-reads `POWER`.

- [ ] Tests first with a fake charger in the test file (decrypts requests with the same key, answers in 20-byte notifications): full read returns `{"firmware": "1.2.7", "state": "idle", "max_current": 32, "limit": 32, ...}`; `amps=17` → fake receives exactly one `SET` with body `00 11` and result has `limit == 17`; `amps=32` when already 32 → no `SET` sent; `amps=40` → `ProtocolError`, no `SET` sent; fake with a different key → `AuthFailed`; fake answering auth step 3 with result 1 → `AuthFailed`; fake answering `STATUS` with result 5 → `Rejected`; silent fake → `TimeoutError` within the timeout; wrong client-nonce echo → `AuthFailed`.
- [ ] Run → fail. Implement. Run → pass. Commit.

### Task 3: Cloud key fetch (`cloud.py`)

**Files:** Create `custom_components/abb_chargersync_ble/cloud.py`, `tests/test_cloud.py`.

**Produces:**
- `class CloudError(Exception)`; `class CloudAuthError(CloudError)`
- `async def login(session: aiohttp.ClientSession, username: str, password: str) -> str` → `Authorization` header value. `POST {API}api/oauth/token`, form `grant_type=password`, app client id/secret, header `X-APP-VERSION`.
- `async def devices(session, auth: str) -> list[dict]` → `[{"id": int, "number": str, "name": str}]` from `GET api/v2/devices`
- `async def credentials(session, auth: str, device_id: int, number: str) -> dict` → `{"device_number", "user_id", "key", "info"}` (hex strings) from `POST api/v2/devices/{id}/cipher`; refuses a reply for another device or keys that are not 16 bytes.

- [ ] Tests first with a fake session (no network): good login → `"Bearer abc"`; HTTP 400/401 on login → `CloudAuthError`; HTTP 500 → `CloudError`; device list shape; cipher for another device number → `CloudError`; 15-byte key → `CloudError`; redirects are not followed.
- [ ] Run → fail. Implement. Run → pass. Commit.

### Task 4: Home Assistant glue

**Files:** Create in `custom_components/abb_chargersync_ble/`: `manifest.json`, `const.py`, `__init__.py`, `coordinator.py`, `entity.py`, `config_flow.py`, `sensor.py`, `number.py`, `strings.json`, `translations/en.json`, `translations/th.json`. Root: `hacs.json`.

**Consumes:** Tasks 1–3.

- `coordinator.py`: `ChargerCoordinator(DataUpdateCoordinator[dict])`; `_async_update_data()` and `async_set_limit(amps: int)` both go through one `asyncio.Lock`. Uses `bluetooth.async_last_service_info(hass, address, connectable=True)`, `establish_connection(BleakClient, device, name)`, always disconnects in `finally`. `AuthFailed` / `InvalidTag` → `ConfigEntryAuthFailed`; everything else → `UpdateFailed`.
- `config_flow.py`: steps `user` (email, password) → `device` (only when several) → entry; `reauth_confirm` refetches the key for the entry's device; options flow `scan_interval` 30–3600 s, default 300. Errors: `invalid_auth`, `cannot_connect`, `not_in_range`; aborts: `no_devices`, `unsupported_mode`, `already_configured`.
- Entities: sensors `state` (enum), `max_current`, `voltage`, `current`, `power`, `energy`, `duration`; number `limit` (6 … `max_current`, step 1 A).
- [ ] Check: `python -m compileall -q custom_components` clean; `tests/test_manifest.py` asserts manifest keys, that `strings.json` equals `translations/en.json`, and that every translation has the same keys; the three pure modules do not import `homeassistant`. Commit.

### Task 5: Repository

**Files:** `README.md`, `LICENSE` (MIT), `docs/protocol.md` (the research notes with no charger-specific data), `.gitignore`, `.github/workflows/ci.yml` (pytest, hassfest, HACS action with `ignore: brands`).

- [ ] Check: `rg` for the owner's device number, address, e-mail, key material and private host names over the whole tree returns nothing. Commit.

### Task 6: Live check on the owner's Home Assistant

- [ ] Copy the package to `/config/custom_components/`, restart HA, add the entry through the config flow.
- [ ] Expect: state `idle`, limit 32 A; set the number to 17 → 17; set back to 32 → 32. Record the result in the README's "Tested on" table.

### Task 7: Review, publish

- [ ] Independent review of the whole tree against the spec; fix findings.
- [ ] Create the public GitHub repository, push `main`, tag `v0.1.0`, confirm CI is green.
