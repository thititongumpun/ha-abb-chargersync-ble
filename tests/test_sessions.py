from datetime import datetime, timedelta, timezone
from struct import pack

import pytest

from abb_chargersync_ble import protocol as p
from abb_chargersync_ble.sessions import merge, restore, summary

TZ = timezone(timedelta(hours=7))


def ts(*args):
    return int(datetime(*args, tzinfo=TZ).timestamp())


def record(seq, energy, start, end, user=b"card"):
    """One 38-byte record as HistoryChargeRecordResponse.processRecode reads it."""
    return pack("<IHBBBB15sIIIB", seq, energy, 6, 0, 2, 1, user, start, end, end - start, 3)


def body(*records, total=None):
    data = b"".join(records)
    return pack("<HH", 4 + len(data), len(records) if total is None else total) + data


A = record(101, 1250, ts(2026, 3, 10, 0, 15), ts(2026, 3, 10, 8, 45))
B = record(102, 3000, ts(2026, 3, 20, 9, 0), ts(2026, 3, 20, 15, 30))
C = record(103, 800, ts(2026, 2, 28, 22, 0), ts(2026, 3, 1, 1, 0))  # ends in March local time
D = record(104, 500, ts(2026, 2, 3, 10, 0), ts(2026, 2, 3, 11, 0))
NOW = ts(2026, 3, 25)
A_KEY = str(ts(2026, 3, 10, 0, 15))  # the log is keyed by start time


def test_parse_total():
    assert p.parse_total(pack("<I", 123456) + b"\0") == {"total_energy": 1234.56}
    with pytest.raises(p.ProtocolError):
        p.parse_total(b"\0\0\0")


def test_parse_history():
    assert p.parse_history(body(A, B)) == [
        {"seq": 101, "energy": 12.5, "start": ts(2026, 3, 10, 0, 15), "end": ts(2026, 3, 10, 8, 45), "duration": 30600},
        {"seq": 102, "energy": 30.0, "start": ts(2026, 3, 20, 9, 0), "end": ts(2026, 3, 20, 15, 30), "duration": 23400},
    ]
    assert p.parse_history(body()) == []
    for odd in (body(A) + b"\1\2\3", body(A, total=2), body(A + b"\0\0")):  # not whole 38-byte records: other firmware
        with pytest.raises(p.ProtocolError):
            p.parse_history(odd)
    unset_clock = record(106, 10, 100, 3700)  # the charger's clock was never set: January 1970
    assert p.parse_history(body(unset_clock, A)) == p.parse_history(body(A))
    unfinished = record(105, 10, ts(2026, 3, 24, 9, 0), ts(2026, 3, 24, 9, 0))[:29] + bytes(9)  # end time 0
    assert p.parse_history(body(unfinished, A)) == p.parse_history(body(A))
    with pytest.raises(p.ProtocolError):
        p.parse_history(b"\0\0\0")


def test_history_never_exposes_the_user_id_field():
    parsed = p.parse_history(body(A))
    assert parsed and "card" not in str(parsed)


def test_merge_keeps_what_the_charger_forgot():
    log = {}
    assert merge(log, p.parse_history(body(A, B)), NOW) is True
    assert merge(log, p.parse_history(body(A, B)), NOW) is False  # same reply again: nothing new
    assert merge(log, p.parse_history(body(B, C)), NOW) is True   # the charger dropped A; we keep it
    assert sorted(log) == sorted(str(ts(*day)) for day in ((2026, 3, 10, 0, 15), (2026, 3, 20, 9, 0), (2026, 2, 28, 22, 0)))
    assert log[A_KEY] == {"start": ts(2026, 3, 10, 0, 15), "end": ts(2026, 3, 10, 8, 45), "duration": 30600, "energy": 12.5}


def test_merge_survives_a_sequence_restart_and_takes_corrections():
    log = {}
    merge(log, p.parse_history(body(A)), NOW)
    again = record(101, 700, ts(2026, 3, 22, 9, 0), ts(2026, 3, 22, 10, 0))  # same number after a factory reset
    assert merge(log, p.parse_history(body(again)), NOW) is True and len(log) == 2
    corrected = record(101, 1300, ts(2026, 3, 10, 0, 15), ts(2026, 3, 10, 9, 0))  # same session, final values
    assert merge(log, p.parse_history(body(corrected)), NOW) is True and len(log) == 2
    assert log[A_KEY]["energy"] == 13.0


def test_merge_skips_a_session_from_the_future():
    log = {}
    wrong_clock = record(107, 100, ts(2096, 1, 1), ts(2096, 1, 1, 1))
    assert merge(log, p.parse_history(body(wrong_clock)), NOW) is False and log == {}


def test_merge_caps_the_log():
    log = {}
    records = [{"seq": i, "energy": 1.0, "start": i, "end": i + 1, "duration": 1} for i in range(1, 1100)]
    assert merge(log, records, NOW) is True
    assert len(log) == 1000 and "1" not in log and "1099" in log
    assert merge(log, records[:5], NOW) is False  # too old to keep: nothing changed, nothing to save


def test_restore_drops_what_is_not_a_session():
    good = {"start": 1, "end": 2, "duration": 1, "energy": 1.5}
    assert restore({"5:1": good, "6:1": {"start": 1}, "7:1": "x", "8": {**good, "start": "1"}}) == {"1": good}
    # A log written before sessions were keyed by start time keeps its sessions.
    other = {"start": 50, "end": 60, "duration": 10, "energy": 2.0}
    assert restore({"101:1": good, "102:50": other}) == {"1": good, "50": other}
    assert restore(None) == {} and restore([1]) == {}


def test_summary():
    log = {}
    merge(log, p.parse_history(body(A, B, C, D)), NOW)
    now = datetime(2026, 3, 25, 21, 0, tzinfo=TZ)
    result = summary(log, now)
    assert result["last_session_energy"] == 30.0
    assert result["last_session_end"] == datetime(2026, 3, 20, 15, 30, tzinfo=TZ)
    assert result["last_session_duration"] == 390
    assert result["month_energy"] == pytest.approx(12.5 + 30.0 + 8.0) and result["month_sessions"] == 3
    assert result["last_month_energy"] == 5.0
    assert result["monthly"] == [{"month": "2026-03", "energy": 50.5, "sessions": 3},
                                 {"month": "2026-02", "energy": 5.0, "sessions": 1}]
    assert [s["energy"] for s in result["sessions"]] == [30.0, 12.5, 8.0, 5.0]  # newest first
    assert result["sessions"][0] == {"start": "2026-03-20 09:00", "end": "2026-03-20 15:30", "energy": 30.0, "minutes": 390}


def test_summary_rolls_over_and_handles_empty():
    log = {}
    merge(log, p.parse_history(body(A, D)), NOW)
    april = summary(log, datetime(2026, 4, 2, 8, 0, tzinfo=TZ))
    assert april["month_energy"] == 0 and april["month_sessions"] == 0
    assert april["last_month_energy"] == 12.5
    empty = summary({}, datetime(2026, 3, 25, tzinfo=TZ))
    assert empty["last_session_energy"] is None and empty["last_session_end"] is None
    assert empty["month_energy"] == 0 and empty["monthly"] == [] and empty["sessions"] == []


def test_summary_limits_attribute_size():
    log = {}
    merge(log, [{"seq": i, "energy": 1.0, "start": ts(2020, 1, 1) + i * 86400 * 20, "end": ts(2020, 1, 1) + i * 86400 * 20 + 60,
                 "duration": 60} for i in range(1, 200)], ts(2031, 1, 1))
    result = summary(log, datetime(2031, 1, 1, tzinfo=TZ))
    assert len(result["sessions"]) == 20 and len(result["monthly"]) == 12
    assert [m["month"] for m in result["monthly"]][::11] == ["2031-01", "2030-02"]  # the newest twelve, to this month


def test_monthly_has_a_zero_entry_for_a_month_without_charging():
    def months(now, *records):
        log = {}
        merge(log, p.parse_history(body(*records)), int(now.timestamp()))
        return [(m["month"], m["energy"], m["sessions"]) for m in summary(log, now)["monthly"]]

    january = record(90, 700, ts(2026, 1, 5, 10, 0), ts(2026, 1, 5, 12, 0))
    december = record(91, 900, ts(2026, 12, 28, 10, 0), ts(2026, 12, 28, 12, 0))
    # A gap between two months with sessions.
    assert months(datetime(2026, 3, 25, tzinfo=TZ), A, january) == [("2026-03", 12.5, 1), ("2026-02", 0, 0), ("2026-01", 7.0, 1)]
    # The current month before its first session, and across the new year.
    assert months(datetime(2026, 4, 2, tzinfo=TZ), A) == [("2026-04", 0, 0), ("2026-03", 12.5, 1)]
    assert months(datetime(2027, 1, 2, tzinfo=TZ), december) == [("2027-01", 0, 0), ("2026-12", 9.0, 1)]
    # Nothing is invented before the first logged session: the log does not know those months.
    assert months(datetime(2026, 12, 30, tzinfo=TZ), december) == [("2026-12", 9.0, 1)]
    # A session that ends just after midnight on the last day belongs to the next month, which then leads.
    late = record(92, 300, ts(2026, 3, 31, 22, 0), ts(2026, 4, 1, 0, 10))
    assert months(datetime(2026, 3, 31, 23, 30, tzinfo=TZ), late, D) == [("2026-04", 3.0, 1), ("2026-03", 0, 0), ("2026-02", 5.0, 1)]


def test_the_same_session_from_bluetooth_and_from_the_cloud_is_one_session():
    cloud_row = {"start": ts(2026, 3, 10, 0, 15), "end": ts(2026, 3, 10, 8, 45), "duration": 30600, "energy": 12.5}
    older = {"start": ts(2025, 11, 2, 20, 0), "end": ts(2025, 11, 2, 23, 0), "duration": 10800, "energy": 20.0}
    # Bluetooth first, then the import.
    log = {}
    merge(log, p.parse_history(body(A, B)), NOW)
    assert merge(log, [cloud_row, older], NOW) is True and len(log) == 3
    # The import first, then every later Bluetooth reading of what the charger still holds.
    log = {}
    merge(log, [cloud_row, older], NOW)
    assert merge(log, p.parse_history(body(A)), NOW) is False and len(log) == 2
    assert merge(log, p.parse_history(body(A, B)), NOW) is True and len(log) == 3


def test_summary_with_a_price_adds_costs():
    log = {}
    merge(log, p.parse_history(body(A, B, C, D)), NOW)
    now = datetime(2026, 3, 25, 21, 0, tzinfo=TZ)
    result = summary(log, now, 4.2)
    assert result["last_session_cost"] == 126.0  # 30 kWh
    assert result["month_cost"] == pytest.approx(50.5 * 4.2) and result["last_month_cost"] == 21.0
    assert result["monthly"][0] == {"month": "2026-03", "energy": 50.5, "sessions": 3, "cost": 212.1}
    assert result["sessions"][0]["cost"] == 126.0 and result["sessions"][1]["cost"] == 52.5
    for no_price in (summary(log, now), summary(log, now, 0)):
        assert no_price["month_cost"] is None and no_price["last_session_cost"] is None and no_price["last_month_cost"] is None
        assert "cost" not in no_price["monthly"][0] and "cost" not in no_price["sessions"][0]
    assert summary({}, now, 4.2)["last_session_cost"] is None and summary({}, now, 4.2)["month_cost"] == 0


def test_month_cost_is_the_same_number_everywhere():
    import random
    rng, now = random.Random(1), datetime(2026, 3, 25, tzinfo=TZ)
    for _ in range(500):
        log = {}
        merge(log, [{"start": ts(2026, 3, 1) + i * 7200, "end": ts(2026, 3, 1) + i * 7200 + 3600, "duration": 3600,
                     "energy": round(rng.uniform(0.01, 60), 2)} for i in range(rng.randint(1, 20))], NOW)
        result = summary(log, now, 4.7)
        assert result["month_cost"] == result["monthly"][0]["cost"]
