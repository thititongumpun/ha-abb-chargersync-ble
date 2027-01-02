"""The integration inside a real Home Assistant instance, against the fake charger. Needs pytest-homeassistant."""
import asyncio
import json
from contextlib import ExitStack, contextmanager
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
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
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
            patch(f"{PKG}.coordinator.bluetooth.async_last_service_info", return_value=ADVERT) as radio.seen:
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


async def later(hass, seconds):
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds + 1))
    await hass.async_block_till_done(wait_background_tasks=True)  # a scheduled refresh is a background task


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
    # In reach but not answering at start-up: Home Assistant's own set-up retry is quick at first, so it stays.
    await setup(hass, ConfigEntryState.SETUP_RETRY)
    assert radio.events == ["open", "close"]


async def test_a_charger_in_reach_that_fails_is_not_asked_more_often(hass, radio):
    entry = await setup(hass)
    radio.quirks = {"results": {(p.STATUS, 0): 5}}
    await later(hass, 300)
    assert state(hass, "sensor", "state").state == "unavailable"
    assert entry.runtime_data.update_interval == timedelta(seconds=300)  # quick retries would keep the phone app out


async def test_a_charger_that_was_out_of_reach_is_read_as_soon_as_it_is_back(hass, caplog, radio):
    radio.seen.return_value = None  # switched off, or busy with the phone app, while Home Assistant starts
    entry = await setup(hass)
    away = state(hass, "sensor", "state")
    # Not the placeholder Home Assistant shows for an entity that failed to load.
    assert away.state == "unavailable" and "restored" not in away.attributes and radio.events == []
    assert "restored" not in state(hass, "number", "limit").attributes
    assert "not in Bluetooth range" in caplog.text  # the only trace of why everything is unavailable

    radio.seen.return_value = ADVERT
    await later(hass, 30)
    assert state(hass, "sensor", "state").state == "idle"
    assert entry.runtime_data.update_interval == timedelta(seconds=300)

    radio.seen.return_value = None  # and away again, now with the entry loaded
    await later(hass, 300)
    assert state(hass, "sensor", "state").state == "unavailable"
    radio.seen.return_value = ADVERT
    await later(hass, 30)
    assert state(hass, "sensor", "state").state == "idle"


async def test_start_up_without_the_charger_keeps_what_is_known_about_it(hass, radio):
    entry = await setup(hass)
    device = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)[0]
    assert device.model and device.sw_version
    radio.seen.return_value = None
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    after = dr.async_get(hass).async_get(device.id)
    assert (after.model, after.sw_version) == (device.model, device.sw_version)
    limit = state(hass, "number", "limit")
    assert limit.state == "unavailable" and "restored" not in limit.attributes


async def test_history_stays_on_show_while_the_charger_is_switched_off(hass, freezer, radio):
    freezer.move_to("2027-01-20 12:00:00+00:00")  # the fake charger's one session ended on 15 January 2027
    entry = await setup(hass)
    radio.seen.return_value = None
    freezer.move_to("2027-02-03 12:00:00+00:00")  # off over a month end
    await later(hass, 300)
    # What only the charger knows is unavailable, never the last value it gave.
    for platform, key in (("sensor", "state"), ("number", "limit"), ("sensor", "total_energy"), ("sensor", "power")):
        assert state(hass, platform, key).state == "unavailable", key
    # What comes from the stored log stays, and follows the calendar.
    assert state(hass, "sensor", "month_energy").state in ("0", "0.0")
    assert state(hass, "sensor", "last_month_energy").state == "12.5"
    assert state(hass, "sensor", "last_session_energy").attributes["sessions"][0]["energy"] == 12.5

    # Home Assistant restarts while the charger is still off: the same, straight from the stored log.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert state(hass, "sensor", "state").state == "unavailable"
    assert state(hass, "sensor", "last_month_energy").state == "12.5"
    assert state(hass, "sensor", "month_energy").attributes["monthly"][1]["energy"] == 12.5


async def test_a_new_month_moves_the_history_without_any_reading(hass, freezer, radio):
    freezer.move_to("2027-01-20 12:00:00+00:00")
    coordinator = (await setup(hass)).runtime_data
    radio.script = [WRONG_KEY, WRONG_KEY]  # a refused key: Home Assistant stops reading until the owner signs in
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert state(hass, "sensor", "state").state == "unavailable"
    assert state(hass, "sensor", "month_energy").state == "12.5"

    freezer.move_to("2027-02-01 08:00:01+00:00")  # just after midnight where the test instance lives
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert state(hass, "sensor", "month_energy").state in ("0", "0.0")
    assert state(hass, "sensor", "last_month_energy").state == "12.5"


async def test_with_polling_switched_off_the_set_up_is_retried_as_before(hass, radio):
    radio.seen.return_value = None  # loaded, nothing would look for the charger again
    entry = MockConfigEntry(domain=DOMAIN, unique_id=SERIAL, data=DATA, pref_disable_polling=True)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_a_stored_log_that_cannot_be_read_stops_set_up(hass, radio):
    # Loading without it would save a new log over the old one at the next reading.
    with patch(f"{PKG}.coordinator.Store.async_load", side_effect=HomeAssistantError("disk")):
        await setup(hass, ConfigEntryState.SETUP_RETRY)
    assert radio.events == []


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
    # The well-formed session is kept, also under a key from an older version; the two broken ones are not.
    assert state(hass, "sensor", "month_energy").attributes["month_sessions"] == 2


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


ME = [{"id": 9, "number": "TEST-UNIT", "name": ""}]
# What the cloud holds: the session the fake charger also reports (15 January 2027), and an older one.
SAME = {"start": 1_800_000_000, "end": 1_800_003_600, "duration": 3600, "energy": 12.5}
OLDER = {"start": 1_797_000_000, "end": 1_797_007_200, "duration": 7200, "energy": 20.0}  # 11 December 2026


@contextmanager
def cloud(devices, key=KEY, history=(), price=None):
    """The cloud as the config flow sees it. An exception as `history` or `price` makes that call fail."""
    creds = {"device_number": devices[0]["number"] if devices else "", "user_id": USER, "key": key.hex(), "info": "00" * 16}
    replies = {"login": "Bearer x", "devices": devices, "credentials": creds,
               "sessions": history if isinstance(history, Exception) else list(history), "price": price}
    with ExitStack() as stack:
        for name, reply in replies.items():
            stack.enter_context(patch(f"{PKG}.config_flow.cloud.{name}", AsyncMock(
                return_value=reply, side_effect=reply if isinstance(reply, Exception) else None)))
        stack.enter_context(patch(f"{PKG}.config_flow.bluetooth.async_discovered_service_info", return_value=[ADVERT]))
        yield


async def sign_in(hass, flow_id):
    return await hass.config_entries.flow.async_configure(flow_id, {"email": "me@example.com", "password": "secret"})


async def test_flow_keeps_the_serial_out_of_the_title_and_the_password_out_of_the_entry(hass, radio):
    with cloud(ME):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
        result = await sign_in(hass, result["flow_id"])
        await hass.async_block_till_done()
    assert result["type"] == "create_entry" and result["title"] == "ABB charger"
    assert result["data"] == DATA
    assert state(hass, "sensor", "state").state == "idle"


async def test_a_refused_key_at_start_up_asks_to_sign_in_and_signing_in_recovers(hass, radio):
    entry = await setup(hass, ConfigEntryState.SETUP_ERROR, key=bytes(range(1, 17)).hex())
    assert radio.events == ["open", "close"] * 2 and len(reauths(hass)) == 1
    with cloud(ME):
        result = await sign_in(hass, reauths(hass)[0]["flow_id"])
        await hass.async_block_till_done()
    assert result["type"] == "abort" and result["reason"] == "reauth_successful"
    assert entry.data["key"] == KEY.hex() and entry.state is ConfigEntryState.LOADED
    assert radio.events.count("open") == 3  # one reload, not two


async def test_reauth_with_another_account_is_refused(hass, radio):
    entry = await setup(hass)
    entry.async_start_reauth(hass)
    await hass.async_block_till_done()
    with cloud([{"id": 4, "number": "OTHER-ONE", "name": "Other"}]):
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


async def test_signing_in_imports_the_history_and_the_price_once(hass, hass_storage, freezer, radio):
    freezer.move_to("2027-01-20 12:00:00+00:00")
    with cloud(ME, history=[SAME, OLDER], price=4.2):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
        result = await sign_in(hass, result["flow_id"])
        await hass.async_block_till_done()
    entry = result["result"]
    assert result["type"] == "create_entry" and entry.options == {"price": 4.2}
    assert "secret" not in json.dumps([dict(entry.data), dict(entry.options)]) and "example.com" not in json.dumps(dict(entry.data))
    month = state(hass, "sensor", "month_energy")
    # The session the charger also reports counts once.
    assert month.state == "12.5" and month.attributes["month_sessions"] == 1
    assert [m["month"] for m in month.attributes["monthly"]] == ["2027-01", "2026-12"]
    assert month.attributes["monthly"][1] == {"month": "2026-12", "energy": 20.0, "sessions": 1, "cost": 84.0}
    assert state(hass, "sensor", "last_month_energy").state == "20.0"
    cost = state(hass, "sensor", "month_cost")
    assert cost.state == "52.5" and cost.attributes["unit_of_measurement"] == hass.config.currency
    assert state(hass, "sensor", "last_month_cost").state == "84.0" and state(hass, "sensor", "last_session_cost").state == "52.5"
    assert len(hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]) == 2
    assert not hass.data.get(DOMAIN)  # the hand-over between the flow and the entry is emptied

    # Later readings of what the charger still holds add nothing.
    await entry.runtime_data.async_refresh()
    assert state(hass, "sensor", "month_energy").attributes["month_sessions"] == 1
    assert len(hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]) == 2


async def test_reconfigure_imports_into_an_entry_that_exists(hass, freezer, radio):
    freezer.move_to("2027-01-20 12:00:00+00:00")
    entry = await setup(hass)
    hass.config_entries.async_update_entry(entry, options={"scan_interval": 600})
    assert state(hass, "sensor", "last_month_energy").state in ("0", "0.0")
    assert state(hass, "sensor", "month_cost").state == "unknown"
    opened = radio.events.count("open")
    result = await entry.start_reconfigure_flow(hass)
    with cloud(ME, history=[SAME, OLDER], price=4.2):
        result = await sign_in(hass, result["flow_id"])
        await hass.async_block_till_done()
    assert result["type"] == "abort" and result["reason"] == "reconfigure_successful"
    assert entry.options == {"scan_interval": 600, "price": 4.2} and entry.data == DATA
    assert state(hass, "sensor", "last_month_energy").state == "20.0"
    assert state(hass, "sensor", "month_energy").attributes["month_sessions"] == 1
    assert state(hass, "sensor", "month_cost").state == "52.5"
    assert radio.events.count("open") == opened + 1  # one reload


async def test_a_failed_import_still_updates_the_key_and_says_so(hass, freezer, radio):
    freezer.move_to("2027-01-20 12:00:00+00:00")
    entry = await setup(hass)
    hass.config_entries.async_update_entry(entry, options={"price": 3.0})
    await hass.async_block_till_done()
    from custom_components.abb_chargersync_ble.cloud import CloudError
    result = await entry.start_reconfigure_flow(hass)
    with cloud(ME, history=CloudError("down"), price=CloudError("down")):
        result = await sign_in(hass, result["flow_id"])
        await hass.async_block_till_done()
    assert result["type"] == "abort" and result["reason"] == "import_failed"
    assert entry.state is ConfigEntryState.LOADED and entry.options == {"price": 3.0}
    assert state(hass, "sensor", "month_energy").state == "12.5"
    # Only the price fails: the history still comes in and the price set by hand stays.
    result = await entry.start_reconfigure_flow(hass)
    with cloud(ME, history=[OLDER], price=CloudError("down")):
        result = await sign_in(hass, result["flow_id"])
        await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful" and entry.options == {"price": 3.0}
    assert state(hass, "sensor", "last_month_energy").state == "20.0"
    assert state(hass, "sensor", "last_month_cost").state == "60.0"


async def test_reconfigure_with_another_account_changes_nothing(hass, radio):
    entry = await setup(hass)
    result = await entry.start_reconfigure_flow(hass)
    with cloud([{"id": 4, "number": "OTHER-ONE", "name": "Other"}], history=[OLDER], price=9.0):
        result = await sign_in(hass, result["flow_id"])
    assert result["type"] == "abort" and result["reason"] == "wrong_account"
    assert entry.data == DATA and not entry.options and not hass.data.get(DOMAIN)


async def test_options_set_and_clear_the_price(hass, freezer, radio):
    freezer.move_to("2027-01-20 12:00:00+00:00")
    entry = await setup(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(result["flow_id"], {"scan_interval": 300, "price": 5})
    await hass.async_block_till_done()
    assert state(hass, "sensor", "month_cost").state == "62.5"
    assert state(hass, "sensor", "last_session_energy").attributes["sessions"][0]["cost"] == 62.5
    result = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(result["flow_id"], {"scan_interval": 300})
    await hass.async_block_till_done()
    assert "price" not in entry.options and state(hass, "sensor", "month_cost").state == "unknown"
    assert "cost" not in state(hass, "sensor", "last_session_energy").attributes["sessions"][0]


async def test_a_sign_in_ended_by_another_client_is_made_once_more(hass, freezer, radio):
    """One session per account: the phone app or another integration signing in ends ours in the middle."""
    from custom_components.abb_chargersync_ble import config_flow
    from custom_components.abb_chargersync_ble.cloud import CloudAuthError
    freezer.move_to("2027-01-20 12:00:00+00:00")
    entry = await setup(hass)
    result = await entry.start_reconfigure_flow(hass)
    with cloud(ME, history=[OLDER], price=4.2):
        config_flow.cloud.sessions.side_effect = [CloudAuthError("ended"), [OLDER]]
        result = await sign_in(hass, result["flow_id"])
        await hass.async_block_till_done()
        assert config_flow.cloud.login.await_count == 2 and config_flow.cloud.login.await_args.args[1:] == ("me@example.com", "secret")
    assert result["reason"] == "reconfigure_successful" and entry.options == {"price": 4.2}
    assert state(hass, "sensor", "last_month_energy").state == "20.0"

    # Ended again on the second try: the key is still updated, the history is reported as not fetched.
    result = await entry.start_reconfigure_flow(hass)
    with cloud(ME, history=CloudAuthError("ended"), price=CloudAuthError("ended")):
        result = await sign_in(hass, result["flow_id"])
        await hass.async_block_till_done()
        assert config_flow.cloud.login.await_count == 2
    assert result["reason"] == "import_failed" and entry.state is ConfigEntryState.LOADED

    # The key itself refused twice: nothing changes.
    result = await entry.start_reconfigure_flow(hass)
    with cloud(ME, history=[OLDER]):
        config_flow.cloud.credentials.side_effect = CloudAuthError("ended")
        result = await sign_in(hass, result["flow_id"])
    assert result["type"] == "abort" and result["reason"] == "cannot_connect" and entry.data == DATA


async def test_a_reading_that_ends_after_unload_does_not_write_the_log(hass, hass_storage, freezer, radio):
    """A poll still running when the entry reloads holds the log from before an import: it must not save it."""
    from homeassistant.helpers.update_coordinator import UpdateFailed
    freezer.move_to("2027-01-20 12:00:00+00:00")
    entry = await setup(hass)
    coordinator = entry.runtime_data
    await hass.config_entries.async_unload(entry.entry_id)
    hass_storage[f"{DOMAIN}.entry1"]["data"]["1797000000"] = OLDER  # what the reloaded entry imported meanwhile
    coordinator._log.clear()  # so this late reading has something "new" to save
    with pytest.raises(UpdateFailed):
        await coordinator._read()
    await hass.async_block_till_done()
    assert "1797000000" in hass_storage[f"{DOMAIN}.entry1"]["data"]


async def test_setup_without_history_says_so_in_the_log(hass, caplog, radio):
    from custom_components.abb_chargersync_ble.cloud import CloudError
    with cloud(ME, history=CloudError("down"), price=4.2):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
        result = await sign_in(hass, result["flow_id"])
        await hass.async_block_till_done()
    assert result["type"] == "create_entry" and result["result"].options == {"price": 4.2}
    assert "history could not be fetched" in caplog.text and "Reconfigure" in caplog.text
    assert "secret" not in caplog.text and "example.com" not in caplog.text


async def test_a_second_sign_in_that_fails_keeps_the_key(hass, radio):
    from custom_components.abb_chargersync_ble import config_flow
    from custom_components.abb_chargersync_ble.cloud import CloudAuthError, CloudError
    entry = await setup(hass, ConfigEntryState.SETUP_ERROR, key=bytes(range(1, 17)).hex())
    with cloud(ME, history=CloudAuthError("ended"), price=4.2):
        config_flow.cloud.login.side_effect = ["Bearer x", CloudError("down")]
        result = await sign_in(hass, reauths(hass)[0]["flow_id"])
        await hass.async_block_till_done()
    assert result["reason"] == "import_failed"
    assert entry.data["key"] == KEY.hex() and entry.state is ConfigEntryState.LOADED


async def test_several_chargers_on_the_account_import_the_chosen_one(hass, freezer, radio):
    from custom_components.abb_chargersync_ble import config_flow
    freezer.move_to("2027-01-20 12:00:00+00:00")
    with cloud([{"id": 4, "number": "OTHER-ONE", "name": "Other"}, {"id": 9, "number": "TEST-UNIT", "name": "Garage"}],
               history=[OLDER], price=4.2):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
        result = await sign_in(hass, result["flow_id"])
        assert result["step_id"] == "device"
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"device": "9"})
        await hass.async_block_till_done()
        assert config_flow.cloud.sessions.await_args.args[2] == 9
    assert result["type"] == "create_entry" and result["title"] == "Garage"
    assert state(hass, "sensor", "last_month_energy").state == "20.0"


async def test_cost_sensors_follow_the_currency_of_home_assistant(hass, radio):
    entry = await setup(hass)
    hass.config.currency = "THB"
    await entry.runtime_data.async_refresh()
    assert state(hass, "sensor", "month_cost").attributes["unit_of_measurement"] == "THB"
    assert state(hass, "sensor", "month_energy").attributes["unit_of_measurement"] == "kWh"
