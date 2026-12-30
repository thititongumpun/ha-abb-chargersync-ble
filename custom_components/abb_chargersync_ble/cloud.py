"""ChargerSync cloud, used once at setup to fetch the charger's Bluetooth key. No Home Assistant imports.

Error messages never include the reply, the URL or the account.
"""
from __future__ import annotations

import aiohttp

API = "https://abb-user.chargedot.com/"
APP_VERSION = "3.6.0"
# The public Android app's OAuth client, the same for every user. Not an account secret.
CLIENT_ID = "3710400e-1c02-4175-84ea-40a227c0dcf6"
CLIENT_SECRET = "f1a6d022-8a8e-453c-862e-ba0d3c5b4521"
TIMEOUT = aiohttp.ClientTimeout(total=20)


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
            if response.status in (400, 401, 403):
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
