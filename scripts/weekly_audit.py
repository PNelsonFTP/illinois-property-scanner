#!/usr/bin/env python3
"""Offline rolling seven-day reconciliation of Git releases and local evidence."""

from __future__ import annotations

import argparse
import gzip
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scanner.audit import rent_range_changes
from scanner.config import load_config
from scanner.pipeline import (
    DASHBOARD, DATASETS, MODES, load_inventory, read, validate_changes, validate_release,
)
from scanner.release_state import CENTRAL, chicago_day, save_state
from scanner.status import is_verified_active, is_verified_active_rental

SOURCES = {
    "realtor-live-parallel": ("distressed", "pool_listings", "new_listings"),
    "large-land": ("large_land",),
    "caves-candidates": ("caves_listings",),
    "wheaton-listings": ("wheaton_listings",),
    "coming-soon": ("coming_soon",),
    "apartments-rent": ("apartments_rent",),
}


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, timeout=45)


def snapshot(revision, folder, *, baseline=False):
    # Read only data from the revision. Never load its Python modules.
    paths = DATASETS if baseline else (*DATASETS, "config.yaml", DASHBOARD, "distressed-properties")
    archive = git("archive", revision, "--", *paths)
    with tarfile.open(fileobj=io.BytesIO(archive)) as files:
        files.extractall(folder, filter="data")


def evidence_file(directory, prefix, suffix, start, end):
    matches = [p for p in directory.glob(f"{prefix}-????????-??????{suffix}")
               if start <= p.name[len(prefix) + 1:-len(suffix)] <= end]
    if len(matches) != 1:
        raise ValueError(f"{start} expected one {prefix} file, found {len(matches)}")
    return matches[0]


def quote(row):
    return (str(row.get("property_id") or ""), str(row.get("listing_id") or ""),
            row.get("list_price"), row.get("list_price_min"), row.get("list_price_max"))


def raw_check(payload, rows_by_mode, config):
    """Match each released quote to a positive source row in the same scan."""
    if payload["count"] != len(payload["records"]):
        raise ValueError("Raw source count mismatch")
    acceptable = set()
    for raw in payload["records"]:
        if raw.get("_negative_check"):
            continue
        if "coming_soon" in rows_by_mode:
            active = (raw.get("flags") or {}).get("is_coming_soon") or raw.get("coming_soon_date")
        else:
            verify = is_verified_active_rental if "apartments_rent" in rows_by_mode else is_verified_active
            active = verify(raw, config)[0]
        if active:
            acceptable.add(quote(raw))
    matched = 0
    for mode, rows in rows_by_mode.items():
        for row in rows:
            if not row.get("property_id") or quote(row) not in acceptable:
                raise ValueError(f"{mode} unmatched raw quote/status for property {row.get('property_id')}")
            matched += 1
    return matched


def audit_revision(rev, folder, previous):
    from scanner.coverage import validate_searches

    counts = validate_release(folder, full=True)
    meta = read(folder / "data/last_scan.json")
    stamp, finish = (datetime.fromisoformat(meta[key]).strftime("%Y%m%d-%H%M%S")
                     for key in ("started_at", "finished_at"))
    audit = ROOT / "data/audit"
    config = load_config(folder / "config.yaml")
    fetch = read(audit / f"fetch-{stamp}.json")
    if fetch["health"] != meta["fetch_health"] or fetch["realtor_http"] != meta["realtor_http"]:
        raise ValueError(f"{stamp} public and private search totals disagree")
    regional = read(evidence_file(audit, "caves-coverage", ".json", stamp, finish))
    legacy = all("candidate_rows" not in area for area in regional["areas"])
    searches = validate_searches(config, fetch, regional, legacy_land=legacy)
    digest = read(folder / "data/changes_latest.json")
    records = {mode: load_inventory(folder, mode) for mode in counts}
    deltas = {}
    for mode, rows in records.items():
        old = load_inventory(previous, mode)
        changes = digest if mode == "distressed" else digest[mode]
        validate_changes(mode, rows, old, changes, legacy=legacy)
        deltas[mode] = {k: len(changes[k]) for k in ("newly_active", "removed", "price_cuts")}
        if mode == "apartments_rent":
            ranges = rent_range_changes(rows, old)
            deltas[mode]["range_changes"] = ranges
            deltas[mode]["ranges_in_digest"] = "rent_range_changes" in changes
    matched = 0
    for label, modes in SOURCES.items():
        if legacy and label == "caves-candidates":
            continue
        path = evidence_file(ROOT / "data/raw", label, ".json.gz", stamp, finish)
        with gzip.open(path) as stream:
            matched += raw_check(json.load(stream), {k: records[k] for k in modes}, config)
    return {
        "commit": rev, "day": chicago_day(meta["started_at"]), "started_at": meta["started_at"],
        "counts": counts, "deltas": deltas, "searches": searches, "legacy_land_checks": legacy,
        "unique_ids": len({str(r["property_id"]) for rows in records.values() for r in rows}),
        "raw_matches": matched, "without_candidate_archive": sum(counts.values()) - matched,
        "regional_areas": len(regional["areas"]), "empty_areas": regional["empty_areas"],
        "review_present": (audit / f"morning-review-{stamp}.md").is_file(),
    }


def summarize(end, releases):
    days = [(end - timedelta(days=i)).isoformat() for i in reversed(range(7))]
    daily = Counter(row["day"] for row in releases)
    return {"through": days[-1], "from": days[0], "missing_dates": [d for d in days if not daily[d]],
            "releases_by_date": dict(daily), "releases": releases}


def run(end):
    first = (end - timedelta(days=6)).isoformat()
    revisions = []
    for rev in git("log", "--first-parent", "--format=%H", "--", "data/last_scan.json").decode().splitlines():
        day = chicago_day(json.loads(git("show", f"{rev}:data/last_scan.json"))["started_at"])
        if day < first:
            break
        if day <= end.isoformat():
            revisions.append(rev)
    releases = []
    with tempfile.TemporaryDirectory() as temp:
        for rev in reversed(revisions):
            folder = Path(temp) / rev
            previous = Path(temp) / (rev + "-parent")
            snapshot(rev, folder)
            snapshot(rev + "^", previous, baseline=True)
            row = audit_revision(rev, folder, previous)
            releases.append(row)
            print(row["day"], rev[:10], row["searches"], "searches,", row["raw_matches"],
                  "of", sum(row["counts"].values()), "rows matched to raw inputs", flush=True)
    return summarize(end, releases)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--through", type=date.fromisoformat, default=datetime.now(CENTRAL).date())
    args = parser.parse_args()
    os.umask(0o077)
    summary = run(args.through)
    save_state(ROOT, f"weekly-audit-{args.through:%Y%m%d}.json", summary)
    print("Missing Chicago dates", summary["missing_dates"])
