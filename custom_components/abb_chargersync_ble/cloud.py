"""ChargerSync cloud, used only while the owner signs in: the charger's Bluetooth key, the charging history and
the price set in the app. No Home Assistant imports.

Error messages never include the reply, the URL or the account.
"""
from __future__ import annotations

from datetime import datetime, tzinfo

import aiohttp

from .protocol import CLOCK_SET

API = "https://abb-user.chargedot.com/"
APP_VERSION = "3.6.0"
# The public Android app's OAuth client, the same for every user. Not an account secret.
CLIENT_ID = "3710400e-1c02-4175-84ea-40a227c0dcf6"
CLIENT_SECRET = "f1a6d022-8a8e-453c-862e-ba0d3c5b4521"
TIMEOUT = aiohttp.ClientTimeout(total=20)
# The session list wants both times, written with %20 as the app does; these bounds take in everything.
EVER = "startTime=2000-01-01%2000:00:00&endTime=2100-01-01%2000:00:00"
PER_PAGE, MAX_PAGES = 100, 10  # newest first, so this is the newest 1000 sessions: as many as the log keeps
MAX_PRICE = 1_000_000  # per kWh; the options form has the same limit


class CloudError(Exception):
    """The cloud could not be reached or answered something unexpected."""


class CloudAuthError(CloudError):
    """Wrong e-mail or password, or the session was refused."""


async def _call(session: aiohttp.ClientSession, method: str, path: str, auth: str | None = None, **kw):
    headers = {"X-APP-VERSION": APP_VERSION, "Accept": "application/json"}
    if auth:
        headers["Authorization"] = auth
    try:
        # No redirects: the password and token must only ever go to this host.
        async with session.request(method, API + path, headers=headers, timeout=TIMEOUT,
                                   allow_redirects=False, **kw) as response:
            # 400 means a wrong password only where the password is sent; elsewhere it is a refused query.
            if response.status in (401, 403) or (response.status == 400 and auth is None):
                raise CloudAuthError("sign-in refused")
            if response.status != 200:
                raise CloudError(f"cloud returned HTTP {response.status}")
            return await response.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError, ValueError) as err:
        raise CloudError("cannot reach the ChargerSync cloud") from err


async def login(session: aiohttp.ClientSession, username: str, password: str) -> str:
    """Sign in and return the Authorization header value."""
    reply = await _call(session, "POST", "api/oauth/token", data={
        "grant_type": "password", "username": username, "password": password,
        "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET})
    if not isinstance(reply, dict) or not isinstance(reply.get("access_token"), str):
        raise CloudError("sign-in reply has no token")
    return f"{reply.get('token_type') or 'Bearer'} {reply['access_token']}"


async def devices(session: aiohttp.ClientSession, auth: str) -> list[dict]:
    """Chargers on the account: [{"id", "number", "name"}]. The name is "" when the owner gave none."""
    reply = await _call(session, "GET", "api/v2/devices", auth)
    try:
        if not isinstance(reply, list):
            raise TypeError
        return [{"id": int(d["id"]), "number": str(d["deviceNumber"]), "name": str(d.get("name") or "")}
                for d in reply]
    except (TypeError, KeyError, ValueError, AttributeError):
        raise CloudError("unexpected charger list") from None


async def credentials(session: aiohttp.ClientSession, auth: str, device_id: int, number: str) -> dict:
    """The Bluetooth key for one charger, as config-entry data (hex strings)."""
    reply = await _call(session, "POST", f"api/v2/devices/{int(device_id)}/cipher", auth)
    try:
        key, info = reply["cipher"]["secretKey"], reply["cipher"]["info"]
        ok = (reply["deviceNumber"] == number and type(reply["userId"]) is int and reply["userId"] > 0
              and len(bytes.fromhex(key)) == len(bytes.fromhex(info)) == 16)
    except (TypeError, KeyError, ValueError):
        ok = False
    if not ok:
        raise CloudError("unexpected key reply")
    return {"device_number": number, "user_id": reply["userId"], "key": key, "info": info}


async def price(session: aiohttp.ClientSession, auth: str, device_id: int) -> float | None:
    """The price per kWh the owner set in the app, or None when there is none.

    shortcut: the single average price only; peak and off-peak prices are ignored, read them here if needed.
    The reply names the currency by an internal number, so the caller uses Home Assistant's own currency.
    """
    reply = await _call(session, "GET", f"api/v2/devices/{int(device_id)}/price", auth)
    try:
        value = float(reply.get("averagePrice") or 0)
    except (TypeError, ValueError, AttributeError, OverflowError):
        raise CloudError("unexpected price reply") from None
    return value if 0 < value <= MAX_PRICE else None  # also false for NaN


async def sessions(session: aiohttp.ClientSession, auth: str, device_id: int, zone: tzinfo) -> list[dict]:
    """Finished charging sessions as [{"start", "end", "duration", "energy"}]: Unix seconds, seconds, kWh.

    The cloud gives times without a zone; `zone` says how to read them. All or nothing: a failed page raises,
    so a half-read history is never taken for the whole. A row that makes no sense is left out.
    """
    found = []
    for page in range(MAX_PAGES):
        reply = await _call(session, "GET",
                            f"api/v2/devices/{int(device_id)}/sessions?page={page}&per_page={PER_PAGE}&{EVER}", auth)
        try:
            rows, more = reply["data"], reply["meta"]["links"].get("next")
            if not isinstance(rows, list):
                raise TypeError
        except (TypeError, KeyError, AttributeError):
            raise CloudError("unexpected session list") from None
        for row in rows:
            try:
                start, end = (int(datetime.strptime(row[key], "%Y-%m-%d %H:%M:%S").replace(tzinfo=zone).timestamp())
                              for key in ("startTime", "stopTime"))
                record = {"start": start, "end": end, "duration": int(row["duration"]),
                          "energy": round(float(row["energy"]) / 1000, 2)}  # the cloud counts in Wh
            except (TypeError, KeyError, ValueError, OverflowError):
                continue
            # Upper bounds too: one absurd number in the log would break every later sum.
            if end > start >= CLOCK_SET and 0 <= record["energy"] < 1e6 and 0 <= record["duration"] < 1e9:
                found.append(record)
        if not rows or not more:
            break
    return found
