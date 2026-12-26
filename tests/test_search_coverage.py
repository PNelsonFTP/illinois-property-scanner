"""Exercise the real search planners with an offline listing source."""

import json

import pytest

from scanner import apartments_rent, caves, coming_soon, fetch, large_land, wheaton_listings
from scanner.config import load_config
from scanner.coverage import validate_searches


@pytest.fixture
def audit(monkeypatch, tmp_path):
    config = load_config()
    config["scan"]["include_county_searches"] = True
    config["caves_bunkers"].update(
        hubs=["Center, IL"], counties=["North County, IL", "South County, IL"],
        county_land_pass_paginated_only=True, coverage_audit=True,
    )

    def source(location, listing_type, **kwargs):
        if listing_type != "for_sale" or kwargs.get("property_type"):
            return []
        candidate = {"property_id": "1", "description": {"text": "A natural cave on this property."}}
        if location == "Center, IL":
            return [candidate]
        ordinary = {"property_id": "2"}
        if location == "North County, IL":
            return [candidate] + [ordinary] * 198  # Only candidate already seen at the hub.
        if location == "South County, IL":
            return [ordinary] * 200
        return []

    monkeypatch.delenv("SCANNER_REGIONAL_CACHE", raising=False)
    monkeypatch.setattr(caves, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(fetch, "scrape_property", source)
    monkeypatch.setattr(fetch.time, "sleep", lambda _: None)
    with fetch.discovery_session(3):
        fetch.fetch_all_towns(config, include_optional=True)
        large_land.fetch_large_land(config)
        caves.fetch_caves_listings(config)
        wheaton_listings.fetch_wheaton_listings(config)
        apartments_rent.fetch_apartments_rent(config)
        coming_soon.fetch_coming_soon(config, include_optional=True)
        report = fetch.fetch_report()
    regional = json.loads(next((tmp_path / "data/audit").glob("caves-coverage-*.json")).read_bytes())
    return config, report, regional


def test_complete_plan_accepts_empty_queries_and_checks_each_search(audit):
    config, report, regional = audit
    hub, north, south = regional["areas"]
    assert north["additional_candidates"] == 0 and north["candidate_rows"] == 1
    assert north["land_rows"] is None and south["land_rows"] == hub["land_rows"] == 0
    assert north["queries"] == 3 and south["queries"] == 2
    assert report["health"]["empty"] and report["health"]["reused"]
    calls = validate_searches(config, report, regional)
    assert calls == len(report["queries"])
    assert any(q["pass"] == "foreclosure-zip-60538" for q in report["queries"])
    # Removing any one call must fail even when successful totals still balance.
    report["health"]["calls"] -= 1
    for _ in range(calls):
        event = report["queries"].pop(0)
        with pytest.raises(RuntimeError, match="missing|Missing"):
            validate_searches(config, report, regional)
        report["queries"].append(event)


def test_duplicate_or_misclassified_search_cannot_replace_a_call(audit):
    config, report, regional = audit
    queries = report["queries"]
    queries[-1] = queries[0].copy()
    with pytest.raises(RuntimeError, match="Duplicate"):
        validate_searches(config, report, regional)
    queries[-1]["type"] = "for_rent"
    with pytest.raises(RuntimeError, match="unexpected"):
        validate_searches(config, report, regional)


def test_coverage_follows_new_configuration(audit):
    config, report, regional = audit
    config["optional_towns"]["Extra"] = {"search_location": "Extra, IL", "zips": [12345]}
    with pytest.raises(RuntimeError, match="Extra"):
        validate_searches(config, report, regional)


def test_regional_evidence_must_agree_even_for_overlaps(audit):
    config, report, regional = audit
    north = regional["areas"][1]
    north["candidate_rows"] = 0
    with pytest.raises(RuntimeError, match="search count"):
        validate_searches(config, report, regional)
    north["all_type_rows"] = 200
    with pytest.raises(RuntimeError, match="inconsistent search"):
        validate_searches(config, report, regional)
    regional["areas"].append(north)
    with pytest.raises(RuntimeError, match="duplicate"):
        validate_searches(config, report, regional)


def test_legacy_land_requires_explicit_retrospective_mode(audit):
    config, report, regional = audit
    omitted = config["large_land"]["hubs"][4:]
    report["queries"] = [q for q in report["queries"]
                         if not (q["town"] == "_land_neg" and q["location"] in omitted)]
    report["health"]["calls"] = len(report["queries"])
    with pytest.raises(RuntimeError, match="large-land"):
        validate_searches(config, report, regional)
    for area in regional["areas"]:
        del area["candidate_rows"]
    with pytest.raises(RuntimeError, match="row count"):
        validate_searches(config, report, regional)
    assert validate_searches(config, report, regional, legacy_land=True) == report["health"]["calls"]
