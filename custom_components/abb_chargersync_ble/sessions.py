"""The integration's own log of charging sessions. Pure: no I/O, no Home Assistant.

The charger may keep only its most recent sessions (how many is unknown), so every reading is merged into a
log that Home Assistant stores.
"""
from __future__ import annotations

from datetime import datetime

MAX_LOG = 1000  # sessions kept; the oldest are dropped
MAX_LISTED, MAX_MONTHS = 20, 12  # entity attributes must stay small for the recorder
FIELDS = ("start", "end", "duration", "energy")


def restore(stored: object) -> dict[str, dict]:
    """The well-formed sessions of a stored log, so a damaged or older file cannot stop the integration."""
    if not isinstance(stored, dict):
        return {}
    return {key: {f: value[f] for f in FIELDS} for key, value in stored.items()
            if ":" in key and isinstance(value, dict) and all(isinstance(value.get(f), (int, float)) for f in FIELDS)}


def merge(log: dict[str, dict], records: list[dict], now: float) -> bool:
    """Add or correct sessions in the log. True if the log changed. `now` is Unix time.

    The key is the charger's sequence number plus the start time: the number alone restarts after a reset.
    """
    before = dict(log)
    for record in records:
        if record["end"] <= now + 86400:  # a clock set far ahead would stay "the last session" for ever
            log[f"{record['seq']}:{record['start']}"] = {f: record[f] for f in FIELDS}
    for key in sorted(log, key=lambda k: log[k]["end"])[:-MAX_LOG]:
        del log[key]
    return log != before


def summary(log: dict[str, dict], now: datetime) -> dict:
    """Sensor values from the log. `now` is timezone-aware; months are counted in its timezone by end time."""
    def local(stamp: int) -> datetime:
        return datetime.fromtimestamp(stamp, now.tzinfo)

    newest = sorted(log.values(), key=lambda s: s["end"], reverse=True)
    months: dict[str, list[float]] = {}
    for session in newest:
        months.setdefault(local(session["end"]).strftime("%Y-%m"), []).append(session["energy"])

    def month(offset: int) -> list[float]:
        index = now.year * 12 + now.month - 1 - offset
        return months.get(f"{index // 12}-{index % 12 + 1:02d}", [])

    last = newest[0] if newest else None
    return {
        "last_session_energy": last and last["energy"],
        "last_session_end": last and local(last["end"]),
        "last_session_duration": last and round(last["duration"] / 60),
        "month_energy": round(sum(month(0)), 2),
        "month_sessions": len(month(0)),
        "last_month_energy": round(sum(month(1)), 2),
        "monthly": [{"month": name, "energy": round(sum(values), 2), "sessions": len(values)}
                    for name, values in list(months.items())[:MAX_MONTHS]],
        "sessions": [{"start": local(s["start"]).strftime("%Y-%m-%d %H:%M"), "end": local(s["end"]).strftime("%Y-%m-%d %H:%M"),
                      "energy": s["energy"], "minutes": round(s["duration"] / 60)} for s in newest[:MAX_LISTED]],
    }
