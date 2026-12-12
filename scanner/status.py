"""Live status verification for property listings."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

ACTIVE_MLS_STATUSES = {
    "active",
    "active and available",
    "active - for sale",
    "for_sale",
    "for sale",
    "new",
    "back on market",
    "price change",
    "price changed",
}

ACTIVE_RENTAL_STATUSES = {
    "active",
    "active and available",
    "for_rent",
    "for rent",
    "rental",
    "available",
    "new",
    "back on market",
    "price change",
    "price changed",
}

INACTIVE_RENTAL_STATUSES = {
    "leased",
    "rented",
    "for_sale",
    "for sale",
}

INACTIVE_MLS_STATUSES = {
    "sold",
    "closed",
    "pending",
    "contingent",
    "active contingent",
    "active under contract",
    "under contract",
    "off market",
    "off-market",
    "off_market",
    "expired",
    "withdrawn",
    "cancelled",
    "canceled",
    "coming soon",
    "hold",
    "backup",
    "kick out",
    "kick-out",
    "kick_out",
    "take backup",
    "take_backup",
}


def normalize_status(value: str | None) -> str:
    if not value:
        return ""
    return re.sub(r"\s+", " ", str(value).lower().strip())


def _inactive_set(config: dict | None = None) -> set[str]:
    inactive = set(INACTIVE_MLS_STATUSES)
    if config:
        inactive.update(normalize_status(s) for s in config.get("inactive_statuses", []))
    return inactive


def _status_time(value: Any) -> datetime:
    stamp = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def source_listing_status(record: dict[str, Any]) -> str:
    """MLS details can say Active Under Contract while mls_status says Active."""
    for block in record.get("details") or []:
        for line in block.get("text") or []:
            if line.lower().startswith("source listing status:"):
                return normalize_status(line.partition(":")[2])
    return ""


def _check_status(
    record: dict[str, Any], config: dict | None, *, rental: bool
) -> tuple[bool, str]:
    """Require positive evidence. A successful search is not a listing status."""
    flags = record.get("flags") or {}
    if flags.get("is_pending"):
        return False, "pending flag set"
    if flags.get("is_contingent"):
        return False, "contingent flag set"
    if flags.get("is_coming_soon") or record.get("coming_soon_date"):
        return False, "coming soon flag or date set"
    if flags.get("is_sold") or flags.get("is_off_market"):
        return False, "sold/off-market flag set"
    if record.get("_negative_check"):
        return False, "negative inventory"
    query = normalize_status(record.get("_listing_type_query"))
    if query in ({"sold", "pending", "for_sale"} if rental else {"sold", "pending", "for_rent"}):
        return False, f"incompatible listing type: {query}"

    active = ACTIVE_RENTAL_STATUSES if rental else ACTIVE_MLS_STATUSES
    inactive = _inactive_set(config)
    if rental:
        inactive.update(INACTIVE_RENTAL_STATUSES)
    status = normalize_status(record.get("status"))
    mls_status = normalize_status(record.get("mls_status"))
    if record.get("pending_date") and "back on market" not in (status, mls_status):
        try:
            pending = _status_time(record["pending_date"])
            changed = _status_time(record.get("last_status_change_date"))
            if changed <= pending:
                return False, "pending date on or after last status change"
        except ValueError:
            return False, "pending date without confirmed later status"
    if not (mls_status or status):
        return False, "missing listing status"
    source = record.get("source_listing_status") or source_listing_status(record)
    if source in inactive or re.search(
        r"\b(?:under contract|pending|contingent|sold|leased|coming soon|backup|off market|kick[- ]out)\b",
        source.replace("_", " "),
    ):
        return False, f"inactive source listing status: {source}"
    # Do not let a generic for_sale override a specific MLS restriction.
    for field in (mls_status, status):
        if field in inactive:
            return False, f"status indicates inactive: {field}"
        if field and field not in active:
            return False, f"unverified listing status: {field}"
    return True, "verified active rental" if rental else "verified active for sale"


def is_verified_active(record: dict[str, Any], config: dict | None = None) -> tuple[bool, str]:
    """Return (is_active, reason) for a for-sale listing."""
    return _check_status(record, config, rental=False)


def is_verified_active_rental(
    record: dict[str, Any], config: dict | None = None
) -> tuple[bool, str]:
    """
    Return (is_active, reason) for a for-rent listing.

    Accepts for_rent / active / rental. Rejects leased, rented, sold, pending,
    off-market, and leftover for-sale rows.
    """
    return _check_status(record, config, rental=True)


def is_active_legacy(record: dict[str, Any], config: dict | None = None) -> tuple[bool, str]:
    """
    Conservative check for legacy hand-curated JSON records.
    Only rejects on explicit current status, not historical note text.
    """
    inactive = _inactive_set(config)

    status = normalize_status(record.get("status"))
    if status and status in inactive:
        return False, f"legacy status: {status}"

    notes = (record.get("notes") or "").lower()
    current_patterns = [
        r"\bstatus:\s*pending\b",
        r"\bnow pending\b",
        r"\bactive under contract\b",
        r"\bcurrently pending\b",
        r"\bcurrently contingent\b",
        r"\bunder contract as of\b",
        r"\btake backup\b",
        r"\bkick[- ]?out\b",
    ]
    for pat in current_patterns:
        if re.search(pat, notes):
            return False, f"legacy notes indicate inactive"

    return True, "legacy record accepted (re-verify recommended)"
