"""Reconcile each full refresh's logical searches with its configured footprint."""

from scanner.apartments_rent import _DEFAULT_AREAS, _rent_cfg
from scanner.caves import _caves_cfg, _regional_plan
from scanner.geo import enabled_towns
from scanner.large_land import _land_cfg
from scanner.wheaton_listings import _wheaton_cfg


def _local_searches(config, checks):
    scan = config["scan"]
    coming = {}
    for town, area in enabled_towns(config, include_optional=True).items():
        city = area["search_location"]
        zips = [str(z) for z in area.get("zips") or []]
        yield town, city, "for_sale", "for_sale"
        if scan.get("include_foreclosure_search", True):
            yield town, city, "foreclosure", "for_sale"
            if scan.get("include_zip_searches", True):
                for code in area.get("foreclosure_zips") or []:
                    yield town, str(code), f"foreclosure-zip-{code}", "for_sale"
        if scan.get("include_distress_passes", True):
            for spec in config.get("distress_passes") or []:
                name = spec.get("name", "distress")
                if not spec.get("property_type") or name in {"foreclosure", "price_reduced"}:
                    continue
                if name not in {"land", "mobile"} or scan.get("include_" + name, True):
                    yield town, city, name, "for_sale"
        sale_zips = zips if scan.get("include_zip_searches", True) else []
        for code in sale_zips:
            yield town, code, f"zip-{code}", "for_sale"
        for location in dict.fromkeys([city, *sale_zips]):
            for status in checks:
                yield town, location, f"{status}-check", status

        # Coming soon shares identical city/ZIP and radius requests across towns.
        rural = town in (config.get("optional_towns") or {})
        radius = area.get("radius_miles") or (
            scan.get("rural_radius_miles", 6) if rural else scan.get("radius_miles", 3))
        for location in [city, *zips]:
            coming.setdefault((location, radius), town)
    for (location, _), town in coming.items():
        yield town, location, "coming-soon", "for_sale"
    for county in config.get("counties") or []:
        yield "_county", county, f"county-{county}", "for_sale"

    metro = _wheaton_cfg(config)
    city = metro["search_location"]
    for location in [city, *(str(z) for z in metro.get("zips") or [])]:
        suffix = "" if location == city else f"-zip-{location}"
        yield "Wheaton", location, "wheaton" + (suffix or "-all-for-sale"), "for_sale"
        for status in checks:
            yield "Wheaton", location, f"wheaton-{status}{suffix}", status

    for area in _rent_cfg(config)["areas"] or _DEFAULT_AREAS:
        name = area.get("name") or "rent"
        if area.get("search_location"):
            yield name, str(area["search_location"]), f"rent-{name}", "for_rent"
        for city in area.get("search_locations") or []:
            yield name, str(city), f"rent-{name}", "for_rent"
        for code in area.get("zips") or []:
            yield name, str(code), f"rent-zip-{code}", "for_rent"


def _land_searches(config, checks, legacy_land):
    land = _land_cfg(config)
    counties = list(dict.fromkeys(land["counties"]))
    hubs = list(dict.fromkeys(land["hubs"]))
    for kind, places in (("county", counties), ("hub", hubs)):
        for place in places:
            yield f"_land_{kind}", place, f"large-land-{kind}-{place}", "for_sale"
    for place in dict.fromkeys(counties + (hubs[:4] if legacy_land else hubs)):
        for status in checks:
            yield "_land_neg", place, f"large-land-{status}-{place}", status


def _count(value):
    if type(value) is not int or value < 0:
        raise RuntimeError("Missing or invalid search row count")
    return value


def _regional_searches(config, checks, regional, observed, legacy):
    cfg = _caves_cfg(config)
    plan = _regional_plan(cfg, bool(checks))
    areas = regional["areas"]
    indexed = {(a["kind"], a["location"]): a for a in areas}
    if len(indexed) != len(areas) or set(indexed) != set(plan):
        raise RuntimeError("Missing, duplicate or unexpected regional search area")
    county_queries = 0
    for kind, place in plan:
        area = indexed[kind, place]
        base = f"caves-{kind}-{place}"
        key = (f"_caves_{kind}", place, base, "for_sale")
        rows = _count(area.get("all_type_rows"))
        if observed.get(key) != rows:
            raise RuntimeError(f"Missing or inconsistent search: {base}")
        yield key
        paginated_only = kind == "county" and cfg.get("county_land_pass_paginated_only")
        land = cfg.get("include_land_pass", True) and (not paginated_only or rows >= 200)
        if land:
            key = (f"_caves_{kind}", place, base + "-land", "for_sale")
            if observed.get(key) != _count(area.get("land_rows")):
                raise RuntimeError(f"Missing or inconsistent search: {base}-land")
            yield key
        elif area["land_rows"] is not None:
            raise RuntimeError(f"Unexpected regional land pass: {place}")

        positives = 1 + int(land)
        added = _count(area.get("additional_candidates"))
        if legacy and "candidate_rows" not in area:
            # Older reports counted only new IDs. Overlapping candidates still
            # required both negatives and were reflected in the area call total.
            candidates = added or area["queries"] > positives
        else:
            candidates = _count(area.get("candidate_rows"))
            if not added <= candidates <= rows + (area["land_rows"] or 0):
                raise RuntimeError(f"Inconsistent regional candidate counts: {place}")
        required = positives + (len(checks) if candidates else 0)
        if area["queries"] != required:
            raise RuntimeError(f"Inconsistent regional search count: {place}")
        if kind == "county":
            county_queries += required
        if candidates:
            for status in checks:
                yield "_caves_neg", place, f"caves-{status}-{place}", status
    if regional["county_queries"] != county_queries:
        raise RuntimeError("Inconsistent regional county search count")


def validate_searches(config, report, regional, *, legacy_land=False):
    """Verify a full (optional towns and counties enabled) run. Return logical calls.

    Count completed zero-row searches and shared-cache hits. Historical four-hub
    land checks are supported only for explicit retrospective audits.
    """
    observed = {}
    for event in report["queries"]:
        key = (event["town"], event["location"], event["pass"], event["type"])
        if key in observed or event["error"]:
            raise RuntimeError(f"Duplicate or failed search: {key}")
        observed[key] = _count(event.get("count"))
    checks = ("sold", "pending") if config["scan"].get("include_sold_pending_checks", True) else ()
    expected = set(_local_searches(config, checks))
    expected.update(_land_searches(config, checks, legacy_land))
    expected.update(_regional_searches(config, checks, regional, observed, legacy_land))
    if expected != observed.keys():
        missing = sorted(expected - observed.keys())
        extra = sorted(observed.keys() - expected)
        raise RuntimeError(f"Search coverage mismatch: missing {missing[:5]}, unexpected {extra[:5]}")
    if report["health"]["calls"] != len(observed) or report["health"]["failed"]:
        raise RuntimeError("Inconsistent search health totals")
    return len(observed)
