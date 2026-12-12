"""Deep verification: re-fetch, sold/pending negatives, dead links, consensus."""

from __future__ import annotations

import ipaddress
import logging
import re
import socket
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from scanner.dedup import normalize_addr
from scanner.listing_age import CHICAGO, local_day, changed_listing
from scanner.normalize import _address_parts, _number
from scanner.status import is_verified_active, normalize_status, source_listing_status

log = logging.getLogger(__name__)

DEAD_PAGE_MARKERS = (
    "no longer available",
    "this listing is no longer",
    "listing has been removed",
    "this home is off market",
    "this home is off-market",
    "this home has been sold",
    "property not found",
    "page not found",
    "listing is pending",
    "this listing is under contract",
)

# Listing probes may only hit these hosts (and realtor.com subdomains).
_ALLOWED_HOST_EXACT = frozenset({
    "realtor.com",
    "www.realtor.com",
    "zillow.com",
    "www.zillow.com",
    "redfin.com",
    "www.redfin.com",
    "www.google.com",
})
_ALLOWED_HOST_SUFFIXES = (".realtor.com", ".zillow.com", ".redfin.com")
_BLOCKED_HOSTNAMES = frozenset({
    "localhost",
    "metadata.google.internal",
    "metadata",
})


def _addr_key(address: str, city: str = "", zip_code: str = "") -> str:
    if not str(address or "").strip() or not (city or zip_code):
        return ""
    return normalize_addr(address, city, str(zip_code or ""))


def _record_address(record: dict[str, Any]) -> str:
    loc = _address_parts(record)
    # Rural land frequently lists only a road. A sale anywhere along
    # that road cannot disqualify every other parcel with the same ZIP.
    if not any(ch.isdigit() for ch in loc["line"]):
        return ""
    return _addr_key(loc["line"], loc["city"], loc["zip"])


class _NegativeIndex(dict[str, str]):
    """Keep the simple status lookup plus sold-listing evidence for relists."""

    def __init__(self) -> None:
        super().__init__()
        self.sales: dict[str, list[tuple[str, str]]] = defaultdict(list)


def build_negative_index(raw_records: list[dict[str, Any]]) -> dict[str, str]:
    """Index each negative by property and unit-aware address. Pending wins."""
    index = _NegativeIndex()
    for r in raw_records:
        neg = r.get("_negative_check") or r.get("_listing_type_query")
        if neg not in ("sold", "pending"):
            continue
        for key in (str(r.get("property_id") or ""), _record_address(r)):
            if not key:
                continue
            if neg == "pending":
                index[key] = neg
            else:
                index.setdefault(key, neg)
                index.sales[key].append((
                    str(r.get("listing_id") or ""), str(r.get("last_sold_date") or "")
                ))
    return index


def _relisted(record: dict[str, Any], sales: list[tuple[str, str]]) -> bool:
    """Only a different, explicitly dated listing after every sale qualifies."""
    listing_id = str(record.get("listing_id") or "")
    if not listing_id or record.get("listing_date_source") in ("last_status_change_date", "dom"):
        return False
    listed = local_day(record.get("list_date"))
    if not sales or not listed or listed > datetime.now(CHICAGO).date():
        return False
    for prior, sold in sales:
        if not prior or prior == listing_id:
            return False
        try:
            # Midnight UTC can represent a civil sale date. Never move the
            # sale one day earlier and mistake a same-day listing for a relist.
            if listed <= date.fromisoformat(sold[:10]):
                return False
        except ValueError:
            return False
    return True


def check_against_negatives(
    record: dict[str, Any],
    negative_index: dict[str, str],
) -> tuple[bool, str]:
    if not negative_index:
        return True, "not in sold/pending inventory"
    for key in (str(record.get("property_id") or ""), _record_address(record)):
        neg = negative_index.get(key)
        if not neg:
            continue
        if (neg == "sold" and isinstance(negative_index, _NegativeIndex)
                and _relisted(record, negative_index.sales[key])):
            continue
        return False, f"found in recent {neg} inventory"
    return True, "not in sold/pending inventory"


def _hostname_allowed(hostname: str) -> bool:
    host = (hostname or "").lower().rstrip(".")
    if not host or host in _BLOCKED_HOSTNAMES:
        return False
    if host in _ALLOWED_HOST_EXACT:
        return True
    return any(host.endswith(suffix) for suffix in _ALLOWED_HOST_SUFFIXES)


def _ip_is_forbidden(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _host_is_forbidden_target(hostname: str) -> tuple[bool, str]:
    """Reject private/link-local/loopback/metadata targets in the URL or via DNS."""
    host = (hostname or "").lower().rstrip(".")
    if not host:
        return True, "empty host"
    if host in _BLOCKED_HOSTNAMES:
        return True, f"blocked hostname: {host}"

    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None

    if ip is not None:
        if _ip_is_forbidden(ip):
            return True, f"forbidden ip: {host}"
        return False, "ok"

    # Best-effort DNS check; resolution failure is not treated as forbidden.
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False, "ok"

    for info in infos:
        addr = info[4][0]
        try:
            resolved = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if _ip_is_forbidden(resolved):
            return True, f"resolves to forbidden ip: {addr}"
    return False, "ok"


def validate_listing_url_for_fetch(url: str) -> tuple[bool, str]:
    """
    SSRF gate for listing probes.
    Returns (True, reason) only when a network fetch is allowed.
    """
    try:
        parsed = urlparse(url)
        if parsed.username is not None or parsed.password is not None:
            return False, "URL credentials not allowed"
        if parsed.port not in (None, 80, 443):
            return False, "unexpected port"
    except ValueError:
        return False, "malformed URL"
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()

    if scheme not in ("http", "https"):
        return False, f"scheme not allowed: {scheme or 'none'}"
    if not host:
        return False, "missing host"
    if not _hostname_allowed(host):
        return False, f"host not allowlisted: {host}"
    # https required in general; http only for allowlisted hosts (checked above)
    # and never to private/link-local/loopback targets (checked below).

    forbidden, why = _host_is_forbidden_target(host)
    if forbidden:
        return False, why

    # https preferred; http permitted only for allowlisted hosts (already checked)
    # and never to private IPs (already checked).
    return True, "ok"


def check_listing_url(url: str, *, timeout: float = 12.0) -> tuple[bool, str]:
    if not url or not url.startswith("http"):
        return True, "no url to check"

    allowed, gate_reason = validate_listing_url_for_fetch(url)
    if not allowed:
        # Do not probe; treat as inconclusive so SSRF blocks never mark a listing dead.
        return True, f"url blocked ({gate_reason}) — inconclusive"

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
    }
    try:
        # Do not auto-follow redirects; re-validate Location hosts ourselves.
        with httpx.Client(follow_redirects=False, timeout=timeout, headers=headers) as client:
            r = client.get(url)
            if r.status_code in (301, 302, 303, 307, 308):
                loc = (r.headers.get("location") or "").strip()
                if not loc:
                    return True, f"http {r.status_code} redirect (inconclusive)"
                redirect_url = urljoin(url, loc)
                redir_ok, redir_reason = validate_listing_url_for_fetch(redirect_url)
                if not redir_ok:
                    return True, (
                        f"http {r.status_code} redirect blocked ({redir_reason}) — inconclusive"
                    )
                return True, f"http {r.status_code} to allowlisted host (inconclusive)"

            if r.status_code in (404, 410):
                return False, f"http {r.status_code}"
            # Realtor.com bot-protection / rate limits — not proof the listing is dead
            if r.status_code in (403, 429):
                return True, f"http {r.status_code} (blocked/rate-limited — inconclusive)"
            if r.status_code >= 500:
                return True, f"http {r.status_code} (server error — inconclusive)"

            text = (r.text or "").lower()[:80000]
            block_markers = (
                "your request could not be processed",
                "unblockrequest@realtor.com",
                "reference id is",
                "access denied",
                "attention required",
            )
            if any(m in text for m in block_markers):
                return True, "realtor block page (inconclusive)"

            for marker in DEAD_PAGE_MARKERS:
                if marker in text:
                    return False, f"page marker: {marker}"

            final = str(r.url).lower()
            if "/sold/" in final or "status=sold" in final:
                return False, "redirected to sold page"
            return True, f"http {r.status_code} ok"
    except Exception as e:
        return True, f"url check error (inconclusive): {e}"


def _locations(record: dict[str, Any]) -> list[str]:
    """Prefer narrow ZIP queries. A city fallback must respect the listing state."""
    locations: list[str] = []
    zip_code = str(record.get("zip") or "").strip()[:5]
    if re.fullmatch(r"[0-9]{5}", zip_code):
        locations.append(zip_code)
    city = str(record.get("city") or "").strip()
    state = str(record.get("state") or "IL").strip().upper()
    if city:
        locations.append(f"{city}, {state}")
    return locations


def _index_live_for_sale(
    locations: list[str], *, workers: int = 3, index: dict | None = None,
) -> dict[str, Any]:
    """Index raw search results in request order, independent of worker timing."""
    from homeharvest import scrape_property

    if index is None:
        index = {"by_pid": {}, "by_addr": {}, "covered": set(), "failed": set()}

    def fetch(loc: str) -> list[dict] | None:
        try:
            # Status, flags, listing IDs and prices are in the base search.
            # Avoid a second bulk details query and nested page workers.
            return scrape_property(
                location=loc, listing_type="for_sale", return_type="raw",
                exclude_pending=False, extra_property_data=False, parallel=False,
                limit=10000,
            ) or []
        except Exception as exc:
            log.warning("Batch reverify fetch failed for %s: %s", loc, exc)
            return None

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for loc, results in zip(locations, pool.map(fetch, locations)):
            if results is None:
                index["failed"].add(loc)
                continue
            if not results:
                log.warning("No reverify coverage for %s", loc)
            for row in results:
                rid = str(row.get("property_id") or "")
                key = _record_address(row)
                if rid or key:
                    index["covered"].add(loc)
                # Avoid retaining photos, description, contacts and property
                # detail blocks for every unrelated home in a fallback city.
                hit = {k: row.get(k) for k in (
                    "property_id", "listing_id", "status", "mls_status", "flags", "list_price", "href",
                    "last_update_date", "last_status_change_date", "pending_date", "coming_soon_date",
                )}
                hit["source_listing_status"] = source_listing_status(row)
                if rid:
                    index["by_pid"].setdefault(rid, hit)
                    # The same property can be marketed simultaneously under
                    # distinct farm and residential listings. Preserve both.
                    if hit["listing_id"]:
                        ident = (rid, str(hit["listing_id"]))
                        index.setdefault("by_listing", {}).setdefault(ident, hit)
                if key:
                    index["by_addr"].setdefault(key, hit)
    return index


def _live_hit(record: dict[str, Any], index: dict) -> dict | None:
    pid = str(record.get("property_id") or "")
    listing = str(record.get("listing_id") or "")
    exact = index.get("by_listing", {}).get((pid, listing))
    if exact:
        return exact
    if pid and pid in index.get("by_pid", {}):
        return index["by_pid"][pid]
    hit = index.get("by_addr", {}).get(_record_address(record))
    # Two properties can share a street address, notably land and apartment units.
    if hit and pid and hit.get("property_id") and str(hit["property_id"]) != pid:
        return None
    return hit


def _reverify_index(properties: list[dict], workers: int) -> dict[str, Any]:
    candidates = [(p, _locations(p)) for p in properties]
    initial = list(dict.fromkeys(locs[0] for _, locs in candidates if locs))
    index = _index_live_for_sale(initial, workers=workers)
    fallback = list(dict.fromkeys(
        locs[1] for p, locs in candidates
        if len(locs) > 1 and locs[1] not in initial and (not _live_hit(p, index) or changed_listing(_live_hit(p, index), p))
    ))
    if fallback:
        _index_live_for_sale(fallback, workers=workers, index=index)
    uncovered = [
        " / ".join(locs) for p, locs in candidates
        if locs and not _live_hit(p, index)
        and (index["covered"].isdisjoint(locs) or not index["failed"].isdisjoint(locs))
    ]
    if uncovered or not index["covered"]:
        raise RuntimeError(
            "Reverification incomplete for " +
            (", ".join(sorted(set(uncovered))) or "any requested location")
        )
    log.info("Reverify: %d primary searches, %d fallbacks, %d unique property IDs",
             len(initial), len(fallback), len(index["by_pid"]))
    return index


def match_live_listing(
    record: dict[str, Any],
    live_index: dict[str, dict],
    config: dict | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    """Match a compiled property against a pre-fetched live for_sale index."""
    hit = _live_hit(record, live_index)
    if not hit:
        return False, "reverify: not found in current for_sale search", {}

    if changed_listing(hit, record):
        return False, "reverify: listing ID changed since discovery", {}
    flags = hit.get("flags") or {}
    status = hit.get("status") or ""
    mls = hit.get("mls_status") or ""
    fresh = {
        "status": status,
        "mls_status": mls,
        "flags": flags,
        "list_price": _number(hit.get("list_price")),
        "href": hit.get("href"),
        "last_update_date": hit.get("last_update_date"),
    }
    active, reason = is_verified_active(hit, config)
    if not active:
        return False, f"reverify: {reason}", fresh
    return True, f"reverify active ({mls or status})", fresh


def consensus_status(record: dict[str, Any]) -> tuple[str, str]:
    sources = record.get("all_sources") or [record.get("listing_source")]
    sources = [s for s in sources if s]
    notes = (record.get("verification_note") or "").lower()
    status = normalize_status(record.get("mls_status") or record.get("status"))

    if any(x in notes for x in ("sold", "pending", "contingent")):
        if "reverify active" in notes or status in ("active", "for_sale"):
            return "needs_review", "conflicting status signals"
        return "inactive", notes

    if len(sources) >= 2:
        return "active", f"consensus across {len(sources)} sources"
    return "active", "single-source verified"


def reverify_properties(
    properties: list[dict[str, Any]],
    *,
    raw_records: list[dict[str, Any]] | None = None,
    config: dict | None = None,
    check_urls: bool = True,
    do_reverify: bool = True,
    max_reverify: int | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    Run verification pipeline. Batch-refetches for_sale by city/ZIP once,
    then matches each property — much faster than per-listing fetches.
    """
    config = config or {}
    verify_cfg = config.get("verification") or {}
    timeout = float(verify_cfg.get("dead_link_timeout_sec", 12))

    negative_index = build_negative_index(raw_records or [])
    kept: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    to_check = properties[:max_reverify] if max_reverify else properties
    log.info(
        "Re-verifying %d properties (url_check=%s, reverify=%s)...",
        len(to_check), check_urls, do_reverify,
    )

    live_index: dict[str, Any] = {}
    if do_reverify:
        candidates = [p for p in to_check if check_against_negatives(p, negative_index)[0]]
        if candidates:
            workers = max(1, int((config.get("scan") or {}).get("workers", 3)))
            live_index = _reverify_index(candidates, workers)

    blocked_hosts: set[str] = set()
    now = datetime.now(timezone.utc).isoformat()
    for i, prop in enumerate(properties):
        in_scope = i < len(to_check)
        reasons: list[str] = []
        ok = True

        neg_ok, neg_reason = check_against_negatives(prop, negative_index)
        if not neg_ok:
            ok = False
            reasons.append(neg_reason)

        if ok and (not in_scope or not do_reverify):
            ok, local_reason = is_verified_active(prop, config)
            if not ok:
                reasons.append(local_reason)

        if ok and in_scope and do_reverify:
            still, rev_reason, fresh = match_live_listing(prop, live_index, config)
            prop["reverify_note"] = rev_reason
            if fresh:
                prop["mls_status"] = fresh["mls_status"]
                prop["status"] = fresh["mls_status"] or fresh["status"]
                price = fresh.get("list_price")
                if price and price != prop.get("list_price"):
                    prop["list_price"] = price
                    if prop.get("sqft"):
                        prop["price_per_sqft"] = round(price / prop["sqft"], 2)
                    if prop.get("acres") and prop.get("is_large_land"):
                        prop["price_per_acre"] = round(price / prop["acres"], 2)
                    if prop.get("original_list_price"):
                        prop["total_reduced"] = max(0, prop["original_list_price"] - price)
            ok = still
            reasons.append(rev_reason)

        if ok and in_scope and check_urls:
            url = prop.get("listing_url") or ""
            try:
                host = urlparse(url).hostname
            except ValueError:
                host = None
            if host and host in blocked_hosts:
                alive, url_reason = True, "skipped after host block (inconclusive)"
            else:
                alive, url_reason = check_listing_url(url, timeout=timeout)
                if host and url_reason.startswith(("http 403", "http 429", "realtor block page")):
                    blocked_hosts.add(host)
                    log.warning("Stopping listing probes for %s: %s", host, url_reason)
            prop["url_check_note"] = url_reason
            if not alive:
                ok = False
                reasons.append(url_reason)

        verdict, consensus_note = consensus_status(prop)
        prop["consensus"] = verdict
        prop["consensus_note"] = consensus_note
        if verdict == "inactive":
            ok = False
            reasons.append(consensus_note)
        elif verdict == "needs_review":
            prop["needs_review"] = True

        if ok and in_scope and do_reverify:
            prop["last_seen_active_at"] = now
            prop["verified_at"] = now
            prop["verification_source"] = "realtor.com-reverified"
        if not in_scope:
            reasons.append("reverify skipped (cap)")
        prop["verification_note"] = "; ".join(reasons) if reasons else prop.get("verification_note", "")

        if ok:
            kept.append(prop)
        else:
            rejected.append({
                **{k: prop.get(k) for k in ("id", "address", "city", "zip", "listing_url", "status")},
                "reject_reasons": reasons,
                "rejected_at": now,
            })

        if in_scope and (i + 1) % 25 == 0:
            log.info(
                "  reverify progress: %d/%d (kept=%d, rejected=%d)",
                i + 1, len(to_check), len(kept), len(rejected),
            )

    log.info("Reverify complete: kept=%d rejected=%d", len(kept), len(rejected))
    return kept, rejected
