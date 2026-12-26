"""A pool county conflict requires independent agreement of point and primary PIN."""

import httpx
import pytest

from scanner import parcels
from scanner.config import load_config
from scanner.pool_listings import compile_pool_listings
from tests.test_parcels import PIN, box


def listing(mls="Kane", source="Kendall", pin=PIN):
    return {
        "property_id": "example", "list_price": 300000, "address": "Test",
        "city": "Oswego", "state": "IL", "zip": "60543", "lat": 41.68, "lon": -88.35,
        "status": "for_sale", "description": {"type": "single_family"}, "tags": ["swimming_pool"],
        "location": {"county": {"name": source}},
        "details": [{"text": ["County: " + mls, "Parcel Number: " + pin]}],
    }


@pytest.mark.parametrize("original,alternate,correct", [
    ("absent", "inside", True), ("outside", "inside", True), ("inside", "inside", False),
    ("absent", "outside", False), ("absent", "absent", False), ("absent", "error", False),
    ("error", "inside", False), ("duplicate", "inside", False), ("absent", "duplicate", False),
])
def test_both_counties_must_respond(monkeypatch, original, alternate, correct):
    calls = []

    def get(url, *, params, timeout):
        county = "kane" if url.startswith(parcels.LAYERS["kane"].url) else "kendall"
        layer = parcels.LAYERS[county]
        assert url == layer.url + "/query"
        assert params["outFields"] == layer.field and PIN in params["where"]
        calls.append(county)
        result = original if county == "kane" else alternate
        if result == "error":
            raise httpx.ConnectError("unavailable")
        feature = {"attributes": {layer.field: PIN},
                   "geometry": {"rings": [box(lat=41.68 if result != "outside" else 42, lon=-88.35)]}}
        data = {"geometryType": "esriGeometryPolygon", "spatialReference": {"wkid": 4326},
                "features": [] if result == "absent" else [feature] * (2 if result == "duplicate" else 1)}
        return httpx.Response(200, json=data, request=httpx.Request("GET", url))

    monkeypatch.setattr(parcels.httpx, "get", get)
    rows, stats = compile_pool_listings([listing()], config=load_config(), check_counties=True)
    row, = rows
    assert row["county"] == ("Kendall" if correct else "Kane")
    assert row["county_check"] == ("point_and_pin" if correct else "conflict")
    assert bool(row.get("needs_review")) == (not correct)
    assert PIN not in str(row)
    assert stats["county_corrected" if correct else "county_conflict"] == 1
    if original not in {"error", "duplicate"}:
        assert sorted(calls) == ["kane", "kendall"]


def test_no_queries_without_clear_county_conflict_and_pin(monkeypatch):
    monkeypatch.setattr(parcels.httpx, "get", lambda *a, **kw: pytest.fail("Unexpected county query"))
    config = load_config()
    rows, _ = compile_pool_listings([listing()], config=config)
    assert rows[0]["needs_review"]
    rows, _ = compile_pool_listings([listing(mls="Kendall County")], config=config, check_counties=True)
    assert "county_check" not in rows[0]
    for raw in [listing(pin="bad"), listing(source="Unsupported"), dict(listing(), lat=None),
                listing(pin=PIN + ", 0202034005"), listing(pin="0000000000")]:
        rows, _ = compile_pool_listings([raw], config=config, check_counties=True)
        assert rows[0]["needs_review"] and rows[0]["county_check"] == "conflict"
    rows, _ = compile_pool_listings([dict(listing(), tags=[])], config=config, check_counties=True)
    assert not rows
