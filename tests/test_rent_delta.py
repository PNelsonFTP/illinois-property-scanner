"""Advertised building rent ranges and individual unit cuts are separate signals."""

import json
import re
import shutil
import subprocess

import pytest

import build_dashboard as dashboard
from scanner import audit
from tests.test_render_takeover import DOM_STUB


BUILDING = {
    "property_id": "a", "listing_id": "x", "address": "Building A",
    "city": "Wheaton", "nearest_target": "Wheaton", "list_price": None,
    "list_price_min": 1845, "list_price_max": 2650,
}
UNIT = dict(BUILDING, property_id="b", listing_id="y", address="Unit B",
            list_price=1500, list_price_min=None, list_price_max=None)


def test_public_rental_digest(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "PROJECT_ROOT", tmp_path)
    path = tmp_path / "data" / "changes_latest.json"
    current = [dict(BUILDING, list_price_min=1830, secret="private"), dict(UNIT, list_price=1400)]
    delta = audit.attach_mode_changes("apartments_rent", current, [BUILDING, UNIT])
    mode = json.loads(path.read_text())["apartments_rent"]
    assert mode["rent_range_changes"] == delta["rent_range_changes"] == [{
        "property_id": "a", "address": "Building A", "city": "Wheaton", "nearest_target": "Wheaton",
        "old_min": 1845, "old_max": 2650, "new_min": 1830, "new_max": 2650,
    }]
    cut, = mode["price_cuts"]
    assert (cut["property_id"], cut["old_price"], cut["new_price"], cut["reduced_by"]) == (
        "b", 1500, 1400, 100,
    )
    audit.attach_mode_changes("new_listings", current, [BUILDING, UNIT])
    assert "rent_range_changes" not in json.loads(path.read_text())["new_listings"]
    assert json.loads(path.read_text())["apartments_rent"] == mode
    audit.attach_mode_changes("apartments_rent", current, current)
    assert json.loads(path.read_text())["apartments_rent"]["rent_range_changes"] == []


@pytest.mark.parametrize("overrides", [
    {"listing_id": None}, {"listing_id": " "}, {"listing_id": "relist"}, {"property_id": ""},
    {"list_price": 1900}, {"list_price_min": None}, {"list_price_min": 0}, {"list_price_min": -1},
    {"list_price_min": True}, {"list_price_min": float("nan")}, {"list_price_min": "unknown"},
    {"list_price_max": float("inf")}, {"list_price_max": 1600},
])
def test_skip_uncertain_comparisons(overrides):
    row = {**BUILDING, "list_price_min": 1830, **overrides}
    assert not audit.rent_range_changes([row], [BUILDING])
    assert not audit.rent_range_changes([BUILDING], [row])


@pytest.mark.parametrize("price", [None, 0, -1, True, float("nan"), float("inf"), "unknown"])
def test_ignore_unknown_unit_prices(price):
    unknown = dict(UNIT, list_price=price)
    assert not audit.detect_changes([unknown], [UNIT])["price_cuts"]
    assert not audit.detect_changes([UNIT], [unknown])["price_cuts"]


def test_only_compare_known_endpoints_on_unique_listings():
    updated = dict(BUILDING, list_price_min=None, list_price_max=2700)
    delta, = audit.rent_range_changes([updated], [BUILDING])
    assert (delta["old_max"], delta["new_max"], delta["new_min"]) == (2650, 2700, None)
    assert not audit.rent_range_changes([updated, updated], [BUILDING])
    assert not audit.rent_range_changes([updated], [BUILDING, BUILDING])
    for key in ["property_id", "listing_id"]:
        assert not audit.rent_range_changes([{**updated, key: None}], [{**BUILDING, key: None}])


@pytest.mark.skipif(shutil.which("node") is None, reason="Node required for offline JavaScript checks")
def test_rental_range_chip(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "PROJECT_ROOT", tmp_path)
    rows = [dict(BUILDING, list_price_min=1830), UNIT]
    missing = dict(BUILDING, property_id="c", listing_id="z")
    audit.attach_mode_changes("apartments_rent", rows + [dict(missing, list_price_min=1900)],
                              [BUILDING, UNIT, missing])
    monkeypatch.setattr(dashboard, "CHANGES_LATEST", tmp_path / "data" / "changes_latest.json")
    for name in ["COMPILED", "NEW_LISTINGS", "LARGE_LAND", "POOL_LISTINGS", "CAVES_LISTINGS",
                 "WHEATON_LISTINGS", "COMING_SOON", "APARTMENTS_RENT"]:
        path = tmp_path / f"{name}.json"
        monkeypatch.setattr(dashboard, name, path)
        path.write_text(json.dumps(rows if name == "COMPILED" else {"records": rows}))
    outfile = tmp_path / "dashboard.html"
    monkeypatch.setattr(dashboard, "OUT", outfile)
    dashboard.main()
    script, = re.findall(r"<script>(.*?)</script>", outfile.read_text(), re.DOTALL)
    checks = """
    setMode('rent');
    assert.equal($('chgStrip').style.display,'block');
    assert.ok($('chgStrip').innerHTML.includes('Rent ranges changed (1)'));
    assert.ok($('chgStrip').innerHTML.includes('Price cuts (0)'));
    assert.ok($('grd').innerHTML.includes('Previous advertised range $1,845–$2,650/mo'));
    applyChangeFilter('ranges');
    assert.equal(_lastFiltered.length,1);
    assert.equal(_lastFiltered[0].property_id,'a');
    assert.ok(location.hash.includes('change=ranges'));
    location.hash='#mode=rent&change=ranges';applyHash();
    assert.equal(_lastFiltered.length,1);
    setDensity('list');
    assert.ok($('grd').innerHTML.includes('Previous advertised range $1,845–$2,650/mo'));
    setMode('pool',true,'ranges');assert.equal(changeFilter,null);
    assert.ok(!$('grd').innerHTML.includes('Previous advertised range'));
    clearFilters();setMode('rent');assert.equal(_lastFiltered.length,2);
    """
    subprocess.run(["node"], input=DOM_STUB + script + checks, text=True, check=True, timeout=10)
