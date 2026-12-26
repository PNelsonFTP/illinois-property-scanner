"""Small synthetic checks. Never use or modify a private scan in the suite."""

from datetime import date

import pytest

from scanner import fetch, large_land, pipeline
from scanner.config import load_config
from scripts import weekly_audit


def test_cross_county_land_keeps_mls_county_and_warns():
    raw = {
        "property_id": "sample", "list_price": 300000, "status": "for_sale",
        "location": {"county": {"name": "Grundy"}, "address": {
            "line": "1 Farm Road", "state_code": "IL", "city": "Minooka", "postal_code": "60447"}},
        "description": {"type": "farm"}, "details": [{"text": ["Lot Size Acres: 60", "County: Kendall"]}],
    }
    rows, _ = large_land.compile_large_land([raw], config=load_config())
    row, = rows
    assert row["needs_review"] and row["county_conflict"] and row["county"] == "Kendall"
    assert "Grundy" in row["land_evidence"][0]
    raw["location"]["county"] = "Kendall County"
    rows, _ = large_land.compile_large_land([raw], config=load_config())
    assert "county_conflict" not in rows[0]


def test_all_hubs_checked_once_even_beyond_four(monkeypatch):
    locations = ["a", "b", "c", "d", "e", "f"]
    seen = []
    def search(town, place, **kw):
        seen.append((place, kw["listing_type"]))
        return []
    monkeypatch.setattr(large_land, "fetch_town_listings", search)
    monkeypatch.setattr(large_land.time, "sleep", lambda *_: None)
    large_land.fetch_large_land({"large_land": {"hubs": locations + ["e"], "counties": ["county"]}})
    assert sorted(seen) == sorted((p, kind) for p in locations + ["county"]
                                  for kind in ("for_sale", "sold", "pending"))


def test_alias_zip_foreclosure_enriches_general_hit(monkeypatch):
    calls = []
    def search(town, place, **kw):
        calls.append(kw["pass_name"])
        if place != "60538":
            return []
        return [{"property_id": "a", "_fetch_foreclosure": kw.get("foreclosure", False)}]
    monkeypatch.setattr(fetch, "fetch_town_listings", search)
    monkeypatch.setattr(fetch, "_ensure_coming_soon_patch", lambda: None)
    monkeypatch.setattr(fetch.time, "sleep", lambda *_: None)
    config = {"towns": {"Oswego": {"search_location": "Oswego, IL", "zips": ["60538"],
                                   "foreclosure_zips": ["60538", "60538"]}},
              "scan": {"include_sold_pending_checks": False}}
    row, = fetch.fetch_all_towns(config)
    assert calls.count("foreclosure-zip-60538") == 1
    assert row["flags"]["is_foreclosure"]
    config["scan"]["include_foreclosure_search"] = False
    plain, = fetch.fetch_all_towns(config)
    assert not plain["_fetch_foreclosure"]
    config["scan"]["include_foreclosure_search"] = True
    config["towns"]["Oswego"]["foreclosure_zips"] = ["11111"]
    with pytest.raises(ValueError, match="Foreclosure ZIP"):
        fetch.fetch_all_towns(config)


def test_same_day_rerun_does_not_conceal_missing_date():
    releases = [{"day": f"2026-12-{n}"} for n in [21, 22, 23, 24, 25, 26, 26]]
    check = weekly_audit.summarize(date(2026, 12, 26), releases)
    assert check["missing_dates"] == ["2026-12-20"]
    assert check["releases_by_date"]["2026-12-26"] == 2


def test_evidence_must_belong_to_exact_run(tmp_path):
    def lookup():
        return weekly_audit.evidence_file(tmp_path, "land", ".json.gz", "20261212-120000", "20261212-120020")
    (tmp_path / "land-20261212-115959.json.gz").touch()
    with pytest.raises(ValueError, match="found 0"):
        lookup()
    first = tmp_path / "land-20261212-120000.json.gz"
    first.touch()
    assert lookup() == first
    (tmp_path / "land-20261212-120020.json.gz").touch()
    with pytest.raises(ValueError, match="found 2"):
        lookup()


def test_verified_times_require_timezone_and_scan_window():
    meta = {"started_at": "2026-12-12T12:00:00+00:00", "finished_at": "2026-12-12T12:02:00+00:00"}
    pipeline.check_timestamp("2026-12-12T06:01:00-06:00", meta, "pool")
    for bad in (None, "2026-12-12T12:01:00", "2026-12-12T12:02:01Z", "2026-12-12T11:59:59Z"):
        with pytest.raises(ValueError):
            pipeline.check_timestamp(bad, meta, "pool")


def test_raw_match_requires_same_listing_price_and_positive_status():
    row = {"property_id": "p", "listing_id": "l", "list_price": 5000, "status": "for_sale"}
    def verify(raw):
        return weekly_audit.raw_check({"count": 1, "records": [raw]}, {"distressed": [row]}, {})
    assert verify(row) == 1
    for bad in (dict(row, listing_id="new"), dict(row, list_price=5001), dict(row, status="pending"),
                dict(row, _negative_check="sold")):
        with pytest.raises(ValueError, match="unmatched"):
            verify(bad)


def test_delta_may_not_drop_a_change():
    old = {"property_id": "p", "listing_id": "l", "list_price": 5000}
    empty = {"price_cuts": [], "newly_active": [], "removed": []}
    pipeline.validate_changes("pool_listings", [old], [old], empty)
    with pytest.raises(ValueError, match="price_cuts"):
        pipeline.validate_changes("pool_listings", [dict(old, list_price=4000)], [old], empty)
    with pytest.raises(ValueError, match="rental ranges"):
        pipeline.validate_changes("apartments_rent", [], [], empty)
