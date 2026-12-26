"""New-to-market listings — all active for-sale in scope, last N days.

No distress filtering. Only geographic distance/town classification applies.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

from scanner.listing_age import CHICAGO, listing_metrics
from scanner.config import PROJECT_ROOT
from scanner.dedup import deduplicate
from scanner.fetch import fetch_all_towns
from scanner.geo import classify_town, within_town_radius
from scanner.links import attach_alt_links
from scanner.normalize import normalize_realtor_record
from scanner.status import is_verified_active
from scanner.verify import build_negative_index, check_against_negatives

log = logging.getLogger(__name__)

NEW_LISTINGS_PATH = PROJECT_ROOT / "data" / "new_listings_7d.json"


def _parse_list_date(value: Any) -> datetime | None:
    if not value:
        return None
    s = str(value).strip()
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def fetch_new_listings(
    config: dict,
    *,
    days: int = 7,
    include_optional: bool | None = None,
    towns_filter: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Fetch current for_sale inventory per town; compile applies the N-day window.

    Do **not** pass ``past_days`` to Realtor — that API filter drops listings
    with a null ``list_date`` (common on MRED). City + ZIP (+ county) matches
    the distress discovery set; ``compile_new_listings`` keeps rows whose
    list / status-change date or DOM falls in the window.
    """
    # Use the same city, ZIP, county and negative checks as a full run.
    # Scope changes locally so a later distressed scan still runs every pass.
    scan_cfg = {
        "include_county_searches": False,
        **(config.get("scan") or {}),
        "include_foreclosure_search": False,
        "include_distress_passes": False,
    }
    return fetch_all_towns(
        {**config, "scan": scan_cfg}, include_optional=include_optional, towns_filter=towns_filter
    )


def compile_new_listings(
    raw_records: list[dict[str, Any]],
    *,
    config: dict,
    days: int = 7,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """
    Compile new listings using:
    - in enabled town / radius (classify_town)
    - active status and any supplied sold/pending negatives
    - list_date within last `days` (status-change date, then DOM as fallback)

    No distress scoring or distress signal requirements.
    """
    stats: Counter = Counter()
    if days < 1:
        raise ValueError("New listing window must be positive")
    as_of = datetime.now(timezone.utc)
    local_today = as_of.astimezone(CHICAGO).date()
    cutoff = as_of - timedelta(days=days)
    accepted: list[dict[str, Any]] = []
    now = as_of.isoformat()
    negatives = build_negative_index(raw_records)

    for raw in raw_records:
        if raw.get("_negative_check"):
            continue
        rec = normalize_realtor_record(raw)
        stats["normalized"] += 1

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

        active, reason = is_verified_active(rec, config)
        if not active:
            stats["rejected_inactive"] += 1
            continue

        if negatives and not check_against_negatives(rec, negatives)[0]:
            stats["rejected_negative_inventory"] += 1
            continue

        # A new-* fetch is a full-inventory query. Its label is never proof
        # of recency. Prefer actual list date even when DOM looks newer.
        list_date = rec.get("list_date")
        source = rec.get("listing_date_source")
        dt = _parse_list_date(list_date)
        if dt is None:
            list_date = raw.get("last_status_change_date")
            dt = _parse_list_date(list_date)
            source = "last_status_change_date"
        dom = rec.get("dom")
        if dt is not None:
            if dt > as_of:
                stats["rejected_future_date"] += 1
                continue
            age_days = (as_of - dt).days
            in_window = dt >= cutoff
        elif dom is not None and dom >= 0:
            source = "dom"
            list_date = None
            age_days = dom
            in_window = dom <= days
        else:
            stats["rejected_unknown_date"] += 1
            continue

        if not in_window:
            stats["rejected_older_than_window"] += 1
            continue

        if county and not rec.get("county"):
            rec["county"] = county

        # Keep the rolling time cutoff above. Actual list ages use Chicago
        # calendar days, including civil MLS dates without a time of day.
        metrics = listing_metrics(rec, today=local_today)
        if metrics["elapsed_listing_days"] is not None:
            age_days = metrics["elapsed_listing_days"]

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
            **metrics,
            "beds": rec.get("beds"),
            "baths": rec.get("baths"),
            "sqft": rec.get("sqft"),
            "lot_size": rec.get("lot_size", ""),
            "year_built": rec.get("year_built"),
            "list_date": list_date,
            "listing_date_source": source,
            "is_new_construction": bool((raw.get("flags") or {}).get("is_new_construction")),
            "days_since_listed": age_days,
            "status": rec.get("mls_status") or rec.get("status") or "Active",
            "mls_status": rec.get("mls_status", ""),
            "listing_source": rec.get("listing_source") or "Realtor.com",
            "listing_url": rec.get("listing_url") or "",
            "photo_url": rec.get("photo_url"),
            "notes": (rec.get("notes") or "")[:500],
            "property_id": rec.get("property_id"),
            "listing_id": rec.get("listing_id"),
            "verified_at": now,
            "verification_source": "realtor.com-new-listings",
            "verification_note": reason,
            "is_new_listing": True,
            "new_listing_window_days": days,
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

    # Sort newest first
    def sort_key(p):
        dt = _parse_list_date(p.get("list_date"))
        ts = (dt or (as_of - timedelta(days=p["days_since_listed"]))).timestamp()
        return (-ts, p.get("list_price") or 0)

    deduped.sort(key=sort_key)
    for i, p in enumerate(deduped):
        p["id"] = i + 1

    stats["final_count"] = len(deduped)
    return deduped, dict(stats)


def save_new_listings(
    records: list[dict[str, Any]], path: Path | None = None, *, days: int | None = None
) -> Path:
    out = path or NEW_LISTINGS_PATH
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "window_days": days if days is not None else (
            records[0].get("new_listing_window_days", 7) if records else 7
        ),
        "count": len(records),
        "records": records,
    }
    with open(out, "w") as f:
        json.dump(payload, f, indent=2, default=str)
    log.info("Saved %d new listings to %s", len(records), out)
    return out


def load_new_listings(path: Path | None = None) -> list[dict[str, Any]]:
    p = path or NEW_LISTINGS_PATH
    if not p.exists():
        return []
    with open(p) as f:
        data = json.load(f)
    if isinstance(data, list):
        return data
    return data.get("records", [])


def print_new_listings_summary(records: list[dict[str, Any]], stats: dict[str, int], days: int = 7) -> None:
    print(f"\n{'=' * 60}")
    print(f"NEW LISTINGS (last {days} days) — all properties, geo only")
    print(f"{'=' * 60}")
    for key, val in sorted(stats.items()):
        print(f"  {key}: {val}")
    by_town = Counter(p["nearest_target"] for p in records)
    print(f"\nBy Town ({len(records)} total):")
    for town, count in by_town.most_common():
        print(f"  {town}: {count}")
    print(f"\nNewest 10:")
    for p in records[:10]:
        price = f"${p['list_price']:,.0f}" if p.get("list_price") else "TBD"
        ld = (p.get("list_date") or "")[:10]
        print(f"  {p['address']}, {p['city']} — {price} — listed {ld} — {p['nearest_target']}")
