"""Separate local calendar age, MLS days on market and listing transitions."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

CHICAGO = ZoneInfo("America/Chicago")


def local_day(value) -> date | None:
    """MLS date-only fields are civil dates. Convert zoned timestamps first."""
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return dt.astimezone(CHICAGO).date() if dt.tzinfo else dt.date()


def listing_metrics(record, *, today=None):
    day = local_day(record.get("list_date"))
    today = today or datetime.now(CHICAGO).date()
    actual = record.get("listing_date_source") in ("list_date", "mls_listing_date")
    return {
        "dom_basis": "mls_current" if record.get("dom") is not None else None,
        "cumulative_dom": record.get("cumulative_dom"),
        "listed_local_date": day.isoformat() if actual and day else None,
        "elapsed_listing_days": (today - day).days if actual and day and day <= today else None,
    }


def changed_listing(prior, current):
    return bool(prior.get("listing_id") and current.get("listing_id")
                and str(prior["listing_id"]) != str(current["listing_id"]))


def relist_evidence(prior, current):
    """A new ID alone can be a concurrent listing, a correction or syndication."""
    if not changed_listing(prior, current) or not prior.get("property_id"):
        return {}
    if str(prior["property_id"]) != str(current.get("property_id")):
        return {}
    observed = local_day(prior.get("verified_at"))
    listed = local_day(current.get("listed_local_date"))
    if (not observed or not listed or listed <= observed
            or current.get("elapsed_listing_days") is None):
        return {"listing_transition": "id_change_unconfirmed"}
    return {"listing_transition": "later_listing",
            "prior_last_seen": observed.isoformat(),
            "days_after_prior_observation": (listed - observed).days}
