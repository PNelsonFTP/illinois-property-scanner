"""Offline checks for the optional Illinois GIS lookups."""
import json

import httpx
import pytest

from scanner import parcels
from scanner.geo import LAKE_HOLIDAY_CENTER


PIN = "0102034005"
LAT, LON = LAKE_HOLIDAY_CENTER


def box(d=0.002, lat=LAT, lon=LON):
    return [[lon-d, lat-d], [lon-d, lat+d], [lon+d, lat+d], [lon+d, lat-d], [lon-d, lat-d]]


def record(**extra):
    base = dict(county="Kendall", parcel_pins=[PIN], parcel_list_incomplete=False,
                lat=LAT, lon=LON, coords_source="city_center", acres=36.6,
                acres_source="mls_lot_size_acres", needs_review=True, state="IL",
                land_evidence=["coords: city_center", "8.2 mi from Lake Holiday"])
    return {**base, **extra}


def install_response(monkeypatch, *, keys=(PIN,), field="pin_dashless", rings=None,
                     errors=(), status=200, **extra):
    calls = []

    def get(url, *, params, timeout):
        calls.append((url, params, timeout))
        if len(calls) <= len(errors):
            raise errors[len(calls) - 1]
        data = {"geometryType": "esriGeometryPolygon", "spatialReference": {"wkid": 4326},
                "features": [{"attributes": {field: key, "owner": "never-persist"},
                              "geometry": {"rings": rings if rings is not None else [box()]}}
                             for key in keys], **extra}
        return httpx.Response(status, json=data, request=httpx.Request("GET", url))

    monkeypatch.setattr(parcels.httpx, "get", get)
    return calls


def test_pin_normalization_accepts_only_structured_identifiers():
    fields = ["Directions: parcel number 1111111111", "Additional Parcels: Yes",
              "Additional Parcels Description: 01-02-034-006, 0102034007, 0102034007",
              "Parcel Number: 01-02-034-005 , 0102034006"]
    assert parcels.extract_parcels("La Salle County", fields) == {
        "parcel_pins": [PIN, "0102034006", "0102034007"], "parcel_list_incomplete": False}
    assert parcels.extract_parcels("Lee", ["Parcel Number: 11161630000600"])["parcel_pins"] == ["111616300006"]
    assert parcels.extract_parcels("Will", ["Parcel Number: 15-08-28-300-003-0000"])["parcel_pins"] == ["1508283000030000"]
    assert not parcels.extract_parcels(
        "Kendall", ["Parcel Number: 555-555-1234 0000000000 bad"], "PIN 1234567890"
    )["parcel_pins"]


@pytest.mark.parametrize("text", ["7PARCELS Example Rd", "Two tax parcels being offered"])
def test_advertised_count_can_reduce_confidence_only(text):
    info = parcels.extract_parcels("Kendall", ["Parcel Number: " + PIN], text)
    assert info["parcel_list_incomplete"]
    assert info["parcel_pins"] == [PIN]


def test_interior_point_and_area_account_for_holes():
    rings = [box(), box(0.001)[::-1]]
    assert parcels._area_acres(rings) == pytest.approx(27.45, abs=0.2)
    y, x = parcels._representative_point(rings)
    assert abs(y - LAT) >= 0.001 or abs(x - LON) >= 0.001
    assert any(left < x < right for left, right in parcels._intervals(rings, y))


def test_query_current_pin_only_and_no_raw_county_data_persisted(monkeypatch):
    calls = install_response(monkeypatch)
    row = record()
    stats = parcels.enrich_land_parcels([row], {})
    assert stats == {"parcel_matched": 1, "parcel_located": 1}
    (url, params, timeout), = calls
    assert url == parcels.LAYERS["kendall"].url + "/query"
    assert params["outFields"] == "pin_dashless" and "retired_doc IS NULL" in params["where"]
    assert params["outSR"] == 4326 and timeout < 10
    assert "never-persist" not in json.dumps(row) and "rings" not in row
    assert row["parcel_acres"] == pytest.approx(36.6, abs=0.3)
    assert row["coords_source"] == "parcel" and not row["needs_review"]
    assert row["miles_from_lake_holiday"] == 0.0
    assert not any("city_center" in item or "8.2 mi" in item for item in row["land_evidence"])


def test_county_batches_use_dashed_filters_and_flag_shared_pin(monkeypatch):
    calls = install_response(monkeypatch, field="PIN", keys=("01-02-034-005",))
    rows = [record(county="La Salle"), record(county="LaSalle County")]
    stats = parcels.enrich_land_parcels(rows, {})
    assert stats["parcel_shared"] == 2 and stats["parcel_matched"] == 2
    assert len(calls) == 1 and calls[0][1]["where"] == "PIN IN ('01-02-034-005')"
    assert all(row["shared_parcel"] and row["needs_review"] for row in rows)


@pytest.mark.parametrize("extra", [
    {"exceededTransferLimit": True}, {"error": {"message": "retry later"}},
    {"spatialReference": {"wkid": 3857}}, {"rings": [[[-90, 41]]]}, {"features": None},
])
def test_county_error_preserves_listing_and_marks_unavailable(monkeypatch, extra):
    calls = install_response(monkeypatch, **extra)
    row = record()
    assert parcels.enrich_land_parcels([row], {}) == {"parcel_unavailable": 1}
    assert len(calls) == 1
    assert row["coords_source"] == "city_center" and row["needs_review"]
    assert "parcel_acres" not in row


def test_timeout_retries_same_grundy_query_with_more_read_time(monkeypatch):
    calls = install_response(monkeypatch, field=parcels.LAYERS["grundy"].field,
                             errors=(httpx.ReadTimeout("slow map"),))
    row = record(county="Grundy")
    assert parcels.enrich_land_parcels([row], {}) == {"parcel_matched": 1, "parcel_located": 1}
    first, retry = calls
    assert first[:2] == retry[:2]
    assert first[2] == 7.0 and retry[2] == httpx.Timeout(7.0, read=15.0)
    assert row["parcel_matches"] == 1


def test_second_timeout_stays_unavailable(monkeypatch):
    calls = install_response(monkeypatch, errors=(httpx.ConnectTimeout("slow"), httpx.ReadTimeout("slow")))
    row = record()
    assert parcels.enrich_land_parcels([row], {}) == {"parcel_unavailable": 1}
    assert len(calls) == 2
    assert row["coords_source"] == "city_center" and "parcel_acres" not in row


@pytest.mark.parametrize("status", [403, 429, 503])
def test_county_http_errors_are_not_retried(monkeypatch, status):
    calls = install_response(monkeypatch, status=status)
    assert parcels.enrich_land_parcels([record()], {}) == {"parcel_unavailable": 1}
    assert len(calls) == 1


@pytest.mark.parametrize("change", [{"parcel_pins": [PIN, "0102034006"]},
                                     {"parcel_list_incomplete": True}])
def test_incomplete_parcel_lists_never_total_or_relocate(monkeypatch, change):
    install_response(monkeypatch)
    row = record(**change)
    parcels.enrich_land_parcels([row], {})
    assert row["parcel_check"] == "partial" and row["needs_review"]
    assert row["coords_source"] == "city_center" and "parcel_acres" not in row


def test_duplicate_geometry_ambiguous(monkeypatch):
    install_response(monkeypatch, keys=(PIN, PIN))
    row = record()
    parcels.enrich_land_parcels([row], {})
    assert row["parcel_check"] == "unmatched" and row["parcel_matches"] == 0
    assert row["coords_source"] == "city_center"


def test_ensure_mls_point_and_area_never_overwritten(monkeypatch):
    install_response(monkeypatch)
    row = record(coords_source="listing", lon=LON + 0.02, needs_review=False, acres=60)
    parcels.enrich_land_parcels([row], {})
    assert row["needs_review"] and not row["parcel_contains_listing_point"]
    assert row["lon"] == LON + 0.02 and row["acres"] == 60
    assert row["coords_source"] == "listing"


def test_discrepancies_and_radius_prevent_location_promotion(monkeypatch):
    install_response(monkeypatch)
    for row, cfg in [(record(acres=100), {}), (record(), {"large_land": {"radius_miles": 0.1}})]:
        parcels.enrich_land_parcels([row], cfg)
        assert row["coords_source"] == "city_center" and row["needs_review"]


def test_unsupported_missing_or_invalid_input_makes_no_requests(monkeypatch):
    calls = install_response(monkeypatch)
    rows = [record(county="Unknown"), record(parcel_pins=[]), record(parcel_pins=["invalid"])]
    stats = parcels.enrich_land_parcels(rows, {})
    assert stats == {"parcel_unsupported": 1, "parcel_no_pin": 1, "parcel_unavailable": 1}
    assert parcels.enrich_land_parcels([record()], {"large_land": {"check_parcels": False}}) == {}
    assert not calls
