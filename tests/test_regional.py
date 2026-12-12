"""Offline regional inventory coverage, evidence and retry tests."""

import json

import pytest

from scanner import caves, fetch
from scanner.config import load_config


def _row(pid, *, text="A natural cave on this property.", county="Hart", state="KY", **kw):
    return {
        "property_id": pid,
        "description": {"text": text, "type": "farm"},
        "location": {"address": {"line": "4 Main St", "city": "Munfordville",
                                 "postal_code": "42765", "state_code": state,
                                 "coordinate": {"lat": 37.27, "lon": -85.89}},
                     "county": {"name": county}},
        "list_date": "2026-01-01",
        "status": "for_sale",
        **kw,
    }


def _config(**kw):
    return {"caves_bunkers": {"hubs": [], "counties": ["Hart County, KY"],
                              "county_land_pass_paginated_only": True, **kw}}


def test_configured_locations_and_budget():
    cfg = load_config()["caves_bunkers"]
    plan = caves._regional_plan(cfg, True)
    hubs = [area for kind, area in plan if kind == "hub"]
    counties = [area for kind, area in plan if kind == "county"]
    assert len(hubs) == 34 and len(counties) == 24
    assert {county[-2:] for county in counties} == set(cfg["states"])
    assert len(counties) * 4 <= cfg["county_query_budget"]


def test_budget_exhaustion_and_unknown_state_fail_before_discovery(monkeypatch):
    monkeypatch.setattr(caves, "fetch_town_listings", lambda *a, **kw: pytest.fail("No calls"))
    with pytest.raises(ValueError, match="budget"):
        caves.fetch_caves_listings(_config(county_query_budget=3))
    with pytest.raises(ValueError, match="out-of-scope"):
        caves.fetch_caves_listings(_config(counties=["Orange County, CA"]))


def test_coverage_overlap_pending_and_single_page(monkeypatch, tmp_path):
    monkeypatch.setattr(caves, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(caves.time, "sleep", lambda _: None)
    calls = []

    def offline(_, location, *, radius, listing_type, **kw):
        calls.append((location, listing_type, bool(kw.get("property_type"))))
        if listing_type != "for_sale":
            return [_row("common")]
        if "County" in location:
            assert radius is None
            assert not kw["exclude_pending"]
            return [_row("common"), _row("county"), _row("other", text="Country property."),
                    _row("pending", flags={"is_contingent": True})]
        return [_row("common")]

    monkeypatch.setattr(caves, "fetch_town_listings", offline)
    cfg = _config(hubs=["Munfordville, KY", "munfordville,KY"],
                  counties=["Hart County, KY", "HART COUNTY,ky"], coverage_audit=True)
    rows = caves.fetch_caves_listings(cfg)
    assert len(calls) == 7  # Four hub, three county
    assert [r["property_id"] for r in rows if not r.get("_negative_check")] == ["common", "county"]
    assert [r["_negative_check"] for r in rows if r.get("_negative_check")] == ["sold", "pending"]
    report = json.loads(next((tmp_path / "data/audit").glob("caves-coverage-*.json")).read_bytes())
    assert report["areas"][1]["overlap_ids"] == 1
    assert report["additional_county_ids"] == 2
    assert report["additional_county_candidates"] == 1
    assert report["county_queries"] == 3
    assert "4 Main St" not in str(report)


def test_county_pagination_gets_dedicated_land_pass(monkeypatch):
    monkeypatch.setattr(caves.time, "sleep", lambda _: None)

    def offline(_, location, *, property_type, **kwargs):
        if property_type:
            assert property_type == ["land", "farm"]
            return [_row("land-only")]
        return [_row(str(i), text="Country property.") for i in range(200)]

    monkeypatch.setattr(caves, "fetch_town_listings", offline)
    cfg = {**_config(), "scan": {"include_sold_pending_checks": False}}
    rows = caves.fetch_caves_listings(cfg)
    assert [r["property_id"] for r in rows] == ["land-only"]
    compiled, _ = caves.compile_caves_listings(rows, config=cfg)
    assert compiled[0]["listed_local_date"] == "2026-01-01"


@pytest.mark.parametrize("state,county", [("TN", "Hart"), ("KY", "Barren")])
def test_misrouted_county_fails(monkeypatch, state, county):
    monkeypatch.setattr(caves, "fetch_town_listings",
                        lambda *a, **k: [_row("wrong", county=county, state=state)])
    with pytest.raises(RuntimeError, match="different area"):
        caves.fetch_caves_listings(_config())


def test_city_inventory_cannot_hide_complete_loss_of_county_coverage(monkeypatch):
    monkeypatch.setattr(caves.time, "sleep", lambda _: None)
    monkeypatch.setattr(caves, "fetch_town_listings",
                        lambda _, area, **kw: [] if "County" in area else [_row("city")])
    with pytest.raises(RuntimeError, match="regional county"):
        caves.fetch_caves_listings(_config(hubs=["Munfordville, KY"]))


def test_checkpoint_reuses_only_filtered_positive_query(monkeypatch, tmp_path):
    monkeypatch.setenv("SCANNER_REGIONAL_CACHE", str(tmp_path))
    monkeypatch.setattr(caves.time, "sleep", lambda _: None)
    calls = []

    def scrape(**kwargs):
        calls.append(kwargs["listing_type"])
        if kwargs["listing_type"] == "for_sale":
            return [_row("good"), _row("other", text="Unrelated extras should disappear.")]
        return [_row("other-sale")]

    monkeypatch.setattr(fetch, "scrape_property", scrape)
    with fetch.discovery_session(1):
        first = caves.fetch_caves_listings(_config())
    with fetch.discovery_session(1):
        second = caves.fetch_caves_listings(_config())
        assert len([e for e in fetch.fetch_report()["queries"] if "resumed_from" in e]) == 1
    assert first == second
    assert calls == ["for_sale", "sold", "pending", "sold", "pending"]
    files = list(tmp_path.glob("*.json"))
    assert len(files) == 1 and "Unrelated extras" not in files[0].read_text()


@pytest.mark.parametrize("text", [
    "Minutes from the natural caves and hiking trails.",
    "Close to limestone caves on the neighboring property.",
    "This farm has natural caves nearby.",
    "Build your own Cave City retreat near the interstate.",
])
def test_tourist_caves_do_not_count(text):
    assert caves.detect_cave_bunker_evidence(_row("noise", text=text))[0] is None


@pytest.mark.parametrize("text", [
    "Discover your own private cave.",
    "A cave located on this tract accompanies a spring.",
    "Near the natural caves. The farm also has its own cave.",
])
def test_explicit_on_site_evidence(text):
    assert caves.detect_cave_bunker_evidence(_row("yes", text=text))[0] == "Cave"
