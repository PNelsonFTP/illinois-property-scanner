"""Additional county schedules. Only projected, local lead data leaves these readers."""

from __future__ import annotations

import re
import time
from datetime import datetime, timedelta
from io import BytesIO

import httpx
from bs4 import BeautifulSoup
from pypdf import PdfReader

from scanner.geo import classify_town, enabled_towns, town_zip_set

KANE = "https://applications.kanecountyil.gov/foreclosures/foreclosures.pdf"
KANE_STATUS = "https://www.kanesheriff.com/Documents/Foreclosures/Weekly%20sales%20opening%20bid%20list.pdf"
DEKALB_FILES = "https://dekalbcountyilsheriff.org/wp-content/uploads/{0:%Y/%m}/SHERIFF-SALE-SCHEDULE-"
DEKALB = DEKALB_FILES + "{0:%Y}.pdf"
TAX = {
    "DuPage": ("https://www.dupagecounty.gov/elected_officials/treasurer/tax_sale_information.php",
               r"annual real estate tax sale will begin on "),
    "Kane": ("https://treasurer.kanecountyil.gov/Pages/Tax-Sale-Information.aspx",
             r"annual real estate and mobile home tax sale on "),
    "LaSalle": ("https://lasallecountytreasurer.com/schedule/", r"annual tax sale\s+[–-]\s+"),
}
DATE = r"([A-Za-z]+ \d{1,2}, \d{4})"
NUM_DATE = r"(\d{1,2}/\d{1,2}/\d{4})"
CASE = r"(\d{2,4}[A-Z]{2}\d+)"
KANE_ROW = re.compile(r"(?:20\d\d )?" + NUM_DATE + " " + CASE + r" (\d+SCH\d+) (.+) [\d,]+\.\d{2}")
WEEKLY_ROW = re.compile(r"(?:[A-Z][a-z]{2} \d{1,2} )?" + CASE + r" .+ ([A-Za-z]+)")
DEKALB_HEADING = re.compile(DATE + r" at (\d{1,2}:\d{2}) ([ap])\.m\. at the DeKalb County Public Safety Building", re.I)
DEKALB_CASE = re.compile(r"^(\d{2,4}\s*(?:FC|CH)\s*\d+)\b", re.I)
WITHHELD = re.compile(r"\b(?:cancel\w*|continu\w*|postpon\w*|sold|stay|withdraw\w*|bankruptcy|vacated)\b", re.I)
MAX_BYTES = 3_000_000


class SourceError(ValueError):
    """A safe diagnostic that contains no source text or exception details."""


def _read(client, url, media):
    """Sources are constants. Do not follow redirects, links or embedded PDF data."""
    end = time.monotonic() + 16
    data = bytearray()
    with client.stream("GET", url, follow_redirects=False) as response:
        response.raise_for_status()
        if response.headers.get("content-type", "").split(";")[0].strip().lower() != media:
            raise SourceError("Unexpected county document type")
        for chunk in response.iter_bytes(65536):
            if len(data) + len(chunk) > MAX_BYTES or time.monotonic() > end:
                raise SourceError("County document exceeded download bounds")
            data.extend(chunk)
    return bytes(data)


def _pdf(client, url):
    data = _read(client, url, "application/pdf")
    if not data.startswith(b"%PDF-"):
        raise SourceError("Expected PDF")
    doc = PdfReader(BytesIO(data))
    if doc.is_encrypted or not 1 <= len(doc.pages) <= 12:
        raise SourceError("Unexpected county PDF")
    pages = []
    for page in doc.pages:
        # Keep spacing between law firm and property columns for the DeKalb schedule.
        text = page.extract_text(extraction_mode="layout", layout_mode_space_vertically=False)
        if not text.strip() or len(text) > 100_000:
            raise SourceError("Missing or excessive schedule text")
        pages.append(text)
    return pages


def _single(pattern, text):
    values = set(re.findall(pattern, text, re.I))
    if len(values) != 1:
        raise SourceError("Ambiguous or missing county field")
    return values.pop()


def _fresh(day, now, max_age):
    if not 0 <= (now.date() - day).days <= max_age:
        raise SourceError("Stale posting or invalid date")
    return day.isoformat()


def _row(place, postal, when, config, county, url, status):
    """Use explicit city suffixes, never infer an unprinted postal code."""
    towns = enabled_towns(config)
    aliases = {str(city).casefold() for zone in towns.values() for city in zone["cities"]}
    for city in sorted(aliases, key=len, reverse=True):
        if not place.casefold().endswith(" " + city):
            continue
        address = place[:-len(city)].strip()
        if not re.fullmatch(r"\d[\w .,#'/-]{1,145}", address):
            raise SourceError("Unrecognized street")
        row = {"address": address, "city": city.title(), "state": "IL", "zip": postal}
        town, _ = classify_town(row, config)
        if town not in towns or (postal and postal not in town_zip_set(town, config)):
            raise SourceError("Inconsistent postal area")
        return {**row, "county": county, "town": town, "source_url": url,
                "sale_date": when.date().isoformat(), "sale_at": when.isoformat(),
                "status": status, "needs_review": True}
    if postal and any(postal in town_zip_set(t, config) for t in towns):
        raise SourceError("Unrecognized city in target ZIP")
    return None


def _weekly(pages):
    text = "\n".join(pages)
    advertised = int(_single(r"Number of Rows:\s*(\d+)", text))
    day = datetime.strptime(_single(r"Opening Bids Report\s+for\s+" + NUM_DATE, text), "%m/%d/%Y").date()
    states = {}
    for line in text.splitlines():
        m = WEEKLY_ROW.fullmatch(" ".join(line.split()))
        if m:
            key, status = m.groups()
            if key in states:
                raise SourceError("Ambiguous weekly case")
            states[key] = status.casefold()
    if len(states) != advertised:
        raise SourceError("Incomplete weekly case table")
    return day, states


def kane(client, config, now):
    pages = _pdf(client, KANE)
    weekly, states = _weekly(_pdf(client, KANE_STATUS))
    posted = _single(r"AS POSTED\s+" + NUM_DATE, pages[0])
    coverage = {"source_url": KANE, "pages": len(pages), "status_url": KANE_STATUS,
                "posted": _fresh(datetime.strptime(posted, "%m/%d/%Y").date(), now, 7),
                "weekly_date": weekly.isoformat(), "weekly_rows": len(states),
                "past_start": 0, "withheld": 0, "outside_area": 0}
    rows, seen = [], set()
    for n, page in enumerate(pages, 1):
        if not re.search(rf"Page\s+{n}\s+of\s+{len(pages)}\b", page):
            raise SourceError("Incomplete foreclosure PDF")
        for line in page.splitlines():
            normalized = " ".join(line.split())
            m = KANE_ROW.fullmatch(normalized)
            if not m:
                if re.search(r"\d+SCH\d+|^(?:20\d\d )?\d{1,2}/", normalized):
                    raise SourceError("Unrecognized foreclosure entry")
                continue
            date, case, sheriff_id, place = m.groups()
            if sheriff_id in seen:
                raise SourceError("Duplicate sheriff ID")
            seen.add(sheriff_id)
            when = datetime.strptime(date, "%m/%d/%Y").replace(hour=9, tzinfo=now.tzinfo)
            if when <= now:
                coverage["past_start"] += 1
                continue
            checked = when.date() == weekly
            if ((checked and states.get(case) != "active")
                    or (not checked and when.date() == now.date())):
                coverage["withheld"] += 1
                continue
            row = _row(place, "", when, config, "Kane", KANE,
                       "weekly_active" if checked else "scheduled_awaiting_weekly_status")
            if row:
                rows.append(row)
            else:
                coverage["outside_area"] += 1
    if not seen:
        raise SourceError("No foreclosure entries")
    coverage.update(distinct=len(seen), matched=len(rows), complete=True, errors=[])
    return rows, coverage


def _dekalb_pages(client, now):
    # The last December posting may already use next year's schedule name.
    # In early January prefer that name when looking back into December.
    urls = [DEKALB.format(now)]
    if now.month == 12:
        urls.append(DEKALB_FILES.format(now) + f"{now.year + 1}.pdf")
    if now.day <= 14:
        previous = now.replace(day=1) - timedelta(days=1)
        if previous.month == 12:
            urls.append(DEKALB_FILES.format(previous) + f"{now.year}.pdf")
        urls.append(DEKALB.format(previous))
    for url in urls:
        try:
            return url, _pdf(client, url)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 404 or url == urls[-1]:
                raise


def dekalb(client, config, now):
    url, pages = _dekalb_pages(client, now)
    updated = _single(r"Updated\s+" + DATE, pages[0])
    coverage = {"source_url": url, "pages": len(pages),
                "posted": _fresh(datetime.strptime(updated, "%B %d, %Y").date(), now, 14),
                "past_start": 0, "withheld": 0, "outside_area": 0}
    # Group each case under its date and inspect the whole block for cancellations.
    # Never retain or log party, firm, case or bid fields.
    text = "\n".join(pages)
    if not re.search(r"SHERIFF SALE SCHEDULE", text, re.I) or "Disclaimer:" not in text:
        raise SourceError("Incomplete DeKalb schedule")
    groups, seen, rows = [], set(), []
    when = None
    body = text.split("Disclaimer:")[0]
    for line in body.splitlines():
        normalized = " ".join(line.split())
        header = DEKALB_HEADING.fullmatch(normalized)
        case = DEKALB_CASE.match(normalized)
        if header:
            date, clock, ampm = header.groups()
            when = datetime.strptime(f"{date} {clock} {ampm}m", "%B %d, %Y %I:%M %p").replace(tzinfo=now.tzinfo)
        elif re.match(DATE, normalized) or "Public Safety Building" in normalized:
            raise SourceError("Unrecognized DeKalb sale time")
        elif case:
            key = re.sub(r"\s", "", case[1].upper())
            if not when or key in seen:
                raise SourceError("Ambiguous DeKalb case")
            seen.add(key)
            groups.append((when, [line]))
        elif groups and normalized and not normalized.lower().startswith("no sale"):
            groups[-1][1].append(line)
    if not groups or len(groups) != len(re.findall(r"\bIL\s+\d{5}\b", body)):
        raise SourceError("DeKalb case/address mismatch")
    for when, lines in groups:
        if WITHHELD.search(" ".join(lines)):
            coverage["withheld"] += 1
            continue
        if when <= now:
            coverage["past_start"] += 1
            continue
        # Read only the rightmost property column, with numeric street and IL ZIP.
        fields = [re.split(r"\s{2,}", line.strip())[-1] for line in lines if re.search(r"IL\s+\d{5}\b", line)]
        address = re.fullmatch(r"(\d[\w .,#'/-]{2,160}),?\s+IL\s+(\d{5})(?:-\d{4})?", fields[0]) if len(fields) == 1 else None
        if not address:
            raise SourceError("Unrecognized DeKalb address column")
        row = _row(address[1].rstrip(","), address[2], when, config, "DeKalb", url, "scheduled")
        if row:
            rows.append(row)
        else:
            coverage["outside_area"] += 1
    coverage.update(distinct=len(seen), matched=len(rows), complete=True, errors=[])
    return rows, coverage


def tax_calendar(client, county, now):
    url, label = TAX[county]
    soup = BeautifulSoup(_read(client, url, "text/html"), "lxml")
    text = " ".join(" ".join(soup.stripped_strings).replace("\u200b", "").split())
    weekday, date = _single(label + r"([A-Za-z]+),? " + DATE, text)
    day = datetime.strptime(date, "%B %d, %Y").date()
    if day.strftime("%A").lower() != weekday.lower() or abs((day - now.date()).days) > 366:
        raise SourceError("Ambiguous tax date")
    state = "upcoming" if day > now.date() else "today" if day == now.date() else "past"
    return {"source_url": url, "kind": "tax_calendar_only", "date": day.isoformat(),
            "state": state, "complete": True, "errors": []}


def checked(url, function, *args):
    """Isolate county failures. Never include untrusted error bodies or case text."""
    try:
        result = function(*args)
        return ([], result) if isinstance(result, dict) else result
    except Exception as exc:
        reason = f"HTTP {exc.response.status_code}" if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
        return [], {"source_url": url, "complete": False, "errors": [str(exc) if isinstance(exc, SourceError) else reason]}
