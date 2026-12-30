from functools import reduce
from operator import xor
from struct import pack

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from abb_chargersync_ble import protocol as p

SERIAL = "TESTUNIT"
KEY, INFO, IV, TOKEN = bytes(range(16)), bytes(16), bytes(12), bytes(8)
AAD = p.associated(SERIAL, 127)


def sealed(cmd, body, marker=0xFE):
    """An encrypted non-auth frame, as the charger would send it."""
    ct = AESGCM(KEY).encrypt(IV, TOKEN + body, AAD)
    frame = bytearray(p.frame(cmd, ct[:-16] + IV + ct[-16:]))
    frame[7] ^= frame[0] ^ marker
    frame[0] = marker
    return bytes(frame)


def test_legacy_vector():
    vector = bytes.fromhex("feb500000100004a000000000000000000")
    assert p.frame(p.STATUS, TOKEN + b"\0", encrypted=False) == vector
    assert p.Frames(encrypted=False).feed(vector) == [(p.STATUS, 0, b"\0")]


def test_identity_and_aad():
    ident = p.identity(SERIAL, 42)
    assert len(ident) == 48 and ident[:8] == b"TESTUNIT" and ident[20:25] == b"\2\1" + b"42\0"
    assert AAD == b"TESTUNIT" + bytes(12) + b"\x7f\0"
    for number, user in (("bad serial!", 1), ("OK1234", 0), ("OK1234", -1), ("x" * 21, 1)):
        with pytest.raises(p.ProtocolError):
            p.identity(number, user)


def test_auth_request_round_trip():
    body = b"\3" + p.identity(SERIAL, 42)
    packet = p.request(p.AUTH, body, TOKEN, KEY, AAD, IV, INFO)
    assert len(packet) == 131 and packet[6] == 0xA5 and reduce(xor, packet) == 0
    assert packet[-16:] == INFO
    assert p.reply(p.AUTH, packet[8:-16], KEY, AAD) == (TOKEN, body)


def test_set_limit_frame():
    packet = p.request(p.SET, b"\0\x11", TOKEN, KEY, AAD, IV, INFO)
    assert len(packet) == 46 and packet[:7] == bytes.fromhex("fec000002600a5")
    assert p.reply(p.SET, packet[8:], KEY, AAD) == (TOKEN, b"\0\x11")


@pytest.mark.parametrize("cmd, body", [
    (p.SET, b""), (p.SET, b"\0\x05"), (p.SET, b"\0\x21"), (p.SET, b"\1\x11"), (p.SET, b"\0\x11\0"),
    (p.POWER, b"\0"), (p.STATUS, b""), (0xB6, b"\0"), (0xB0, bytes(5)), (0xFA, b""),
    (p.AUTH, b"\4" + bytes(16)), (p.AUTH, b"\1" + bytes(15)),
])
def test_only_allowed_commands(cmd, body):
    with pytest.raises(p.ProtocolError):
        p.request(cmd, body, TOKEN, KEY, AAD, IV, INFO)


@pytest.mark.parametrize("size", [1, 7, 20, 253])
def test_reassembly(size):
    sample = sealed(p.POWER, b"\0\x20\x11")
    stream = sample * 2
    decoder, frames = p.Frames(), []
    for pos in range(0, len(stream), size):
        frames += decoder.feed(stream[pos:pos + size])
    assert len(frames) == 2 and frames[0] == frames[1]
    cmd, result, payload = frames[0]
    assert (cmd, result) == (p.POWER, 0)
    assert p.parse_power(p.reply(cmd, payload, KEY, AAD)[1]) == {"max_current": 32, "limit": 17}


def test_noise_and_alternate_marker():
    sample = sealed(p.POWER, b"\0\x20\x11")
    assert p.Frames().feed(b"noise" + sealed(p.POWER, b"\0\x20\x11", marker=0xAA)) == p.Frames().feed(sample)


def test_corruption_is_refused():
    sample = sealed(p.POWER, b"\0\x20\x11")
    with pytest.raises(p.ProtocolError):
        p.Frames().feed(sample[:-1] + bytes([sample[-1] ^ 1]))
    with pytest.raises(p.ProtocolError):
        p.Frames().feed(b"\xfe\xb5\0\0\xff\xff\0\0")  # declared length over 1024
    with pytest.raises(InvalidTag):
        p.reply(p.POWER, sample[8:], KEY, p.associated(SERIAL, 128))
    with pytest.raises(p.ProtocolError):
        p.reply(p.POWER, bytes(20), KEY, AAD)  # too short to hold IV and tag


def test_advertised():
    assert p.advertised({0x01FE: bytes([0, 0x7F, 0])}) == (1, 127)
    assert p.advertised({0x004C: b"apple", 0x00FE: bytes([0, 0x7F, 0])}) == (0, 127)
    assert p.advertised({0x01FE: bytes([0, 0x0C, 0x56])}) == (1, 120)  # 0x56 means 0; "12" pads to "120"
    for data in ({}, {0x004C: b"apple"}, {0x01FE: b"\0"}, {0x01FE: bytes(3), 0x02FE: bytes(3)}):
        with pytest.raises(p.ProtocolError):
            p.advertised(data)


def test_parse_system():
    body = p.identity(SERIAL, 42)[:28] + b"\7\2\1" + b"MODEL-X".ljust(20, b"\0")
    assert p.parse_system(body, SERIAL) == {"firmware": "1.2.7", "model": "MODEL-X"}
    assert p.parse_system(body[:31], SERIAL) == {"firmware": "1.2.7", "model": None}
    with pytest.raises(p.ProtocolError):
        p.parse_system(body, "OTHERUNIT")
    with pytest.raises(p.ProtocolError):
        p.parse_system(body[:30], SERIAL)


def test_parse_status():
    assert p.parse_status(b"\0") == {"state": "idle"}
    assert p.parse_status(b"\x0f\x01\x00") == {"state": "fault"}
    assert p.parse_status(b"\x63") == {"state": None}
    one = p.parse_status(b"\6" + pack("<BIHIHIB", 0, 42, 125, 23000, 1600, 3600, 32))
    assert one == {"state": "charging", "energy": 1.25, "voltage": 230.0, "current": 16.0,
                   "power": 3680.0, "duration": 3600}
    three = p.parse_status(b"\6" + pack("<BIHIHIHIHIB", 1, 3, 456, 23000, 1000, 23100, 1100, 23200, 1200, 120, 16))
    assert three["voltage_l2"] == 231.0 and three["current_l3"] == 12.0 and three["duration"] == 120
    assert three["power"] == pytest.approx(230 * 10 + 231 * 11 + 232 * 12)
    short = p.parse_status(b"\6" + pack("<BIHIH", 0, 42, 125, 23000, 1600))  # duration is optional
    assert short["current"] == 16.0 and "duration" not in short
    for bad in (b"", b"\6", b"\6\0", b"\6" + pack("<BIHI", 0, 42, 125, 23000)):
        with pytest.raises(p.ProtocolError):
            p.parse_status(bad)


def test_parse_power():
    assert p.parse_power(b"\0\x20\x11") == {"max_current": 32, "limit": 17}
    assert p.parse_power(b"\0\x20\x11\0") == {"max_current": 32, "limit": 17}
    for bad in (b"", b"\0\x20", b"\1\x20\x11", bytes(7)):
        with pytest.raises(p.ProtocolError):
            p.parse_power(bad)
