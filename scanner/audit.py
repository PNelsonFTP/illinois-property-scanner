"""Rejection audit log and scan-to-scan change detection."""

from __future__ import annotations

import json
import logging
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scanner.config import PROJECT_ROOT
from scanner.dedup import normalize_addr
from scanner.listing_age import changed_listing

log = logging.getLogger(__name__)

AUDIT_DIR = PROJECT_ROOT / "data" / "audit"
HISTORY_DIR = PROJECT_ROOT / "data" / "history"


def _ensure_dirs() -> None:
    AUDIT_DIR.mkdir(parents=True, exist_ok=True)
    HISTORY_DIR.mkdir(parents=True, exist_ok=True)


def write_rejection_audit(
    rejections: list[dict[str, Any]],
    *,
    label: str = "compile",
) -> Path:
    """Persist every rejected listing with reason for debugging coverage."""
    _ensure_dirs()
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    path = AUDIT_DIR / f"rejections-{label}-{ts}.json"
    payload = {
        "written_at": datetime.now(timezone.utc).isoformat(),
        "label": label,
        "count": len(rejections),
        "rejections": rejections,
    }
    with open(path, "w") as f:
        json.dump(payload, f, indent=2, default=str)
    # Also write a rolling "latest" pointer
    latest = AUDIT_DIR / f"rejections-{label}-latest.json"
    with open(latest, "w") as f:
        json.dump(payload, f, indent=2, default=str)
    log.info("Wrote rejection audit: %s (%d entries)", path, len(rejections))
    return path


def _prop_key(p: dict[str, Any]) -> str:
    """Prefer property_id; else normalized address (same as dedup)."""
    pid = p.get("property_id")
    if pid:
        return f"pid:{pid}"
    return normalize_addr(p.get("address", ""), p.get("city", ""), p.get("zip", ""))


def load_previous_compiled(path: Path | None = None) -> list[dict[str, Any]]:
    compiled = path or (PROJECT_ROOT / "v2_compiled.json")
    if not compiled.exists():
        return []
    try:
        with open(compiled) as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, OSError):
        return []


def _known_price(value: Any) -> bool:
    return type(value) in (int, float) and value > 0 and math.isfinite(value)


def detect_changes(
    current: list[dict[str, Any]],
    previous: list[dict[str, Any]],
) -> dict[str, Any]:
    """
    Diff current vs previous scan.
    Categories: newly_active, went_pending_or_removed, sold_or_gone, price_cut, still_active.
    """
    prev_map = {_prop_key(p): p for p in previous if _prop_key(p)}
    curr_map = {_prop_key(p): p for p in current if _prop_key(p)}

    newly_active = []
    still_active = []
    price_cuts = []
    for key, p in curr_map.items():
        if key not in prev_map:
            newly_active.append(_summary(p))
        else:
            still_active.append(_summary(p))
            old_price = prev_map[key].get("list_price")
            new_price = p.get("list_price")
            if (_known_price(old_price) and _known_price(new_price)
                    and new_price < old_price and not changed_listing(prev_map[key], p)):
                price_cuts.append({
                    **_summary(p),
                    "old_price": old_price,
                    "new_price": new_price,
                    "reduced_by": old_price - new_price,
                })

    removed = []
    for key, p in prev_map.items():
        if key not in curr_map:
            removed.append(_summary(p))

    return {
        "compared_at": datetime.now(timezone.utc).isoformat(),
        "previous_count": len(previous),
        "current_count": len(current),
        "newly_active": newly_active,
        "still_active_count": len(still_active),
        "price_cuts": price_cuts,
        "removed_or_inactive": removed,
    }


def _summary(p: dict[str, Any]) -> dict[str, Any]:
    return {
        "address": p.get("address"),
        "city": p.get("city"),
        "nearest_target": p.get("nearest_target"),
        "list_price": p.get("list_price"),
        "status": p.get("status") or p.get("mls_status"),
        "listing_url": p.get("listing_url"),
        "distress_score": p.get("distress_score"),
        "property_id": p.get("property_id"),
    }


def _slim_change_item(p: dict[str, Any]) -> dict[str, Any]:
    return {
        "address": p.get("address"),
        "city": p.get("city"),
        "nearest_target": p.get("nearest_target"),
        "list_price": p.get("list_price"),
        "distress_score": p.get("distress_score"),
        "property_id": p.get("property_id"),
        **{k: p[k] for k in ("old_price", "new_price", "reduced_by") if k in p},
    }


def _load_changes_latest(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        with open(path) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def rent_range_changes(current: list[dict], previous: list[dict]) -> list[dict]:
    """Compare advertised building ranges separately from single-unit price cuts."""
    def unique(rows):
        index = {}
        for row in rows:
            key = str(row.get("property_id") or "").strip()
            if key:
                index[key] = row if key not in index else None
        return index

    def bounds(row):
        if row.get("list_price") is not None:
            return None
        low, high = row.get("list_price_min"), row.get("list_price_max")
        for n in (low, high):
            if n is not None and not _known_price(n):
                return None
        if low is not None and high is not None and low > high:
            return None
        return low, high

    prior = unique(previous)
    result = []
    for key, row in unique(current).items():
        old = prior.get(key)
        if not row or not old:
            continue
        listing = str(row.get("listing_id") or "").strip()
        if not listing or listing != str(old.get("listing_id") or "").strip():
            continue
        before, after = bounds(old), bounds(row)
        # A missing or newly supplied endpoint alone proves no price change.
        if not before or not after or not any(
            a is not None and b is not None and a != b for a, b in zip(before, after)
        ):
            continue
        result.append({
            **{name: row.get(name) for name in ("property_id", "address", "city", "nearest_target")},
            "old_min": before[0], "old_max": before[1], "new_min": after[0], "new_max": after[1],
        })
    return result


def attach_mode_changes(
    mode: str,
    current: list[dict[str, Any]],
    previous: list[dict[str, Any]],
) -> dict[str, Any]:
    """Merge a non-distress mode delta into data/changes_latest.json."""
    data_dir = PROJECT_ROOT / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / "changes_latest.json"
    changes = detect_changes(current, previous)
    existing = _load_changes_latest(path)
    existing[mode] = {
        "newly_active": [
            _slim_change_item(p) for p in (changes.get("newly_active") or [])
        ],
        "removed": [
            _slim_change_item(p) for p in (changes.get("removed_or_inactive") or [])
        ],
        "price_cuts": [
            _slim_change_item(p) for p in (changes.get("price_cuts") or [])
        ],
    }
    if mode == "apartments_rent":
        ranges = rent_range_changes(current, previous)
        changes["rent_range_changes"] = ranges
        existing[mode]["rent_range_changes"] = ranges
        log.info("Advertised rent ranges changed for %d listings", len(ranges))
    existing["generated_at"] = changes.get("compared_at") or existing.get(
        "generated_at"
    ) or datetime.now(timezone.utc).isoformat()
    with open(path, "w") as f:
        json.dump(existing, f, indent=2, default=str)
    log.info(
        "Mode %s changes: +%d new, %d removed, %d price cuts → %s",
        mode,
        len(existing[mode]["newly_active"]),
        len(existing[mode]["removed"]),
        len(existing[mode]["price_cuts"]),
        path,
    )
    return changes


def save_changes_latest_public(changes: dict[str, Any]) -> Path:
    """Write slim change digest to data/changes_latest.json (not under history/)."""
    data_dir = PROJECT_ROOT / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / "changes_latest.json"
    existing = _load_changes_latest(path)
    payload = {
        "generated_at": changes.get("compared_at")
        or datetime.now(timezone.utc).isoformat(),
        "newly_active": [
            _slim_change_item(p) for p in (changes.get("newly_active") or [])
        ],
        "removed": [
            _slim_change_item(p) for p in (changes.get("removed_or_inactive") or [])
        ],
        "price_cuts": [
            _slim_change_item(p) for p in (changes.get("price_cuts") or [])
        ],
    }
    for key, value in existing.items():
        if key not in payload:
            payload[key] = value
    with open(path, "w") as f:
        json.dump(payload, f, indent=2, default=str)
    log.info(
        "Public changes digest: +%d new, %d removed, %d price cuts → %s",
        len(payload["newly_active"]),
        len(payload["removed"]),
        len(payload["price_cuts"]),
        path,
    )
    return path


def save_change_report(changes: dict[str, Any]) -> Path:
    _ensure_dirs()
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    path = HISTORY_DIR / f"changes-{ts}.json"
    with open(path, "w") as f:
        json.dump(changes, f, indent=2, default=str)
    latest = HISTORY_DIR / "changes-latest.json"
    with open(latest, "w") as f:
        json.dump(changes, f, indent=2, default=str)
    save_changes_latest_public(changes)
    log.info(
        "Change report: +%d new, %d removed, %d price cuts → %s",
        len(changes.get("newly_active") or []),
        len(changes.get("removed_or_inactive") or []),
        len(changes.get("price_cuts") or []),
        path,
    )
    return path


def annotate_staleness(
    properties: list[dict[str, Any]],
    *,
    stale_hours: float = 48,
) -> list[dict[str, Any]]:
    """Mark properties whose verified_at / last_seen_active_at is older than stale_hours."""
    now = datetime.now(timezone.utc)
    for p in properties:
        ts = p.get("last_seen_active_at") or p.get("verified_at")
        p["is_stale"] = False
        p["stale_hours"] = None
        if not ts:
            p["is_stale"] = True
            p["stale_hours"] = None
            continue
        try:
            when = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
            age_h = (now - when).total_seconds() / 3600
            p["stale_hours"] = round(age_h, 1)
            p["is_stale"] = age_h > stale_hours
        except (ValueError, TypeError):
            p["is_stale"] = True
    return properties


def archive_compiled_snapshot(properties: list[dict[str, Any]], *, change_file: Path | None = None) -> Path:
    _ensure_dirs()
    ts = (change_file.stem.removeprefix("changes-") if change_file else
          datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S"))
    path = HISTORY_DIR / f"compiled-{ts}.json"
    with open(path, "w") as f:
        json.dump(properties, f, indent=2, default=str)
    return path
