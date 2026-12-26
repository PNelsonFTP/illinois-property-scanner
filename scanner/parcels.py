"""Read-only county parcel checks for reverified Illinois land listings.

A geometry match identifies the advertised PIN. It does not establish that
the full tax parcel is for sale. Geometry stays in memory for this run only.
"""

from __future__ import annotations

import logging
import math
import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import httpx

from scanner.geo import LAKE_HOLIDAY_CENTER, haversine_miles, nearest_configured_town

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Layer:
    url: str
    field: str
    current: str = ""
    dashed: bool = False
    version: str = ""


# Fixed public ArcGIS services. Never follow a URL or use a field from an MLS row.
LAYERS = {
    "kendall": Layer(
        "https://maps.co.kendall.il.us/server/rest/services/Hosted/fabric_hosted/FeatureServer/1",
        "pin_dashless", "(retired_doc IS NULL OR retired_doc = '')"),
    "lasalle": Layer(
        "https://gis.lasallecounty.org/arcgis/rest/services/TaxParcels/MapServer/0",
        "PIN", dashed=True),
    "dekalb": Layer(
        "https://services7.arcgis.com/hEXJrPwm89CLXBYe/ArcGIS/rest/services/DeKalbIL_Parcels_View/FeatureServer/0",
        "Parcel_Number"),
    "lee": Layer(
        "https://gis.leecountyil.gov/leecogis/rest/services/Parcel_Polygons/MapServer/0",
        "dbo_gis_data_parcel_number"),
    "grundy": Layer(
        "https://maps.grundyco.org/arcgis/rest/services/CountyWebsiteMaps/"
        "CountyParcelsBaseLayer_ParcelFabric_SPIE/MapServer/0",
        "GrundyParcels.dbo.GISParcelsLegalDescriptionIncluded.PIN",
        "(Grundy_Fabric.SDEDATA.ParcelFabric_Parcels.Historical IS NULL OR "
        "Grundy_Fabric.SDEDATA.ParcelFabric_Parcels.Historical = 0)"),
    "kane": Layer(
        "https://gistech.countyofkane.org/arcgis/rest/services/KanePINList/MapServer/0",
        "PIN", version="2025 layer"),
    "will": Layer(
        "https://gis.willcountyillinois.com/hosting/rest/services/Hosted/Map/FeatureServer/5",
        "pin", version="Feb 2026 layer"),
    "mchenry": Layer(
        "https://services1.arcgis.com/6iYC5AXXYapRVNzl/ArcGIS/rest/services/McHenry_County_TaxParcels/FeatureServer/0",
        "ParcelNumber", dashed=True),
    "bureau": Layer(
        "https://services7.arcgis.com/LiP3SciiR8VBXvcO/arcgis/rest/services/BureauParcels_polygons/FeatureServer/29",
        "PIN", "YearRetired IS NULL"),
}


def _county(name: str) -> str:
    return re.sub(r"\s+", "", (name or "").lower()).removesuffix("county")


def _pin(county: str, token: str) -> str | None:
    # Never convert to integer. Leading zeros are part of the identifier.
    token = token.strip()
    if "-" in token:
        pattern = {"lee": r"[0-9]{2}-[0-9]{2}-[0-9]{2}-[0-9]{3}-[0-9]{3}(?:-00)?",
                   "will": r"[0-9]{2}-[0-9]{2}-[0-9]{2}-[0-9]{3}-[0-9]{3}-[0-9]{4}"}
        if not re.fullmatch(pattern.get(county, r"[0-9]{2}-[0-9]{2}-[0-9]{3}-[0-9]{3}"), token):
            return None
    value = token.replace("-", "")
    if county == "lee" and len(value) == 14 and value.endswith("00"):
        value = value[:-2]
    size = {"lee": 12, "will": 16}.get(county, 10)
    if re.fullmatch(r"[0-9]+", value) and len(value) == size and value.strip("0"):
        return value
    return None


_NUMBERS = "zero one two three four five six seven eight nine ten".split()
_COUNT = re.compile(r"\b([0-9]{1,2}|" + "|".join(_NUMBERS[2:]) + r")\s*(?:tax\s+|separate\s+)?(?:parcels|pins)\b", re.I)


def extract_parcels(county: str, details: list[str], advertised: str = "") -> dict:
    """Read only dedicated MLS fields. Do not extract digits from marketing copy."""
    primary, additional = [], []
    expects_more = incomplete = False
    for detail in details:
        key, _, value = detail.partition(":")
        key = key.strip().lower()
        if key == "additional parcels":
            expects_more |= value.strip().lower() in {"yes", "true"}
        if key not in {"parcel number", "additional parcels description"}:
            continue
        dest = primary if key == "parcel number" else additional
        for part in re.split(r"[,;\s]+", value.strip()):
            if not part:
                continue
            pin = _pin(_county(county), part)
            if pin:
                dest.append(pin)
            else:
                incomplete = True
    pins = list(dict.fromkeys(primary + additional))
    # Copy can identify a missing parcel, but it must never supply a PIN.
    for count in _COUNT.findall(advertised.lower()):
        if (int(count) if count.isdigit() else _NUMBERS.index(count)) > len(pins):
            incomplete = True
    return {"parcel_pins": pins,
            "parcel_list_incomplete": bool(incomplete or not primary or (expects_more and len(pins) < 2))}


def _intervals(rings: list, y: float) -> list[tuple[float, float]]:
    """Interior intervals on a latitude. Even-odd intersections handle holes."""
    crossings = sorted(
        x1 + (y - y1) * (x2 - x1) / (y2 - y1)
        for ring in rings for (x1, y1), (x2, y2) in zip(ring, ring[1:])
        if (y1 > y) != (y2 > y)
    )
    return list(zip(crossings[::2], crossings[1::2], strict=True))


def _representative_point(rings: list) -> tuple[float, float] | None:
    """Midpoint of a wide interior chord. A centroid can lie in a hole."""
    ys = [y for ring in rings for _, y in ring]
    lo, hi = min(ys), max(ys)
    best, width = None, 0.0
    for fraction in (0.5, 0.25, 0.75, 0.125, 0.875):
        y = lo + fraction * (hi - lo)
        for left, right in _intervals(rings, y):
            if right - left > width:
                best, width = (y, (left + right) / 2), right - left
    return best


def _area_acres(rings: list) -> float:
    """Approximate mapped acres from WGS84 rings using local ellipsoid scales.

    ArcGIS polygon exterior and hole rings wind in opposite directions.
    Translate the origin before applying the shoelace formula for stability.
    """
    if not rings or any(len(r) < 4 or r[0] != r[-1] for r in rings):
        raise ValueError("Unclosed parcel polygon")
    if any(not (-92 < x < -87 and 40 < y < 43) for ring in rings for x, y in ring):
        raise ValueError("Unexpected Illinois parcel coordinates")
    x, y = rings[0][0]
    twice = math.fsum((x1-x)*(y2-y) - (x2-x)*(y1-y)
                      for ring in rings for (x1, y1), (x2, y2) in zip(ring, ring[1:]))
    phi = math.radians(y)
    e2 = 0.00669437999014
    scale = (6378137 * math.pi / 180) ** 2 * (1 - e2) * math.cos(phi) / (1 - e2 * math.sin(phi)**2)**2
    acres = abs(twice) * scale / (2 * 4046.8564224)
    if not 0 < acres < 100_000:
        raise ValueError("Implausible parcel area")
    return acres


def _query(county: str, pins: list[str], *, strict: bool = False) -> dict[str, tuple[float, list]]:
    """Fetch just PIN and geometry. Reject truncated and ambiguous results."""
    layer = LAYERS[county]
    if not pins or len(pins) > 50 or any(_pin(county, p) != p for p in pins):
        raise ValueError("Invalid parcel batch")
    keys = [f"{p[:2]}-{p[2:4]}-{p[4:7]}-{p[7:]}" if layer.dashed else p for p in pins]
    where = f"{layer.field} IN (" + ",".join(f"'{p}'" for p in keys) + ")"
    if layer.current:
        where += " AND " + layer.current
    url = layer.url + "/query"
    params = {
        "f": "json", "where": where, "outFields": layer.field,
        "returnGeometry": "true", "outSR": 4326, "geometryPrecision": 7,
    }
    try:
        response = httpx.get(url, params=params, timeout=7.0)
    except httpx.TimeoutException as exc:
        # Repeat only the timed-out batch. Allow more time for large polygons.
        log.warning("Retrying parcel lookup for %s after %s", county, type(exc).__name__)
        response = httpx.get(url, params=params, timeout=httpx.Timeout(7.0, read=15.0))
    response.raise_for_status()
    data = response.json()
    if (data.get("error") or data.get("exceededTransferLimit")
            or data.get("spatialReference", {}).get("wkid") != 4326
            or data.get("geometryType") != "esriGeometryPolygon"):
        raise ValueError("Incomplete or invalid county response")
    matches = {}
    duplicates = set()
    for feature in data["features"]:
        pin = _pin(county, str(feature["attributes"][layer.field]))
        if pin not in pins:
            if strict:
                raise ValueError("Unexpected PIN in county response")
            continue
        if pin in matches:
            duplicates.add(pin)
            continue
        rings = feature["geometry"]["rings"]
        matches[pin] = (_area_acres(rings), rings)
    if strict and duplicates:
        raise ValueError("Ambiguous PIN in county response")
    return {k: v for k, v in matches.items() if k not in duplicates}


def confirm_alternate_county(original: str, alternate: str, details: list[str], lat, lon) -> bool:
    """Confirm a conflict only when the alternate county alone maps the PIN to the listing point."""
    counties = [_county(original), _county(alternate)]
    if (counties[0] == counties[1] or not all(c in LAYERS for c in counties)
            or lat is None or lon is None or not (40 < lat < 43 and -92 < lon < -87)):
        return False
    primary = [line.partition(":")[2] for line in details
               if line.partition(":")[0].strip().lower() == "parcel number"]
    if len(primary) != 1:
        return False
    pin = _pin(counties[0], primary[0])
    if not pin or pin != _pin(counties[1], primary[0]):
        return False

    def contains(county):
        parcel = _query(county, [pin], strict=True).get(pin)
        return parcel is not None and any(left <= lon <= right for left, right in _intervals(parcel[1], lat))

    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            original_match, alternate_match = workers.map(contains, counties)
        return alternate_match and not original_match
    except (httpx.HTTPError, ValueError, TypeError, AttributeError, KeyError, IndexError, OverflowError) as exc:
        log.warning("County conflict check unavailable (%s)", type(exc).__name__)
        return False


def _lookup(job: tuple[str, list[str]]) -> tuple[str, dict | None]:
    county, pins = job
    try:
        found = {}
        for i in range(0, len(pins), 50):
            found.update(_query(county, pins[i:i+50]))
        return county, found
    except (httpx.HTTPError, ValueError, TypeError, AttributeError, KeyError, IndexError, OverflowError) as exc:
        log.warning("Optional parcel lookup unavailable for %s (%s)", county, type(exc).__name__)
        return county, None


def _check(row: dict, county: str, found: dict | None, config: dict) -> str:
    pins, evidence = row["parcel_pins"], row["land_evidence"]
    if not pins:
        evidence.append("MLS parcel identifier missing or unrecognized")
        row["needs_review"] = True
        return "no_pin"
    if county not in LAYERS:
        evidence.append("No county map configured")
        return "unsupported"
    layer = LAYERS[county]
    row["parcel_source_url"] = layer.url
    if found is None:
        evidence.append("County map unavailable")
        return "unavailable"
    matched = [found[p] for p in pins if p in found]
    row["parcel_matches"] = len(matched)
    suffix = f" ({layer.version})" if layer.version else ""
    evidence.append(f"County map{suffix} matched {len(matched)}/{len(pins)} PINs")
    if len(matched) != len(pins) or row.get("parcel_list_incomplete"):
        row["needs_review"] = True
        if row.get("parcel_list_incomplete"):
            evidence.append("MLS parcel list may be incomplete")
        return "partial" if matched else "unmatched"

    acres = sum(a for a, _ in matched)
    row["parcel_acres"] = round(acres, 2)
    discrepancy = abs(acres - row["acres"]) > max(2, 0.1 * row["acres"])
    if discrepancy:
        row["needs_review"] = True
        evidence.append("Check advertised tract against full parcel area")

    if row["coords_source"] == "listing":
        inside = any(left <= row["lon"] <= right for _, rings in matched
                     for left, right in _intervals(rings, row["lat"]))
        row["parcel_contains_listing_point"] = inside
        if not inside:
            evidence.append("MLS point outside mapped parcel boundaries")
            row["needs_review"] = True
    elif (row["coords_source"] == "city_center" and not discrepancy and not layer.version
          and not row.get("county_conflict")):
        # Marker only, never an address or survey. Do not move a marker onto
        # a distant tract or promote a city estimate across the search boundary.
        radius = float((config.get("large_land") or {}).get("radius_miles", 40))
        largest = max(matched, key=lambda pair: pair[0])[1]
        point = _representative_point(largest)
        safe = point and all(
            haversine_miles(*LAKE_HOLIDAY_CENTER, lat, lon) <= radius
            and haversine_miles(row["lat"], row["lon"], lat, lon) <= 20
            for _, rings in matched for ring in rings for lon, lat in ring
        )
        if safe:
            miles = round(haversine_miles(*LAKE_HOLIDAY_CENTER, *point), 1)
            row.update(lat=round(point[0], 7), lon=round(point[1], 7),
                       miles_from_lake_holiday=miles, coords_source="parcel")
            row["nearest_scanner_town"] = nearest_configured_town(row, config)
            evidence[:] = [s for s in evidence if s != "coords: city_center"
                           and not s.endswith(" mi from Lake Holiday")]
            evidence.extend([f"{miles:.1f} mi from Lake Holiday", "Map point inside largest listed parcel"])
            row["needs_review"] = bool(row.get("possible_cross_listing") or row.get("shared_parcel")
                                        or row["acres_source"] in {"text_description", "mls_dimensions_feet"})
        else:
            evidence.append("Check parcel extent against search area")
    return "matched"


def enrich_land_parcels(records: list[dict], config: dict) -> dict[str, int]:
    """Annotate verified rows without changing MLS prices, acreage or eligibility."""
    if not (config.get("large_land") or {}).get("check_parcels", True):
        return {}
    by_county = defaultdict(set)
    counts = Counter()
    for row in records:
        county = _county(row.get("county"))
        for pin in row.get("parcel_pins", []):
            counts[county, pin] += 1
            if county in LAYERS:
                by_county[county].add(pin)
    jobs = [(county, sorted(pins)) for county, pins in by_county.items()]
    with ThreadPoolExecutor(max_workers=3) as workers:
        results = dict(workers.map(_lookup, jobs))
    stats = Counter()
    for row in records:
        county = _county(row.get("county"))
        row.setdefault("parcel_pins", [])
        if any(counts[county, pin] > 1 for pin in row["parcel_pins"]):
            row["shared_parcel"] = row["needs_review"] = True
            row["land_evidence"].append("Another active listing shares an MLS PIN in this county")
            stats["parcel_shared"] += 1
        status = _check(row, county, results.get(county), config)
        row["parcel_check"] = status
        stats[f"parcel_{status}"] += 1
        if row["coords_source"] == "parcel":
            stats["parcel_located"] += 1
    return dict(stats)
