"""Coming-soon listings — quarantined stream, not merged into active for-sale modes.

HomeHarvest has no ``coming_soon`` listing_type. Realtor.com hides these from
a plain ``for_sale`` search, so we fetch with ``is_coming_soon: true`` and keep
rows whose flags / status / coming_soon_date indicate coming soon.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scanner.listing_age import listing_metrics
from scanner.config import PROJECT_ROOT
from scanner.dedup import deduplicate
from scanner.fetch import fetch_town_listings, _merge_unique
from scanner.geo import classify_town, enabled_towns, within_town_radius
from scanner.links import attach_alt_links
from scanner.normalize import normalize_realtor_record
from scanner.status import INACTIVE_MLS_STATUSES, normalize_status

log = logging.getLogger(__name__)

COMING_SOON_PATH = PROJECT_ROOT / "data" / "coming_soon.json"

_SOLD_OR_PENDING = (INACTIVE_MLS_STATUSES - {"coming soon"}) | {
    "leased", "rented", "for_rent", "for rent",
}


def is_coming_soon(record: dict[str, Any]) -> bool:
    """True when MLS/status/flags indicate coming soon (not yet active for-sale).

    Mirrors the coming-soon signals used by ``scanner.status.is_verified_active``.
    """
    flags = record.get("flags") or {}
    if flags.get("is_coming_soon"):
        return True
    if record.get("coming_soon_date"):
        return True
    for field in (record.get("mls_status"), record.get("status")):
        normalized = normalize_status(field)
        if not normalized:
            continue
        if normalized.replace("_", " ").replace("-", " ").startswith("coming soon"):
            return True
    return False


def _is_sold_or_pending(record: dict[str, Any], config: dict | None = None) -> bool:
    flags = record.get("flags") or {}
    if any(flags.get(key) for key in ("is_pending", "is_contingent", "is_sold", "is_off_market")):
        return True
    if record.get("_listing_type_query") in {"sold", "pending", "for_rent"}:
        return True
    inactive = set(_SOLD_OR_PENDING)
    if config:
        inactive.update(normalize_status(s) for s in config.get("inactive_statuses", []))
    inactive.discard("coming soon")
    for field in (record.get("mls_status"), record.get("status")):
        normalized = normalize_status(field)
        if normalized and normalized in inactive:
            return True
    return False


def fetch_coming_soon(
    config: dict,
    *,
    include_optional: bool | None = None,
    towns_filter: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Fetch candidate inventory and keep coming-soon rows only.

    HomeHarvest listing types: for_sale, for_rent, sold, pending, off_market,
    new_community, other, ready_to_build — no dedicated coming_soon type.
    Realtor.com hides coming-soon from a plain for_sale search, so the primary
    pass injects ``is_coming_soon: true``.
    """
    scan_cfg = config.get("scan", {})
    default_radius = scan_cfg.get("radius_miles", 3)
    rural_radius = scan_cfg.get("rural_radius_miles", 6)

    towns = enabled_towns(config, include_optional=include_optional)
    if towns_filter:
        wanted = {t.lower() for t in towns_filter}
        towns = {k: v for k, v in towns.items() if k.lower() in wanted}

    all_records: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _keep(batch: list[dict[str, Any]]) -> list[dict[str, Any]]:
        kept = [r for r in batch if is_coming_soon(r)]
        for record in kept:
            record["_coming_soon_fetch"] = True
        return kept

    jobs = {}
    for town_name, town_cfg in towns.items():
        radius = town_cfg.get("radius_miles") or (
            rural_radius if town_name in (config.get("optional_towns") or {}) else default_radius
        )
        for location in [town_cfg["search_location"], *town_cfg.get("zips", [])]:
            jobs.setdefault((str(location), radius), town_name)

    def fetch(job):
        location, radius = job
        return _keep(fetch_town_listings(
            jobs[job], location, radius=radius, exclude_pending=False,
            listing_type="for_sale", pass_name="coming-soon", coming_soon=True,
        ))

    workers = min(3, max(1, int(scan_cfg.get("workers", 3))))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for batch in pool.map(fetch, jobs):
            _merge_unique(all_records, seen, batch)

    log.info("Coming-soon raw fetch: %d unique", len(all_records))
    return all_records


def compile_coming_soon(
    raw_records: list[dict[str, Any]],
    *,
    config: dict,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Compile active coming-soon listings in configured towns (geo only)."""
    stats: Counter = Counter()
    accepted: list[dict[str, Any]] = []
    now = datetime.now(timezone.utc).isoformat()

    for raw in raw_records:
        if raw.get("_negative_check"):
            continue

        rec = normalize_realtor_record(raw)
        stats["normalized"] += 1

        # Prefer flags/status from normalized record; fall back to raw.
        if not is_coming_soon(rec) and not is_coming_soon(raw):
            stats["rejected_not_coming_soon"] += 1
            continue

        if _is_sold_or_pending(rec, config) or _is_sold_or_pending(raw, config):
            stats["rejected_sold_or_pending"] += 1
            continue

        town, county = classify_town(rec, config)
        if town is None:
            stats["rejected_out_of_zone"] += 1
            continue

        if not within_town_radius(rec, town, config):
            stats["rejected_outside_radius"] += 1
            continue

        if not (rec.get("address") or "").strip():
            stats["rejected_missing_address"] += 1
            continue

        if county and not rec.get("county"):
            rec["county"] = county

        entry = {
            "address": rec.get("address", ""),
            "city": rec.get("city", ""),
            "state": rec.get("state", "IL"),
            "zip": rec.get("zip", ""),
            "county": rec.get("county", ""),
            "nearest_target": town,
            "property_type": rec.get("property_type", "Unknown"),
            "list_price": rec.get("list_price"),
            "original_list_price": rec.get("original_list_price"),
            "price_reductions": rec.get("price_reductions") or 0,
            "total_reduced": rec.get("total_reduced"),
            "price_per_sqft": None,
            "dom": rec.get("dom"),
            **listing_metrics(rec),
            "beds": rec.get("beds"),
            "baths": rec.get("baths"),
            "sqft": rec.get("sqft"),
            "lot_size": rec.get("lot_size", ""),
            "year_built": rec.get("year_built"),
            "list_date": rec.get("list_date"),
            "listing_date_source": rec.get("listing_date_source"),
            "status": rec.get("mls_status") or rec.get("status") or "Coming Soon",
            "mls_status": rec.get("mls_status", ""),
            "listing_source": rec.get("listing_source") or "Realtor.com",
            "listing_url": rec.get("listing_url") or "",
            "photo_url": rec.get("photo_url"),
            "notes": (rec.get("notes") or "")[:500],
            "property_id": rec.get("property_id"),
            "listing_id": rec.get("listing_id"),
            "verified_at": now,
            "verification_source": "realtor.com-coming-soon",
            "verification_note": "coming soon",
            "is_coming_soon": True,
            "coming_soon_date": raw.get("coming_soon_date"),
            "lat": rec.get("lat"),
            "lon": rec.get("lon"),
        }
        attach_alt_links(entry)
        if entry["list_price"] and entry["sqft"] and entry["sqft"] > 0:
            entry["price_per_sqft"] = round(entry["list_price"] / entry["sqft"], 2)

        accepted.append(entry)
        stats["accepted_pre_dedup"] += 1

    deduped = deduplicate(accepted)
    stats["duplicates_merged"] = len(accepted) - len(deduped)

    def sort_key(p: dict[str, Any]) -> tuple:
        return (p.get("list_price") is None, p.get("list_price") or 0, p.get("address") or "")

    deduped.sort(key=sort_key)
    for i, record in enumerate(deduped):
        record["id"] = i + 1

    stats["final_count"] = len(deduped)
    return deduped, dict(stats)


def save_coming_soon(records: list[dict[str, Any]], path: Path | None = None) -> Path:
    out = path or COMING_SOON_PATH
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "count": len(records),
        "records": records,
    }
    with open(out, "w") as handle:
        json.dump(payload, handle, indent=2, default=str)
    log.info("Saved %d coming-soon listings to %s", len(records), out)
    return out


def load_coming_soon(path: Path | None = None) -> list[dict[str, Any]]:
    source = path or COMING_SOON_PATH
    if not source.exists():
        return []
    with open(source) as handle:
        payload = json.load(handle)
    if isinstance(payload, list):
        return payload
    return payload.get("records", [])


def print_coming_soon_summary(
    records: list[dict[str, Any]],
    stats: dict[str, int],
) -> None:
    print(f"\n{'=' * 60}")
    print("COMING SOON — quarantined (not merged into active modes)")
    print(f"{'=' * 60}")
    for key, value in sorted(stats.items()):
        print(f"  {key}: {value}")
    by_town = Counter(p["nearest_target"] for p in records)
    print(f"\nBy Town ({len(records)} total):")
    for town, count in by_town.most_common():
        print(f"  {town}: {count}")
    print("\nSample:")
    for p in records[:10]:
        price = f"${p['list_price']:,.0f}" if p.get("list_price") else "TBD"
        print(f"  {p['address']}, {p['city']} — {price} — {p['nearest_target']}")
