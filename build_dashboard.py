#!/usr/bin/env python3
"""Build the self-contained property dashboard from all eight saved datasets."""

from __future__ import annotations

import html
import json
import math
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from build_markdown import TAG_GROUPS, distressed_timestamp
from scanner.config import load_config

PROJECT_ROOT = Path(__file__).resolve().parent
COMPILED = PROJECT_ROOT / "v2_compiled.json"
NEW_LISTINGS = PROJECT_ROOT / "data" / "new_listings_7d.json"
POOL_LISTINGS = PROJECT_ROOT / "data" / "pool_listings.json"
LARGE_LAND = PROJECT_ROOT / "data" / "large_land.json"
CAVES_LISTINGS = PROJECT_ROOT / "data" / "caves_listings.json"
WHEATON_LISTINGS = PROJECT_ROOT / "data" / "wheaton_listings.json"
COMING_SOON = PROJECT_ROOT / "data" / "coming_soon.json"
APARTMENTS_RENT = PROJECT_ROOT / "data" / "apartments_rent.json"
CHANGES_LATEST = PROJECT_ROOT / "data" / "changes_latest.json"
OUT = PROJECT_ROOT / "dashboard" / "distressed-property-dashboard.html"

CENTRAL_TIME = ZoneInfo("America/Chicago")

VERIFIED_NOTE = (
    "Realtor.com inventory screened for distress signals. "
    "Pending/contingent/sold/removed listings excluded. "
    "Scores range from <strong>1 to 10</strong>. Stronger signals raise the score. "
    "Use Large land for acreage searches. "
    "Open via <strong>Zillow</strong> or <strong>Google</strong> first — "
    "Realtor.com often blocks direct listing links after scanning."
)
NEW_NOTE = (
    "For-sale listings with activity in the last {days} days. Missing list dates use the latest status change or DOM. "
    "Refresh with <code>python scan.py --new-listings-only --include-optional</code>. "
    "Prefer Zillow/Google if Realtor.com shows a block page."
)
POOL_NOTE = (
    "Residential listings with evidence of a "
    "private or community pool. Pool type is labeled on every property."
)
LAND_NOTE = (
    "Land and farm tracts of <strong>{acres:g}+ acres</strong> within "
    "<strong>{miles:g} miles of Lake Holiday, IL</strong>. "
    "Use the links on each card to cross-check acreage and location."
)
CAVES_NOTE = (
    "Active listings with MLS evidence of a <strong>cave</strong>, "
    "<strong>underground bunker</strong>, storm shelter, earth-sheltered home, "
    "or similar underground structure. Centered on ZIP <strong>60189</strong> "
    "(Wheaton). Estimated hours use straight-line distance divided by the configured speed. "
    "Actual road trips can be longer. "
    "Refresh with <code>python scan.py --caves-only</code>."
)
WHEATON_NOTE = (
    "For-sale inventory in <strong>Wheaton, IL</strong> "
    "(ZIPs 60187 / 60189) — not limited to distressed or newly listed. "
    "Pending, sold and contingent listings excluded. "
    "Shown as one list (no town toggles). "
    "Refresh with <code>python scan.py --wheaton-only</code>."
)
SOON_NOTE = (
    "Coming-soon inventory is kept separate from active listings. "
    "Use Locations to include or exclude towns. "
    "Refresh with <code>python scan.py --coming-soon-only --include-optional</code>."
)
RENT_NOTE = (
    "Apartments for rent in <strong>Wheaton</strong> (ZIPs 60187 / 60189) and "
    "<strong>Somonauk / Lake Holiday</strong> only. "
    "Includes apartments, condos, multi-family units and townhomes. "
    "Sandwich is omitted unless the listing is Lake Holiday. "
    "Prices are monthly rent. Max price applies to starting rent for ranges. "
    "Refresh with <code>python scan.py --apartments-only</code>."
)


def load_mode(path):
    """Read the mode once. Missing output differs from an empty search."""
    if not path.exists():
        return [], {"stamp": "No scan available"}
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, list):
        return payload, {"stamp": "Unknown"}
    rows = payload.pop("records")
    if not isinstance(rows, list) or payload.get("count", len(rows)) != len(rows):
        raise ValueError(f"Inconsistent listing count in {path}")
    generated = payload.get("generated_at")
    payload["stamp"] = "Unknown"
    if generated:
        stamp = datetime.fromisoformat(generated.replace("Z", "+00:00"))
        if stamp.tzinfo is not None:
            payload["stamp"] = stamp.astimezone(CENTRAL_TIME).strftime("%B %d, %Y at %-I:%M %p %Z")
    return rows, payload


def threshold_options(default, choices, suffix):
    """Include the exact dataset boundary, even after a config change."""
    if not all(math.isfinite(v) and v > 0 for v in [default, *choices]):
        raise ValueError("Filter thresholds must be positive finite numbers")
    return "".join(
        f'<option value="{value:g}"{" selected" if value == default else ""}>{value:g}{suffix}</option>'
        for value in sorted({*choices, default})
    )


def load_changes_latest():
    """Slim change digest committed as data/changes_latest.json (optional)."""
    if not CHANGES_LATEST.exists():
        return {}
    try:
        with open(CHANGES_LATEST) as f:
            payload = json.load(f)
        return payload if isinstance(payload, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


# Only fields consumed by the public UI belong in the embedded dataset.
DISPLAY_FIELDS = frozenset("""
    address city state zip county nearest_target property_type list_price list_price_min
    list_price_max original_list_price total_reduced price_per_sqft dom beds baths sqft
    acres year_built distress_types distress_score listing_url photo_url status mls_status
    verified_at last_seen_active_at verification_source verification_note is_stale
    needs_review notes property_id listing_id lat lon lng latitude longitude waterfront
    hoa_fee manufactured lot_rent_monthly subdivision list_date listing_date_source
    google_url zillow_url redfin_url assessor_url parcel_search_url price_history dom_history
    elapsed_listing_days cumulative_dom listed_local_date listing_transition
    days_after_prior_observation prior_last_seen parcel_pins parcel_check parcel_acres parcel_source_url
    days_since_listed is_new_construction rent_area feature_type cave_evidence evidence_strength
    drive_hours_from_60189 miles_from_60189 preferred_band coords_source pool_type
    pool_evidence price_per_acre miles_from_lake_holiday land_evidence landwatch_url
    lands_of_america_url coming_soon_date alternate_listings
""".split())


def truncate_notes_for_embed(records, limit=200):
    """Copy records and truncate notes for public Pages embed (do not mutate disk)."""
    out = []
    for rec in records:
        r = {k: v for k, v in rec.items() if k in DISPLAY_FIELDS and v is not None}
        notes = r.get("notes")
        if isinstance(notes, str) and len(notes) > limit:
            r["notes"] = notes[:limit]
        out.append(r)
    return out


def embed_json(obj):
    """JSON for HTML <script> — ASCII + escaped angle brackets so </script> cannot break out."""
    s = json.dumps(obj, separators=(",", ":"), ensure_ascii=True)
    return s.replace("<", "\\u003c").replace(">", "\\u003e")


def main():
    with open(COMPILED) as f:
        data = json.load(f)

    new_data, new_meta = load_mode(NEW_LISTINGS)
    new_days = int(new_meta.get("window_days", 7))
    pool_data, pool_meta = load_mode(POOL_LISTINGS)
    land_data, land_meta = load_mode(LARGE_LAND)
    caves_data, caves_meta = load_mode(CAVES_LISTINGS)
    wheaton_data, wheaton_meta = load_mode(WHEATON_LISTINGS)
    soon_data, soon_meta = load_mode(COMING_SOON)
    rent_data, rent_meta = load_mode(APARTMENTS_RENT)
    changes = load_changes_latest()
    ts = distressed_timestamp(PROJECT_ROOT / "data" / "last_scan.json")
    scan_file = PROJECT_ROOT / "data" / "last_scan.json"
    meta = json.loads(scan_file.read_text()) if scan_file.exists() else {}
    capped = len(meta.get("source_caps") or [])
    coverage_note = ""
    if capped:
        coverage_note = (
            f'<div class="src-note" role="status">The last scan reached the source result limit '
            f'on {capped} searches. Some listings may be missing.</div>'
        )
    min_acres = float(land_meta.get("min_acres", 20))
    max_miles = float(land_meta.get("radius_miles", 40))
    max_hours = float(caves_meta.get("exceptional_max_hours", 12))
    acres_options = threshold_options(min_acres, [a for a in (20, 40, 80, 160) if a > min_acres], "+")
    miles_options = threshold_options(max_miles, [m for m in (10, 20, 30, 40) if m < max_miles], " mi")
    hours_options = threshold_options(max_hours, [
        h for h in (float(caves_meta.get("preferred_hours", 4)), float(caves_meta.get("max_hours", 8)))
        if h < max_hours
    ], " hr or less")
    mode_stamps = {
        "distress": ts, "new": new_meta["stamp"], "pool": pool_meta["stamp"],
        "land": land_meta["stamp"], "caves": caves_meta["stamp"],
        "wheaton": wheaton_meta["stamp"], "soon": soon_meta["stamp"], "rent": rent_meta["stamp"],
    }
    stale_hours = float(load_config()["scan"].get("stale_hours", 48))
    tag_groups = {k: sorted(v) for k, v in TAG_GROUPS.items()}

    verified = sum(1 for p in data if "realtor.com" in (p.get("verification_source") or ""))
    reverified = sum(1 for p in data if p.get("verification_source") == "realtor.com-reverified")
    # Land / caves / Wheaton-all must NOT add extra cities to location toggles.
    # Coming soon uses the same town sliders as distressed / new / pools.
    towns_present = sorted({
        *(p.get("nearest_target") for p in data if p.get("nearest_target")),
        *(p.get("nearest_target") for p in new_data if p.get("nearest_target")),
        *(p.get("nearest_target") for p in pool_data if p.get("nearest_target")),
        *(p.get("nearest_target") for p in soon_data if p.get("nearest_target")),
    })
    towns_json = embed_json(towns_present)
    town_toggles = "".join(
        f'<label class="loc-toggle" data-town="{html.escape(t, quote=True)}">'
        f'<input type="checkbox" class="loc-cb" value="{html.escape(t, quote=True)}" checked onchange="onTownToggle()">'
        f'<span class="loc-switch" aria-hidden="true"></span>'
        f'<span class="loc-name">{html.escape(t)}</span>'
        f'</label>'
        for t in towns_present
    )

    land_cities = sorted({
        (p.get("city") or p.get("nearest_target") or "").strip()
        for p in land_data
        if (p.get("city") or p.get("nearest_target") or "").strip()
    })
    land_city_opts = "".join(
        f'<option value="{html.escape(c, quote=True)}">{html.escape(c)}</option>'
        for c in land_cities
    )
    rent_areas = sorted({
        (p.get("rent_area") or p.get("nearest_target") or "").strip()
        for p in rent_data
        if (p.get("rent_area") or p.get("nearest_target") or "").strip()
    })
    rent_area_opts = "".join(
        f'<option value="{html.escape(a, quote=True)}">{html.escape(a)}</option>'
        for a in rent_areas
    )

    props_json = embed_json(truncate_notes_for_embed(data))
    new_json = embed_json(truncate_notes_for_embed(new_data))
    pool_json = embed_json(truncate_notes_for_embed(pool_data))
    land_json = embed_json(truncate_notes_for_embed(land_data))
    caves_json = embed_json(truncate_notes_for_embed(caves_data))
    wheaton_json = embed_json(truncate_notes_for_embed(wheaton_data))
    soon_json = embed_json(truncate_notes_for_embed(soon_data))
    rent_json = embed_json(truncate_notes_for_embed(rent_data))
    changes_json = embed_json(changes)

    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Distressed Property Scanner — Illinois</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" integrity="sha256-p4NxAoJBhIIN+hmNHrzRCf9tD/miZyoHS5obTRR9BMY=" crossorigin="">
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js" integrity="sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo=" crossorigin=""></script>
<style>
*,*::before,*::after{{box-sizing:border-box;margin:0;padding:0}}
:root{{
  --bg:#0b0d11;--bg2:#13161d;--card:#181b24;--text:#e2e4e9;--text2:#8b91a0;--muted:#5c6170;
  --accent:#3b82f6;--accent-h:#2563eb;--green:#22c55e;--green-bg:rgba(34,197,94,.1);
  --yellow:#eab308;--orange:#f97316;--red:#ef4444;--purple:#a855f7;
  --border:#222633;--r:10px;--rs:6px;
  --f:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
}}
body{{font-family:var(--f);background:var(--bg);color:var(--text);line-height:1.5}}
a{{color:var(--accent);text-decoration:none}}a:hover{{text-decoration:underline}}
.hdr{{background:var(--bg2);border-bottom:1px solid var(--border);padding:18px 20px;position:sticky;top:0;z-index:100}}
.hdr-in{{max-width:1200px;margin:0 auto}}
.hdr-top{{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px}}
.hdr h1{{font-size:1.25rem;font-weight:700}}.hdr h1 span{{color:var(--accent)}}
.hdr-meta{{display:flex;gap:14px;align-items:center;font-size:.75rem;color:var(--text2);flex-wrap:wrap}}
.hdr-meta strong{{color:var(--text)}}
.scope-badge{{background:var(--green-bg);color:var(--green);padding:2px 8px;border-radius:12px;font-size:.65rem;font-weight:600}}
.verify-badge{{background:rgba(59,130,246,.1);color:var(--accent);padding:2px 8px;border-radius:12px;font-size:.65rem;font-weight:600}}
.stale-badge{{background:rgba(249,115,22,.15);color:var(--orange);padding:2px 8px;border-radius:12px;font-size:.65rem;font-weight:600}}
.new-badge{{background:rgba(168,85,247,.15);color:var(--purple);padding:2px 8px;border-radius:12px;font-size:.65rem;font-weight:600}}
.pool-badge{{background:rgba(6,182,212,.14);color:#22d3ee;padding:2px 8px;border-radius:12px;font-size:.65rem;font-weight:600}}
.land-badge{{background:rgba(132,204,22,.14);color:#a3e635;padding:2px 8px;border-radius:12px;font-size:.65rem;font-weight:600}}
.caves-badge{{background:rgba(168,85,247,.14);color:#c084fc;padding:2px 8px;border-radius:12px;font-size:.65rem;font-weight:600}}
.wheaton-badge{{background:rgba(249,115,22,.14);color:#fb923c;padding:2px 8px;border-radius:12px;font-size:.65rem;font-weight:600}}
.soon-badge{{background:rgba(236,72,153,.14);color:#f472b6;padding:2px 8px;border-radius:12px;font-size:.65rem;font-weight:600}}
.rent-badge{{background:rgba(45,212,191,.14);color:#2dd4bf;padding:2px 8px;border-radius:12px;font-size:.65rem;font-weight:600}}
.v-stale{{color:var(--orange)}}
.cd[data-stale="1"]{{opacity:.85;border-style:dashed}}
.wrap{{max-width:1200px;margin:0 auto;padding:14px 20px}}
.mode-bar{{display:flex;gap:8px;margin-bottom:12px;flex-wrap:wrap}}
.mode-btn{{padding:8px 14px;border:1px solid var(--border);border-radius:var(--rs);background:var(--card);color:var(--text2);font-size:.8rem;font-weight:600;cursor:pointer}}
.mode-btn:hover{{border-color:var(--accent);color:var(--text)}}
.mode-btn.active{{background:var(--accent);border-color:var(--accent);color:#fff}}
.loc-panel{{background:var(--bg2);border:1px solid var(--border);border-radius:var(--r);padding:12px;margin-bottom:12px}}
body.mode-land .loc-panel,body.mode-caves .loc-panel,body.mode-wheaton .loc-panel,body.mode-rent .loc-panel{{display:none}}
.loc-head{{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:10px}}
.loc-panel summary{{cursor:pointer;margin-bottom:8px;font-size:.7rem;font-weight:700;color:var(--text2);text-transform:uppercase;letter-spacing:.04em}}
.loc-actions{{display:flex;gap:6px;flex-wrap:wrap}}
.loc-actions button{{padding:4px 10px;border:1px solid var(--border);border-radius:var(--rs);background:var(--card);color:var(--text2);font-size:.7rem;font-weight:600;cursor:pointer}}
.loc-actions button:hover{{border-color:var(--accent);color:var(--text)}}
.loc-grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:8px}}
.loc-toggle{{display:flex;align-items:center;gap:10px;padding:8px 10px;background:var(--card);border:1px solid var(--border);border-radius:var(--rs);cursor:pointer;user-select:none}}
.loc-toggle:hover{{border-color:var(--accent)}}
.loc-toggle.off{{opacity:.55;border-style:dashed}}
.loc-cb{{position:absolute;opacity:0;pointer-events:none}}
.loc-switch{{position:relative;width:36px;height:20px;border-radius:999px;background:#3a3f4d;flex-shrink:0;transition:background .15s ease}}
.loc-switch::after{{content:"";position:absolute;top:2px;left:2px;width:16px;height:16px;border-radius:50%;background:#fff;transition:transform .15s ease}}
.loc-cb:checked + .loc-switch{{background:var(--accent)}}
.loc-cb:checked + .loc-switch::after{{transform:translateX(16px)}}
.loc-name{{font-size:.8rem;font-weight:600;color:var(--text)}}
.loc-meta{{font-size:.65rem;color:var(--muted);margin-left:auto}}
.ctrls{{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:8px;margin-bottom:14px;background:var(--bg2);padding:12px;border-radius:var(--r);border:1px solid var(--border)}}
.cg label{{display:block;font-size:.65rem;font-weight:600;color:var(--text2);margin-bottom:3px;text-transform:uppercase}}
.cg select,.cg input{{width:100%;padding:6px 8px;border:1px solid var(--border);border-radius:var(--rs);background:var(--card);color:var(--text);font-size:.75rem}}
.cg-check{{display:flex;align-items:flex-end;padding-bottom:2px}}
.cg-check label{{display:flex;align-items:center;gap:6px;font-size:.75rem;font-weight:600;color:var(--text2);text-transform:none;margin:0;cursor:pointer}}
.cg-check input{{width:auto}}
.rc{{font-size:.75rem;color:var(--text2);margin-bottom:10px}}.rc strong{{color:var(--text)}}
.view-bar{{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:12px}}
.view-btn{{padding:5px 12px;border:1px solid var(--border);border-radius:var(--rs);background:var(--card);color:var(--text2);font-size:.7rem;font-weight:600;cursor:pointer}}
.view-btn:hover{{border-color:var(--accent);color:var(--text)}}
.view-btn.active{{background:var(--accent);border-color:var(--accent);color:#fff}}
#mapEl{{display:none;height:420px;border-radius:var(--r);border:1px solid var(--border);margin-bottom:14px;z-index:1}}
body.view-map #mapEl{{display:block}}
body.view-map #grd{{display:none}}
.loc-cb:focus-visible+.loc-switch{{outline:2px solid var(--accent)}}
body.view-list .grid{{display:flex;flex-direction:column;gap:6px}}
body.view-list .cd{{display:flex;align-items:center;gap:10px;padding:8px 12px;cursor:default}}
body.view-list .cd-s,body.view-list .cd-ph,body.view-list .cd-img,body.view-list .cd-det,body.view-list .cd-tags,body.view-list .cd-x,body.view-list .cd-price,body.view-list .cd-ft{{display:none!important}}
body.view-list .cd-b{{padding:0;flex:1;display:flex;align-items:center;gap:10px;flex-wrap:wrap}}
body.view-list .cd-addr{{font-size:.8rem}}
body.view-list .cd-city{{margin:0;font-size:.7rem}}
body.view-list .list-meta{{font-size:.75rem;color:var(--text2);margin-left:auto}}
body.view-list .list-z{{flex-shrink:0}}
.stats{{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px;margin-bottom:16px}}
.sc{{background:var(--bg2);border:1px solid var(--border);border-radius:var(--r);padding:14px}}
.sc h3{{font-size:.7rem;font-weight:600;color:var(--text2);margin-bottom:8px;text-transform:uppercase}}
.st{{width:100%;border-collapse:collapse}}.st td{{padding:4px 6px;font-size:.75rem;border-bottom:1px solid var(--border)}}
.st td:last-child{{text-align:right;font-weight:600}}
.tp{{background:linear-gradient(135deg,rgba(239,68,68,.06),rgba(249,115,22,.03));border:1px solid rgba(239,68,68,.15);border-radius:var(--r);padding:14px;margin-bottom:16px}}
.tp.new-mode{{background:linear-gradient(135deg,rgba(168,85,247,.08),rgba(59,130,246,.04));border-color:rgba(168,85,247,.2)}}
.tp.pool-mode{{background:linear-gradient(135deg,rgba(6,182,212,.09),rgba(59,130,246,.04));border-color:rgba(6,182,212,.24)}}
.tp.land-mode{{background:linear-gradient(135deg,rgba(132,204,22,.1),rgba(34,197,94,.04));border-color:rgba(132,204,22,.28)}}
.tp.caves-mode{{background:linear-gradient(135deg,rgba(168,85,247,.1),rgba(99,102,241,.04));border-color:rgba(168,85,247,.28)}}
.tp.wheaton-mode{{background:linear-gradient(135deg,rgba(249,115,22,.1),rgba(234,179,8,.04));border-color:rgba(249,115,22,.28)}}
.tp.soon-mode{{background:linear-gradient(135deg,rgba(236,72,153,.1),rgba(168,85,247,.04));border-color:rgba(236,72,153,.28)}}
.tp.rent-mode{{background:linear-gradient(135deg,rgba(45,212,191,.1),rgba(14,165,233,.04));border-color:rgba(45,212,191,.28)}}
.tp h3{{font-size:.8rem;font-weight:700;color:var(--red);margin-bottom:8px}}
.tp.new-mode h3{{color:var(--purple)}}
.tp.pool-mode h3{{color:#22d3ee}}
.tp.land-mode h3{{color:#a3e635}}
.tp.caves-mode h3{{color:#c084fc}}
.tp.wheaton-mode h3{{color:#fb923c}}
.tp.soon-mode h3{{color:#f472b6}}
.tp.rent-mode h3{{color:#2dd4bf}}
.tpi{{display:flex;justify-content:space-between;align-items:center;padding:6px 0;border-bottom:1px solid rgba(239,68,68,.08);gap:10px}}
.tp.new-mode .tpi{{border-bottom-color:rgba(168,85,247,.1)}}
.tp.pool-mode .tpi{{border-bottom-color:rgba(6,182,212,.12)}}
.tp.land-mode .tpi{{border-bottom-color:rgba(132,204,22,.14)}}
.tp.caves-mode .tpi{{border-bottom-color:rgba(168,85,247,.14)}}
.tp.wheaton-mode .tpi{{border-bottom-color:rgba(249,115,22,.14)}}
.tp.soon-mode .tpi{{border-bottom-color:rgba(236,72,153,.14)}}
.tp.rent-mode .tpi{{border-bottom-color:rgba(45,212,191,.14)}}
.tpi-a{{font-weight:600;font-size:.8rem;flex:1}}.tpi-p{{color:var(--green);font-weight:700;font-size:.8rem}}
.tpi-s{{min-width:28px;height:28px;display:flex;align-items:center;justify-content:center;border-radius:50%;font-weight:800;font-size:.7rem;color:#fff}}
.s-h{{background:var(--orange)}}.s-m{{background:var(--yellow);color:#000}}.s-l{{background:var(--green)}}
.s-new{{background:var(--purple)}}
.s-pool{{background:#0891b2}}
.s-land{{background:#65a30d}}
.s-caves{{background:#7c3aed}}
.s-wheaton{{background:#ea580c}}
.s-soon{{background:#db2777}}
.s-rent{{background:#0d9488}}
.vb{{display:inline-flex;padding:5px 12px;background:var(--accent);color:#fff;border-radius:var(--rs);font-size:.7rem;font-weight:600}}
.vb-sm{{padding:4px 8px;font-size:.65rem;background:var(--card);color:var(--text2);border:1px solid var(--border)}}
.vb-sm:hover{{border-color:var(--accent);color:var(--text);text-decoration:none}}
.link-row{{display:flex;flex-wrap:wrap;gap:5px;align-items:center}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:12px}}
.cd{{background:var(--card);border:1px solid var(--border);border-radius:var(--r);overflow:hidden;cursor:pointer;position:relative}}
.cd:hover{{border-color:var(--accent)}}
.cd-s{{position:absolute;top:8px;right:8px;width:32px;height:32px;display:flex;align-items:center;justify-content:center;border-radius:50%;font-weight:800;font-size:.7rem;color:#fff;z-index:2}}
.cd-ph,.cd-img{{width:100%;height:140px;object-fit:cover;background:var(--bg2)}}
.cd-ph{{display:flex;align-items:center;justify-content:center;color:var(--muted);font-size:1.8rem}}
button.cd-addr{{color:inherit;background:none;border:0;text-align:left;cursor:pointer}}
button.cd-addr::after{{content:' ▾';color:var(--accent)}}
button.cd-addr[aria-expanded=true]::after{{content:' ▴'}}
.cd-b{{padding:12px}}.cd-addr{{font-weight:700;font-size:.85rem}}.cd-city{{font-size:.7rem;color:var(--text2);margin:4px 0}}
.cd-price{{font-size:1.1rem;font-weight:800;color:var(--green)}}.cd-orig{{font-size:.7rem;color:var(--muted);text-decoration:line-through;margin-left:6px;font-weight:500}}
.cd-cut{{font-size:.7rem;color:var(--orange);margin-left:6px;font-weight:700}}
.cd-det{{display:flex;flex-wrap:wrap;gap:8px;font-size:.7rem;color:var(--text2);margin:6px 0}}
.hist{{font-size:.65rem;color:var(--text2);margin-top:6px;line-height:1.4}}
.chg-strip{{display:none;font-size:.75rem;color:var(--text2);margin-bottom:12px;padding:10px 12px;background:rgba(59,130,246,.08);border:1px solid rgba(59,130,246,.25);border-radius:var(--r)}}
.chg-strip strong{{color:var(--text)}}
.chg-strip .chg-samples{{color:var(--muted)}}
.chg-chip{{display:inline-flex;align-items:center;gap:4px;padding:2px 8px;margin:0 2px;border-radius:12px;border:1px solid rgba(59,130,246,.35);background:rgba(59,130,246,.12);color:var(--accent);font-weight:600;font-size:.7rem;cursor:pointer}}
.chg-chip:hover{{background:rgba(59,130,246,.22)}}
.chg-chip.active{{background:var(--accent);color:#fff;border-color:var(--accent)}}
.empty-msg{{padding:28px;text-align:center;color:var(--text2);background:var(--bg2);border:1px dashed var(--border);border-radius:var(--r)}}
.empty-msg button{{margin-top:10px;padding:8px 14px;border:1px solid var(--border);border-radius:var(--rs);background:var(--card);color:var(--text);font-weight:600;cursor:pointer}}
body.mode-land .no-land,body.mode-caves .no-land{{display:none}}
body:not(.mode-pool) .sort-pool{{display:none}}
body:not(.mode-land) .sort-land{{display:none}}
body:not(.mode-caves) .sort-caves{{display:none}}
body.mode-new .sort-distress,body.mode-pool .sort-distress,body.mode-land .sort-distress,body.mode-caves .sort-distress,body.mode-wheaton .sort-distress,body.mode-soon .sort-distress,body.mode-coming .sort-distress,body.mode-rent .sort-distress{{display:none}}
.cd-tags{{display:flex;flex-wrap:wrap;gap:3px;margin-bottom:8px}}
.t{{padding:1px 7px;border-radius:10px;font-size:.6rem;font-weight:600}}
.t-fc{{background:rgba(239,68,68,.1);color:var(--red)}}.t-pr{{background:rgba(59,130,246,.1);color:var(--accent)}}
.t-hd{{background:rgba(107,114,128,.15);color:#9ca3af}}.t-ai{{background:rgba(234,179,8,.1);color:var(--yellow)}}
.t-d{{background:rgba(107,114,128,.1);color:#9ca3af}}
.t-new{{background:rgba(168,85,247,.15);color:var(--purple)}}
.t-pool{{background:rgba(6,182,212,.15);color:#22d3ee}}
.t-land{{background:rgba(132,204,22,.16);color:#a3e635}}
.t-caves{{background:rgba(168,85,247,.18);color:#c084fc}}
.t-wheaton{{background:rgba(249,115,22,.18);color:#fb923c}}
.t-soon{{background:rgba(236,72,153,.18);color:#f472b6}}
.t-rent{{background:rgba(45,212,191,.18);color:#2dd4bf}}
.t-wf{{background:rgba(14,165,233,.15);color:#38bdf8}}
.t-hoa{{background:rgba(234,179,8,.12);color:var(--yellow)}}
.t-mh{{background:rgba(249,115,22,.15);color:var(--orange)}}
.t-sub{{background:rgba(107,114,128,.12);color:#9ca3af}}
.t-approx{{background:rgba(234,179,8,.14);color:var(--yellow)}}
.cd-ft{{display:flex;justify-content:space-between;align-items:center}}.cd-src{{font-size:.65rem;color:var(--muted)}}
.cd-x{{display:none;padding:0 12px 12px;border-top:1px solid var(--border);margin-top:8px}}.cd.open .cd-x{{display:block}}
.xg{{display:grid;grid-template-columns:1fr 1fr;gap:4px}}.xi{{font-size:.7rem}}.xi .l{{color:var(--muted)}}
.v-ok{{color:var(--green)}}.v-warn{{color:var(--orange)}}
.src-note{{font-size:.7rem;color:var(--muted);margin-bottom:14px;padding:10px;background:var(--bg2);border-radius:var(--rs);border:1px solid var(--border)}}
.badges{{display:flex;flex-wrap:wrap;gap:5px;margin-top:10px}}
.bdg{{display:inline-flex;align-items:center;gap:3px;padding:2px 8px;border-radius:14px;font-size:.65rem;font-weight:600;background:var(--card);border:1px solid var(--border)}}
.bdg .n{{background:var(--accent);color:#fff;padding:0 5px;border-radius:8px;font-size:.6rem}}
.distress-only{{}}.new-only,.pool-only,.land-only,.caves-only,.wheaton-only,.soon-only,.rent-only{{display:none}}
body.mode-new .distress-only,body.mode-pool .distress-only,body.mode-land .distress-only,body.mode-caves .distress-only,body.mode-wheaton .distress-only,body.mode-soon .distress-only,body.mode-coming .distress-only,body.mode-rent .distress-only{{display:none}}
body.mode-new .new-only{{display:block}}
body.mode-new .new-only-inline{{display:inline}}
body.mode-new .new-only-flex{{display:flex}}
body.mode-pool .pool-only{{display:block}}
body.mode-pool .pool-only-inline{{display:inline}}
body.mode-pool .pool-only-flex{{display:flex}}
body.mode-land .land-only{{display:block}}
body.mode-land .land-only-inline{{display:inline}}
body.mode-land .land-only-flex{{display:flex}}
body.mode-caves .caves-only{{display:block}}
body.mode-caves .caves-only-inline{{display:inline}}
body.mode-caves .caves-only-flex{{display:flex}}
body.mode-wheaton .wheaton-only{{display:block}}
body.mode-wheaton .wheaton-only-inline{{display:inline}}
body.mode-wheaton .wheaton-only-flex{{display:flex}}
body.mode-soon .soon-only,body.mode-coming .soon-only{{display:block}}
body.mode-soon .soon-only-inline,body.mode-coming .soon-only-inline{{display:inline}}
body.mode-soon .soon-only-flex,body.mode-coming .soon-only-flex{{display:flex}}
body.mode-rent .rent-only{{display:block}}
body.mode-rent .rent-only-inline{{display:inline}}
body.mode-rent .rent-only-flex{{display:flex}}
.new-only-inline,.new-only-flex,.pool-only-inline,.pool-only-flex,.land-only-inline,.land-only-flex,.caves-only-inline,.caves-only-flex,.wheaton-only-inline,.wheaton-only-flex,.soon-only-inline,.soon-only-flex,.rent-only-inline,.rent-only-flex{{display:none}}
@media (max-width:800px){{
  .mode-btn{{padding:6px 10px;font-size:.7rem}}
  .hdr{{position:static}}
  .grid{{grid-template-columns:repeat(auto-fill,minmax(min(100%,320px),1fr))}}
  .tpi{{flex-wrap:wrap}}
  .tpi-a{{min-width:125px}}
  .loc-panel,.ctrls,.sc{{min-width:0}}
}}
</style>
</head>
<body>
<div class="hdr"><div class="hdr-in">
  <div class="hdr-top">
    <h1>Distressed Property Scanner — <span>Illinois</span></h1>
    <div class="hdr-meta">
      <span id="scanStamp">Scan: {html.escape(ts)}</span>
      <strong id="hdrCount">{len(data)} properties</strong>
      <span class="scope-badge distress-only">Configured towns</span>
      <span class="verify-badge distress-only">{verified} verified ({reverified} re-checked)</span>
      <span class="stale-badge" id="staleBadge" hidden></span>
      <span class="new-badge new-only-inline">{len(new_data)} new (last {new_days}d)</span>
      <span class="pool-badge pool-only-inline">{len(pool_data)} pool homes</span>
      <span class="land-badge land-only-inline">{len(land_data)} large tracts</span>
      <span class="caves-badge caves-only-inline">{len(caves_data)} caves/bunkers</span>
      <span class="wheaton-badge wheaton-only-inline">{len(wheaton_data)} Wheaton for sale</span>
      <span class="soon-badge soon-only-inline">{len(soon_data)} coming soon</span>
      <span class="rent-badge rent-only-inline">{len(rent_data)} apartments for rent</span>
    </div>
  </div>
  <div class="badges distress-only" id="hBdg"></div>
</div></div>
<div class="wrap">
  <div class="mode-bar">
    <button type="button" class="mode-btn active" id="modeDistress" onclick="setMode('distress')">Distressed</button>
    <button type="button" class="mode-btn" id="modeNew" onclick="setMode('new')">New to market ({new_days} days)</button>
    <button type="button" class="mode-btn" id="modePool" onclick="setMode('pool')">Homes with pools</button>
    <button type="button" class="mode-btn" id="modeLand" onclick="setMode('land')">Large land ({min_acres:g}+ ac)</button>
    <button type="button" class="mode-btn" id="modeCaves" onclick="setMode('caves')">Caves &amp; bunkers</button>
    <button type="button" class="mode-btn" id="modeWheaton" onclick="setMode('wheaton')">Wheaton for sale</button>
    <button type="button" class="mode-btn" id="modeSoon" onclick="setMode('soon')">Coming soon</button>
    <button type="button" class="mode-btn" id="modeRent" onclick="setMode('rent')">Apartments for Rent</button>
  </div>
  <div class="src-note distress-only">{VERIFIED_NOTE} Run <code>python scan.py --include-optional</code> to refresh. Use <code>--reverify-only</code> for a status-only pass.</div>
  <div class="src-note new-only">{NEW_NOTE.format(days=new_days)}</div>
  <div class="src-note pool-only">{POOL_NOTE}</div>
  <div class="src-note land-only">{LAND_NOTE.format(acres=min_acres, miles=max_miles)}</div>
  <div class="src-note caves-only">{CAVES_NOTE}</div>
  <div class="src-note wheaton-only">{WHEATON_NOTE}</div>
  <div class="src-note soon-only">{SOON_NOTE}</div>
  <div class="src-note rent-only">{RENT_NOTE}</div>
{coverage_note}
  <div class="chg-strip" id="chgStrip"></div>
  <details class="loc-panel" open>
    <summary>Locations</summary>
    <div class="loc-head">
      <div class="loc-actions">
        <button type="button" onclick="setAllTowns(true)">All on</button>
        <button type="button" onclick="setAllTowns(false)">All off</button>
        <button type="button" onclick="invertTowns()">Invert</button>
      </div>
    </div>
    <div class="loc-grid" id="locGrid">{town_toggles}</div>
  </details>
  <div class="ctrls">
    <div class="cg"><label for="fT">Type</label><select id="fT" onchange="go()"><option value="">All</option><option value="SFH">Single Family</option><option value="Condo">Condo</option><option value="Apartment">Apartment</option><option value="Manufactured">Manufactured</option><option value="Land">Land</option><option value="Farm">Farm</option><option value="Multi-Family">Multi-Family</option><option value="Townhome">Townhome</option></select></div>
    <div class="cg new-only"><label for="fBuild">Construction</label><select id="fBuild" onchange="go()"><option value="">All</option><option value="exclude">Exclude new builds</option><option value="only">New builds only</option></select></div>
    <div class="cg pool-only"><label for="fPool">Pool</label><select id="fPool" onchange="go()"><option value="">Private + community</option><option value="private">Private pool</option><option value="community">Community pool</option></select></div>
    <div class="cg land-only"><label for="fAcres">Min acres</label><select id="fAcres" onchange="go()">{acres_options}</select></div>
    <div class="cg land-only"><label for="fMiles">Max miles from LH</label><select id="fMiles" onchange="go()">{miles_options}</select></div>
    <div class="cg land-only"><label for="fLandCity">City</label><select id="fLandCity" onchange="go()"><option value="">All cities</option>{land_city_opts}</select></div>
    <div class="cg caves-only"><label for="fHours">Max drive hr</label><select id="fHours" onchange="go()">{hours_options}</select></div>
    <div class="cg caves-only"><label for="fFeat">Feature</label><select id="fFeat" onchange="go()"><option value="">All</option><option value="Cave">Cave</option><option value="Bunker">Bunker</option><option value="Underground home">Underground home</option><option value="Storm shelter">Storm shelter</option><option value="Cellar">Cellar</option></select></div>
    <div class="cg rent-only"><label for="fRentArea">Area</label><select id="fRentArea" onchange="go()"><option value="">All areas</option>{rent_area_opts}</select></div>
    <div class="cg distress-only"><label for="fD">Distress</label><select id="fD" onchange="go()"><option value="">All</option><option value="foreclosure">Foreclosure / REO</option><option value="auction">Auction</option><option value="short-sale">Short sale</option><option value="estate">Estate / probate</option><option value="as-is">As-Is/Fixer</option><option value="price-reduced">Price Reduced</option><option value="high-dom">High DOM</option><option value="below-market">Below Market</option></select></div>
    <div class="cg distress-only"><label for="fV">Verified</label><select id="fV" onchange="go()"><option value="">All</option><option value="live">Verified Only</option><option value="reverified">Re-verified Only</option></select></div>
    <div class="cg distress-only"><label for="fFresh">Freshness</label><select id="fFresh" onchange="go()"><option value="">All</option><option value="fresh">Fresh only</option><option value="stale">Stale only</option></select></div>
    <div class="cg distress-only cg-check"><label><input type="checkbox" id="fWf" onchange="go()"> Waterfront only</label></div>
    <div class="cg distress-only cg-check"><label><input type="checkbox" id="fExMh" onchange="go()"> Exclude manufactured</label></div>
    <div class="cg distress-only"><label for="fHoa">Max HOA $/mo</label><input type="number" id="fHoa" min="0" step="1" placeholder="No max" onchange="go()"></div>
    <div class="cg no-land"><label for="fBeds">Min beds</label><input type="number" id="fBeds" min="0" step="1" placeholder="Any" onchange="go()"></div>
    <div class="cg no-land"><label for="fDom">Max MLS DOM</label><input type="number" id="fDom" min="0" step="1" placeholder="No max" onchange="go()"></div>
    <div class="cg"><label for="fP">Max Price</label><input type="number" id="fP" placeholder="No max" onchange="go()"></div>
    <div class="cg distress-only"><label for="fS">Min Score</label><select id="fS" onchange="go()"><option value="0">All</option><option value="3">3+</option><option value="4">4+</option><option value="5">5+</option></select></div>
    <div class="cg"><label for="fO">Sort</label><select id="fO" onchange="go()">
      <option value="score" class="sort-distress">Score</option>
      <option value="cut" class="sort-distress">Biggest total cut</option>
      <option value="listed">Newest listed</option>
      <option value="pool" class="sort-pool">Pool type</option>
      <option value="acres" class="sort-land">Acres High</option>
      <option value="ppa-asc" class="sort-land">$/acre Low</option>
      <option value="hours" class="sort-caves">Drive hours</option>
      <option value="dom">MLS days on market</option>
      <option value="elapsed">Days since listed</option>
      <option value="cumulative">Cumulative days on market</option>
      <option value="price-asc">Price Low</option>
      <option value="price-desc">Price High</option>
      <option value="ppsqft-asc">$/sqft Low</option>
      <option value="ppsqft-desc">$/sqft High</option>
    </select></div>
    <div class="cg"><label for="fQ">Search</label><input type="text" id="fQ" placeholder="Address, ZIP, MLS ID…" oninput="scheduleSearch()"></div>
  </div>
  <div class="rc" id="rc" aria-live="polite"></div>
  <div class="view-bar">
    <button type="button" class="view-btn" onclick="clearFilters()">Reset filters</button>
    <button type="button" class="view-btn active" id="btnCards" onclick="setDensity('cards')">Cards</button>
    <button type="button" class="view-btn" id="btnList" onclick="setDensity('list')">List</button>
    <span style="color:var(--muted);font-size:.7rem">|</span>
    <button type="button" class="view-btn active" id="btnGridView" onclick="setView('cards')">Grid</button>
    <button type="button" class="view-btn" id="btnMap" onclick="setView('map')">Map</button>
  </div>
  <div class="stats">
    <div class="sc"><h3 id="sATitle">By Town</h3><table class="st" id="sA"></table></div>
    <div class="sc distress-only"><h3>Distress Types</h3><table class="st" id="sD"></table></div>
    <div class="sc"><h3>Property Types</h3><table class="st" id="sT"></table></div>
  </div>
  <div class="tp" id="tpBox"><h3 id="tpTitle">Top Picks</h3><div id="tpL"></div></div>
  <div id="mapEl"></div>
  <div class="grid" id="grd"></div>
</div>
<script>
const PD={props_json};
const PN={new_json};
const PP={pool_json};
const PL={land_json};
const PC={caves_json};
const PW={wheaton_json};
const PS={soon_json};
const PR={rent_json};
const MODE_STAMPS={embed_json(mode_stamps)};
const STALE_HOURS={stale_hours};
const TAG_GROUPS={embed_json(tag_groups)};
const TOWNS={towns_json};
const NEW_DAYS={new_days};
const MIN_ACRES={min_acres:g}, MAX_MILES={max_miles:g}, MAX_HOURS={max_hours:g};
const CHANGES={changes_json};
// A partial refresh can replace rental rows before the change digest is regenerated.
const rentalRows=new Map(PR.map(row=>[changeKey(row),row]));
const rentRangeChanges=new Map();
for(const change of CHANGES.apartments_rent?.rent_range_changes||[]){{
  const key=changeKey(change);
  const row=rentalRows.get(key);
  if(row&&row.list_price==null&&change.new_min===(row.list_price_min??null)&&change.new_max===(row.list_price_max??null)){{
    rentRangeChanges.set(key,change);
  }}
}}
const LOC_KEY='dps-enabled-towns';
const TC={{'foreclosure':'t-fc','as-is':'t-ai','as is':'t-ai','fixer':'t-ai','price-reduced':'t-pr','high-dom':'t-hd','below-market':'t-d','investor':'t-ai','estate':'t-d'}};
let mode='distress';
let density='cards';
let viewMode='cards';
let changeFilter=null;
let _hashQuiet=false;
let _map=null;
let _markers=null;
let _lastFiltered=[];
function $(id){{return document.getElementById(id)}}
const dollars=new Intl.NumberFormat('en-US',{{maximumFractionDigits:0}});
function fmt(n){{return n==null||!Number.isFinite(Number(n))?'TBD':'$'+dollars.format(n)}}
function e(s){{
  return String(s??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;')
    .replaceAll('"','&quot;').replaceAll("'",'&#39;');
}}
function stale(p){{
  const checked=Date.parse(p.last_seen_active_at||p.verified_at);
  return p.is_stale||!Number.isFinite(checked)||Date.now()-checked>STALE_HOURS*3600000;
}}
function hasSignal(p,signal){{
  const tags=TAG_GROUPS[signal]||[signal];
  return (p.distress_types||[]).some(x=>tags.includes(x.toLowerCase().trim().replaceAll(' ','-')));
}}
let searchTimer;
function scheduleSearch(){{
  clearTimeout(searchTimer);
  searchTimer=setTimeout(go,100);
}}
function safeHttpUrl(u){{
  if(u==null)return'';
  const s=String(u).trim();
  if(!s)return'';
  try{{
    const parsed=new URL(s);
    if((parsed.protocol!=='http:'&&parsed.protocol!=='https:')||parsed.username||parsed.password)return'';
    return parsed.href;
  }}catch(_err){{return'';}}
}}
function tcl(s){{return s>=5?'s-h':s>=3?'s-m':'s-l'}}
function listDate(p){{return (p.listed_local_date||p.list_date||'').toString().slice(0,10)}}
function dateLabel(p){{
  if(p.listing_date_source==='dom')return 'Estimated from DOM';
  if(!listDate(p))return 'Date unknown';
  return (p.listing_date_source==='last_status_change_date'?'Status change ':'Listed ')+listDate(p);
}}
const localTime=new Intl.DateTimeFormat('en-US',{{
  timeZone:'America/Chicago',month:'short',day:'numeric',year:'numeric',
  hour:'numeric',minute:'2-digit',timeZoneName:'short'
}});
function checkedAt(p){{
  const dt=Date.parse(p.verified_at);
  return Number.isFinite(dt)?localTime.format(dt):'N/A';
}}
function ageDays(p){{
  return p.elapsed_listing_days??null;
}}
function marketTime(p){{
  const parts=[];
  if(p.elapsed_listing_days!=null)parts.push(p.elapsed_listing_days+'d since listed');
  if(p.dom!=null)parts.push(p.dom+' MLS DOM');
  if(p.cumulative_dom!=null&&p.cumulative_dom!==p.dom)parts.push(p.cumulative_dom+' cumulative DOM');
  return parts.join(' · ');
}}
function parcelBlock(p){{
  if(!p.parcel_check)return '';
  const link=safeHttpUrl(p.parcel_source_url);
  const pins=(p.parcel_pins||[]).map(x=>e(x)).join(', ');
  const label=({{matched:'PINs matched',partial:'Incomplete PIN coverage',no_pin:'No PIN supplied'}})[p.parcel_check]||p.parcel_check;
  const acres=p.parcel_acres!=null?' · '+e(p.parcel_acres)+' GIS acres':'';
  return `<div class="hist">Parcel check · ${{e(label)}}${{acres}}${{pins?'<br>PIN '+pins:''}}${{link?'<br><a target="_blank" rel="noopener noreferrer" href="'+e(link)+'">County parcel layer</a>':''}}</div>`;
}}
function ppsqft(p){{
  if(p.price_per_sqft!=null&&p.price_per_sqft>0)return p.price_per_sqft;
  if(p.list_price!=null&&p.sqft!=null&&p.sqft>0)return p.list_price/p.sqft;
  return null;
}}
function isLandFarm(p){{
  const t=(p.property_type||'').toLowerCase();
  return t==='land'||t==='farm';
}}
function priceCutAmount(p){{
  if(p.total_reduced!=null&&p.total_reduced>0)return p.total_reduced;
  if(p.original_list_price!=null&&p.list_price!=null&&p.original_list_price>p.list_price){{
    return p.original_list_price-p.list_price;
  }}
  return null;
}}
function askingPrice(p){{
  return mode==='rent'?(p.list_price??p.list_price_min):p.list_price;
}}
function fmtPrice(p){{
  if(mode!=='rent')return fmt(p.list_price);
  if(p.list_price!=null)return fmt(p.list_price)+'/mo';
  const lo=p.list_price_min, hi=p.list_price_max;
  if(lo!=null&&hi!=null)return (lo===hi?fmt(lo):fmt(lo)+'–'+fmt(hi))+'/mo';
  if(lo!=null)return 'From '+fmt(lo)+'/mo';
  return hi!=null?'Up to '+fmt(hi)+'/mo':'TBD';
}}
function priorRentRange(p){{
  if(mode!=='rent')return '';
  const change=rentRangeChanges.get(changeKey(p));
  if(!change)return '';
  return 'Previous advertised range '+fmtPrice({{list_price_min:change.old_min,list_price_max:change.old_max}});
}}
function priceBlock(p){{
  const cut=priceCutAmount(p);
  const showOrig=p.original_list_price!=null&&p.list_price!=null&&p.original_list_price>p.list_price;
  return `<div class="cd-price">${{fmtPrice(p)}}${{showOrig?` <span class="cd-orig">${{fmt(p.original_list_price)}}</span>`:''}}${{cut?` <span class="cd-cut">−${{fmt(cut)}}</span>`:''}}</div>`;
}}
function historyBlock(p){{
  const ph=p.price_history||[];
  const dh=p.dom_history||[];
  let html=parcelBlock(p);
  (p.alternate_listings||[]).forEach(item=>{{
    const href=safeHttpUrl(item.listing_url);
    if(href)html+='<div class="hist"><a target="_blank" rel="noopener noreferrer" href="'+e(href)+'">Alternate listing for this home</a></div>';
  }});
  if(p.listing_transition==='later_listing')html+='<div class="hist">New listing ID · listed '+e(p.days_after_prior_observation)+'d after previous listing last seen on '+e(p.prior_last_seen)+'</div>';
  if(p.listing_transition==='id_change_unconfirmed')html+='<div class="hist">Listing ID changed · relisting unconfirmed</div>';
  if(ph.length){{
    const uniq=[];
    ph.forEach(x=>{{const v=x&&x.v;if(v==null)return;if(!uniq.length||uniq[uniq.length-1]!==v)uniq.push(v);}});
    if(uniq.length)html+=`<div class="hist">Price: ${{uniq.map(v=>fmt(v)).join(' → ')}}</div>`;
  }}
  if(dh.length){{
    const uniq=[];
    dh.forEach(x=>{{const v=x&&x.v;if(v==null)return;if(!uniq.length||uniq[uniq.length-1]!==v)uniq.push(v);}});
    if(uniq.length)html+=`<div class="hist">Prior MLS DOM: ${{uniq.map(v=>e(String(v))).join(' → ')}}</div>`;
  }}
  return html;
}}
function lakeBadges(p){{
  const bits=[];
  if(p.waterfront)bits.push('<span class="t t-wf">Waterfront</span>');
  if(p.manufactured)bits.push('<span class="t t-mh">Manufactured</span>');
  if(p.hoa_fee!=null&&p.hoa_fee!=='')bits.push(`<span class="t t-hoa">HOA ${{fmt(p.hoa_fee)}}/mo</span>`);
  if(p.lot_rent_monthly!=null&&p.lot_rent_monthly!=='')bits.push(`<span class="t t-hoa">Lot rent ${{fmt(p.lot_rent_monthly)}}/mo</span>`);
  if(p.subdivision)bits.push(`<span class="t t-sub">${{e(p.subdivision)}}</span>`);
  return bits.join('');
}}
function approxBadge(p){{
  if(p.coords_source==='city_center')return'<span class="t t-approx">Approx location</span>';
  return p.needs_review?'<span class="t t-approx">Review</span>':'';
}}
function reviewBadges(p){{
  const staleBadge=stale(p)?'<span class="t t-approx">Stale or undated</span>':'';
  const construction=p.is_new_construction?'<span class="t t-new">New construction</span>':'';
  const transition=p.listing_transition?'<span class="t t-new">'+(p.listing_transition==='later_listing'?'Later listing':'ID changed')+'</span>':'';
  return staleBadge+construction+transition+approxBadge(p);
}}
function photoHtml(p, fallback){{
  const src=safeHttpUrl(p.photo_url);
  if(src)return`<img class="cd-img" referrerpolicy="no-referrer" alt="" src="${{e(src)}}" loading="lazy" onerror="this.outerHTML='<div class=cd-ph>${{fallback}}</div>'">`;
  return`<div class="cd-ph">${{fallback}}</div>`;
}}
function fullAddr(p){{
  return [p.address,p.city||p.nearest_target,p.state||'IL',p.zip].filter(Boolean).join(' ');
}}
function googleUrl(p){{
  if(p.google_url)return p.google_url;
  const q=fullAddr(p)+(mode==='rent'?' apartment for rent':' for sale');
  return 'https://www.google.com/search?q='+encodeURIComponent(q);
}}
function zillowUrl(p){{
  if(p.zillow_url)return p.zillow_url;
  const suffix=mode==='rent'?'_rental/':'_rb/';
  return 'https://www.zillow.com/homes/'+encodeURIComponent(fullAddr(p))+suffix;
}}
function redfinUrl(p){{
  if(p.redfin_url)return p.redfin_url;
  return 'https://www.redfin.com/stingray/do/location-search?location='+encodeURIComponent(fullAddr(p));
}}
function landwatchUrl(p){{
  if(p.landwatch_url)return p.landwatch_url;
  const q=(p.city||p.nearest_target||'')+' IL land for sale '+(p.acres?p.acres+' acres':'20+ acres');
  return 'https://www.landwatch.com/search?q='+encodeURIComponent(q);
}}
function loaUrl(p){{
  if(p.lands_of_america_url)return p.lands_of_america_url;
  return 'https://www.landsofamerica.com/search/?q='+encodeURIComponent((p.city||p.nearest_target||'')+', IL');
}}
function ppa(p){{
  if(p.price_per_acre!=null&&p.price_per_acre>0)return p.price_per_acre;
  if(p.list_price!=null&&p.acres!=null&&p.acres>0)return p.list_price/p.acres;
  return null;
}}
function linkButtons(p){{
  const z=safeHttpUrl(zillowUrl(p)), g=safeHttpUrl(googleUrl(p)), r=safeHttpUrl(redfinUrl(p)), rd=safeHttpUrl(p.listing_url||'');
  const asr=safeHttpUrl(p.assessor_url||''), parcel=safeHttpUrl(p.parcel_search_url||'');
  const landExtra=mode==='land'?`${{safeHttpUrl(landwatchUrl(p))?`<a href="${{e(safeHttpUrl(landwatchUrl(p)))}}" target="_blank" rel="noopener noreferrer" class="vb vb-sm">LandWatch</a>`:''}}
    ${{safeHttpUrl(loaUrl(p))?`<a href="${{e(safeHttpUrl(loaUrl(p)))}}" target="_blank" rel="noopener noreferrer" class="vb vb-sm">LOA</a>`:''}}`:'';
  return `<div class="link-row" onclick="event.stopPropagation()">
    ${{z?`<a href="${{e(z)}}" target="_blank" rel="noopener noreferrer" class="vb">Zillow →</a>`:''}}
    ${{g?`<a href="${{e(g)}}" target="_blank" rel="noopener noreferrer" class="vb vb-sm">Google</a>`:''}}
    ${{r?`<a href="${{e(r)}}" target="_blank" rel="noopener noreferrer" class="vb vb-sm">Redfin</a>`:''}}
    ${{landExtra}}
    ${{rd?`<a href="${{e(rd)}}" target="_blank" rel="noopener noreferrer" class="vb vb-sm" title="May be blocked by Realtor.com">Realtor</a>`:''}}
    ${{asr?`<a href="${{e(asr)}}" target="_blank" rel="noopener noreferrer" class="vb vb-sm">Assessor</a>`:''}}
    ${{parcel?`<a href="${{e(parcel)}}" target="_blank" rel="noopener noreferrer" class="vb vb-sm">Parcel</a>`:''}}
  </div>`;
}}
function linkButtonsCompact(p){{
  const z=safeHttpUrl(zillowUrl(p)), g=safeHttpUrl(googleUrl(p));
  const asr=safeHttpUrl(p.assessor_url||''), parcel=safeHttpUrl(p.parcel_search_url||'');
  if(mode==='land'){{
    const lw=safeHttpUrl(landwatchUrl(p));
    return `<span class="link-row" onclick="event.stopPropagation()">
      ${{z?`<a href="${{e(z)}}" target="_blank" rel="noopener noreferrer" class="vb">Zillow →</a>`:''}}
      ${{lw?`<a href="${{e(lw)}}" target="_blank" rel="noopener noreferrer" class="vb vb-sm">LandWatch</a>`:''}}
      ${{asr?`<a href="${{e(asr)}}" target="_blank" rel="noopener noreferrer" class="vb vb-sm">Assessor</a>`:''}}
      ${{parcel?`<a href="${{e(parcel)}}" target="_blank" rel="noopener noreferrer" class="vb vb-sm">Parcel</a>`:''}}
    </span>`;
  }}
  return `<span class="link-row" onclick="event.stopPropagation()">
    ${{z?`<a href="${{e(z)}}" target="_blank" rel="noopener noreferrer" class="vb">Zillow →</a>`:''}}
    ${{g?`<a href="${{e(g)}}" target="_blank" rel="noopener noreferrer" class="vb vb-sm">Google</a>`:''}}
    ${{asr?`<a href="${{e(asr)}}" target="_blank" rel="noopener noreferrer" class="vb vb-sm">Assessor</a>`:''}}
    ${{parcel?`<a href="${{e(parcel)}}" target="_blank" rel="noopener noreferrer" class="vb vb-sm">Parcel</a>`:''}}
  </span>`;
}}
function enabledTowns(){{
  return new Set([...document.querySelectorAll('.loc-cb:checked')].map(cb=>cb.value));
}}
function syncTownVisuals(){{
  document.querySelectorAll('.loc-toggle').forEach(el=>{{
    const on=el.querySelector('.loc-cb').checked;
    el.classList.toggle('off', !on);
  }});
}}
function saveTownPrefs(){{
  try{{
    localStorage.setItem(LOC_KEY, JSON.stringify([...enabledTowns()]));
  }}catch(_err){{}}
}}
function loadTownPrefs(){{
  try{{
    const raw=localStorage.getItem(LOC_KEY);
    if(!raw)return;
    const saved=new Set(JSON.parse(raw));
    const known=TOWNS.filter(t=>saved.has(t));
    if(!known.length && saved.size){{
      return;
    }}
    if(!known.length)return;
    document.querySelectorAll('.loc-cb').forEach(cb=>{{
      cb.checked=saved.has(cb.value);
    }});
  }}catch(_err){{}}
}}
function onTownToggle(){{
  syncTownVisuals();
  saveTownPrefs();
  go();
}}
function setAllTowns(on){{
  document.querySelectorAll('.loc-cb').forEach(cb=>{{cb.checked=!!on}});
  onTownToggle();
}}
function invertTowns(){{
  document.querySelectorAll('.loc-cb').forEach(cb=>{{cb.checked=!cb.checked}});
  onTownToggle();
}}
function currentData(){{
  if(mode==='new')return PN;
  if(mode==='pool')return PP;
  if(mode==='land')return PL;
  if(mode==='caves')return PC;
  if(mode==='wheaton')return PW;
  if(mode==='soon'||mode==='coming')return PS;
  if(mode==='rent')return PR;
  return PD;
}}
function isAllOrNothingMode(){{
  return mode==='land'||mode==='caves'||mode==='wheaton'||mode==='rent';
}}
function modeSupportsMap(){{
  return currentData().some(p=>(p.lat??p.latitude)!=null&&(p.lon??p.lng??p.longitude)!=null);
}}
function setDensity(d, fromHash){{
  density=d==='list'?'list':'cards';
  document.body.classList.toggle('view-list', density==='list');
  $('btnCards').classList.toggle('active', density==='cards');
  $('btnList').classList.toggle('active', density==='list');
  if(viewMode==='map')setView('cards', true);
  if(!fromHash)writeHash();
  go();
}}
function setView(v, quiet){{
  if(v==='map'&&!modeSupportsMap())v='cards';
  viewMode=v==='map'?'map':'cards';
  document.body.classList.toggle('view-map', viewMode==='map');
  $('btnMap').classList.toggle('active', viewMode==='map');
  $('btnGridView').classList.toggle('active', viewMode==='cards');
  document.body.classList.toggle('view-list',viewMode!=='map'&&density==='list');
  if(viewMode==='map')renderMap(_lastFiltered);
  else if(!quiet)go();
  if(!quiet)writeHash();
}}
function ensureMap(){{
  if(_map)return;
  if(typeof L==='undefined'){{
    $('mapEl').textContent='Map unavailable. Use Grid to view the listings.';
    return;
  }}
  _map=L.map('mapEl');
  L.tileLayer('https://{{s}}.tile.openstreetmap.org/{{z}}/{{x}}/{{y}}.png',{{
    maxZoom:19,
    attribution:'&copy; OpenStreetMap'
  }}).addTo(_map);
  _markers=L.layerGroup().addTo(_map);
}}
function renderMap(list){{
  if(viewMode!=='map'||!modeSupportsMap())return;
  ensureMap();
  if(!_map)return;
  _markers.clearLayers();
  const pts=[];
  (list||[]).forEach((p,i)=>{{
    const lat=p.lat!=null?p.lat:p.latitude;
    const lon=p.lon!=null?p.lon:(p.lng!=null?p.lng:p.longitude);
    if(lat==null||lon==null||!Number.isFinite(+lat)||!Number.isFinite(+lon)||Math.abs(lat)>90||Math.abs(lon)>180)return;
    const m=L.marker([+lat,+lon]);
    const z=safeHttpUrl(zillowUrl(p));
    const label=e(p.address||'Listing');
    m.bindPopup(`<strong>${{label}}</strong><br>${{reviewBadges(p)}} ${{fmtPrice(p)}}${{z?`<br><a href="${{e(z)}}" target="_blank" rel="noopener noreferrer">Zillow</a>`:''}}`);
    m.addTo(_markers);
    pts.push([+lat,+lon]);
  }});
  setTimeout(()=>{{
    _map.invalidateSize();
    if(pts.length){{_map.fitBounds(pts,{{padding:[24,24]}});}}
    else{{_map.setView([41.62,-88.66],9);}}
  }},50);
}}
function clearFilters(){{
  changeFilter=null;
  ['fT','fD','fV','fFresh','fBuild','fPool','fFeat','fQ','fP','fBeds','fDom','fHoa'].forEach(id=>{{const el=$(id);if(el)el.value='';}});
  if($('fS'))$('fS').value='0';
  $('fAcres').value=String(MIN_ACRES);
  $('fMiles').value=String(MAX_MILES);
  if($('fLandCity'))$('fLandCity').value='';
  if($('fRentArea'))$('fRentArea').value='';
  $('fHours').value=String(MAX_HOURS);
  $('fO').value=defaultSort(mode);
  if($('fWf'))$('fWf').checked=false;
  if($('fExMh'))$('fExMh').checked=false;
  renderChanges();
  setAllTowns(true);
}}
const CHANGE_KEYS={{
  new:'new_listings', pool:'pool_listings', land:'large_land', caves:'caves_listings',
  wheaton:'wheaton_listings', soon:'coming_soon', rent:'apartments_rent'
}};
function currentChanges(){{
  return mode==='distress'?CHANGES:(CHANGES[CHANGE_KEYS[mode]]||{{}});
}}
function changeKey(p){{
  if(p.property_id)return 'id:'+String(p.property_id);
  return 'address:'+JSON.stringify([p.address,p.city]);
}}
function applyChangeFilter(kind){{
  changeFilter=changeFilter===kind?null:kind;
  renderChanges();
  go();
}}
function renderChanges(){{
  const box=$('chgStrip');
  const changes=currentChanges();
  const neu=changes.newly_active||[], cuts=changes.price_cuts||[];
  const rem=changes.removed||changes.removed_or_inactive||[];
  const ranges=mode==='rent'?[...rentRangeChanges.values()]:[];
  if(!neu.length&&!rem.length&&!cuts.length&&!ranges.length){{box.style.display='none';return;}}
  const chip=(kind,label,count)=>`<button type="button" class="chg-chip${{changeFilter===kind?' active':''}}" aria-pressed="${{changeFilter===kind}}" onclick="applyChangeFilter('${{kind}}')">${{label}} (${{count}})</button>`;
  const samples=[...neu,...cuts,...ranges].slice(0,5).map(p=>e(p.address)).join(', ');
  box.style.display='block';
  box.innerHTML='<strong>Since previous scan of this view</strong> · '+
    chip('new','Added',neu.length)+` · ${{rem.length}} left this view · `+chip('cuts','Price cuts',cuts.length)+
    (ranges.length?' · '+chip('ranges','Rent ranges changed',ranges.length):'')+
    (samples?` <span class="chg-samples">· ${{samples}}</span>`:'');
}}
function writeHash(){{
  if(_hashQuiet)return;
  const p=new URLSearchParams();
  p.set('mode', mode);
  if(changeFilter)p.set('change',changeFilter);
  if(density==='list')p.set('density','list');
  if(viewMode==='map')p.set('view','map');
  const towns=[...enabledTowns()];
  if(towns.length<TOWNS.length)p.set('towns', towns.join(','));
  const map=[['type','fT'],['distress','fD'],['verified','fV'],['fresh','fFresh'],['pool','fPool'],['build','fBuild'],['acres','fAcres'],['miles','fMiles'],['landCity','fLandCity'],['rentArea','fRentArea'],['hours','fHours'],['feat','fFeat'],['price','fP'],['score','fS'],['beds','fBeds'],['dom','fDom'],['hoa','fHoa'],['sort','fO'],['q','fQ']];
  map.forEach(([k,id])=>{{
    const el=$(id); if(!el)return;
    const v=(el.value||'').trim();
    if(!v||(k==='score'&&v==='0'))return;
    if(k==='acres'&&mode!=='land')return;
    if(k==='miles'&&(mode!=='land'||Number(v)===MAX_MILES))return;
    if(k==='landCity'&&mode!=='land')return;
    if(k==='rentArea'&&mode!=='rent')return;
    if(k==='build'&&mode!=='new')return;
    if(k==='pool'&&mode!=='pool')return;
    if((k==='hours'||k==='feat')&&mode!=='caves')return;
    if(k==='hours'&&Number(v)===MAX_HOURS)return;
    if((k==='distress'||k==='verified'||k==='fresh'||k==='score'||k==='hoa')&&mode!=='distress')return;
    p.set(k,v);
  }});
  if(mode==='distress'&&$('fWf')&&$('fWf').checked)p.set('wf','1');
  if(mode==='distress'&&$('fExMh')&&$('fExMh').checked)p.set('exMh','1');
  const next='#'+p.toString();
  if(location.hash!==next){{
    try{{history.replaceState(null,'',next);}}catch(_err){{/* Local file previews may disallow history changes. */}}
  }}
}}
function applyHash(){{
  const raw=location.hash.replace(/^#/,'');
  if(!raw)return false;
  const p=new URLSearchParams(raw);
  _hashQuiet=true;
  try{{
    const m=p.get('mode');
    const towns=p.get('towns');
    if(towns!==null){{
      const want=new Set(towns.split(',').map(s=>s.trim()).filter(Boolean));
      document.querySelectorAll('.loc-cb').forEach(cb=>{{cb.checked=want.has(cb.value)}});
      syncTownVisuals();
    }}
    const setIf=(id,key)=>{{const el=$(id); if(el&&p.has(key))el.value=p.get(key);}};
    setIf('fT','type'); setIf('fD','distress'); setIf('fV','verified'); setIf('fFresh','fresh');
    setIf('fBuild','build'); setIf('fPool','pool'); setIf('fAcres','acres'); setIf('fMiles','miles'); setIf('fLandCity','landCity'); setIf('fRentArea','rentArea');
    setIf('fHours','hours'); setIf('fFeat','feat');
    setIf('fP','price'); setIf('fS','score'); setIf('fHoa','hoa');
    setIf('fBeds','beds'); setIf('fDom','dom'); setIf('fO','sort'); setIf('fQ','q');
    if($('fWf'))$('fWf').checked=p.get('wf')==='1';
    if($('fExMh'))$('fExMh').checked=p.get('exMh')==='1';
    if(p.get('density')==='list'){{density='list';document.body.classList.add('view-list');$('btnCards').classList.remove('active');$('btnList').classList.add('active');}}
    const requested=['distress','new','pool','land','caves','wheaton','soon','coming','rent'].includes(m)?m:'distress';
    if(!p.has('sort'))$('fO').value=defaultSort(requested);
    setMode(requested,true,p.get('change'));
    if(p.get('view')==='map')setView('map',true);
  }}finally{{_hashQuiet=false;}}
  return true;
}}
function defaultSort(m){{
  return {{distress:'score',pool:'pool',land:'acres',caves:'hours',rent:'price-asc'}}[m]||'listed';
}}
function toggleCard(card){{
  const expanded=card.classList.toggle('open');
  card.querySelector('button.cd-addr').setAttribute('aria-expanded',String(expanded));
}}
function setMode(m, fromHash, requestedChange){{
  mode=(m==='coming')?'soon':m;
  document.body.classList.toggle('mode-new', mode==='new');
  document.body.classList.toggle('mode-pool', mode==='pool');
  document.body.classList.toggle('mode-land', mode==='land');
  document.body.classList.toggle('mode-caves', mode==='caves');
  document.body.classList.toggle('mode-wheaton', mode==='wheaton');
  document.body.classList.toggle('mode-soon', mode==='soon');
  document.body.classList.toggle('mode-coming', mode==='soon');
  document.body.classList.toggle('mode-rent', mode==='rent');
  $('modeDistress').classList.toggle('active', mode==='distress');
  $('modeNew').classList.toggle('active', mode==='new');
  $('modePool').classList.toggle('active', mode==='pool');
  $('modeLand').classList.toggle('active', mode==='land');
  $('modeCaves').classList.toggle('active', mode==='caves');
  $('modeWheaton').classList.toggle('active', mode==='wheaton');
  $('modeSoon').classList.toggle('active', mode==='soon');
  $('modeRent').classList.toggle('active', mode==='rent');
  document.querySelectorAll('.mode-btn').forEach(button=>{{
    button.setAttribute('aria-pressed', String(button.classList.contains('active')));
  }});
  const sort=$('fO');
  $('tpBox').classList.remove('new-mode','pool-mode','land-mode','caves-mode','wheaton-mode','soon-mode','rent-mode');
  const validChange=['new','cuts'].includes(requestedChange)||
    (mode==='rent'&&requestedChange==='ranges'&&rentRangeChanges.size);
  changeFilter=validChange?requestedChange:null;
  $('scanStamp').textContent='Scan: '+MODE_STAMPS[mode];
  const staleCount=currentData().filter(stale).length;
  $('staleBadge').hidden=staleCount===0;
  $('staleBadge').textContent=staleCount+' stale or undated';
  renderChanges();
  if(!fromHash){{
    if(mode==='new'||mode==='wheaton'){{
      density='list';
      document.body.classList.add('view-list');
      $('btnCards').classList.remove('active');
      $('btnList').classList.add('active');
    }}else if(density==='list'&&mode!=='new'&&mode!=='wheaton'){{
      /* keep user density unless switching into default-list modes above */
    }}
  }}
  if(mode==='new'){{
    if(!fromHash&&(sort.value==='score'||sort.value==='cut'||sort.value==='pool'||sort.value==='acres'||sort.value==='ppa-asc'||sort.value==='hours'))sort.value='listed';
    $('tpTitle').textContent='Recent activity';
    $('tpBox').classList.add('new-mode');
    $('hdrCount').textContent=PN.length+' new listings';
  }}else if(mode==='pool'){{
    if(!fromHash)sort.value='pool';
    $('tpTitle').textContent='Homes with pools';
    $('tpBox').classList.add('pool-mode');
    $('hdrCount').textContent=PP.length+' pool homes';
  }}else if(mode==='land'){{
    if(!fromHash)sort.value='acres';
    $('tpTitle').textContent='Land and farms';
    $('tpBox').classList.add('land-mode');
    $('hdrCount').textContent=PL.length+' large tracts';
  }}else if(mode==='caves'){{
    if(!fromHash)sort.value='hours';
    $('tpTitle').textContent='Caves and bunkers';
    $('tpBox').classList.add('caves-mode');
    $('hdrCount').textContent=PC.length+' caves/bunkers';
  }}else if(mode==='wheaton'){{
    if(!fromHash)sort.value='listed';
    $('tpTitle').textContent='Wheaton listings';
    $('tpBox').classList.add('wheaton-mode');
    $('hdrCount').textContent=PW.length+' Wheaton for sale';
  }}else if(mode==='soon'){{
    if(!fromHash)sort.value='listed';
    $('tpTitle').textContent='Coming soon';
    $('tpBox').classList.add('soon-mode');
    $('hdrCount').textContent=PS.length+' coming soon';
  }}else if(mode==='rent'){{
    if(!fromHash)sort.value='price-asc';
    $('tpTitle').textContent='Apartments for rent';
    $('tpBox').classList.add('rent-mode');
    $('hdrCount').textContent=PR.length+' apartments for rent';
  }}else{{
    if(!fromHash&&(sort.value==='listed'||sort.value==='pool'||sort.value==='acres'||sort.value==='ppa-asc'||sort.value==='hours'))sort.value='score';
    $('tpTitle').textContent='Top Picks';
    $('hdrCount').textContent=PD.length+' properties';
  }}
  if(viewMode==='map'&&!modeSupportsMap())setView('cards',true);
  if(viewMode==='map')document.body.classList.remove('view-list');
  $('btnMap').style.display=modeSupportsMap()?'':'none';
  go();
}}
function renderStats(rows){{
  const areas=new Map(), tags=new Map(), types=new Map();
  const inc=(map,key)=>map.set(key,(map.get(key)||0)+1);
  rows.forEach(p=>{{
    const town=(isAllOrNothingMode()?p.city:p.nearest_target)||p.nearest_target||'Unknown';
    const a=areas.get(town)||{{count:0,total:0,prices:0,days:0,doms:0}};
    a.count++;
    const price=askingPrice(p);
    if(Number.isFinite(price)){{a.total+=price;a.prices++;}}
    if(Number.isFinite(p.dom)){{a.days+=p.dom;a.doms++;}}
    areas.set(town,a);
    inc(types,p.property_type||'Unknown');
    if(mode==='distress')new Set(p.distress_types||[]).forEach(tag=>inc(tags,tag));
  }});
  $('sATitle').textContent=(isAllOrNothingMode()?'By city':'By town')+
    (mode==='rent'?' · Avg starting rent · Avg MLS DOM':' · Avg price · Avg MLS DOM');
  $('sA').innerHTML=[...areas].sort(([a],[b])=>a.localeCompare(b)).map(([town,a])=>
    `<tr><td>${{e(town)}}</td><td>${{a.count}}</td><td>${{a.prices?fmt(a.total/a.prices):'—'}}</td><td>${{a.doms?Math.round(a.days/a.doms):'—'}}</td></tr>`
  ).join('')||'<tr><td colspan="4">No matches</td></tr>';
  const ranked=map=>[...map].sort((a,b)=>b[1]-a[1]||a[0].localeCompare(b[0]));
  const counts=map=>ranked(map).map(([k,v])=>`<tr><td>${{e(k)}}</td><td>${{v}}</td></tr>`).join('')||'<tr><td colspan="2">—</td></tr>';
  $('sT').innerHTML=counts(types);
  if(mode==='distress'){{
    $('sD').innerHTML=counts(tags);
    $('hBdg').innerHTML=ranked(tags).slice(0,12).map(([tag,n])=>`<span class="bdg">${{e(tag)}}<span class="n">${{n}}</span></span>`).join('');
  }}
}}
function go(){{
  const P=currentData();
  let f=[...P];
  const towns=enabledTowns();
  const t=$('fT').value,d=$('fD').value,v=$('fV').value,fr=$('fFresh').value,pt=$('fPool').value,minAc=parseFloat($('fAcres').value)||MIN_ACRES,mp=parseFloat($('fP').value)||Infinity,ms=parseInt($('fS').value)||0,o=$('fO').value,q=$('fQ').value.toLowerCase().trim();
  const minBeds=parseFloat(($('fBeds')||{{}}).value);
  const maxDom=parseFloat(($('fDom')||{{}}).value);
  const maxHours=parseFloat($('fHours').value)||MAX_HOURS;
  const feat=($('fFeat')||{{}}).value||'';
  const maxMiles=parseFloat($('fMiles').value)||MAX_MILES;
  const landCity=($('fLandCity')||{{}}).value||'';
  const rentArea=($('fRentArea')||{{}}).value||'';
  const maxHoa=parseFloat(($('fHoa')||{{}}).value);
  const wfOnly=$('fWf')&&$('fWf').checked;
  const exMh=$('fExMh')&&$('fExMh').checked;
  if(!isAllOrNothingMode())f=f.filter(p=>towns.has(p.nearest_target));
  if(t)f=f.filter(p=>p.property_type===t);
  if(mode==='distress'){{
    if(v==='live')f=f.filter(p=>(p.verification_source||'').includes('realtor.com'));
    if(v==='reverified')f=f.filter(p=>p.verification_source==='realtor.com-reverified');
    if(fr==='fresh')f=f.filter(p=>!stale(p));
    if(fr==='stale')f=f.filter(stale);
    if(d)f=f.filter(p=>hasSignal(p,d));
    if(ms)f=f.filter(p=>p.distress_score>=ms);
    if(wfOnly)f=f.filter(p=>!!p.waterfront);
    if(exMh)f=f.filter(p=>!p.manufactured&&(p.property_type||'')!=='Manufactured');
    if(!Number.isNaN(maxHoa))f=f.filter(p=>p.hoa_fee==null||p.hoa_fee<=maxHoa);
  }}
  if(changeFilter){{
    const changes=currentChanges();
    const matches=changeFilter==='new'?changes.newly_active:
      changeFilter==='ranges'?[...rentRangeChanges.values()]:changes.price_cuts;
    const ids=new Set((matches||[]).map(changeKey));
    f=f.filter(p=>ids.has(changeKey(p)));
  }}
  if(mode==='new'&&$('fBuild').value){{
    const only=$('fBuild').value==='only';
    f=f.filter(p=>Boolean(p.is_new_construction)===only);
  }}
  if(mode==='pool'&&pt)f=f.filter(p=>(p.pool_type||'').toLowerCase().includes(pt));
  if(mode==='land'){{
    f=f.filter(p=>(p.acres||0)>=minAc);
    f=f.filter(p=>p.miles_from_lake_holiday==null||p.miles_from_lake_holiday<=maxMiles);
    if(landCity)f=f.filter(p=>(p.city||p.nearest_target||'')===landCity);
  }}
  if(mode==='caves'){{
    f=f.filter(p=>(p.drive_hours_from_60189??99)<=maxHours);
    if(feat)f=f.filter(p=>(p.feature_type||'')===feat);
  }}
  if(mode==='rent'&&rentArea){{
    f=f.filter(p=>(p.rent_area||p.nearest_target||'')===rentArea);
  }}
  if(mode!=='land'&&mode!=='caves'&&!Number.isNaN(minBeds))f=f.filter(p=>p.beds!=null&&p.beds>=minBeds);
  if(mode!=='land'&&mode!=='caves'&&!Number.isNaN(maxDom))f=f.filter(p=>p.dom!=null&&p.dom<=maxDom);
  if(mp<Infinity)f=f.filter(p=>askingPrice(p)!=null&&askingPrice(p)<=mp);
  if(q)f=f.filter(p=>([p.address,p.city,p.state,p.zip,p.county,p.nearest_target,p.property_id,p.listing_id,...(p.parcel_pins||[])].join(' ')+' '+(p.notes||'')+' '+(p.distress_types||[]).join(' ')+' '+(p.pool_evidence||[]).join(' ')+' '+(p.land_evidence||[]).join(' ')+' '+(p.cave_evidence||[]).join(' ')+' '+(p.feature_type||'')+' '+(p.city||'')+' '+(p.subdivision||'')).toLowerCase().includes(q));
  f.sort((a,b)=>{{
    switch(o){{
      case'score':{{
        const ha=isLandFarm(a)?1:0, hb=isLandFarm(b)?1:0;
        if(ha!==hb)return ha-hb;
        return(b.distress_score||0)-(a.distress_score||0)||(b.dom||0)-(a.dom||0);
      }}
      case'cut':return(priceCutAmount(b)||0)-(priceCutAmount(a)||0)||(b.distress_score||0)-(a.distress_score||0);
      case'listed':{{
        const da=listDate(a),db=listDate(b);
        if(db!==da)return db.localeCompare(da);
        return (ageDays(a)??99)-(ageDays(b)??99);
      }}
      case'price-asc':return(askingPrice(a)??Infinity)-(askingPrice(b)??Infinity);
      case'price-desc':return(askingPrice(b)??0)-(askingPrice(a)??0);
      case'ppsqft-asc':return(ppsqft(a)??1e9)-(ppsqft(b)??1e9);
      case'ppsqft-desc':return(ppsqft(b)??0)-(ppsqft(a)??0);
      case'elapsed':return(b.elapsed_listing_days??-1)-(a.elapsed_listing_days??-1);
      case'cumulative':return(b.cumulative_dom??-1)-(a.cumulative_dom??-1);
      case'dom':return(b.dom??-1)-(a.dom??-1);
      case'acres':return(b.acres||0)-(a.acres||0)||(a.list_price||1e9)-(b.list_price||1e9);
      case'ppa-asc':return(ppa(a)??1e9)-(ppa(b)??1e9);
      case'hours':return(a.drive_hours_from_60189??99)-(b.drive_hours_from_60189??99)||(a.list_price||1e9)-(b.list_price||1e9);
      case'pool':{{
        const rank={{'Private + Community':0,'Private':1,'Community':2}};
        return(rank[a.pool_type]??9)-(rank[b.pool_type]??9)||(a.list_price||1e9)-(b.list_price||1e9);
      }}
      default:return 0;
    }}
  }});
  _lastFiltered=f;
  renderStats(f);
  const label=mode==='new'?`new (last ${{NEW_DAYS}}d)`:mode==='pool'?'pool homes':mode==='land'?'large tracts':mode==='caves'?'caves/bunkers':mode==='wheaton'?'Wheaton for sale':(mode==='soon'||mode==='coming')?'coming soon':mode==='rent'?'apartments for rent':'properties';
  if(mode==='land'){{
    $('rc').innerHTML=`<strong>${{f.length}}</strong> of ${{P.length}} ${{label}} · within ${{maxMiles}} mi of Lake Holiday`;
  }}else if(mode==='caves'){{
    $('rc').innerHTML=`<strong>${{f.length}}</strong> of ${{P.length}} ${{label}} · drive hours from ZIP 60189 (approx)`;
  }}else if(mode==='wheaton'){{
    $('rc').innerHTML=`<strong>${{f.length}}</strong> of ${{P.length}} ${{label}} · Wheaton, IL (60187 / 60189)`;
  }}else if(mode==='soon'||mode==='coming'){{
    $('rc').innerHTML=`<strong>${{f.length}}</strong> of ${{P.length}} ${{label}} · pre-market / coming soon`;
  }}else if(mode==='rent'){{
    $('rc').innerHTML=`<strong>${{f.length}}</strong> of ${{P.length}} ${{label}} · Wheaton + Somonauk / Lake Holiday · monthly rent`;
  }}else{{
    const onCount=towns.size;
    $('rc').innerHTML=`<strong>${{f.length}}</strong> of ${{P.length}} ${{label}} · <strong>${{onCount}}</strong>/${{TOWNS.length}} locations on`;
  }}
  if(mode==='new'){{
    $('tpL').innerHTML=f.slice(0,8).map(p=>`<div class="tpi"><div class="tpi-s s-new">${{e(ageDays(p)??'—')}}</div><div class="tpi-a">${{e(p.address)}} · ${{e(p.nearest_target)}} · ${{e(dateLabel(p))}}</div><div class="tpi-p">${{fmt(p.list_price)}}</div>${{linkButtonsCompact(p)}}</div>`).join('')||'<div class="tpi"><div class="tpi-a">No new listings yet. Run the new-listings scan.</div></div>';
  }}else if(mode==='pool'){{
    $('tpL').innerHTML=f.slice(0,8).map(p=>`<div class="tpi"><div class="tpi-s s-pool">🏊</div><div class="tpi-a">${{e(p.address)}} · ${{e(p.nearest_target)}} · ${{e(p.pool_type)}}</div><div class="tpi-p">${{fmt(p.list_price)}}</div>${{linkButtonsCompact(p)}}</div>`).join('')||'<div class="tpi"><div class="tpi-a">No pool homes in the enabled locations.</div></div>';
  }}else if(mode==='land'){{
    $('tpL').innerHTML=f.slice(0,8).map(p=>`<div class="tpi"><div class="tpi-s s-land">${{Math.round(p.acres||0)}}</div><div class="tpi-a">${{e(p.address)}} · ${{e(p.city||p.nearest_target)}} · ${{e(p.miles_from_lake_holiday)}} mi</div><div class="tpi-p">${{fmt(p.list_price)}}</div>${{linkButtonsCompact(p)}}</div>`).join('')||'<div class="tpi"><div class="tpi-a">No large tracts within the current mile filter.</div></div>';
  }}else if(mode==='caves'){{
    $('tpL').innerHTML=f.slice(0,8).map(p=>`<div class="tpi"><div class="tpi-s s-caves">${{e(p.drive_hours_from_60189!=null?p.drive_hours_from_60189:'—')}}</div><div class="tpi-a">${{e(p.address)}} · ${{e(p.city)}} ${{e(p.state)}} · ${{e(p.feature_type)}}</div><div class="tpi-p">${{fmt(p.list_price)}}</div>${{linkButtonsCompact(p)}}</div>`).join('')||'<div class="tpi"><div class="tpi-a">No cave/bunker listings in the current drive-hour filter. Run <code>python scan.py --caves-only</code>.</div></div>';
  }}else if(mode==='wheaton'){{
    $('tpL').innerHTML=f.slice(0,8).map(p=>`<div class="tpi"><div class="tpi-s s-wheaton">${{e(ageDays(p)??'—')}}</div><div class="tpi-a">${{e(p.address)}} · ${{e(dateLabel(p))}} · ${{e(p.property_type||'')}}</div><div class="tpi-p">${{fmt(p.list_price)}}</div>${{linkButtonsCompact(p)}}</div>`).join('')||'<div class="tpi"><div class="tpi-a">No Wheaton listings yet. Run <code>python scan.py --wheaton-only</code>.</div></div>';
  }}else if(mode==='soon'||mode==='coming'){{
    $('tpL').innerHTML=f.slice(0,8).map(p=>`<div class="tpi"><div class="tpi-s s-soon">${{e(ageDays(p)??'—')}}</div><div class="tpi-a">${{e(p.address)}} · ${{e(p.city||p.nearest_target||'')}} · ${{e(listDate(p)||'?')}}</div><div class="tpi-p">${{fmt(p.list_price)}}</div>${{linkButtonsCompact(p)}}</div>`).join('')||'<div class="tpi"><div class="tpi-a">No coming-soon listings in the enabled locations. Run <code>python scan.py --coming-soon-only --include-optional</code>.</div></div>';
  }}else if(mode==='rent'){{
    $('tpL').innerHTML=f.slice(0,8).map(p=>`<div class="tpi"><div class="tpi-s s-rent">${{e(ageDays(p)??'—')}}</div><div class="tpi-a">${{e(p.address)}} · ${{e(p.nearest_target||p.city||'')}} · ${{e(p.property_type||'')}}</div><div class="tpi-p">${{fmtPrice(p)}}</div>${{linkButtonsCompact(p)}}</div>`).join('')||'<div class="tpi"><div class="tpi-a">No apartment rentals yet. Run <code>python scan.py --apartments-only</code>.</div></div>';
  }}else{{
    const homes=f.filter(p=>!isLandFarm(p));
    $('tpL').innerHTML=homes.slice(0,8).map(p=>`<div class="tpi"><div class="tpi-s ${{tcl(p.distress_score)}}">${{e(p.distress_score)}}</div><div class="tpi-a">${{e(p.address)}} · ${{e(p.nearest_target)}}</div><div class="tpi-p">${{fmt(p.list_price)}}</div>${{linkButtonsCompact(p)}}</div>`).join('')||'<div class="tpi"><div class="tpi-a">No home Top Picks in the current filters (land/farm excluded from this list).</div></div>';
  }}
  $('tpBox').hidden=!f.length;
  if(viewMode==='map'){{renderMap(f);writeHash();return;}}
  if(!f.length){{
    $('grd').innerHTML=`<div class="empty-msg">No listings match. <button type="button" onclick="clearFilters()">Clear filters</button></div>`;
    writeHash();
    return;
  }}
  if(density==='list'){{
    $('grd').innerHTML=f.map((p,i)=>{{
      const z=safeHttpUrl(zillowUrl(p));
      const beds=p.beds!=null?p.beds+' bd':'';
      const previous=priorRentRange(p);
      return`<div class="cd" data-card-idx="${{i}}"><div class="cd-b">
        <div class="cd-addr">${{e(p.address)}}</div>
        <div class="cd-city">${{e(p.city||p.nearest_target||'')}}</div>
        <div class="list-meta">${{reviewBadges(p)}} ${{fmtPrice(p)}}${{previous?' · '+e(previous):''}}${{beds?' · '+e(beds):''}}${{mode==='new'?' · '+e(dateLabel(p)):''}}${{marketTime(p)?' · '+e(marketTime(p)):''}}</div>
        ${{z?`<a class="list-z vb vb-sm" href="${{e(z)}}" target="_blank" rel="noopener noreferrer" onclick="event.stopPropagation()">Zillow</a>`:''}}
      </div></div>`;
    }}).join('');
    writeHash();
    return;
  }}
  $('grd').innerHTML=f.map((p,i)=>{{
    if(mode==='new'){{
      const age=ageDays(p);
      const det=[];if(p.beds!=null)det.push(p.beds+' bd');if(p.baths!=null)det.push(p.baths+' ba');
      det.push(dateLabel(p));
      if(age==null&&p.listing_date_source==='last_status_change_date')det.push(p.days_since_listed+'d since status change');
      const psf=ppsqft(p);if(psf!=null)det.push('$'+Math.round(psf)+'/sqft');
      const img=photoHtml(p,'🏠');
      return`<div class="cd" data-card-idx="${{i}}" onclick="toggleCard(this)"><div class="cd-s s-new">${{e(age??'N')}}</div>${{img}}<div class="cd-b">
        <button class="cd-addr" type="button" aria-expanded="false">${{e(p.address)}}</button><div class="cd-city">${{e(p.city||p.nearest_target)}}, IL · ${{e(p.nearest_target)}}</div>
        ${{reviewBadges(p)}}${{priceBlock(p)}}<div class="cd-det">${{det.concat(marketTime(p)||[]).map(d=>`<span>${{e(d)}}</span>`).join('')}}</div>
        <div class="cd-tags"><span class="t t-new">Recent activity</span><span class="t t-d">${{e(p.property_type||'')}}</span>${{lakeBadges(p)}}</div>
        <div class="cd-ft">${{linkButtons(p)}}</div>
        <div class="cd-x"><div class="xg">
          <div class="xi"><span class="l">Status:</span> <span class="v">${{e(p.status||p.mls_status)}}</span></div>
          <div class="xi"><span class="l">Source:</span> <span class="v">${{e(p.listing_date_source||'MLS')}}</span></div>
          <div class="xi"><span class="l">Sqft:</span> <span class="v">${{e(p.sqft||'N/A')}}</span></div>
          <div class="xi"><span class="l">Year:</span> <span class="v">${{e(p.year_built||'N/A')}}</span></div>
        </div>${{historyBlock(p)}}${{p.notes?`<div style="font-size:.7rem;color:var(--text2);margin-top:6px">${{e(String(p.notes).substring(0,300))}}</div>`:''}}</div>
      </div></div>`;
    }}
    if(mode==='pool'){{
      const det=[];if(p.beds!=null)det.push(p.beds+' bd');if(p.baths!=null)det.push(p.baths+' ba');
      const psf=ppsqft(p);if(psf!=null)det.push('$'+Math.round(psf)+'/sqft');
      const img=photoHtml(p,'🏠');
      const evidence=(p.pool_evidence||[]).map(x=>e(x)).join(' · ');
      const verifiedAt=checkedAt(p);
      return`<div class="cd" data-card-idx="${{i}}" onclick="toggleCard(this)"><div class="cd-s s-pool">🏊</div>${{img}}<div class="cd-b">
        <button class="cd-addr" type="button" aria-expanded="false">${{e(p.address)}}</button><div class="cd-city">${{e(p.city||p.nearest_target)}}, IL · ${{e(p.nearest_target)}}</div>
        ${{reviewBadges(p)}}${{priceBlock(p)}}<div class="cd-det">${{det.concat(marketTime(p)||[]).map(d=>`<span>${{e(d)}}</span>`).join('')}}</div>
        <div class="cd-tags"><span class="t t-pool">${{e(p.pool_type||'Pool')}}</span><span class="t t-d">${{e(p.property_type||'')}}</span></div>
        <div class="cd-ft">${{linkButtons(p)}}</div>
        <div class="cd-x"><div class="xg">
          <div class="xi"><span class="l">Status:</span> <span class="v">${{e(p.status||p.mls_status)}}</span></div>
          <div class="xi"><span class="l">Verified:</span> <span class="v v-ok">Live inventory</span></div>
          <div class="xi"><span class="l">Checked:</span> <span class="v">${{e(verifiedAt)}}</span></div>
          <div class="xi"><span class="l">Pool:</span> <span class="v">${{e(p.pool_type||'Yes')}}</span></div>
        </div>${{evidence?`<div style="font-size:.65rem;color:var(--muted);margin-top:4px">${{evidence}}</div>`:''}}
        ${{historyBlock(p)}}${{p.notes?`<div style="font-size:.7rem;color:var(--text2);margin-top:6px">${{e(String(p.notes).substring(0,300))}}</div>`:''}}</div>
      </div></div>`;
    }}
    if(mode==='land'){{
      const det=[];
      if(p.acres!=null)det.push(p.acres+' acres');
      if(p.miles_from_lake_holiday!=null)det.push(p.miles_from_lake_holiday+' mi from LH');

      const acrePrice=ppa(p);if(acrePrice!=null)det.push('$'+Math.round(acrePrice).toLocaleString('en-US')+'/acre');
      const img=photoHtml(p,'🌾');
      const evidence=(p.land_evidence||[]).map(x=>e(x)).join(' · ');
      const verifiedAt=checkedAt(p);
      return`<div class="cd" data-card-idx="${{i}}" onclick="toggleCard(this)"><div class="cd-s s-land">${{Math.round(p.acres||0)}}</div>${{img}}<div class="cd-b">
        <button class="cd-addr" type="button" aria-expanded="false">${{e(p.address)}}</button><div class="cd-city">${{e(p.city||p.nearest_target)}}, IL · ${{e(p.nearest_target)}}</div>
        ${{reviewBadges(p)}}${{priceBlock(p)}}<div class="cd-det">${{det.concat(marketTime(p)||[]).map(d=>`<span>${{e(d)}}</span>`).join('')}}</div>
        <div class="cd-tags"><span class="t t-land">${{e(p.acres)}} acres</span><span class="t t-d">${{e(p.property_type||'Land')}}</span></div>
        <div class="cd-ft">${{linkButtons(p)}}</div>
        <div class="cd-x"><div class="xg">
          <div class="xi"><span class="l">Status:</span> <span class="v">${{e(p.status||p.mls_status)}}</span></div>
          <div class="xi"><span class="l">Verified:</span> <span class="v v-ok">Live inventory</span></div>
          <div class="xi"><span class="l">Checked:</span> <span class="v">${{e(verifiedAt)}}</span></div>
          <div class="xi"><span class="l">From LH:</span> <span class="v">${{e(p.miles_from_lake_holiday!=null?p.miles_from_lake_holiday+' mi':'N/A')}}</span></div>
        </div>${{evidence?`<div style="font-size:.65rem;color:var(--muted);margin-top:4px">${{evidence}}</div>`:''}}
        ${{historyBlock(p)}}${{p.notes?`<div style="font-size:.7rem;color:var(--text2);margin-top:6px">${{e(String(p.notes).substring(0,300))}}</div>`:''}}</div>
      </div></div>`;
    }}
    if(mode==='caves'){{
      const det=[];
      if(p.drive_hours_from_60189!=null)det.push('~'+p.drive_hours_from_60189+' hr from 60189');
      if(p.miles_from_60189!=null)det.push(p.miles_from_60189+' mi');
      if(p.beds!=null)det.push(p.beds+' bd');
      if(p.baths!=null)det.push(p.baths+' ba');
      const img=photoHtml(p,'⛰');
      const evidence=(p.cave_evidence||[]).map(x=>e(x)).join(' · ');
      const verifiedAt=checkedAt(p);
      const band=p.preferred_band?'preferred ≤4h':(p.evidence_strength==='strong'?'strong evidence':'');
      return`<div class="cd" data-card-idx="${{i}}" onclick="toggleCard(this)"><div class="cd-s s-caves">${{e(p.drive_hours_from_60189!=null?p.drive_hours_from_60189:'—')}}</div>${{img}}<div class="cd-b">
        <button class="cd-addr" type="button" aria-expanded="false">${{e(p.address)}}</button><div class="cd-city">${{e(p.city)}}, ${{e(p.state||'')}} · ${{e(p.feature_type||'Underground')}}</div>
        ${{reviewBadges(p)}}${{priceBlock(p)}}<div class="cd-det">${{det.concat(marketTime(p)||[]).map(d=>`<span>${{e(d)}}</span>`).join('')}}</div>
        <div class="cd-tags"><span class="t t-caves">${{e(p.feature_type||'Cave')}}</span>${{band?`<span class="t t-d">${{e(band)}}</span>`:''}}<span class="t t-d">${{e(p.property_type||'')}}</span></div>
        <div class="cd-ft">${{linkButtons(p)}}</div>
        <div class="cd-x"><div class="xg">
          <div class="xi"><span class="l">Status:</span> <span class="v">${{e(p.status||p.mls_status)}}</span></div>
          <div class="xi"><span class="l">Drive:</span> <span class="v">${{e(p.drive_hours_from_60189!=null?'~'+p.drive_hours_from_60189+' hr':'N/A')}}</span></div>
          <div class="xi"><span class="l">Checked:</span> <span class="v">${{e(verifiedAt)}}</span></div>
          <div class="xi"><span class="l">Strength:</span> <span class="v">${{e(p.evidence_strength||'N/A')}}</span></div>
        </div>${{evidence?`<div style="font-size:.65rem;color:var(--muted);margin-top:4px">${{evidence}}</div>`:''}}
        ${{historyBlock(p)}}${{p.notes?`<div style="font-size:.7rem;color:var(--text2);margin-top:6px">${{e(String(p.notes).substring(0,300))}}</div>`:''}}</div>
      </div></div>`;
    }}
    if(mode==='wheaton'){{
      const age=ageDays(p);
      const det=[];if(p.beds!=null)det.push(p.beds+' bd');if(p.baths!=null)det.push(p.baths+' ba');
      if(listDate(p))det.push(dateLabel(p));
      const psf=ppsqft(p);if(psf!=null)det.push('$'+Math.round(psf)+'/sqft');
      const img=photoHtml(p,'🏠');
      const verifiedAt=checkedAt(p);
      const rev=(p.verification_source||'')==='realtor.com-reverified';
      return`<div class="cd" data-card-idx="${{i}}" onclick="toggleCard(this)"><div class="cd-s s-wheaton">${{e(age??'W')}}</div>${{img}}<div class="cd-b">
        <button class="cd-addr" type="button" aria-expanded="false">${{e(p.address)}}</button><div class="cd-city">${{e(p.city||'Wheaton')}}, IL · ${{e(p.zip||'')}}</div>
        ${{reviewBadges(p)}}${{priceBlock(p)}}<div class="cd-det">${{det.concat(marketTime(p)||[]).map(d=>`<span>${{e(d)}}</span>`).join('')}}</div>
        <div class="cd-tags"><span class="t t-wheaton">Wheaton</span><span class="t t-d">${{e(p.property_type||'')}}</span>${{rev?`<span class="t t-d">re-verified</span>`:''}}</div>
        <div class="cd-ft">${{linkButtons(p)}}</div>
        <div class="cd-x"><div class="xg">
          <div class="xi"><span class="l">Status:</span> <span class="v">${{e(p.status||p.mls_status)}}</span></div>
          <div class="xi"><span class="l">Verified:</span> <span class="v v-ok">${{rev?'Live re-verified':'Live inventory'}}</span></div>
          <div class="xi"><span class="l">Checked:</span> <span class="v">${{e(verifiedAt)}}</span></div>
          <div class="xi"><span class="l">Sqft:</span> <span class="v">${{e(p.sqft||'N/A')}}</span></div>
        </div>${{historyBlock(p)}}${{p.notes?`<div style="font-size:.7rem;color:var(--text2);margin-top:6px">${{e(String(p.notes).substring(0,300))}}</div>`:''}}</div>
      </div></div>`;
    }}
    if(mode==='soon'||mode==='coming'){{
      const age=ageDays(p);
      const det=[];if(p.beds!=null)det.push(p.beds+' bd');if(p.baths!=null)det.push(p.baths+' ba');
      if(listDate(p))det.push(dateLabel(p));
      const psf=ppsqft(p);if(psf!=null)det.push('$'+Math.round(psf)+'/sqft');
      const img=photoHtml(p,'🏠');
      return`<div class="cd" data-card-idx="${{i}}" onclick="toggleCard(this)"><div class="cd-s s-soon">${{e(age??'CS')}}</div>${{img}}<div class="cd-b">
        <button class="cd-addr" type="button" aria-expanded="false">${{e(p.address)}}</button><div class="cd-city">${{e(p.city||p.nearest_target||'')}}, IL</div>
        ${{reviewBadges(p)}}${{priceBlock(p)}}<div class="cd-det">${{det.concat(marketTime(p)||[]).map(d=>`<span>${{e(d)}}</span>`).join('')}}</div>
        <div class="cd-tags"><span class="t t-soon">Coming soon</span><span class="t t-d">${{e(p.property_type||'')}}</span></div>
        <div class="cd-ft">${{linkButtons(p)}}</div>
        <div class="cd-x"><div class="xg">
          <div class="xi"><span class="l">Status:</span> <span class="v">${{e(p.status||p.mls_status||'Coming soon')}}</span></div>
          <div class="xi"><span class="l">List date:</span> <span class="v">${{e(listDate(p)||'N/A')}}</span></div>
          <div class="xi"><span class="l">Sqft:</span> <span class="v">${{e(p.sqft||'N/A')}}</span></div>
          <div class="xi"><span class="l">Year:</span> <span class="v">${{e(p.year_built||'N/A')}}</span></div>
        </div>${{historyBlock(p)}}${{p.notes?`<div style="font-size:.7rem;color:var(--text2);margin-top:6px">${{e(String(p.notes).substring(0,300))}}</div>`:''}}</div>
      </div></div>`;
    }}
    if(mode==='rent'){{
      const age=ageDays(p);
      const det=[];if(p.beds!=null)det.push(p.beds+' bd');if(p.baths!=null)det.push(p.baths+' ba');
      const previous=priorRentRange(p);if(previous)det.push(previous);
      if(listDate(p))det.push(dateLabel(p));
      const psf=ppsqft(p);if(psf!=null)det.push('$'+Math.round(psf)+'/sqft');
      const img=photoHtml(p,'🏢');
      return`<div class="cd" data-card-idx="${{i}}" onclick="toggleCard(this)"><div class="cd-s s-rent">${{e(age??'R')}}</div>${{img}}<div class="cd-b">
        <button class="cd-addr" type="button" aria-expanded="false">${{e(p.address)}}</button><div class="cd-city">${{e(p.city||p.nearest_target||'')}}, IL · ${{e(p.nearest_target||'')}}</div>
        ${{reviewBadges(p)}}${{priceBlock(p)}}<div class="cd-det">${{det.concat(marketTime(p)||[]).map(d=>`<span>${{e(d)}}</span>`).join('')}}</div>
        <div class="cd-tags"><span class="t t-rent">For rent</span><span class="t t-d">${{e(p.property_type||'Apartment')}}</span><span class="t t-d">${{e(p.nearest_target||'')}}</span></div>
        <div class="cd-ft">${{linkButtons(p)}}</div>
        <div class="cd-x"><div class="xg">
          <div class="xi"><span class="l">Status:</span> <span class="v">${{e(p.status||p.mls_status||'For rent')}}</span></div>
          <div class="xi"><span class="l">Area:</span> <span class="v">${{e(p.nearest_target||'')}}</span></div>
          <div class="xi"><span class="l">Sqft:</span> <span class="v">${{e(p.sqft||'N/A')}}</span></div>
          <div class="xi"><span class="l">Year:</span> <span class="v">${{e(p.year_built||'N/A')}}</span></div>
        </div>${{historyBlock(p)}}${{p.notes?`<div style="font-size:.7rem;color:var(--text2);margin-top:6px">${{e(String(p.notes).substring(0,300))}}</div>`:''}}</div>
      </div></div>`;
    }}
    const verified=(p.verification_source||'').includes('realtor.com');
    const rev=p.verification_source==='realtor.com-reverified';
    const tags=(p.distress_types||[]).slice(0,5).map(x=>`<span class="t ${{TC[x.toLowerCase()]||'t-d'}}">${{e(x)}}</span>`).join('');
    const det=[];if(p.beds!=null)det.push(p.beds+' bd');if(p.baths!=null)det.push(p.baths+' ba');
    const psf=ppsqft(p);if(psf!=null)det.push('$'+Math.round(psf)+'/sqft');
    const img=photoHtml(p,'🏠');
    const vlabel=rev?'Re-verified':(verified?'Verified':'Legacy');
    const verifiedAt=checkedAt(p);
    return`<div class="cd" data-card-idx="${{i}}" data-stale="${{stale(p)?1:0}}" onclick="toggleCard(this)"><div class="cd-s ${{tcl(p.distress_score)}}">${{e(p.distress_score)}}</div>${{img}}<div class="cd-b">
      <button class="cd-addr" type="button" aria-expanded="false">${{e(p.address)}}</button><div class="cd-city">${{e(p.city||p.nearest_target)}}, IL · ${{e(p.nearest_target)}}</div>
      ${{reviewBadges(p)}}${{priceBlock(p)}}<div class="cd-det">${{det.concat(marketTime(p)||[]).map(d=>`<span>${{e(d)}}</span>`).join('')}}</div><div class="cd-tags">${{tags}}${{lakeBadges(p)}}</div>
      <div class="cd-ft">${{linkButtons(p)}}</div>
      <div class="cd-x"><div class="xg">
        <div class="xi"><span class="l">Status:</span> <span class="v">${{e(p.status||p.mls_status)}}</span></div>
        <div class="xi"><span class="l">Verified:</span> <span class="v ${{stale(p)?'v-stale':(verified?'v-ok':'v-warn')}}">${{vlabel}}</span></div>
        <div class="xi"><span class="l">Checked:</span> <span class="v">${{e(verifiedAt)}}</span></div>
        <div class="xi"><span class="l">DOM:</span> <span class="v">${{e(p.dom??'N/A')}}</span></div>
      </div>${{p.verification_note?`<div style="font-size:.65rem;color:var(--muted);margin-top:4px">${{e(String(p.verification_note).substring(0,200))}}</div>`:''}}
      ${{historyBlock(p)}}${{p.notes?`<div style="font-size:.7rem;color:var(--text2);margin-top:6px">${{e(String(p.notes).substring(0,300))}}</div>`:''}}</div>
    </div></div>`;
  }}).join('');
  writeHash();
}}
loadTownPrefs();
syncTownVisuals();
if(!applyHash())setMode('distress');
window.addEventListener('hashchange',()=>{{if(!_hashQuiet)applyHash();}});
</script>
</body></html>"""

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(page)
    print(
        f"Wrote dashboard: {OUT} "
        f"({len(data)} distressed, {len(new_data)} new/{new_days}d, "
        f"{len(pool_data)} pool homes, {len(land_data)} large tracts, "
        f"{len(caves_data)} caves/bunkers, {len(wheaton_data)} Wheaton for sale, "
        f"{len(soon_data)} coming soon, {len(rent_data)} apartments for rent, "
        f"{verified} verified, {reverified} re-checked)"
    )


if __name__ == "__main__":
    main()
