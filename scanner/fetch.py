"""Fetch live property listings — multi-pass, ZIP/county, distress queries."""

from __future__ import annotations

import gzip
import json
import logging
import re
import threading
import time
from concurrent.futures import Future
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from inspect import unwrap
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

import requests
from homeharvest import scrape_property

from scanner.config import RAW_DIR
from scanner.geo import enabled_towns

_COMING_SOON_FETCH = threading.local()
_RETRYING = ContextVar("realtor_retrying", default=False)
_READ_OPERATIONS = {"Search_suggestions", "GetHomeSearch"}


def inject_coming_soon_or_filter(query: str) -> str:
    """Ask Realtor.com for coming-soon rows (HomeHarvest has no listing_type).

    ``is_coming_soon`` is a top-level HomeSearchCriteria field. ``coming_soon``
    is not a HomeStatus enum value and is not valid inside ``or_filters``.
    """
    if not query or "is_coming_soon: true" in query:
        return query
    if "search_location: $search_location" in query:
        return query.replace(
            "search_location: $search_location",
            "search_location: $search_location\n                                        is_coming_soon: true",
        )
    return query


# Request only fields consumed by the scanner. Exclude contacts, photo galleries,
# broker metadata and unrelated valuations from bulk downloads and raw archives.
_SEARCH_FIELDS = """{
    count total results {
        listing_id property_id href list_date status mls_status pending_date last_sold_date
        last_status_change_date last_update_date list_price list_price_max list_price_min
        tags details { category text parent_category } units { list_price }
        flags { is_contingent is_pending is_new_construction }
        description { type sqft beds baths_full baths_half lot_sqft year_built text }
        hoa { fee } primary_photo(https: true) { href }
        location {
            address { line unit city state_code postal_code coordinate { lon lat } }
            county { name }
        }
    }
}"""


class _TimedRequests:
    """Restrict timeouts to HomeHarvest's Realtor module, without changing global requests."""

    def __init__(self, original):
        self.original = original

    def post(self, *args, **kwargs):
        # Give a slow connection a longer read window on the affected page only.
        kwargs.setdefault("timeout", (8, 45 if _RETRYING.get() else 30))
        started = time.monotonic()
        status = "exception"
        try:
            response = self.original.post(*args, **kwargs)
            status = str(response.status_code)
            # HomeHarvest otherwise decodes e.g. a rate-limit body as search data.
            if not 200 <= response.status_code < 300:
                raise requests.HTTPError(f"Realtor HTTP {status}", response=response)
            return response
        finally:
            with _LOCK:
                _TRANSPORT.append((status, time.monotonic() - started))

    def __getattr__(self, name):
        return getattr(self.original, name)


def _ensure_coming_soon_patch() -> None:
    from homeharvest.core.scrapers.realtor import RealtorScraper
    from homeharvest.core.scrapers.realtor.queries import GENERAL_RESULTS_QUERY

    if getattr(RealtorScraper, "_dps_coming_soon_patched", False):
        return
    from homeharvest.core.scrapers import realtor
    if not isinstance(realtor.requests, _TimedRequests):
        realtor.requests = _TimedRequests(realtor.requests)
    # HomeHarvest 0.8.18 retries all location exceptions three times, including
    # access denials. Own the retry budget here so the two loops cannot multiply.
    RealtorScraper.handle_location = unwrap(RealtorScraper.handle_location)
    original = RealtorScraper._graphql_post

    def patched(self, query: str, variables: dict, operation_name: str):
        if operation_name == "GetHomeSearch" and not self.extra_property_data:
            query = query.replace(GENERAL_RESULTS_QUERY, _SEARCH_FIELDS)
        if getattr(_COMING_SOON_FETCH, "enabled", False) and operation_name == "GetHomeSearch":
            query = inject_coming_soon_or_filter(query)
            query = re.sub(r"\bflags\s*\{", "flags { is_coming_soon ", query)
        # Share one attempt counter across transport and GraphQL errors. Release
        # the HTTP slot before backoff so other page workers can keep moving.
        for attempt in range(5):
            token = _RETRYING.set(attempt > 0)
            try:
                with _HTTP_LIMIT:
                    response = original(self, query, variables, operation_name)
            except (requests.exceptions.SSLError, requests.exceptions.ProxyError):
                raise
            except (requests.Timeout, requests.ConnectionError, requests.exceptions.ChunkedEncodingError) as exc:
                if operation_name not in _READ_OPERATIONS or attempt >= 3:
                    raise
                cause, delay = type(exc).__name__, 2 ** (attempt + 1)
            else:
                errors = (response or {}).get("errors") or []
                if not errors or attempt == 4 or operation_name not in _READ_OPERATIONS:
                    break
                message = str(errors[0].get("message") or "").lower()
                if not any(word in message for word in ("aborted", "timeout", "timed out", "temporarily unavailable")):
                    break
                cause, delay = "transient GraphQL error", 2 ** attempt
            finally:
                _RETRYING.reset(token)
            log.warning("Retry %s of %s for %s in %ss after %s", attempt + 1, operation_name,
                        self.location, delay, cause)
            with _LOCK:
                _FETCH_HEALTH["retries"] += 1
            time.sleep(delay)
        if operation_name == "Search_suggestions" and errors:
            raise RuntimeError("Location lookup failed")
        if operation_name == "GetHomeSearch":
            # HomeHarvest 0.8.18 otherwise turns an invalid query into zero results.
            search = ((response or {}).get("data") or {}).get("homeSearch")
            if not isinstance(search, dict) or not isinstance(search.get("results"), list):
                errors = (response or {}).get("errors") or [{}]
                raise RuntimeError(f"Invalid home search response: {str(errors[0].get('message'))[:200]}")
            if response.get("errors"):
                raise RuntimeError("Partial home search response with GraphQL errors")
            if not variables.get("offset") and search.get("total", 0) > self.limit:
                log.warning("Source result cap: %s has %s rows, limit %s", self.location, search["total"], self.limit)
                with _LOCK:
                    _TRUNCATED.add(self.location)
        return response

    RealtorScraper._graphql_post = patched
    RealtorScraper._dps_coming_soon_patched = True


@contextmanager
def coming_soon_or_filter():
    """Enable the Realtor coming-soon or_filters hook for this thread."""
    _ensure_coming_soon_patch()
    _COMING_SOON_FETCH.enabled = True
    try:
        yield
    finally:
        _COMING_SOON_FETCH.enabled = False

log = logging.getLogger(__name__)

# One CLI run owns the cache. Never share inventory across mornings or with
# the independent reverify fetches. Keep large regional queries out of memory.
_LOCK = threading.Lock()
_FETCH_HEALTH = dict.fromkeys(("calls", "failed", "empty", "ok", "reused", "retries"), 0)
_EVENTS: list[dict] = []
_TRANSPORT: list[tuple[str, float]] = []
_TRUNCATED: set[str] = set()
_CACHE: dict[str, Future] | None = None
_LIMIT = threading.BoundedSemaphore(3)
_HTTP_LIMIT = threading.BoundedSemaphore(6)


def reset_fetch_health() -> None:
    with _LOCK:
        _FETCH_HEALTH.update(dict.fromkeys(_FETCH_HEALTH, 0))
        _EVENTS.clear()
        _TRANSPORT.clear()
        _TRUNCATED.clear()


@contextmanager
def discovery_session(workers: int):
    global _CACHE, _LIMIT, _HTTP_LIMIT
    if _CACHE is not None:
        raise RuntimeError("Discovery already running")
    reset_fetch_health()
    _ensure_coming_soon_patch()
    _LIMIT = threading.BoundedSemaphore(max(1, workers))
    _HTTP_LIMIT = threading.BoundedSemaphore(max(1, 2 * workers))
    _CACHE = {}
    try:
        yield
    finally:
        _CACHE = None


def get_fetch_health() -> dict[str, int]:
    with _LOCK:
        return dict(_FETCH_HEALTH)


def record_resumed(event, timestamp):
    with _LOCK:
        _FETCH_HEALTH["calls"] += 1
        _FETCH_HEALTH["ok"] += 1
        _EVENTS.append({**event, "seconds": 0, "resumed_from": timestamp})


def fetch_report() -> dict:
    from collections import Counter
    with _LOCK:
        times = sorted(t for _, t in _TRANSPORT)
        http = {"requests": len(times), "status": dict(Counter(s for s, _ in _TRANSPORT)),
                "p95_seconds": round(times[int(0.95 * (len(times)-1))], 2) if times else None,
                "max_seconds": round(times[-1], 2) if times else None}
        return {"health": dict(_FETCH_HEALTH), "queries": list(_EVENTS), "realtor_http": http,
                "truncated": sorted(_TRUNCATED)}


def _request(kwargs: dict, *, coming_soon: bool, cacheable: bool) -> list[dict]:
    # A shared future prevents two workers sending the same ZIP search.
    cache = _CACHE if cacheable else None
    if cache is not None:
        key = json.dumps([coming_soon, kwargs], sort_keys=True)
        ticket = Future()
        with _LOCK:
            result = cache.setdefault(key, ticket)
            if result is not ticket:
                _FETCH_HEALTH["reused"] += 1
        if result is not ticket:
            return result.result()
    try:
        with _LIMIT:
            if coming_soon:
                with coming_soon_or_filter():
                    rows = scrape_property(**kwargs)
            else:
                rows = scrape_property(**kwargs)
        if not isinstance(rows, list):
            raise ValueError("Unexpected listing response")
        if cache is not None:
            ticket.set_result(rows)
        return rows
    except BaseException as exc:
        if cache is not None:
            ticket.set_exception(exc)
        raise


def is_fetch_catastrophic(records: list[dict[str, Any]] | None = None) -> bool:
    """True when discovery produced no usable inventory after multiple failures."""
    health = get_fetch_health()
    if health["failed"] < 3:
        return False
    if records is None:
        return health["ok"] == 0
    usable = [r for r in records if not r.get("_negative_check")]
    return len(usable) == 0


def fetch_town_listings(
    town_name: str,
    search_location: str,
    *,
    radius: float | None = 3,
    exclude_pending: bool = True,
    foreclosure: bool = False,
    property_type: str | list[str] | None = None,
    listing_type: str = "for_sale",
    past_days: int | None = None,
    lot_sqft_min: int | None = None,
    pass_name: str = "for_sale",
    coming_soon: bool = False,
) -> list[dict[str, Any]]:
    if _CACHE is None:
        _ensure_coming_soon_patch()
    if coming_soon:
        exclude_pending = False
    kwargs: dict[str, Any] = {
        "location": search_location,
        "listing_type": listing_type,
        "return_type": "raw",
        "exclude_pending": exclude_pending if listing_type == "for_sale" else False,
        # The base search includes MLS details, units and primary photo already.
        "extra_property_data": False,
        # Keep all pages of the thread-local coming-soon hook in this thread.
        "parallel": not coming_soon,
        "limit": 10000,
    }
    if radius:
        kwargs["radius"] = float(radius)
    if foreclosure:
        kwargs["foreclosure"] = True
    if property_type:
        kwargs["property_type"] = [property_type] if isinstance(property_type, str) else property_type
    # HomeHarvest sets an unsupported sort=pending_date with past_days.
    # All *currently* pending/contingent homes are negatives, even on long contracts.
    if past_days is not None and listing_type != "pending":
        kwargs["past_days"] = past_days
    if lot_sqft_min is not None:
        kwargs["lot_sqft_min"] = lot_sqft_min

    log.info(
        "Fetching %s [%s] (type=%s, foreclosure=%s, radius=%s, coming_soon=%s)...",
        search_location, pass_name, listing_type, foreclosure, radius, coming_soon,
    )
    started = time.monotonic()
    error = None
    try:
        results = _request(kwargs, coming_soon=coming_soon,
                           cacheable=not pass_name.startswith(("caves-", "large-land-")))
    except Exception as exc:
        error = str(exc)[:300] or type(exc).__name__
        log.warning("Fetch failed for %s [%s]: %s", search_location, pass_name, error)
        results = []
    outcome = "failed" if error else "ok" if results else "empty"
    with _LOCK:
        _FETCH_HEALTH["calls"] += 1
        _FETCH_HEALTH[outcome] += 1
        _EVENTS.append({"town": town_name, "location": search_location, "pass": pass_name,
                        "type": listing_type, "count": len(results), "error": error,
                        "seconds": round(time.monotonic() - started, 2)})
    # Downstream code annotates rows by pass. Never mutate the cache.
    return [dict(r, _fetch_town=town_name, _fetch_location=search_location,
                 _fetch_foreclosure=foreclosure, _fetch_pass=pass_name,
                 _listing_type_query=listing_type) for r in results]


def _record_key(record: dict[str, Any]) -> str | None:
    pid = record.get("property_id") or record.get("listing_id") or record.get("href")
    stream = record.get("_negative_check") or record.get("_listing_type_query") or "for_sale"
    return f"{stream}:{pid}" if pid else None


def _merge_unique(all_records: list, seen: set[str], batch: list) -> int:
    added = 0
    for record in batch:
        key = _record_key(record)
        if record.get("_fetch_foreclosure") and not record.get("_negative_check"):
            # Positive results from the dedicated foreclosure query add
            # information even when a broader city/ZIP search found them first.
            match = record
            if key and key in seen:
                match = next(r for r in all_records if _record_key(r) == key)
            match["_fetch_foreclosure"] = True
            match["flags"] = {**(match.get("flags") or {}), "is_foreclosure": True}
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        all_records.append(record)
        added += 1
    return added


def fetch_all_towns(
    config: dict,
    *,
    include_optional: bool | None = None,
    towns_filter: list[str] | None = None,
) -> list[dict[str, Any]]:
    """
    Multi-pass discovery:
    1. City searches (core + optional)
    2. ZIP searches
    3. County searches (filtered later by geo)
    4. Distress passes (foreclosure, land, mobile)
    5. Sold/pending negative-check inventories (tagged, not published as active)
    """
    scan_cfg = config.get("scan", {})
    default_radius = scan_cfg.get("radius_miles", 3)
    rural_radius = scan_cfg.get("rural_radius_miles", 6)
    exclude_pending = scan_cfg.get("exclude_pending", True)
    include_foreclosure = scan_cfg.get("include_foreclosure_search", True)
    include_zips = scan_cfg.get("include_zip_searches", True)
    include_counties = scan_cfg.get("include_county_searches", True)
    include_distress = scan_cfg.get("include_distress_passes", True)
    include_sold_pending = scan_cfg.get("include_sold_pending_checks", True)

    if _CACHE is None:
        reset_fetch_health()
        _ensure_coming_soon_patch()
    towns = enabled_towns(config, include_optional=include_optional)
    if towns_filter:
        wanted = {t.lower() for t in towns_filter}
        towns = {k: v for k, v in towns.items() if k.lower() in wanted}

    all_records: list[dict[str, Any]] = []
    seen: set[str] = set()
    verify_cfg = config.get("verification") or {}
    sold_days = verify_cfg.get("sold_lookback_days", 90)
    pending_days = verify_cfg.get("pending_lookback_days", 30)

    for town_name, town_cfg in towns.items():
        location = town_cfg["search_location"]
        radius = town_cfg.get("radius_miles") or (
            rural_radius if town_name in (config.get("optional_towns") or {}) else default_radius
        )

        # Pass 1: standard for_sale
        added = _merge_unique(
            all_records, seen,
            fetch_town_listings(
                town_name, location, radius=radius,
                exclude_pending=exclude_pending, pass_name="for_sale",
            ),
        )
        log.info("  %s for_sale unique added: %d", town_name, added)

        # Area searches ignore radius. Repeating an empty search without it adds no inventory.
        if include_foreclosure:
            fc = fetch_town_listings(
                town_name, location, radius=radius,
                exclude_pending=exclude_pending, foreclosure=True,
                pass_name="foreclosure",
            )
            _merge_unique(all_records, seen, fc)

        # Pass 3: ZIP searches
        if include_zips:
            for zip_code in town_cfg.get("zips") or []:
                _merge_unique(
                    all_records, seen,
                    fetch_town_listings(
                        town_name, str(zip_code), radius=radius,
                        exclude_pending=exclude_pending, pass_name=f"zip-{zip_code}",
                    ),
                )
            if include_foreclosure:
                for code in dict.fromkeys(map(str, town_cfg.get("foreclosure_zips", []))):
                    if code not in map(str, town_cfg.get("zips", [])):
                        raise ValueError(f"Foreclosure ZIP outside configured coverage for {town_name}")
                    _merge_unique(all_records, seen, fetch_town_listings(
                        town_name, code, radius=radius, foreclosure=True,
                        exclude_pending=exclude_pending, pass_name=f"foreclosure-zip-{code}",
                    ))

        # Pass 4: distress property-type passes
        if include_distress:
            for dpass in config.get("distress_passes") or []:
                name = dpass.get("name", "distress")
                if name == "foreclosure":
                    continue  # already done
                if name == "price_reduced":
                    continue  # filtered post-fetch
                ptype = dpass.get("property_type")
                if name in {"land", "mobile"} and not scan_cfg.get(f"include_{name}", True):
                    continue
                if not ptype:
                    continue
                _merge_unique(
                    all_records, seen,
                    fetch_town_listings(
                        town_name, location, radius=radius,
                        exclude_pending=exclude_pending,
                        property_type=ptype, pass_name=name,
                    ),
                )

        # Pass 5: sold + pending inventories for negative checks
        if include_sold_pending:
            check_locations = [location]
            if include_zips:
                check_locations.extend(str(z) for z in town_cfg.get("zips") or [])
            for place in dict.fromkeys(check_locations):
                for kind, days in (("sold", sold_days), ("pending", pending_days)):
                    rows = fetch_town_listings(
                        town_name, place, radius=radius, listing_type=kind, past_days=days,
                        exclude_pending=False, pass_name=f"{kind}-check",
                    )
                    for row in rows:
                        row["_negative_check"] = kind
                    _merge_unique(all_records, seen, rows)

        time.sleep(0.3)  # be polite between towns

    # County-level sweeps (for_sale only; geo filter later)
    if include_counties:
        for county in config.get("counties") or []:
            _merge_unique(
                all_records, seen,
                fetch_town_listings(
                    "_county", county, radius=None,
                    exclude_pending=exclude_pending, pass_name=f"county-{county}",
                ),
            )
            time.sleep(0.3)

    health = get_fetch_health()
    log.info(
        "Fetch health: calls=%d ok=%d empty=%d failed=%d",
        health["calls"], health["ok"], health["empty"], health["failed"],
    )
    log.info("Total unique raw records fetched: %d", len(all_records))
    if is_fetch_catastrophic(all_records):
        log.error(
            "Catastrophic fetch: %d failures and no usable inventory — abort recommended",
            health["failed"],
        )
    return all_records


CAVES_CANDIDATES = "caves-candidates"
_CAVE_SOURCES = {"realtor-hub", "realtor-hub-land", "realtor-county", "realtor-county-land"}
_MAX_CAVE_CANDIDATES = 500
_MAX_CAVE_BYTES = 8 * 1024 * 1024


def _cave_candidates(records: list[dict]) -> list[dict] | None:
    """Keep positive discovery evidence only, before distance and MLS checks."""
    # The regional collector itself imports the fetch client.
    from scanner.caves import detect_cave_bunker_evidence

    result = []
    remaining = _MAX_CAVE_BYTES
    for row in records:
        if (row.get("_negative_check") or row.get("_listing_type_query") != "for_sale"
                or row.get("_caves_source") not in _CAVE_SOURCES
                or not detect_cave_bunker_evidence(row)[0]):
            continue
        remaining -= len(json.dumps(row, separators=(",", ":"), default=str))
        if len(result) >= _MAX_CAVE_CANDIDATES or remaining < 0:
            log.warning("Skipping oversized cave candidate archive, no partial snapshot saved")
            return None
        result.append(row)
    return result


def save_raw(records: list[dict], label: str = "realtor-live") -> Path | None:
    # The unfiltered regional inventory and checks can exceed a gigabyte.
    if label == CAVES_CANDIDATES:
        records = _cave_candidates(records)
        if records is None:
            return None
    elif label.startswith("caves"):
        log.info("Skipping unfiltered regional archive for %s", label)
        return None
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    path = RAW_DIR / f"{label}-{ts}.json.gz"
    payload = {
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "count": len(records),
        "records": records,
    }
    if label == CAVES_CANDIDATES:
        payload["archive_kind"] = label
    # Private from creation, including manual runs outside the morning job.
    tmp = NamedTemporaryFile(dir=RAW_DIR, delete=False)
    try:
        with tmp, gzip.GzipFile(filename="", fileobj=tmp, mode="wb", compresslevel=2) as f:
            f.write(json.dumps(payload, separators=(",", ":"), default=str).encode())
        Path(tmp.name).replace(path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)
    log.info("Saved raw data to %s", path)
    return path
