"""Compile, filter, score, and write the final property dataset."""

from __future__ import annotations

import json
import logging
from collections import Counter
from datetime import datetime, timezone
from typing import Any

from scanner.assessor import attach_assessor_links
from scanner.audit import write_rejection_audit
from scanner.listing_age import listing_metrics
from scanner.config import COMPILED_PATH, LEGACY_RAW_GLOB, PROJECT_ROOT, load_config
from scanner.dedup import deduplicate, normalize_addr
from scanner.distress import (
    detect_distress_signals,
    estimate_acres,
    is_land_type,
)
from scanner.geo import classify_town, within_town_radius
from scanner.history import attach_history
from scanner.lh_features import extract_lh_features
from scanner.links import attach_alt_links
from scanner.normalize import normalize_legacy_record, normalize_realtor_record
from scanner.public_records import load_public_records
from scanner.status import is_active_legacy, is_verified_active

log = logging.getLogger(__name__)


def load_legacy_raw() -> list[dict[str, Any]]:
    records = []
    for path in sorted(PROJECT_ROOT.glob(LEGACY_RAW_GLOB)):
        if path.name == "v2_compiled.json":
            continue
        try:
            with open(path) as f:
                data = json.load(f)
            if isinstance(data, list):
                for item in data:
                    item["_src_file"] = path.name
                records.extend(data)
                log.info("Loaded legacy %s: %d records", path.name, len(data))
        except (json.JSONDecodeError, OSError) as e:
            log.warning("Skipping %s: %s", path.name, e)
    return records


def compile_records(
    live_records: list[dict[str, Any]],
    *,
    include_legacy: bool = False,
    include_public_records: bool = False,
    write_audit: bool = True,
    config: dict | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int], list[dict[str, Any]]]:
    """
    Returns (final_properties, stats, rejections_audit).
    Negative-check sold/pending records are excluded from publishing but kept
    available via raw data for the verify pass.
    """
    config = config or load_config()
    stats = Counter()
    rejections: list[dict[str, Any]] = []
    distress_cfg = config.get("distress") or {}
    min_land_acres = float(distress_cfg.get("min_land_acres_for_distress", 20))

    normalized: list[dict[str, Any]] = []
    raw_by_pid: dict[str, dict] = {}
    for raw in live_records:
        if raw.get("_negative_check") or raw.get("_listing_type_query") in ("sold", "pending"):
            stats["negative_check_inventory"] += 1
            continue
        rec = normalize_realtor_record(raw)
        normalized.append(rec)
        pid = str(rec.get("property_id") or "")
        if pid:
            raw_by_pid[pid] = raw
        stats["live_normalized"] += 1

    if include_legacy:
        for raw in load_legacy_raw():
            normalized.append(normalize_legacy_record(raw))
            stats["legacy_normalized"] += 1

    if include_public_records:
        # County notices are leads. They can add evidence to a unique live
        # listing, but cannot establish that a home is currently for sale.
        by_address: dict[str, list[dict]] = {}
        for rec in normalized:
            if rec.get("_raw_source") == "realtor.com" and is_verified_active(rec, config)[0]:
                key = normalize_addr(rec["address"], rec["city"], rec["zip"])
                by_address.setdefault(key, []).append(rec)
        for lead in load_public_records():
            stats["public_records_loaded"] += 1
            key = normalize_addr(lead["address"], lead["city"], lead["zip"])
            matches = by_address.get(key, [])
            if (
                lead["state"].lower() in ("il", "illinois")
                and lead["city"] and len(lead["zip"]) >= 5 and len(matches) == 1
            ):
                matches[0]["distress_types"] = ["public-record"]
                matches[0]["needs_review"] = True
                stats["public_records_matched"] += 1
            else:
                stats["unverified_public_record"] += 1
                rejections.append({
                    "address": lead["address"], "city": lead["city"], "zip": lead["zip"],
                    "reason": "unverified_public_record",
                    "detail": "no unique active MLS match by address, city and ZIP",
                    "source_file": lead.get("_source_file"),
                })

    accepted: list[dict[str, Any]] = []
    verified_at = datetime.now(timezone.utc).isoformat()

    for rec in normalized:
        addr = (rec.get("address") or "").strip()
        if not addr:
            stats["rejected_missing_address"] += 1
            rejections.append({
                "address": "", "city": rec.get("city"),
                "reason": "missing_address", "detail": "empty street address",
            })
            continue

        town, county = classify_town(rec, config)
        if town is None:
            stats["rejected_out_of_zone"] += 1
            rejections.append({
                "address": addr, "city": rec.get("city"),
                "reason": "out_of_zone", "detail": "city not in enabled towns",
            })
            continue

        rec["nearest_target"] = town
        if county and not rec.get("county"):
            rec["county"] = county

        # True radius gate (haversine vs town center) when coords exist
        if not within_town_radius(rec, town, config):
            stats["rejected_outside_radius"] += 1
            rejections.append({
                "address": addr, "city": rec.get("city"),
                "reason": "outside_radius",
                "detail": f"beyond radius for {town}",
            })
            continue

        is_live = rec.get("_raw_source") == "realtor.com"
        if is_live:
            active, reason = is_verified_active(rec, config)
            rec["verification_source"] = "realtor.com-live"
        else:
            active, reason = is_active_legacy(rec, config)
            rec["verification_source"] = "legacy-unverified"

        if not active:
            stats["rejected_inactive"] += 1
            rejections.append({
                "address": addr, "city": rec.get("city"),
                "reason": "inactive", "detail": reason,
                "status": rec.get("mls_status") or rec.get("status"),
            })
            continue

        distress = detect_distress_signals(rec, config)
        if distress.get("excluded_as_flip"):
            stats["rejected_renovated_flip"] += 1
            rejections.append({
                "address": addr, "city": rec.get("city"),
                "reason": "renovated_flip", "detail": "weak signals only on flip/turnkey",
            })
            continue
        if not distress.get("has_signal"):
            stats["rejected_no_distress"] += 1
            rejections.append({
                "address": addr, "city": rec.get("city"),
                "reason": "no_distress", "detail": "no distress signal detected",
            })
            continue

        ptype = rec.get("property_type") or ""
        acres = distress.get("acres")
        if acres is None:
            acres = estimate_acres(rec)

        if is_land_type(ptype):
            if acres is None or acres < min_land_acres:
                stats["rejected_small_vacant_lot"] += 1
                rejections.append({
                    "address": addr, "city": rec.get("city"),
                    "reason": "small_vacant_lot",
                    "detail": f"land/farm below {min_land_acres:g} acres or acreage unknown",
                })
                continue

        if not distress.get("meets_publish_composite"):
            stats["rejected_weak_composite"] += 1
            rejections.append({
                "address": addr, "city": rec.get("city"),
                "reason": "weak_composite",
                "detail": "DOM-only or price-cut-only (or below min publish score)",
                "tags": distress.get("tags"),
            })
            continue

        rec["distress_types"] = distress["tags"]
        rec["dom"] = distress.get("dom") or rec.get("dom")
        rec["acres"] = acres
        if distress.get("original_list_price"):
            rec["original_list_price"] = distress["original_list_price"]

        rec["distress_score"] = distress["score_preview"]
        rec["verified_at"] = verified_at if is_live else rec.get("verified_at")
        rec["last_seen_active_at"] = verified_at if is_live else rec.get("last_seen_active_at")
        rec["status"] = rec.get("mls_status") or rec.get("status") or "Active"
        rec["verification_note"] = reason

        raw = raw_by_pid.get(str(rec.get("property_id") or ""))
        features = extract_lh_features(raw or rec)
        rec.update(features)

        accepted.append(rec)
        stats["accepted_pre_dedup"] += 1

    deduped = deduplicate(accepted)
    stats["duplicates_merged"] = len(accepted) - len(deduped)

    final: list[dict[str, Any]] = []
    for rec in deduped:
        entry = {
            "address": rec.get("address", ""),
            "city": rec.get("city", ""),
            "state": rec.get("state", "IL"),
            "zip": rec.get("zip", ""),
            "county": rec.get("county", ""),
            "nearest_target": rec.get("nearest_target", ""),
            "property_type": rec.get("property_type", "Unknown"),
            "list_price": rec.get("list_price"),
            "original_list_price": rec.get("original_list_price"),
            "price_reductions": rec.get("price_reductions") or rec.get("price_cuts") or 0,
            "total_reduced": rec.get("total_reduced"),
            "price_per_sqft": rec.get("price_per_sqft"),
            "assessed_value": rec.get("assessed_value"),
            "dom": rec.get("dom"),
            **listing_metrics(rec),
            "beds": rec.get("beds"),
            "baths": rec.get("baths"),
            "sqft": rec.get("sqft"),
            "lot_size": rec.get("lot_size", ""),
            "acres": rec.get("acres"),
            "year_built": rec.get("year_built"),
            "distress_types": rec.get("distress_types", []),
            "distress_score": rec.get("distress_score", 1),
            "listing_source": rec.get("listing_source") or rec.get("source", ""),
            "listing_url": rec.get("listing_url") or rec.get("url", ""),
            "photo_url": rec.get("photo_url"),
            "status": rec.get("status", ""),
            "mls_status": rec.get("mls_status", ""),
            "verified_at": rec.get("verified_at"),
            "last_seen_active_at": rec.get("last_seen_active_at"),
            "verification_source": rec.get("verification_source", ""),
            "verification_note": rec.get("verification_note", ""),
            "is_stale": False,
            "needs_review": bool(rec.get("needs_review")),
            "notes": rec.get("notes", ""),
            "all_sources": rec.get("all_sources", []),
            "all_urls": rec.get("all_urls", []),
            "property_id": rec.get("property_id"),
            "listing_id": rec.get("listing_id"),
            "lat": rec.get("lat"),
            "lon": rec.get("lon"),
            "waterfront": rec.get("waterfront"),
            "hoa_fee": rec.get("hoa_fee"),
            "manufactured": rec.get("manufactured"),
            "lot_rent_monthly": rec.get("lot_rent_monthly"),
            "subdivision": rec.get("subdivision"),
            "list_date": rec.get("list_date"),
            "listing_date_source": rec.get("listing_date_source"),
        }
        attach_alt_links(entry)
        attach_assessor_links(entry)
        if entry["list_price"] and entry["sqft"] and entry["sqft"] > 0:
            entry["price_per_sqft"] = round(entry["list_price"] / entry["sqft"], 2)
        if (
            entry.get("original_list_price")
            and entry.get("list_price")
            and entry["original_list_price"] > entry["list_price"]
        ):
            entry["total_reduced"] = entry["original_list_price"] - entry["list_price"]
        final.append(entry)

    attach_history(final)

    final.sort(key=lambda p: (p["distress_score"], p.get("dom") or 0), reverse=True)
    for i, prop in enumerate(final):
        prop["id"] = i + 1

    stats["final_count"] = len(final)
    if write_audit:
        write_rejection_audit(rejections, label="compile")
    return final, dict(stats), rejections


def save_compiled(records: list[dict[str, Any]], path=None):
    out = path or COMPILED_PATH
    with open(out, "w") as f:
        json.dump(records, f, indent=2, default=str)
    log.info("Saved %d properties to %s", len(records), out)
    return out


def print_summary(records: list[dict[str, Any]], stats: dict[str, int]) -> None:
    print(f"\n{'=' * 60}")
    print("COMPILE SUMMARY")
    print(f"{'=' * 60}")
    for key, val in sorted(stats.items()):
        print(f"  {key}: {val}")

    by_town = Counter(p["nearest_target"] for p in records)
    print(f"\nBy Town ({len(records)} total):")
    for town, count in by_town.most_common():
        print(f"  {town}: {count}")

    verified = sum(
        1 for p in records
        if "realtor.com" in (p.get("verification_source") or "")
    )
    print(f"\nLive-verified: {verified}/{len(records)}")
    stale = sum(1 for p in records if p.get("is_stale"))
    if stale:
        print(f"Stale: {stale}")

    print(f"\nTop 15 by score:")
    for p in records[:15]:
        price = f"${p['list_price']:,.0f}" if p.get("list_price") else "TBD"
        dom = f"{p['dom']}d" if p.get("dom") else "?"
        tags = ", ".join(p.get("distress_types", [])[:3])
        print(f"  [{p['distress_score']}] {p['address']}, {p['city']} — {price} — DOM:{dom} — {tags}")
