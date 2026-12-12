"""Regression tests for takeover findings. No network or project output writes."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from scanner.compile import compile_records
from scanner.config import load_config
from scanner.dedup import normalize_addr
from scanner.distress import detect_distress_signals
from scanner.geo import classify_town, extract_coords_with_source
from scanner.lh_features import extract_lh_features
from scanner.normalize import normalize_realtor_record
from scanner.public_records import load_public_records
from scanner.status import is_verified_active, is_verified_active_rental
from scanner.verify import (
    build_negative_index,
    check_against_negatives,
    match_live_listing,
    reverify_properties,
    validate_listing_url_for_fetch,
)


def _listing(pid="1", **kwargs):
    return {
        "address": "100 Main St", "city": "Wheaton", "zip": "60187", "state": "IL",
        "property_id": pid, "listing_id": "new-id", "status": "for_sale",
        "listing_url": f"https://www.realtor.com/example/{pid}", **kwargs,
    }


@pytest.mark.parametrize("record", [
    {}, {"status": "unrecognized"}, {"status": "for_rent"},
    {"status": "for_sale", "mls_status": "Active Under Contract - Show"},
    {"status": "for_sale", "mls_status": "active_contingent"},
    {"status": "for_sale", "mls_status": "Coming_Soon"},
    {"status": "active", "coming_soon_date": "2026-11-21"},
    {"status": "for_sale", "pending_date": "2026-11-21"},
    {"status": "for_sale", "flags": {"is_sold": True}},
    {"status": "for_sale", "mls_status": "Active",
     "details": [{"text": ["Source Listing Status: Active Under Contract"]}]},
    {"status": "active", "_listing_type_query": "for_rent"},
])
def test_sale_requires_compatible_positive_status(record):
    assert not is_verified_active(normalize_realtor_record(record))[0]


def test_status_evidence_and_rental():
    assert is_verified_active({"status": "for_sale"})[0]
    assert is_verified_active({"mls_status": "Active and Available"})[0]
    assert is_verified_active({"status": "for_sale", "pending_date": "2026-11-21",
                               "last_status_change_date": "2026-11-24"})[0]
    assert not is_verified_active_rental({"_listing_type_query": "for_rent"})[0]
    assert not is_verified_active_rental({"status": "for_rent", "mls_status": "Lease Pending"})[0]


def test_mls_listing_date_precedes_last_status_change_and_primary_photo():
    rec = normalize_realtor_record(_listing(
        location={"county": {"name": "DuPage"}},
        description={"type": "townhouse"},
        primary_photo={"href": "https://example.com/main.jpg"},
        last_status_change_date="2026-12-10T11:00:00Z",
        details=[{"text": ["Listing Date: 2026-07-19", "Original List Price: $199,900"]}],
    ))
    assert (rec["listing_date_source"], rec["list_date"]) == ("mls_listing_date", "2026-07-19")
    assert rec["original_list_price"] == 199900
    assert rec["county"] == "DuPage"
    assert rec["property_type"] == "Townhome"
    assert rec["photo_url"].endswith("main.jpg")


def test_geo_respects_state_optional_zip_and_street_names():
    cfg = load_config()
    cfg["_include_optional"] = False
    assert classify_town(_listing(city="", address="1 Sheridan St", zip="60551"), cfg)[0] is None
    assert classify_town(_listing(city="", address="1 Sheridan St", zip="60187"), cfg)[0] == "Wheaton"
    assert classify_town(_listing(city="Sheridan", address="1 Wildwood Dr"), cfg)[0] is None
    assert classify_town(_listing(address="1 Wildwood Dr"), cfg)[0] == "Wheaton"
    assert classify_town(_listing(state="MN"), cfg)[0] is None
    assert extract_coords_with_source(_listing(state="MN")) is None
    assert extract_coords_with_source(_listing(state="MN", lat=45, lon=-95)) == (45, -95, "listing")


def test_unit_aware_address_and_negative_matching():
    assert normalize_addr("3 Main Street Apt 2") == normalize_addr("3 Main St #2")
    assert normalize_addr("3 Main Street Unit 2") != normalize_addr("3 Main St #3")
    negative = build_negative_index([_listing("a", address="1 Main Street Unit 1", _negative_check="pending")])
    assert not check_against_negatives(_listing("b", address="1 Main St Apt 1"), negative)[0]
    assert check_against_negatives(_listing("b", address="1 Main St Apt 2"), negative)[0]
    assert not match_live_listing(_listing("b"), {"by_pid": {"a": _listing("a")},
        "by_addr": {normalize_addr("100 Main St", "Wheaton", "60187"): _listing("a")}})[0]


def test_recent_sale_needs_distinct_later_listing_and_no_pending():
    previous = _listing(listing_id="old", last_sold_date="2026-10-15", _negative_check="sold")
    negatives = build_negative_index([previous])
    active = _listing(list_date="2026-10-16")
    assert check_against_negatives(active, negatives)[0]
    assert not check_against_negatives({**active, "listing_id": "old"}, negatives)[0]
    assert not check_against_negatives({**active, "list_date": "2026-10-15"}, negatives)[0]
    assert not check_against_negatives({**active, "listing_date_source": "last_status_change_date"}, negatives)[0]
    pending = _listing(_negative_check="pending")
    for rows in ([previous, pending], [pending, previous]):
        assert not check_against_negatives(active, build_negative_index(rows))[0]


def test_reverify_zip_first_with_state_aware_fallback_and_no_cap():
    listings = [_listing(str(i), zip=str(60000 + i)) for i in range(30)]
    listings.append(_listing("fallback", zip="49505", state="MI", city="Grand Rapids"))

    def fake_fetch(**kwargs):
        assert not kwargs["parallel"]
        assert not kwargs["extra_property_data"]
        loc = kwargs["location"]
        if loc == "49505":
            return []
        if loc == "Grand Rapids, MI":
            return [dict(listings[-1])]
        return [dict(listings[int(loc) - 60000])]

    with patch("homeharvest.scrape_property", side_effect=fake_fetch) as fetch:
        kept, rejected = reverify_properties(listings, check_urls=False)
    assert len(kept) == 31
    assert not rejected
    assert fetch.call_count == 32


def test_reverify_partial_outage_fails_before_modifying_any_rows():
    rows = [_listing("covered"), _listing("uncovered", city="Oswego", zip="60543")]
    def query(**kwargs):
        if kwargs["location"] == "60187":
            return [rows[0]]
        raise TimeoutError("simulated")
    with patch("homeharvest.scrape_property", side_effect=query):
        with pytest.raises(RuntimeError, match="60543"):
            reverify_properties(rows, check_urls=False)
    assert all("verified_at" not in r for r in rows)


def test_reverify_negative_after_cap_and_host_rate_limit():
    rows = [_listing(str(i), address=f"{i} Main St") for i in range(4)]
    negatives = [{**rows[-1], "_negative_check": "sold"}]
    with patch("homeharvest.scrape_property", return_value=rows), patch(
        "scanner.verify.check_listing_url", return_value=(True, "http 429 (inconclusive)")
    ) as probe:
        kept, rejected = reverify_properties(rows, raw_records=negatives, max_reverify=2)
    assert [r["property_id"] for r in kept] == ["0", "1", "2"]
    assert len(rejected) == 1
    assert probe.call_count == 1
    assert "skipped" in kept[1]["url_check_note"]
    assert "verified_at" not in kept[2]


def test_no_false_timestamp_without_live_reverification():
    kept, rejected = reverify_properties(
        [_listing(verified_at="original"), _listing("pending", status="pending")],
        do_reverify=False, check_urls=False,
    )
    assert len(kept) == len(rejected) == 1
    assert kept[0]["verified_at"] == "original"


@pytest.mark.parametrize("url", [
    "https://www.realtor.com:99999/a", "https://user@realtor.com/a", "https://[broken",
])
def test_bad_link_does_not_raise(url):
    assert not validate_listing_url_for_fetch(url)[0]


@pytest.mark.parametrize("notes", [
    "A stereo system and an ocean view. Not a foreclosure or short sale.",
    "Bedroom could be left as is for an office.",
    "Green area next door and a vacant lot on the opposite side.",
    "Not sold as-is. This home is not a fixer.",
])
def test_incidental_or_negated_keywords_do_not_publish(notes):
    result = detect_distress_signals({"notes": notes, "details": [{"text": ["Directions: park if vacant"]}]})
    assert not result["meets_publish_composite"]


def test_distress_word_boundaries_and_stale_small_cut():
    assert "as-is" in detect_distress_signals({"notes": "Property sold AS/IS"})["tags"]
    assert detect_distress_signals({"notes": "pre-foreclosure"})["score_preview"] == 2
    assert detect_distress_signals({"notes": "Special Listing Conditions: REO/Lender owned"})["score_preview"] == 3
    result = detect_distress_signals({"dom": 120, "original_list_price": 300000, "list_price": 299500})
    assert result["meets_publish_composite"]


@pytest.mark.parametrize(("period", "fee", "expected"), [
    ("Annually", 200, 16.67), ("Quarterly", 113, 37.67), ("Monthly", 720, 720),
])
def test_hoa_monthly_from_separate_frequency_and_no_false_frontage(period, fee, expected):
    features = extract_lh_features({"details": [{"text": [
        f"Association Fee: {fee}", f"Association Fee Frequency: {period}",
        "Association Fee Includes: Clubhouse, Lake Rights",
    ]}]})
    assert features["hoa_fee"] == expected
    assert features["waterfront"] is False


def test_public_records_require_unique_active_match(tmp_path):
    (tmp_path / "leads.csv").write_text(
        "address,city,zip,notes,pin\n"
        "100 Main Street,Wheaton,60187,private county document,secret123\n"
        "102 Main St,Wheaton,60187,unconfirmed lead,secret456\n"
    )
    leads = load_public_records(tmp_path)
    assert all(not is_verified_active(lead)[0] for lead in leads)
    with patch("scanner.compile.write_rejection_audit"), patch("scanner.compile.attach_history"), patch(
        "scanner.compile.load_public_records", return_value=leads
    ):
        rows, stats, rejected = compile_records([_listing()], include_public_records=True)
    assert len(rows) == stats["public_records_matched"] == 1
    assert rows[0]["needs_review"] and rows[0]["distress_types"] == ["public-record"]
    assert "private county document" not in str(rows)
    assert "secret123" not in str(rows)
    assert rejected[0]["reason"] == "unverified_public_record"


def test_normalize_currency_nonfinite_and_same_day_back_on_market():
    row = normalize_realtor_record(_listing(
        list_date="bad-date", list_price="$155,000", description={"sqft": "1,500", "lot_sqft": "NaN"},
        details=[{"text": ["Original List Price: $185,000", "Listing Date: 2026-04-15"]}],
        pending_date="2026-06-15T12:00:00Z", last_status_change_date="2026-06-15T18:00:00Z",
    ))
    assert row["list_date"] == "2026-04-15"
    assert row["total_reduced"] == 30000 and row["sqft"] == 1500
    assert row["lot_size"] == ""
    assert is_verified_active(row)[0]


def test_unnumbered_land_negative_is_not_a_road_wide_veto():
    sold = _listing("one", address="Inlet Rd", _negative_check="sold")
    negatives = build_negative_index([sold])
    assert check_against_negatives(_listing("another", address="Inlet Road"), negatives)[0]
    assert not check_against_negatives(_listing("one", address="Inlet Rd"), negatives)[0]


def test_reverify_unresolved_missing_zip_hit_and_city_outage():
    with patch("homeharvest.scrape_property", side_effect=[[_listing("another")], TimeoutError()]):
        with pytest.raises(RuntimeError, match="60187"):
            reverify_properties([_listing()], check_urls=False)
