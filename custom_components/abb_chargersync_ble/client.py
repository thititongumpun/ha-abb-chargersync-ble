"""One authenticated session with the charger. Transport-agnostic: no bleak, no Home Assistant."""
from __future__ import annotations

import asyncio
import hmac
import logging
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag

from .protocol import (AUTH, HISTORY, MAX_AMPS, MIN_AMPS, POWER, QUERIES, SET, STATUS, SYS, TOTAL, Frames,
                       ProtocolError, _check, associated, identity, parse_history, parse_power, parse_status,
                       parse_system, parse_total, reply, request)

_LOGGER = logging.getLogger(__name__)
EMPTY = bytes(8)


class Rejected(ProtocolError):
    """The charger answered with a non-zero result code."""

    def __init__(self, result: int) -> None:
        super().__init__(f"charger rejected the command (result {result})")
        self.result = result


class AuthFailed(ProtocolError):
    """The charger refused the handshake, or its reply did not verify: the stored key is not accepted."""


@dataclass(frozen=True)
class Credentials:
    device_number: str
    user_id: int
    key: bytes
    info: bytes

    def __repr__(self) -> str:  # never let these reach a log or a traceback
        return "Credentials(<hidden>)"


def accepted(body: bytes, step: int) -> None:
    """A handshake reply starts with its step number and a zero. Another second byte is the charger saying no."""
    _check(len(body) >= 2 and body[0] == step, "out-of-step handshake reply")
    if body[1]:
        raise AuthFailed("handshake step refused")


async def run(write: Callable[[bytes], Awaitable[None]], inbox: asyncio.Queue[bytes], chunk: int,
              creds: Credentials, version: int, amps: int | None = None, timeout: float = 12) -> dict:
    """Authenticate, read system info, status and current limit, optionally set the limit, then read history.

    `write` sends one write-without-response of at most `chunk` bytes; `inbox` receives notifications.
    `version` is the firmware number from the advertisement.
    """
    number = creds.device_number
    aad = associated(number, version)
    frames, token = Frames(), EMPTY

    async def exchange(cmd: int, body: bytes) -> tuple[bytes, bytes]:
        raw = request(cmd, body, token, creds.key, aad, os.urandom(12), creds.info)
        async with asyncio.timeout(timeout):
            for pos in range(0, len(raw), chunk):
                await write(raw[pos:pos + chunk])
            while True:
                for response, result, payload in frames.feed(await inbox.get()):
                    if response != cmd:
                        raise ProtocolError("unexpected response command")
                    if result:
                        raise Rejected(result)
                    return reply(cmd, payload, creds.key, aad)

    try:
        nonce = os.urandom(16)
        _, first = await exchange(AUTH, b"\1" + nonce)
        accepted(first, 1)
        # A reply that verifies but has the wrong shape is a glitch, not a wrong key: ProtocolError, so it is retried.
        _check(len(first) == 34 and hmac.compare_digest(first[2:18], nonce) and first[18:] != bytes(16),
               "invalid handshake challenge")
        token, second = await exchange(AUTH, b"\2" + first[18:])
        accepted(second, 2)
        _check(token != EMPTY, "no session token")
        accepted((await exchange(AUTH, b"\3" + identity(number, creds.user_id)))[1], 3)
    except (Rejected, InvalidTag):
        raise AuthFailed("handshake rejected") from None

    try:
        data = parse_system((await exchange(SYS, QUERIES[SYS]))[1], number)
        # From here on the charger authenticates with its real firmware number.
        aad = associated(number, int(data["firmware"].replace(".", "")))
        data |= parse_status((await exchange(STATUS, QUERIES[STATUS]))[1])
        data |= parse_power((await exchange(POWER, QUERIES[POWER]))[1])
        if amps is not None:
            if not MIN_AMPS <= amps <= min(MAX_AMPS, data["max_current"]):
                raise ProtocolError("current limit outside what the charger allows")
            if amps != data["limit"]:
                await exchange(SET, bytes([0, amps]))
                data |= parse_power((await exchange(POWER, QUERIES[POWER]))[1])
                _check(data["limit"] == amps, "charger did not apply the current limit")
    except InvalidTag:
        raise ProtocolError("reply failed authentication") from None

    # Lifetime energy and finished sessions come last and are optional: older firmware may not answer them.
    # A failure here, even a lost link, must not cost the reading above or turn a finished set into an error.
    for cmd, parse in ((TOTAL, parse_total), (HISTORY, lambda body: {"history": parse_history(body)})):
        try:
            data |= parse((await exchange(cmd, QUERIES[cmd]))[1])
        except Rejected as err:
            _LOGGER.debug("Charger refused read %#x (result %d)", cmd, err.result)
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Read %#x failed (%s)", cmd, type(err).__name__)
            break  # a late reply would be taken for the next one
    return data
