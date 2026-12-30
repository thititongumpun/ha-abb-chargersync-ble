"""ChargerSync encrypted Bluetooth wire format. Pure: no I/O, no Home Assistant.

See docs/protocol.md for where each layout comes from.
"""
from __future__ import annotations

import struct
from functools import reduce
from operator import xor

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

AUTH, SYS, STATUS, POWER, SET, TOTAL, HISTORY = 0xFE, 0xB1, 0xB5, 0xE0, 0xC0, 0xB8, 0xB7
# Read-only queries and their fixed bodies, as RequestBodyFactory builds them.
QUERIES = {SYS: b"", STATUS: b"\0", POWER: b"", TOTAL: b"", HISTORY: b"\0"}
STATES = {0: "idle", 1: "connected", 2: "waiting", 3: "reserved", 4: "suspended_evse",
          5: "suspended_ev", 6: "charging", 7: "pausing", 8: "finished", 14: "out_of_service", 15: "fault"}
MIN_AMPS, MAX_AMPS = 6, 32
CLOCK_SET = 1_577_836_800  # 2020-01-01: a session dated before this comes from a clock that was never set


class ProtocolError(Exception):
    """Malformed data, or a request this integration refuses to build. Messages carry no identifiers."""


def _check(ok: bool, message: str) -> None:
    if not ok:
        raise ProtocolError(message)


def identity(number: str, user_id: int) -> bytes:
    """48-byte record sent in auth step 3: device number, 02 01, account id as ASCII digits."""
    _check(number.isascii() and number.isalnum() and 6 <= len(number) <= 20
           and 0 < user_id <= 2147483647, "invalid charger number or account id")
    return struct.pack("<20sBB15s11x", number.encode(), 2, 1, str(user_id).encode())


def associated(number: str, version: int) -> bytes:
    """AES-GCM associated data: device number padded to 20 bytes, then the firmware number."""
    _check(number.isascii() and len(number) <= 20 and 0 < version <= 32767, "unsupported firmware number")
    return struct.pack("<20sh", number.encode(), version)


def advertised(manufacturer_data: dict[int, bytes]) -> tuple[int, int]:
    """(encryption mode, firmware number) from the advertisement's FE manufacturer field."""
    # bleak splits off the first two bytes as a little-endian company id; put them back.
    fields = [struct.pack("<H", k) + v for k, v in manufacturer_data.items() if k & 255 == 0xFE]
    _check(len(fields) == 1 and len(fields[0]) >= 5, "no ChargerSync advertisement")
    raw = fields[0][3:5].replace(b"\x56", b"\0")  # the app maps 0x56 to zero
    number = int.from_bytes(raw, "little", signed=True)
    _check(number > 0, "unsupported firmware number")
    return fields[0][1], int(str(number).ljust(3, "0"))


def frame(cmd: int, payload: bytes, encrypted: bool = True) -> bytes:
    length = len(payload) if encrypted else len(payload) - 8
    header = struct.pack("<BBHHB", 0xFE, cmd, 0, length, 0xA5 if encrypted else 0)
    return header + bytes([reduce(xor, header + payload)]) + payload


def request(cmd: int, body: bytes, token: bytes, key: bytes, aad: bytes, iv: bytes, info: bytes) -> bytes:
    """Build one encrypted request. This allow-list is the only place frames are made."""
    if cmd == AUTH:
        _check((body[:1], len(body)) in ((b"\1", 17), (b"\2", 17), (b"\3", 49)), "invalid handshake request")
    elif cmd == SET:
        # RequestBodyFactory.buildPowerControlRequestBody: port 0, then amps. The app's slider starts at 6 A.
        _check(len(body) == 2 and body[0] == 0 and MIN_AMPS <= body[1] <= MAX_AMPS, "current limit outside 6..32 A")
    else:
        _check(cmd in QUERIES and body == QUERIES[cmd], "command not allowed")
    _check(len(token) == 8 and len(key) == len(info) == 16 and len(aad) == 22 and len(iv) == 12,
           "bad session parameter lengths")
    sealed = AESGCM(key).encrypt(iv, token + body, aad)
    payload = sealed[:-16] + (aad if cmd == AUTH else b"") + iv + sealed[-16:]
    return frame(cmd, payload + (info if cmd == AUTH else b""))


class Frames:
    """Reassemble notifications into (command, result, payload) frames."""

    def __init__(self, encrypted: bool = True) -> None:
        self.buf = bytearray()
        self.prefix = 8 if encrypted else 16

    def feed(self, chunk: bytes) -> list[tuple[int, int, bytes]]:
        self.buf.extend(chunk)
        out = []
        while len(self.buf) >= 8:
            # CDBleResponse.process accepts either marker and skips anything before it.
            if self.buf[0] not in (0xFE, 0xAA):
                start = next((i for i, b in enumerate(self.buf) if b in (0xFE, 0xAA)), len(self.buf))
                del self.buf[:start]
                continue
            size = struct.unpack_from("<H", self.buf, 4)[0]
            _check(size <= 1024, "oversized response")
            end = self.prefix + size
            if len(self.buf) < end:
                break
            data = bytes(self.buf[:end])
            del self.buf[:end]
            _check(reduce(xor, data) == 0, "checksum mismatch")
            out.append((data[1], data[2], data[self.prefix:]))
        return out


def reply(cmd: int, payload: bytes, key: bytes, aad: bytes) -> tuple[bytes, bytes]:
    """Decrypt a response payload into (session token, body). Raises InvalidTag on a wrong key."""
    extra = 22 if cmd == AUTH else 0
    _check(len(payload) >= 8 + 28 + extra, "short encrypted response")
    plain = AESGCM(key).decrypt(payload[-28:-16], payload[:-28 - extra] + payload[-16:], aad)
    return plain[:8], plain[8:]


def parse_system(body: bytes, number: str) -> dict:
    """QuerySysInfoResponse: device number at 0..19, firmware patch/minor/major at 28..30, model at 31..50."""
    _check(len(body) >= 31 and body[:20].rstrip(b"\0") == number.encode(), "system reply missing or for another charger")
    model = body[31:51].rstrip(b"\0").decode("ascii", "ignore").strip()
    return {"firmware": ".".join(map(str, body[28:31][::-1])), "model": model if model.isprintable() and model else None}


def parse_status(body: bytes) -> dict:
    """ReadStatusResponse: state byte, then session values while charging (state 6)."""
    _check(len(body) >= 1, "empty status reply")
    result: dict = {"state": STATES.get(body[0])}
    if body[0] != 6:
        return result
    _check(len(body) >= 2, "truncated charging status")
    phases = 3 if body[1] else 1
    fmt = "<BIH" + "IH" * phases  # phase flag, session id, energy, then voltage and current per phase
    _check(len(body) >= 1 + struct.calcsize(fmt), "truncated charging status")
    values = struct.unpack_from(fmt, body, 1)
    result["energy"] = values[2] / 100
    for i in range(phases):
        suffix = f"_l{i + 1}" if i else ""
        result["voltage" + suffix] = values[3 + 2 * i] / 100
        result["current" + suffix] = values[4 + 2 * i] / 100
    # V x I per phase: apparent power, close to real power for an EV charger.
    result["power"] = round(sum(values[3 + 2 * i] * values[4 + 2 * i] for i in range(phases)) / 10000, 1)
    rest = body[1 + struct.calcsize(fmt):]
    if len(rest) >= 4:
        result["duration"] = int.from_bytes(rest[:4], "little")
    return result


def parse_power(body: bytes) -> dict:
    """QueryPowerControlResponse: port, maximum amps, then the limit as a little-endian integer."""
    _check(3 <= len(body) <= 6 and body[0] == 0, "unexpected current-limit reply")
    return {"max_current": body[1], "limit": int.from_bytes(body[2:], "little")}


def parse_total(body: bytes) -> dict:
    """QueryChargeQuantityResponse: lifetime energy as a uint32 in 0.01 kWh."""
    _check(len(body) >= 4, "truncated lifetime energy reply")
    return {"total_energy": int.from_bytes(body[:4], "little") / 100}


def parse_history(body: bytes) -> list[dict]:
    """HistoryChargeRecordResponse: a 4-byte header (body length, record count), then 38-byte session records.

    Only finished sessions with a plausible date are returned. The record's user-id field (RFID card or
    account) is skipped.
    """
    _check(len(body) >= 4, "truncated history reply")
    # Another record size would be read as junk and then kept in the stored log for good: refuse it.
    _check(len(body) == 4 + 38 * struct.unpack_from("<H", body, 2)[0], "history reply is not whole 38-byte records")
    records = []
    for pos in range(4, len(body), 38):
        seq, energy = struct.unpack_from("<IH", body, pos)
        start, end, duration = struct.unpack_from("<III", body, pos + 25)
        if end > start >= CLOCK_SET:
            records.append({"seq": seq, "energy": energy / 100, "start": start, "end": end, "duration": duration})
    return records
