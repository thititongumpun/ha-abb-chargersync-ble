import asyncio
from datetime import datetime, timedelta, timezone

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


class Pages(Session):
    """One canned (status, body) per request, the last one repeated."""

    def __init__(self, *pages):
        self.pages, self.calls = list(pages), []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        return Response(*(self.pages.pop(0) if len(self.pages) > 1 else self.pages[0]))


TZ = timezone(timedelta(hours=7))


def ts(*args):
    return int(datetime(*args, tzinfo=TZ).timestamp())


def row(start, stop, energy=12500, duration=3600):
    return {"orderId": "x", "startTime": start, "stopTime": stop, "energy": energy, "duration": duration, "cost": 52.5}


def page(*rows, more=None):
    return 200, {"data": list(rows), "meta": {"page": 0, "per_page": 100, "links": {"prev": None, "next": more}}}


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


def test_price():
    session = Session(body={"averagePrice": "4.20", "open": 1, "currencyType": 39, "onPeakPrice": "0.00"})
    assert call(cloud.price(session, "Bearer abc", 7)) == 4.2
    assert session.calls[0][:2] == ("GET", "https://abb-user.chargedot.com/api/v2/devices/7/price")
    for unset in ({"averagePrice": "0.00"}, {"averagePrice": ""}, {"averagePrice": None}, {}, {"averagePrice": "nan"},
                  {"averagePrice": "inf"}, {"averagePrice": "-1"}):
        assert call(cloud.price(Session(body=unset), "Bearer abc", 7)) is None
    # Beyond what the options form accepts: taken as no price rather than as a number.
    for absurd in ("1e300", "1000001", "9" * 400):
        assert call(cloud.price(Session(body={"averagePrice": absurd}), "Bearer abc", 7)) is None
    for bad in ([], None, {"averagePrice": "cheap"}, {"averagePrice": [1]}, {"averagePrice": int("9" * 400)}):
        with pytest.raises(cloud.CloudError):
            call(cloud.price(Session(body=bad), "Bearer abc", 7))


def test_sessions_reads_every_page_in_the_given_time_zone():
    pages = Pages(page(row("2026-03-20 09:00:00", "2026-03-20 15:30:00", 30000, 23400), more="next"),
                  page(row("2026-02-03 10:00:00", "2026-02-03 11:00:00", 5004)))
    assert call(cloud.sessions(pages, "Bearer abc", 7, TZ)) == [
        {"start": ts(2026, 3, 20, 9), "end": ts(2026, 3, 20, 15, 30), "duration": 23400, "energy": 30.0},
        {"start": ts(2026, 2, 3, 10), "end": ts(2026, 2, 3, 11), "duration": 3600, "energy": 5.0}]
    assert [c[0] for c in pages.calls] == ["GET", "GET"]
    first, second = (c[1] for c in pages.calls)
    assert first.startswith("https://abb-user.chargedot.com/api/v2/devices/7/sessions?page=0&per_page=100&startTime=")
    assert "page=1&" in second and " " not in first and "%20" in first  # the cloud refuses a query without both times
    assert pages.calls[0][2]["headers"]["Authorization"] == "Bearer abc"


def test_sessions_skip_rows_that_make_no_sense():
    good = row("2026-03-20 09:00:00", "2026-03-20 15:30:00")
    rows = [good, row("2026-03-21 09:00:00", "2026-03-21 08:00:00"), row("2019-03-20 09:00:00", "2019-03-20 15:30:00"),
            row("yesterday", "2026-03-20 15:30:00"), row("2026-03-22 09:00:00", "2026-03-22 10:00:00", energy="much"),
            row("2026-03-23 09:00:00", "2026-03-23 10:00:00", energy=-5), {"startTime": "2026-03-24 09:00:00"}, "row", None,
            row("2026-03-25 09:00:00", "2026-03-25 10:00:00", duration=None),
            row("2026-03-26 09:00:00", "2026-03-26 10:00:00", duration=10 ** 400),
            row("2026-03-27 09:00:00", "2026-03-27 10:00:00", duration=-1),
            row("2026-03-28 09:00:00", "2026-03-28 10:00:00", energy=10 ** 400)]
    assert [r["start"] for r in call(cloud.sessions(Pages(page(*rows)), "Bearer abc", 7, TZ))] == [ts(2026, 3, 20, 9)]


def test_sessions_are_all_or_nothing_and_a_refused_query_is_not_a_wrong_password():
    one = page(row("2026-03-20 09:00:00", "2026-03-20 15:30:00"), more="next")
    with pytest.raises(cloud.CloudAuthError):  # another sign-in ended this one between two pages
        call(cloud.sessions(Pages(one, (401, {})), "Bearer abc", 7, TZ))
    with pytest.raises(cloud.CloudError) as err:
        call(cloud.sessions(Pages((400, {})), "Bearer abc", 7, TZ))
    assert not isinstance(err.value, cloud.CloudAuthError)
    for bad in ({}, [], {"data": 5, "meta": {"links": {}}}, None):
        with pytest.raises(cloud.CloudError):
            call(cloud.sessions(Pages((200, bad)), "Bearer abc", 7, TZ))


def test_sessions_stop_at_the_page_limit_and_at_an_empty_page():
    endless = Pages(page(row("2026-03-20 09:00:00", "2026-03-20 15:30:00"), more="next"))
    call(cloud.sessions(endless, "Bearer abc", 7, TZ))
    assert len(endless.calls) == 10
    empty = Pages(page(more="next"))
    assert call(cloud.sessions(empty, "Bearer abc", 7, TZ)) == [] and len(empty.calls) == 1
