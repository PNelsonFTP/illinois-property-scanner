#!/usr/bin/env python3
"""Local auction watch. Never imports sheriff sales into for-sale inventory."""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import httpx
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scanner.config import load_config
from scanner.geo import classify_town, enabled_towns
from scripts import county_watch as county

CENTRAL = ZoneInfo("America/Chicago")
KENDALL = "https://kendallcountysheriff-il.roup.com/Auctions"
DUPAGE = "https://www.dupagesheriff.gov/foreclosurelistings"
MAX_PAGES = 15
MAX_BYTES = 2_000_000
TIME_LIMIT = 60
START = re.compile(r"Starts:\s*(\d{1,2}/\d{1,2}/\d{4} \d{1,2}:\d{2} [AP]M) (C[DS]T)")
DETAIL = re.compile(re.escape(KENDALL) + r"/(\d+)/[a-zA-Z0-9_.%~-]+")


def _get_html(client, url, deadline):
    # Follow no redirects or untrusted detail links. Read public indexes only.
    body = bytearray()
    with client.stream("GET", url) as response:
        response.raise_for_status()
        if "text/html" not in response.headers.get("content-type", "").lower():
            raise ValueError("Expected an HTML listing page")
        for chunk in response.iter_bytes():
            if time.monotonic() > deadline:
                raise TimeoutError
            if len(body) + len(chunk) > MAX_BYTES:
                raise ValueError("Auction page exceeded the size limit")
            body.extend(chunk)
    return BeautifulSoup(bytes(body), "lxml")


def _text(node):
    return " ".join(node.stripped_strings) if node else ""


def _card(card, config, towns, now):
    """Project a small allowlist of fields from an Upcoming property card."""
    link = card.select_one("h5.card-title a[href]")
    url = urljoin(KENDALL, link["href"]) if link else ""
    match = DETAIL.fullmatch(url)
    status = _text(card.select_one(".property-status-badge")).casefold()
    if not match or not status:
        raise ValueError("Missing auction identity or state")
    key = match[1]
    if status != "upcoming":
        if status not in {"bidding open", "sold", "canceled", "cancelled", "postponed", "ended"}:
            raise ValueError("Unknown auction state")
        return key, "not_upcoming", None

    start = START.fullmatch(_text(card.select_one(".card-footer")))
    address = _text(link)
    locality = card.select(".card-body .text-muted span")
    if not start or not re.fullmatch(r"\d[\w .,#'/-]{1,145}", address) or len(locality) != 3:
        raise ValueError("Malformed auction fields")
    when = datetime.strptime(start[1], "%m/%d/%Y %I:%M %p").replace(tzinfo=CENTRAL)
    if when.tzname() != start[2]:
        raise ValueError("Inconsistent Central time offset")
    if when <= now:
        return key, "past_start", None
    city, state, postal = map(_text, locality)
    state = state.rstrip(",").upper()
    if not re.fullmatch(r"[A-Za-z .'-]{2,60}", city) or not re.fullmatch(r"\d{5}(?:-\d{4})?", postal):
        raise ValueError("Malformed locality")
    row = {"address": address, "city": city.title(), "state": state, "zip": postal[:5]}
    town, _ = classify_town(row, config)
    if state != "IL" or town not in towns:
        return key, "outside_area", None
    return key, "matched", {
        **row, "town": town, "source_url": url, "sale_date": when.date().isoformat(),
        "sale_at": when.isoformat(), "status": "upcoming_sheriff_sale",
    }


def collect(client, config, now):
    """Check every numbered page, matching displayed totals to distinct auction IDs."""
    towns = enabled_towns(config)
    coverage = {
        "source_url": KENDALL + "?page=1", "pages": 0, "advertised": None,
        "cards": 0, "not_upcoming": 0, "outside_area": 0, "past_start": 0,
        "invalid": 0, "duplicate_ids": 0, "matched": 0, "errors": [],
    }
    errors = coverage["errors"]
    rows = {}
    seen = set()
    deadline = time.monotonic() + TIME_LIMIT
    for page in range(1, MAX_PAGES + 1):
        try:
            if time.monotonic() >= deadline:
                raise TimeoutError
            soup = _get_html(client, f"{KENDALL}?page={page}", deadline)
            count = re.fullmatch(r"([\d,]+) auctions?", _text(soup.select_one("#auctionSearchStatus")), re.I)
            if not count:
                raise ValueError("Auction count missing")
            advertised = int(count[1].replace(",", ""))
            if page > 1 and coverage["advertised"] != advertised:
                raise ValueError("Auction count changed during the scan")
            coverage["advertised"] = advertised
            coverage["pages"] += 1
            for card in soup.select(".property-card"):
                coverage["cards"] += 1
                try:
                    key, reason, row = _card(card, config, towns, now)
                except ValueError:
                    coverage["invalid"] += 1
                    continue
                if key in seen:
                    coverage["duplicate_ids"] += 1
                    rows.pop(key, None)
                    continue
                seen.add(key)
                if row:
                    rows[key] = row
                else:
                    coverage[reason] += 1
            next_page = next((a for a in soup.select("a[href]") if _text(a) == "Next"), None)
            if not next_page:
                break
            if urljoin(KENDALL, next_page["href"]) != f"{KENDALL}?page={page+1}":
                raise ValueError("Unexpected pagination link")
        except (httpx.HTTPError, TimeoutError, ValueError) as exc:
            # Never copy source HTML, parties, bid fields or exception bodies to the audit.
            reason = f"HTTP {exc.response.status_code}" if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
            errors.append(f"Page {page} failed ({reason})")
            break
    else:
        errors.append("Page limit reached")
    if len(seen) != coverage["advertised"] or coverage["invalid"] or coverage["duplicate_ids"]:
        errors.append("Could not reconcile distinct auction IDs and advertised count")
    records = sorted(rows.values(), key=lambda row: (row["sale_at"], row["town"], row["address"]))
    coverage.update(distinct=len(seen), matched=len(records), complete=not errors)
    return {
        "generated_at": now.astimezone(timezone.utc).isoformat(),
        "kind": "sheriff_sale_watch", "count": len(records),
        "coverage": {
            "Kendall": coverage,
            "DuPage": {
                "source_url": DUPAGE, "complete": False, "pages": 0,
                "errors": ["Skipped. General automated listing access is disallowed by https://www.dupagesheriff.gov/robots.txt"],
            },
        },
        "records": records,
    }


def collect_all(client, config, now):
    """Run read-only, independent sources concurrently. Keep original Kendall fields."""
    now = now.astimezone(CENTRAL)
    with ThreadPoolExecutor(max_workers=4) as pool:
        kendall = pool.submit(collect, client, config, now)
        schedules = {
            "Kane": pool.submit(county.checked, county.KANE, county.kane, client, config, now),
            "DeKalb": pool.submit(county.checked, county.DEKALB.format(now), county.dekalb, client, config, now),
        }
        calendars = {
            name: pool.submit(county.checked, url, county.tax_calendar, client, name, now)
            for name, (url, _) in county.TAX.items()
        }
        report = kendall.result()
        records = []
        for name, job in schedules.items():
            rows, report["coverage"][name] = job.result()
            records.extend(rows)
        report["county_records"] = sorted(records, key=lambda r: (r["sale_at"], r["town"], r["address"]))
        report["county_count"] = len(records)
        report["tax_calendars"] = {name: job.result()[1] for name, job in calendars.items()}
    report["coverage"]["LaSalle"] = {
        "source_url": "https://www.lasallecountyil.gov/526/Civil-Process---Paper-Service",
        "complete": False, "pages": 0,
        "errors": ["Skipped. The linked Public Notice Illinois site excludes automated collection."],
    }
    report["enabled_sources_complete"] = (
        all(report["coverage"][name]["complete"] for name in ("Kendall", *schedules))
        and all(info["complete"] for info in report["tax_calendars"].values())
    )
    return report


def save(report, directory):
    directory.mkdir(parents=True, exist_ok=True)
    data = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    stamp = datetime.fromisoformat(report["generated_at"]).strftime("%Y%m%d-%H%M%S-%f")
    for suffix in (stamp, "latest"):
        path = directory / f"sheriff-watch-{suffix}.json"
        with tempfile.NamedTemporaryFile("w", dir=directory, encoding="utf-8", delete=False) as f:
            try:
                f.write(data)
                f.flush()
                os.replace(f.name, path)
            finally:
                Path(f.name).unlink(missing_ok=True)
    return path


def main():
    with httpx.Client(timeout=8, follow_redirects=False) as client:
        report = collect_all(client, load_config(), datetime.now(CENTRAL))
    latest = save(report, ROOT / "data" / "audit")
    for name, info in report["coverage"].items():
        if info["complete"]:
            print(f"{name} sheriff: {info['matched']} matches, {info['distinct']} reviewed")
        else:
            print(f"{name} sheriff: {' '.join(info['errors'])}", file=sys.stderr)
    for name, info in report["tax_calendars"].items():
        if info["complete"]:
            print(f"{name} tax calendar: {info['date']} ({info['state']})")
        else:
            print(f"{name} tax calendar: {' '.join(info['errors'])}", file=sys.stderr)
    print(f"Private county report: {latest}")
    return 0 if report["enabled_sources_complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
