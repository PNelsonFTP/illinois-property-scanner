"""The recency window uses timestamps. Displayed list ages use Chicago dates."""

from datetime import datetime

import pytest

from scanner import new_listings
from scanner.config import load_config


def _row(**fields):
    return {
        "property_id": "1", "address": "100 Main St", "city": "Wheaton",
        "state": "IL", "zip": "60187", "status": "for_sale", **fields,
    }


def _clock(monkeypatch, stamp):
    class FixedTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(stamp).astimezone(tz)

    monkeypatch.setattr(new_listings, "datetime", FixedTime)


@pytest.mark.parametrize(("now", "fields", "day", "age"), [
    ("2026-12-26T12:00Z", {"list_date": "2026-12-26T00:07Z"}, "2026-12-25", 1),
    ("2026-12-26T12:00Z", {"list_date": "2026-12-26T06:30Z"}, "2026-12-26", 0),
    ("2026-12-26T03:00Z", {"details": [{"text": ["Listing Date: 2026-12-25"]}]}, "2026-12-25", 0),
    ("2026-07-01T12:00Z", {"list_date": "2026-07-01T05:30Z"}, "2026-07-01", 0),
])
def test_list_age_uses_local_calendar_and_civil_dates(monkeypatch, now, fields, day, age):
    _clock(monkeypatch, now)
    rows, _ = new_listings.compile_new_listings([_row(**fields)], config=load_config())
    assert rows[0]["listed_local_date"] == day
    assert rows[0]["days_since_listed"] == rows[0]["elapsed_listing_days"] == age


def test_calendar_age_does_not_extend_the_rolling_window(monkeypatch):
    _clock(monkeypatch, "2026-12-26T12:00Z")
    rows, stats = new_listings.compile_new_listings([
        _row(list_date="2026-12-19T12:00:00Z"),
        _row(list_date="2026-12-19T11:59:59Z", property_id="2"),
    ], config=load_config())
    assert [row["property_id"] for row in rows] == ["1"]
    assert rows[0]["days_since_listed"] == 7
    assert stats["rejected_older_than_window"] == 1


@pytest.mark.parametrize(("fields", "source", "age"), [
    ({"last_status_change_date": "2026-12-26T00:07Z"}, "last_status_change_date", 0),
    ({"details": [{"text": ["Days on Market: 4"]}]}, "dom", 4),
])
def test_fallback_age_does_not_become_a_listing_date(monkeypatch, fields, source, age):
    _clock(monkeypatch, "2026-12-26T12:00Z")
    rows, _ = new_listings.compile_new_listings([_row(**fields)], config=load_config())
    assert rows[0]["listing_date_source"] == source
    assert rows[0]["days_since_listed"] == age
    assert rows[0]["elapsed_listing_days"] is None
