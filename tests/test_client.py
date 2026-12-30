import asyncio
import os
from struct import pack

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from abb_chargersync_ble import protocol as p
from abb_chargersync_ble.client import AuthFailed, Credentials, Rejected, run

SERIAL, USER = "TESTUNIT", 42
KEY = bytes(range(16))
CREDS = Credentials(SERIAL, USER, KEY, bytes(16))
ADVERTISED = 120  # differs from firmware 1.2.7 on purpose: the session must switch to 127 after system info


class FakeCharger:
    """Answers like the real charger: 20-byte notifications, AAD follows the firmware after system info."""

    def __init__(self, **quirks):
        self.inbox = asyncio.Queue()
        self.requests = p.Frames()
        self.aad = p.associated(SERIAL, ADVERTISED)
        self.token = bytes(8)
        self.limit, self.maximum = 32, 32
        self.seen = []
        self.reply_key = quirks.pop("reply_key", KEY)
        self.silent = quirks.pop("silent", False)
        self.bad_echo = quirks.pop("bad_echo", False)
        self.results = quirks.pop("results", {})  # (cmd, first body byte) -> result code
        assert not quirks

    async def write(self, chunk):
        assert len(chunk) <= 20
        for cmd, _, payload in self.requests.feed(chunk):
            if cmd == p.AUTH:
                payload = payload[:-16]  # the info block
            token, body = p.reply(cmd, payload, KEY, self.aad)
            assert token == self.token
            self.seen.append((cmd, body))
            if not self.silent:
                self.answer(cmd, body)

    def answer(self, cmd, body):
        token = self.token
        if cmd == p.AUTH and body[0] == 1:
            nonce = bytes(16) if self.bad_echo else body[1:]
            out = b"\1\0" + nonce + b"S" * 16
        elif cmd == p.AUTH and body[0] == 2:
            assert body[1:] == b"S" * 16
            token = self.token = b"TOKEN123"
            out = b"\2\0"
        elif cmd == p.AUTH:
            assert body[1:] == p.identity(SERIAL, USER)
            out = b"\3\0"
        elif cmd == p.SYS:
            out = p.identity(SERIAL, USER)[:28] + b"\7\2\1" + b"MODEL-X".ljust(20, b"\0")
        elif cmd == p.STATUS:
            out = b"\0\0"
        elif cmd == p.POWER:
            out = bytes([0, self.maximum, self.limit])
        else:
            self.limit = body[1]
            out = b"\0"
        iv = os.urandom(12)
        sealed = AESGCM(self.reply_key).encrypt(iv, token + out, self.aad)
        frame = bytearray(p.frame(cmd, sealed[:-16] + (self.aad if cmd == p.AUTH else b"") + iv + sealed[-16:]))
        result = self.results.get((cmd, body[0] if body else None), 0)
        frame[2], frame[7] = result, frame[7] ^ result
        if cmd == p.SYS:
            self.aad = p.associated(SERIAL, 127)
        for pos in range(0, len(frame), 20):
            self.inbox.put_nowait(bytes(frame[pos:pos + 20]))


def session(charger, **kw):
    return asyncio.run(run(charger.write, charger.inbox, 20, CREDS, ADVERTISED, **kw))


def sets(charger):
    return [body for cmd, body in charger.seen if cmd == p.SET]


def test_read():
    charger = FakeCharger()
    assert session(charger) == {"firmware": "1.2.7", "model": "MODEL-X", "state": "idle",
                                "max_current": 32, "limit": 32}
    assert [cmd for cmd, _ in charger.seen] == [p.AUTH] * 3 + [p.SYS, p.STATUS, p.POWER]


def test_set_limit():
    charger = FakeCharger()
    assert session(charger, amps=17)["limit"] == 17
    assert sets(charger) == [b"\0\x11"]


def test_set_same_limit_sends_nothing():
    charger = FakeCharger()
    assert session(charger, amps=32)["limit"] == 32
    assert sets(charger) == []


@pytest.mark.parametrize("amps", [5, 33, 40])
def test_set_out_of_range_sends_nothing(amps):
    charger = FakeCharger()
    with pytest.raises(p.ProtocolError):
        session(charger, amps=amps)
    assert sets(charger) == []


def test_set_above_reported_maximum_sends_nothing():
    charger = FakeCharger()
    charger.maximum, charger.limit = 16, 16
    with pytest.raises(p.ProtocolError):
        session(charger, amps=20)
    assert sets(charger) == []


def test_wrong_key_is_auth_failure():
    with pytest.raises(AuthFailed):
        session(FakeCharger(reply_key=bytes(16)))


@pytest.mark.parametrize("step", [1, 2, 3])
def test_rejected_handshake_is_auth_failure(step):
    with pytest.raises(AuthFailed):
        session(FakeCharger(results={(p.AUTH, step): 1}))


def test_wrong_nonce_echo_is_auth_failure():
    with pytest.raises(AuthFailed):
        session(FakeCharger(bad_echo=True))


def test_rejected_read_is_not_auth_failure():
    with pytest.raises(Rejected) as err:
        session(FakeCharger(results={(p.STATUS, 0): 5}))
    assert err.value.result == 5 and not isinstance(err.value, AuthFailed)


def test_silent_charger_times_out():
    with pytest.raises(TimeoutError):
        session(FakeCharger(silent=True), timeout=0.05)
