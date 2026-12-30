"""The integration inside a real Home Assistant instance, against the fake charger. Needs pytest-homeassistant."""
import asyncio
import json
from datetime import timedelta
from pathlib import Path
from struct import pack
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

pytest.importorskip("pytest_homeassistant")

from bleak.exc import BleakError
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry
from test_client import ADVERTISED, KEY, SERIAL, USER, FakeCharger

from abb_chargersync_ble import protocol as p
from custom_components.abb_chargersync_ble.const import DOMAIN

PKG = "custom_components.abb_chargersync_ble"
DATA = {"address": "AA:BB:CC:DD:EE:FF", "device_number": SERIAL, "user_id": USER, "key": KEY.hex(), "info": "00" * 16}
ADVERT = SimpleNamespace(name=SERIAL, address=DATA["address"], device=object(),
                         manufacturer_data={0x01FE: b"\0" + pack("<h", ADVERTISED)})
NO_HISTORY = {"results": {(p.TOTAL, None): 3}}
WRONG_KEY = {"reply_key": bytes(16)}


class Radio:
    """Hands out one fake charger per connection and records connects and disconnects."""

    def __init__(self):
        self.quirks, self.limit, self.disconnect_error = {}, 32, None
        self.script = []  # quirks for the next connections, one each, before `quirks` applies again
        self.events, self.chargers = [], []

    async def connect(self, *args, **kwargs):
        self.events.append("open")
        charger = FakeCharger(**(self.script.pop(0) if self.script else self.quirks))
        charger.limit = self.limit
        self.chargers.append(charger)
        return FakeBle(self, charger)

    def sets(self):
        return [body for charger in self.chargers for cmd, body in charger.seen if cmd == p.SET]


class FakeBle:
    def __init__(self, radio, charger):
        self.radio, self.charger = radio, charger
        self.services = SimpleNamespace(
            get_characteristic=lambda uuid: SimpleNamespace(max_write_without_response_size=20))

    async def start_notify(self, uuid, callback):
        self.notify = callback

    async def write_gatt_char(self, char, data, response):
        await self.charger.write(data)
        await asyncio.sleep(0)  # give another session the chance to cut in
        while not self.charger.inbox.empty():
            self.notify(None, bytearray(self.charger.inbox.get_nowait()))

    async def disconnect(self):
        self.radio.limit = self.charger.limit
        self.radio.events.append("close")
        if self.radio.disconnect_error:
            raise self.radio.disconnect_error


@pytest.fixture
def radio(hass, enable_bluetooth):
    radio = Radio()
    with patch(f"{PKG}.coordinator.establish_connection", radio.connect), \
            patch(f"{PKG}.coordinator.bluetooth.async_last_service_info", return_value=ADVERT):
        yield radio


async def setup(hass, expected=ConfigEntryState.LOADED, **data):
    entry = MockConfigEntry(domain=DOMAIN, title="Garage", unique_id=SERIAL, data=DATA | data, entry_id="entry1")
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is expected
    return entry


def state(hass, platform, key):
    return hass.states.get(er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{SERIAL}_{key}"))


def reauths(hass):
    return [f for f in hass.config_entries.flow.async_progress() if f["context"]["source"] == "reauth"]


async def test_entities_and_history_that_outlives_the_charger(hass, freezer, radio):
    freezer.move_to("2027-01-20 12:00:00+00:00")  # the fake charger's one session ended on 15 January 2027
    entry = await setup(hass)
    assert state(hass, "sensor", "state").state == "idle"
    assert state(hass, "number", "limit").state == "32"
    assert state(hass, "sensor", "total_energy").state == "1234.56"
    assert state(hass, "sensor", "total_energy").attributes["state_class"] == "total_increasing"
    last = state(hass, "sensor", "last_session_energy")
    assert last.state == "12.5" and last.attributes["sessions"][0]["energy"] == 12.5
    assert last.attributes["sessions"][0]["minutes"] == 60
    month = state(hass, "sensor", "month_energy")
    assert month.state == "12.5" and month.attributes["month_sessions"] == 1
    assert month.attributes["monthly"] == [{"month": "2027-01", "energy": 12.5, "sessions": 1}]
    assert state(hass, "sensor", "last_month_energy").state in ("0", "0.0")
    assert radio.events == ["open", "close"]

    # The charger forgets, or stops answering the history read: the stored log still feeds the sensors.
    radio.quirks = NO_HISTORY
    freezer.move_to("2027-02-03 12:00:00+00:00")
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert state(hass, "sensor", "state").state == "idle"
    assert state(hass, "sensor", "total_energy").state == "unknown"
    assert state(hass, "sensor", "month_energy").state in ("0", "0.0")
    assert state(hass, "sensor", "last_month_energy").state == "12.5"
    assert state(hass, "sensor", "last_session_energy").state == "12.5"


async def test_removing_the_entry_removes_the_stored_history(hass, hass_storage, freezer, radio):
    freezer.move_to("2027-01-20 12:00:00+00:00")
    entry = await setup(hass)
    assert any(key.startswith(DOMAIN) for key in hass_storage)
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert not any(key.startswith(DOMAIN) for key in hass_storage)


async def test_disconnect_error_does_not_hide_the_reading(hass, radio):
    radio.disconnect_error = BleakError("gone")
    await setup(hass)
    assert state(hass, "sensor", "state").state == "idle"


async def test_failed_session_still_disconnects(hass, radio):
    radio.quirks = {"results": {(p.STATUS, 0): 5}}
    await setup(hass, ConfigEntryState.SETUP_RETRY)
    assert radio.events == ["open", "close"]


async def test_one_refusal_is_retried_and_two_ask_to_sign_in(hass, radio):
    coordinator = (await setup(hass)).runtime_data
    radio.script = [WRONG_KEY]
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert coordinator.last_update_success and reauths(hass) == []
    assert radio.events == ["open", "close"] * 3  # set-up, the refused session, the retry

    radio.script = [WRONG_KEY, WRONG_KEY]
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert not coordinator.last_update_success and len(reauths(hass)) == 1


async def test_a_refused_key_while_setting_asks_to_sign_in(hass, radio):
    await setup(hass)
    radio.quirks = WRONG_KEY
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call("number", "set_value", {"value": 17}, blocking=True,
                                       target={"entity_id": state(hass, "number", "limit").entity_id})
    await hass.async_block_till_done()
    assert len(reauths(hass)) == 1 and radio.sets() == []


async def test_a_damaged_stored_log_does_not_stop_the_integration(hass, hass_storage, freezer, radio):
    freezer.move_to("2027-01-20 12:00:00+00:00")
    old_shape = {"start": 1_799_000_000, "end": 1_799_003_600, "duration": 3600, "energy": 9.0}
    hass_storage[f"{DOMAIN}.entry1"] = {"version": 1, "minor_version": 1, "key": f"{DOMAIN}.entry1",
                                        "data": {"7": old_shape, "8:1": {"start": 1}, "9:1": "x"}}
    await setup(hass)
    assert state(hass, "sensor", "month_energy").attributes["month_sessions"] == 1  # only the charger's own


async def test_set_limit(hass, radio):
    await setup(hass)
    await hass.services.async_call("number", "set_value", {"value": 17}, blocking=True,
                                   target={"entity_id": state(hass, "number", "limit").entity_id})
    assert state(hass, "number", "limit").state == "17"
    assert radio.sets() == [b"\0\x11"]


async def test_failed_set_raises_and_reads_the_charger_again(hass, radio):
    await setup(hass)
    radio.quirks = {"ignore_set": True}
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call("number", "set_value", {"value": 17}, blocking=True,
                                       target={"entity_id": state(hass, "number", "limit").entity_id})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert radio.events == ["open", "close"] * 3  # set-up, the failed set, the reading after it
    assert state(hass, "number", "limit").state == "32"


async def test_poll_and_set_take_turns(hass, radio):
    coordinator = (await setup(hass)).runtime_data
    await asyncio.gather(coordinator.async_refresh(), coordinator.async_set_limit(17))
    assert radio.events == ["open", "close"] * 3
    assert radio.sets() == [b"\0\x11"]


def cloud(devices, key=KEY):
    creds = {"device_number": devices[0]["number"] if devices else "", "user_id": USER, "key": key.hex(), "info": "00" * 16}
    return (patch(f"{PKG}.config_flow.cloud.login", AsyncMock(return_value="Bearer x")),
            patch(f"{PKG}.config_flow.cloud.devices", AsyncMock(return_value=devices)),
            patch(f"{PKG}.config_flow.cloud.credentials", AsyncMock(return_value=creds)),
            patch(f"{PKG}.config_flow.bluetooth.async_discovered_service_info", return_value=[ADVERT]))


async def sign_in(hass, flow_id):
    return await hass.config_entries.flow.async_configure(flow_id, {"email": "me@example.com", "password": "secret"})


async def test_flow_keeps_the_serial_out_of_the_title_and_the_password_out_of_the_entry(hass, radio):
    a, b, c, d = cloud([{"id": 9, "number": "TEST-UNIT", "name": ""}])
    with a, b, c, d:
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
        result = await sign_in(hass, result["flow_id"])
        await hass.async_block_till_done()
    assert result["type"] == "create_entry" and result["title"] == "ABB charger"
    assert result["data"] == DATA
    assert state(hass, "sensor", "state").state == "idle"


async def test_a_refused_key_at_start_up_asks_to_sign_in_and_signing_in_recovers(hass, radio):
    entry = await setup(hass, ConfigEntryState.SETUP_ERROR, key=bytes(range(1, 17)).hex())
    assert radio.events == ["open", "close"] * 2 and len(reauths(hass)) == 1
    a, b, c, d = cloud([{"id": 9, "number": "TEST-UNIT", "name": ""}])
    with a, b, c, d:
        result = await sign_in(hass, reauths(hass)[0]["flow_id"])
        await hass.async_block_till_done()
    assert result["type"] == "abort" and result["reason"] == "reauth_successful"
    assert entry.data["key"] == KEY.hex() and entry.state is ConfigEntryState.LOADED
    assert radio.events.count("open") == 3  # one reload, not two


async def test_reauth_with_another_account_is_refused(hass, radio):
    entry = await setup(hass)
    entry.async_start_reauth(hass)
    await hass.async_block_till_done()
    a, b, c, d = cloud([{"id": 4, "number": "OTHER-ONE", "name": "Other"}])
    with a, b, c, d:
        result = await sign_in(hass, reauths(hass)[0]["flow_id"])
    assert result["type"] == "abort" and result["reason"] == "wrong_account"
    assert entry.data == DATA


async def test_options_change_the_interval_with_one_reload(hass, radio):
    entry = await setup(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"scan_interval": 60})
    await hass.async_block_till_done()
    assert result["type"] == "create_entry"
    assert entry.runtime_data.update_interval == timedelta(seconds=60)
    assert radio.events.count("open") == 2


async def test_the_dashboard_card_is_served_and_loaded(hass, hass_client, radio):
    hass.config.components.add("frontend")  # the real one needs the frontend package; only its presence matters here
    with patch(f"{PKG}.add_extra_js_url") as load:
        await setup(hass)
    version = json.loads((Path(__file__).parents[1] / "custom_components" / DOMAIN / "manifest.json").read_text())["version"]
    assert load.call_args.args[1] == f"/{DOMAIN}/abb-charger-card.js?v={version}"
    response = await (await hass_client()).get(f"/{DOMAIN}/abb-charger-card.js")
    assert response.status == 200 and "abb-charger-card" in await response.text()
