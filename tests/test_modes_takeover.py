"""Offline regressions from the December 2026 review of non-distress modes."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from threading import Barrier, Lock

import pytest

from scanner import caves, large_land, new_listings, pool_listings, wheaton_listings
from scanner.apartments_rent import classify_rent_area, compile_apartments_rent
from scanner.coming_soon import compile_coming_soon
from scanner.config import load_config
from scanner.verify import build_negative_index, check_against_negatives


def _raw(pid="test-1", *, text="", prop_type="single_family", **fields):
    return {
        "property_id": pid,
        "list_price": 300000,
        "address": "100 Main St",
        "city": "Wheaton",
        "state": "IL",
        "zip": "60187",
        "status": "for_sale",
        "description": {"type": prop_type, "text": text},
        **fields,
    }


@pytest.mark.parametrize("module,func", [
    (new_listings, new_listings.fetch_new_listings),
    (pool_listings, pool_listings.fetch_pool_listings),
])
def test_mode_only_fetches_request_negative_checks(monkeypatch, module, func):
    config = load_config()

    def check(cfg, **params):
        assert cfg["scan"]["include_sold_pending_checks"]
        assert not cfg["scan"]["include_distress_passes"]
        assert not cfg["scan"]["include_foreclosure_search"]
        assert params == {"include_optional": False, "towns_filter": ["Wheaton"]}
        return []

    monkeypatch.setattr(module, "fetch_all_towns", check)
    assert func(config, include_optional=False, towns_filter=["Wheaton"]) == []
    assert config["scan"]["include_distress_passes"]


@pytest.mark.parametrize("kind", ["sold", "pending"])
@pytest.mark.parametrize("compile_mode", [
    new_listings.compile_new_listings,
    pool_listings.compile_pool_listings,
])
def test_negative_inventory_kept_separate(kind, compile_mode):
    raw = _raw(list_date=datetime.now(timezone.utc).isoformat(), tags=["swimming_pool"])
    negative = {**raw, "_negative_check": kind, "status": kind}
    records, stats = compile_mode([raw, negative], config=load_config())
    assert records == []
    assert stats["rejected_negative_inventory"] == 1


def test_new_requires_a_date_or_dom_and_rejects_future_and_stale_status_updates():
    now = datetime.now(timezone.utc)
    records, stats = new_listings.compile_new_listings([
        _raw("unknown", _fetch_pass="new-7d"),
        _raw("future", list_date=(now + timedelta(days=1)).isoformat()),
        _raw("old", last_status_change_date=now.isoformat(),
             details=[{"text": ["Listing Date: 2001-01-01"]}]),
        _raw("dom", details=[{"text": ["Days on Market: 3"]}]),
        _raw("builder", list_date=now.isoformat(), flags={"is_new_construction": True}),
    ], config=load_config())
    assert [r["property_id"] for r in records] == ["builder", "dom"]
    assert records[0]["is_new_construction"] is True
    assert records[1]["listing_date_source"] == "dom"
    assert records[1]["days_since_listed"] == 3
    assert stats["rejected_unknown_date"] == 1
    assert stats["rejected_future_date"] == 1
    assert stats["rejected_older_than_window"] == 1


@pytest.mark.parametrize("description", [
    "Backyard is perfect for an in-ground pool!",
    "Room for a private pool and patio.",
    "The heated pool was removed last year.",
    "Enjoy a private pool table.",
    "Clubhouse includes a heated pool.",
])
def test_community_or_hypothetical_pool_is_not_private(description):
    raw = _raw(text=description, tags=["community_swimming_pool"])
    kind, evidence = pool_listings.detect_pool_evidence(raw)
    assert kind == "Community"
    assert evidence == ["MLS feature: community swimming pool"]


def test_pool_features_reject_negative_amenities_and_find_real_swimming_pools():
    negative = _raw(details=[
        {"category": "Homeowners Association", "text": ["Pool table", "No pool"]},
        {"text": ["Pool Features: None"]},
    ])
    assert pool_listings.detect_pool_evidence(negative) == (None, [])
    positive = _raw(text="Beautiful above ground swimming pool with deck.")
    assert pool_listings.detect_pool_evidence(positive)[0] == "Private"


def test_area_state_and_zip_bleed_rejected():
    out = _raw(state="MO")
    assert classify_rent_area(out) is None
    assert classify_rent_area(_raw(city="Sheridan", zip="60552")) is None
    assert classify_rent_area(_raw(city="Lake Holiday", zip="60188")) is None
    assert wheaton_listings.compile_wheaton_listings([out], config=load_config())[0] == []


def test_rent_price_ranges_and_lake_holiday_county():
    apartment = dict(status="for_rent", prop_type="apartment", list_price=None)
    rows = [
        _raw("units", **apartment, units=[
            {"list_price": 2100}, {"list_price": "$1,505"}, {"list_price": 0},
        ]),
        _raw("range", **apartment, list_price_min=1600, list_price_max=2400,
             city="Lake Holiday", zip="60552"),
    ]
    rentals, _ = compile_apartments_rent(rows, config=load_config())
    by_id = {r["property_id"]: r for r in rentals}
    assert by_id["units"]["list_price"] is None
    assert by_id["units"]["list_price_min"] == 1505
    assert by_id["units"]["list_price_max"] == 2100
    assert by_id["range"]["list_price_min"] == 1600
    assert by_id["range"]["county"] == "LaSalle"


def test_coming_soon_excludes_inactive_and_rental_records():
    flagged = {"is_coming_soon": True}
    records, stats = compile_coming_soon([
        _raw("hold", flags=flagged, status="hold"),
        _raw("sold", flags={**flagged, "is_sold": True}),
        _raw("rent", flags=flagged, status="for_rent"),
        _raw("soon", flags=flagged, coming_soon_date="2099-03-02"),
    ], config=load_config())
    assert stats["rejected_sold_or_pending"] == 3
    assert records[0]["coming_soon_date"] == "2099-03-02"


def test_land_threshold_before_rounding_and_approximate_matches():
    attrs = dict(prop_type="farm", city="Marseilles", zip="61341")
    too_small = _raw("small", **attrs)
    too_small["description"]["lot_sqft"] = 20 * 43560 - 1
    farm = _raw("farm", text="This 75+/- acre all-timber property offers a building site.", **attrs)
    amenity = _raw("park", text="Parcel near a 55-acre forest preserve.", **attrs)
    rows, stats = large_land.compile_large_land([too_small, farm, amenity], config=load_config())
    assert stats["rejected_under_acres"] == 1
    assert len(rows) == 1 and rows[0]["acres"] == 75
    assert rows[0]["coords_source"] == "city_center"
    assert rows[0]["needs_review"] is True


def test_possible_land_cross_listings_flagged_and_retained():
    attrs = dict(address="Inlet Rd", city="Amboy", zip="61310", lat=41.72, lon=-89.24,
                 list_date="2026-07-13", details=[{"text": ["Lot Size Acres: 239.74"]}])
    rows, stats = large_land.compile_large_land([
        _raw("a", prop_type="land", **attrs), _raw("b", prop_type="farm", **attrs),
    ], config=load_config())
    assert len(rows) == 2
    assert stats["possible_cross_listings"] == 2
    assert all(row["needs_review"] for row in rows)


def test_mode_metadata_uses_window_and_config_for_empty_results(tmp_path):
    new_path = new_listings.save_new_listings([], tmp_path / "new.json", days=4)
    assert json.loads(new_path.read_text())["window_days"] == 4
    cfg = {"large_land": {"min_acres": 25, "radius_miles": 34}}
    land_path = large_land.save_large_land([], tmp_path / "land.json", config=cfg)
    data = json.loads(land_path.read_text())
    assert (data["min_acres"], data["radius_miles"]) == (25, 34)


@pytest.mark.parametrize("module,mode,fetcher", [
    (caves, "caves_bunkers", caves.fetch_caves_listings),
    (large_land, "large_land", large_land.fetch_large_land),
])
def test_regional_fetch_concurrent_but_ordered(monkeypatch, module, mode, fetcher):
    gate = Barrier(2, timeout=5)
    lock = Lock()
    calls = []
    config = {
        mode: {"hubs": ["A", "B", "A"], "counties": [], "include_land_pass": False},
        "scan": {"workers": 2, "include_sold_pending_checks": True},
    }

    def offline(_, location, *, listing_type, **kwargs):
        with lock:
            calls.append((location, listing_type))
        if listing_type == "for_sale":
            gate.wait()
        return [_raw(location, text="Natural caves on the property.", photos=["large body"])]

    monkeypatch.setattr(module, "fetch_town_listings", offline)
    monkeypatch.setattr(module.time, "sleep", lambda _: None)
    rows = fetcher(config)
    assert len(calls) == len(rows) == 6
    assert [p["property_id"] for p in rows if not p.get("_negative_check")] == ["A", "B"]
    negatives = build_negative_index(rows)
    assert not check_against_negatives(rows[0], negatives)[0]
    if module is caves:
        assert all("photos" not in row for row in rows if row.get("_negative_check"))
        assert all("photos" in row for row in rows if not row.get("_negative_check"))


def test_cave_prefilter_keeps_description_details_tags_and_land_pass(monkeypatch):
    config = {
        "caves_bunkers": {"hubs": ["A"], "include_land_pass": True},
        "scan": {"workers": 1, "include_sold_pending_checks": False},
    }

    def offline(*args, property_type, **kwargs):
        if property_type:
            return [_raw("land", prop_type="land", text="Two limestone caves.")]
        return [
            _raw("no", text="Fresh paint and appliances."),
            _raw("tag", tags=["earth_sheltered"]),
            _raw("detail", details=[{"text": ["Bermed house"]}]),
        ]

    monkeypatch.setattr(caves, "fetch_town_listings", offline)
    monkeypatch.setattr(caves.time, "sleep", lambda _: None)
    rows = caves.fetch_caves_listings(config)
    assert [p["property_id"] for p in rows] == ["tag", "detail", "land"]
    assert all(caves.detect_cave_bunker_evidence(row)[0] for row in rows)
