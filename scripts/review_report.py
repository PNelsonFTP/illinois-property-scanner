"""Human-readable private review of one validated collection."""

from __future__ import annotations

import json
import os
import tempfile
from collections import Counter
from datetime import datetime, timedelta
from html import escape
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
CENTRAL = ZoneInfo("America/Chicago")


def cell(value):
    return escape(str(value or "")).replace("|", "&#124;").replace("\n", " ").replace("[", "&#91;").replace("]", "&#93;")


def link(label, url):
    if not url or urlsplit(url).scheme != "https" or any(ch in url for ch in " ()<>\n\r"):
        return cell(label)
    return f"[{cell(label)}]({url})"


def review_text(meta, watch, land, regional):
    started = datetime.fromisoformat(meta["started_at"])
    when = started.astimezone(CENTRAL).strftime("%B %d, %Y at %I:%M %p %Z")
    lines = [f"# Private collection review · {when}", "",
             "## Sheriff sales", "",
             "These are scheduled events. Recheck each source for cancellations before acting.", ""]
    checked = datetime.fromisoformat(watch["generated_at"]) if watch else None
    fresh = (checked and checked >= started - timedelta(minutes=3)
             and checked.astimezone(CENTRAL).date() == started.astimezone(CENTRAL).date())
    if not fresh:
        lines.append("**No current county report. Previous results withheld.**")
    else:
        if checked > started + timedelta(minutes=3):
            lines.extend([f"County follow-up completed at {checked.astimezone(CENTRAL):%I:%M %p %Z}.", ""])
        rows = watch["records"] + watch.get("county_records", [])
        lines.extend([f"{len(rows)} scheduled leads in the target towns.", "",
                      "| Central time | County | Property | Status |",
                      "|---|---|---|---|"])
        for r in sorted(rows, key=lambda r: r["sale_at"]):
            when = datetime.fromisoformat(r["sale_at"]).astimezone(CENTRAL).strftime("%Y-%m-%d %I:%M %p")
            prop = link(f'{r["address"]}, {r["city"]}', r["source_url"])
            county = r.get("county", "Kendall")
            lines.append(f'| {when} | {cell(county)} | {prop} | {cell(r["status"].replace("_", " "))} |')
        lines.extend(["", "### Source coverage", ""])
        for name, info in watch["coverage"].items():
            status = (f'{info["matched"]} matches from {info["distinct"]} entries, '
                      f'{info.get("withheld", 0)} withheld by status checks'
                      if info["complete"] else cell(" ".join(info.get("errors", []))))
            lines.append(f'- {link(name, info.get("source_url"))} · {status}')
        lines.extend(["", "### Tax sale calendars", ""])
        for name, info in watch.get("tax_calendars", {}).items():
            status = f'{info["date"]} ({info["state"]})' if info["complete"] else "Unavailable"
            lines.append(f'- {link(name, info.get("source_url"))} · {cell(status)}')
    lines.extend(["", "## Large land", ""])
    review = [r for r in land if r.get("needs_review") or r.get("parcel_check") != "matched"]
    checks = Counter(r.get("parcel_check") for r in land)
    lines.extend([f'{checks["matched"]} of {len(land)} listings matched all supplied PINs. '
                  f'{len(review)} need review. Mapped area can differ from the portion offered for sale.', "",
                  "| Property | MLS acres | Mapped acres | Parcel status | Review reason |", "|---|---:|---:|---|---|"])
    def discrepancy(r):
        return abs(r["acres"] - r["parcel_acres"]) / r["acres"] if r.get("parcel_acres") else 0
    for row in sorted(review, key=discrepancy, reverse=True):
        prop = link(f'{row["address"]}, {row["city"]}', row["listing_url"])
        status = link(row.get("parcel_check", "Unchecked"), row.get("parcel_source_url"))
        reasons = [s for s in row.get("land_evidence", []) if s.startswith((
            "Check ", "Another ", "Possible ", "MLS ", "County map unavailable", "No county", "Map unavailable"))]
        if row.get("coords_source") == "city_center":
            reasons.append("City location only")
        if row.get("acres_source") in {"text_description", "mls_dimensions_feet"}:
            reasons.append("Estimated acreage")
        lines.append(f'| {prop} | {row["acres"]} | {row.get("parcel_acres", "—")} | {status} | '
                     f'{cell(" · ".join(reasons) or "Verify PIN and marketed tract")} |')
    if regional:
        lines.extend(["", "## Regional searches", "",
                      f'{len(regional["areas"])} areas, {regional["distinct_ids"]:,} distinct property IDs. '
                      f'Counties contributed {regional["additional_county_ids"]:,} additional IDs and '
                      f'{regional["additional_county_candidates"]} additional candidates before verification.',
                      "", "Areas without inventory · " + cell(", ".join(regional["empty_areas"]) or "None")])
    return "\n".join(lines) + "\n"


def write_review(root=ROOT):
    audit = root / "data/audit"
    meta = json.loads((root / "data/last_scan.json").read_bytes())
    watch_path = audit / "sheriff-watch-latest.json"
    watch = json.loads(watch_path.read_bytes()) if watch_path.exists() else None
    land = json.loads((root / "data/large_land.json").read_bytes())["records"]
    start = datetime.fromisoformat(meta["started_at"])
    regional = None
    reports = sorted(audit.glob("caves-coverage-*.json"))
    if reports:
        latest = json.loads(reports[-1].read_bytes())
        if datetime.fromisoformat(latest["generated_at"]) >= start:
            regional = latest
    text = review_text(meta, watch, land, regional)
    for suffix in (start.strftime("%Y%m%d-%H%M%S"), "latest"):
        path = audit / f"morning-review-{suffix}.md"
        with tempfile.NamedTemporaryFile(mode="w", dir=audit, delete=False) as stream:
            stream.write(text)
        os.replace(stream.name, path)
    print(f"Private review {path}")
    return path


if __name__ == "__main__":
    write_review()
