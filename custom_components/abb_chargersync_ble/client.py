"""One authenticated session with the charger. Transport-agnostic: no bleak, no Home Assistant."""
from __future__ import annotations

import asyncio
import hmac
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag

from .protocol import (AUTH, MAX_AMPS, MIN_AMPS, POWER, QUERIES, SET, STATUS, SYS, Frames, ProtocolError,
                       associated, identity, parse_power, parse_status, parse_system, reply, request)

EMPTY = bytes(8)


class Rejected(ProtocolError):
    """The charger answered with a non-zero result code."""

    def __init__(self, result: int) -> None:
        super().__init__(f"charger rejected the command (result {result})")
        self.result = result


class AuthFailed(ProtocolError):
    """The handshake failed: the stored key is not accepted (any more)."""


@dataclass(frozen=True)
class Credentials:
    device_number: str
    user_id: int
    key: bytes
    info: bytes

    def __repr__(self) -> str:  # never let these reach a log or a traceback
        return "Credentials(<hidden>)"


async def run(write: Callable[[bytes], Awaitable[None]], inbox: asyncio.Queue[bytes], chunk: int,
              creds: Credentials, version: int, amps: int | None = None, timeout: float = 12) -> dict:
    """Authenticate, read system info, status and current limit, optionally set the limit.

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
        if len(first) != 34 or first[:2] != b"\1\0" or not hmac.compare_digest(first[2:18], nonce) \
                or first[18:] == bytes(16):
            raise AuthFailed("invalid challenge")
        token, second = await exchange(AUTH, b"\2" + first[18:])
        if second[:2] != b"\2\0" or token == EMPTY:
            raise AuthFailed("no session token")
        _, third = await exchange(AUTH, b"\3" + identity(number, creds.user_id))
        if third[:2] != b"\3\0":
            raise AuthFailed("identity not acknowledged")
    except (Rejected, InvalidTag) as err:
        raise AuthFailed("handshake rejected") from err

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
    except InvalidTag as err:
        raise ProtocolError("reply failed authentication") from err
    return data
