#!/usr/bin/env python3
"""Build markdown file tree from v2_compiled.json"""

from __future__ import annotations

import html
import json
import os
import re
from collections import Counter
from pathlib import Path
from urllib.parse import quote, urlsplit

from scanner.config import load_config
from scanner.links import attach_alt_links

PROJECT_ROOT = Path(__file__).resolve().parent
COMPILED = PROJECT_ROOT / "v2_compiled.json"
BASE = PROJECT_ROOT / "distressed-properties"

SCOPE = (
    "Distressed listings in configured towns. See the dashboard for other modes. "
    "City is the MLS city and Area is the scanner target (Wildwood streets → Lake Holiday)."
)

# Tags are emitted in both space- and hyphen-separated form by older scans.
TAG_GROUPS = {
    "foreclosure": {"foreclosure", "pre-foreclosure", "bank-owned", "reo"},
    "as-is": {
        "as-is", "fixer", "fixer-upper", "investor", "investor-special", "needs-work",
        "good-bones", "handyman", "incomplete-remodel",
    },
    "auction": {"auction", "sheriff-sale", "tax-sale"},
    "estate": {"estate", "estate-sale", "probate"},
}


def distressed_timestamp(path: Path | None = None) -> str:
    """A partial mode refresh must not re-date the distressed inventory."""
    metadata = path or PROJECT_ROOT / "data" / "last_scan.json"
    meta = json.loads(metadata.read_text()) if metadata.exists() else {}
    if meta.get("scan_date"):
        date, time = meta["scan_date"], meta.get("scan_time")
    else:
        date, time = os.environ.get("SCAN_DATE", "Unknown"), os.environ.get("SCAN_TIME")
    return f"{date} at {time}" if time else date


def table_text(value) -> str:
    """Treat MLS fields as single-line text, including Markdown table delimiters."""
    text = " ".join(str(value if value is not None else "").splitlines())
    return re.sub(r"([\\|`*\[\]])", r"\\\1", html.escape(text, quote=False))


def load_data() -> list:
    with open(COMPILED) as f:
        data = json.load(f)
    for rec in data:
        attach_alt_links(rec)
    return data


def fmt_price(v):
    if v is None:
        return "N/A"
    try:
        return f"${int(v):,}"
    except Exception:
        return "TBD"


def fmt_dom(v):
    return str(int(v)) if v is not None else "N/A"


def fmt_link(url, label="Source"):
    if not url:
        return "N/A"
    try:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None:
            return "N/A"
    except ValueError:
        return "N/A"
    target = quote(parts.geturl(), safe=":/?&=+%#@,.-_~")
    return f"[{table_text(label)}]({target})"


def fmt_city_area(d) -> tuple[str, str]:
    """Return (MLS city, nearest_target area) for table columns."""
    city = (d.get("city") or "").strip()
    area = (d.get("nearest_target") or "").strip()
    return city or area or "", area or city or ""


def sort_props(props):
    return sorted(props, key=lambda d: (-(d.get("distress_score") or 0), -(d.get("dom") or 0)))


def header_block(title, count, ts):
    return (
        f"# {title}\n\n"
        f"**Scan Date:** {ts}<br>\n"
        f"**Scope:** {SCOPE}<br>\n"
        f"**Properties:** {count}\n\n"
        f"*Links prefer Zillow/Google — Realtor.com deep-links often block after scanning.*\n\n"
    )


def make_table(props, num_offset=1):
    rows = [
        "| # | Address | City | Area | Price | Type | Distress Tags | MLS DOM | Cumulative DOM | Days since listed | Score | Status | Zillow | Google | Realtor |",
        "|---|---------|------|------|-------|------|---------------|-----|-----|-----|-------|--------|--------|--------|---------|",
    ]
    for i, d in enumerate(props, num_offset):
        city, area = fmt_city_area(d)
        rows.append(
            f"| {i} | {table_text(d.get('address', 'Unknown'))} | {table_text(city)} | {table_text(area)} "
            f"| {fmt_price(d.get('list_price'))} | {table_text(d.get('property_type', ''))} "
            f"| {table_text(', '.join(d.get('distress_types', [])) or 'N/A')} "
            f"| {fmt_dom(d.get('dom'))} | {fmt_dom(d.get('cumulative_dom'))} | {fmt_dom(d.get('elapsed_listing_days'))} | {table_text(d.get('distress_score', 'N/A'))} "
            f"| {table_text(d.get('status', 'N/A'))} "
            f"| {fmt_link(d.get('zillow_url'), 'Zillow')} "
            f"| {fmt_link(d.get('google_url'), 'Google')} "
            f"| {fmt_link(d.get('listing_url'), 'Realtor')} |"
        )
    return "\n".join(rows) + "\n"


def make_full_table(props, num_offset=1):
    cols = [
        "#", "Address", "City", "Area", "State", "ZIP", "County", "Type",
        "Price", "Orig Price", "Reductions", "Total Reduced", "$/sqft",
        "Assessed", "MLS DOM", "Cumulative DOM", "Days since listed", "Beds", "Baths", "Sqft", "Lot Size",
        "Year Built", "Distress Tags", "Score", "Source", "Status",
        "MLS Status", "Verified At", "Notes", "Zillow", "Google", "Realtor",
    ]
    rows = ["| " + " | ".join(cols) + " |", "|" + "|".join(["---"] * len(cols)) + "|"]
    for i, d in enumerate(props, num_offset):
        def v(k, default=""):
            val = d.get(k)
            return str(val) if val is not None else default

        city, area = fmt_city_area(d)
        row = [
            str(i), v("address"), city, area,
            v("state"), v("zip"), v("county"), v("property_type"),
            fmt_price(d.get("list_price")), fmt_price(d.get("original_list_price")),
            v("price_reductions", "0"),
            fmt_price(d.get("total_reduced")) if d.get("total_reduced") else "N/A",
            v("price_per_sqft"), fmt_price(d.get("assessed_value")),
            fmt_dom(d.get("dom")), fmt_dom(d.get("cumulative_dom")), fmt_dom(d.get("elapsed_listing_days")), v("beds"), v("baths"), v("sqft"),
            v("lot_size"), v("year_built"),
            ", ".join(d.get("distress_types", [])) or "N/A",
            v("distress_score"), v("listing_source"), v("status"),
            v("mls_status"), v("verified_at"),
            (d.get("notes") or "")[:200],
        ]
        row = [table_text(item) for item in row] + [
            fmt_link(d.get("zillow_url"), "Zillow"),
            fmt_link(d.get("google_url"), "Google"),
            fmt_link(d.get("listing_url"), "Realtor"),
        ]
        rows.append("| " + " | ".join(row) + " |")
    return "\n".join(rows) + "\n"


def is_foreclosure(d):
    return has_tag(d, "foreclosure") or is_auction(d)


def has_tag(d, group):
    return any(
        t.lower().strip().replace(" ", "-") in TAG_GROUPS[group]
        for t in d.get("distress_types", [])
    )


def is_as_is(d):
    return has_tag(d, "as-is")


def is_price_reduced(d):
    return (d.get("price_reductions") or 0) >= 1 or "price-reduced" in d.get("distress_types", [])


def is_land(d):
    return d.get("property_type") in ("Land", "Farm")


def is_auction(d):
    src = (d.get("listing_source") or "").lower()
    return has_tag(d, "auction") or "auction" in src or "auction" in (d.get("status") or "").lower()


def main():
    data = load_data()
    ts = table_text(distressed_timestamp())
    config = load_config()
    high_dom = int(config["distress"]["high_dom_days"])
    by_town = Counter(d["nearest_target"] for d in data)
    core = config["towns"]
    optional = [town for town in config.get("optional_towns", {}) if town in by_town]
    extra = sorted(set(by_town).difference(core, optional))
    area_map = {}
    for town in [*core, *optional, *extra]:
        slug = re.sub(r"[^a-z0-9]+", "-", town.lower()).strip("-")
        if not slug or slug in area_map:
            raise ValueError(f"Missing or duplicate area filename for {town!r}")
        area_map[slug] = town

    # Finish rendering every page before replacing any prior report.
    pages = {}

    def add_page(name, title, props, table=make_table):
        pages[name] = header_block(title, len(props), ts) + table(sort_props(props))

    for slug, town in area_map.items():
        props = [d for d in data if d.get("nearest_target") == town]
        add_page(f"by-area/{slug}.md", f"Distressed Properties — {table_text(town)}, IL", props)

    type_filters = {
        ("foreclosure", "Foreclosures & Bank-Owned / Auction"): is_foreclosure,
        ("as-is-fixer", "As-Is / Fixer / Investor Opportunities"): is_as_is,
        ("high-dom", f"High Days-on-Market (DOM ≥ {high_dom})"): lambda d: (d.get("dom") or 0) >= high_dom,
        ("price-reduced", "Price-Reduced Listings"): is_price_reduced,
        ("land", "Land / Farms / Vacant Lots"): is_land,
        ("auction", "Auction Listings"): is_auction,
    }
    for (slug, title), fn in type_filters.items():
        add_page(f"by-type/{slug}.md", f"Distressed Properties — {title}", [d for d in data if fn(d)])

    high_props = [d for d in data if (d.get("distress_score") or 0) >= 4]
    add_page("by-score/high-4-plus.md", "High-Score Distressed Properties (Score 4+)", high_props)
    add_page("by-score/all-scored.md", "All Scored Properties", data)
    add_page("raw/all-properties.md", "All Properties — Full Data", data, make_full_table)
    total = len(data)
    verified = sum(1 for d in data if "realtor.com" in (d.get("verification_source") or ""))
    reverified = sum(1 for d in data if d.get("verification_source") == "realtor.com-reverified")
    stale = sum(1 for d in data if d.get("is_stale"))

    idx = f"# Distressed Properties Index — Illinois\n\n"
    idx += f"**Scan Date:** {ts}<br>\n"
    idx += f"**Scope:** {SCOPE}<br>\n"
    idx += f"**Total Properties:** {total}<br>\n"
    idx += f"**Live-Verified:** {verified}/{total}<br>\n"
    idx += f"**Re-verified:** {reverified}/{total}<br>\n"
    idx += f"**Stale:** {stale}\n\n"
    idx += "## Summary Statistics\n\n### By Town (nearest_target)\n\n| Town | Count |\n|------|-------|\n"
    for town, cnt in sorted(by_town.items(), key=lambda x: -x[1]):
        idx += f"| {table_text(town)} | {cnt} |\n"
    idx += f"\n## Top 10 Properties by Distress Score\n\n{make_table(sort_props(data)[:10])}"
    idx += "\n## Quick Links\n\n"
    for slug, town in area_map.items():
        idx += f"- [by-area/{slug}.md](by-area/{slug}.md) — {table_text(town)} ({by_town.get(town, 0)} properties)\n"
    pages["_index.md"] = idx
    for name, content in pages.items():
        path = BASE / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    # Remove obsolete generated area reports only. Never delete the whole tree.
    for path in (BASE / "by-area").glob("*.md"):
        if path.stem not in area_map and path.read_text().startswith("# Distressed Properties — "):
            path.unlink()
    print(f"Wrote {len(pages)} Markdown reports for {total} listings.")


if __name__ == "__main__":
    main()
