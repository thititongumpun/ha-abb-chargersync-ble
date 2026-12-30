import asyncio

import pytest

from abb_chargersync_ble import cloud

KEY, INFO = "00112233445566778899aabbccddeeff", "ffeeddccbbaa99887766554433221100"


class Response:
    def __init__(self, status, body):
        self.status, self.body = status, body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self, content_type=None):
        if isinstance(self.body, Exception):
            raise self.body
        return self.body


class Session:
    """Stands in for aiohttp.ClientSession: one canned response, records the call."""

    def __init__(self, status=200, body=None):
        self.response, self.calls = Response(status, body), []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        return self.response


def call(coro):
    return asyncio.run(coro)


def test_login():
    session = Session(body={"access_token": "abc", "token_type": "Bearer"})
    assert call(cloud.login(session, "me@example.com", "pw")) == "Bearer abc"
    method, url, kw = session.calls[0]
    assert (method, url) == ("POST", "https://abb-user.chargedot.com/api/oauth/token")
    assert kw["data"]["grant_type"] == "password" and kw["data"]["username"] == "me@example.com"
    assert kw["allow_redirects"] is False and "X-APP-VERSION" in kw["headers"]


@pytest.mark.parametrize("status", [400, 401, 403])
def test_login_refused(status):
    with pytest.raises(cloud.CloudAuthError):
        call(cloud.login(Session(status, {}), "me@example.com", "wrong"))


@pytest.mark.parametrize("status, body", [(500, {}), (302, {}), (200, {}), (200, []), (200, ValueError())])
def test_login_broken(status, body):
    with pytest.raises(cloud.CloudError) as err:
        call(cloud.login(Session(status, body), "me@example.com", "pw"))
    assert not isinstance(err.value, cloud.CloudAuthError)


def test_devices():
    session = Session(body=[{"id": 7, "deviceNumber": "TESTUNIT", "name": "Garage", "extra": 1},
                            {"id": 8, "deviceNumber": "OTHERUNIT"}])
    assert call(cloud.devices(session, "Bearer abc")) == [
        {"id": 7, "number": "TESTUNIT", "name": "Garage"}, {"id": 8, "number": "OTHERUNIT", "name": ""}]  # no name: the caller must not fall back to the number
    assert session.calls[0][2]["headers"]["Authorization"] == "Bearer abc"
    for bad in ({}, [{"id": 7}], [7]):
        with pytest.raises(cloud.CloudError):
            call(cloud.devices(Session(body=bad), "Bearer abc"))
    with pytest.raises(cloud.CloudAuthError):
        call(cloud.devices(Session(401, {}), "Bearer old"))


def test_credentials():
    good = {"deviceNumber": "TESTUNIT", "userId": 42, "cipher": {"secretKey": KEY, "info": INFO}}
    session = Session(body=good)
    assert call(cloud.credentials(session, "Bearer abc", 7, "TESTUNIT")) == {
        "device_number": "TESTUNIT", "user_id": 42, "key": KEY, "info": INFO}
    assert session.calls[0][:2] == ("POST", "https://abb-user.chargedot.com/api/v2/devices/7/cipher")
    for bad in (
        {**good, "deviceNumber": "OTHERUNIT"},
        {**good, "userId": 0},
        {**good, "userId": "42"},
        {**good, "cipher": {"secretKey": KEY[:-2], "info": INFO}},
        {**good, "cipher": {"secretKey": "zz" * 16, "info": INFO}},
        {**good, "cipher": None},
        [],
    ):
        with pytest.raises(cloud.CloudError):
            call(cloud.credentials(Session(body=bad), "Bearer abc", 7, "TESTUNIT"))


def test_errors_do_not_leak_the_reply():
    secret = {"deviceNumber": "OTHERUNIT", "userId": 42, "cipher": {"secretKey": KEY, "info": INFO}}
    with pytest.raises(cloud.CloudError) as err:
        call(cloud.credentials(Session(body=secret), "Bearer abc", 7, "TESTUNIT"))
    assert KEY not in str(err.value) and "OTHERUNIT" not in str(err.value)
