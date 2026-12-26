#!/usr/bin/env python3
"""Full refresh worker. The CLI runs in an isolated directory until validated."""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import scan
from scanner.audit import (
    annotate_staleness, archive_compiled_snapshot, attach_mode_changes,
    detect_changes, load_previous_compiled, save_change_report, write_rejection_audit,
)
from scanner.compile import compile_records, save_compiled
from scanner.config import ensure_dirs, load_config
from scanner.coverage import validate_searches
from scanner.fetch import (
    _merge_unique, discovery_session, fetch_all_towns, fetch_report, save_raw,
)
from scanner.geo import enabled_towns
from scanner.io_records import load_records_envelope
from scanner.pipeline import MODES, check_timestamp, run_staged, validate_discovery
from scanner.verify import reverify_properties
from scanner.resume import validate_resumed

log = logging.getLogger("parallel_refresh")


def arguments(argv):
    parser = argparse.ArgumentParser(description="Stage and validate a parallel refresh")
    parser.add_argument("--workers", type=int, choices=range(1, 5))
    parser.add_argument("--new-days", type=int)
    for _, (_, flag, _) in MODES.items():
        parser.add_argument(f"--skip-{flag}", action="store_true")
    parser.add_argument("--no-markdown", action="store_true")
    parser.add_argument("--enable-counties", action="store_true")
    parser.add_argument("--include-public-records", action="store_true")
    args = parser.parse_args(argv)
    if args.new_days is not None and args.new_days < 1:
        parser.error("--new-days must be positive")
    return args


def discover(config, workers):
    """One worker task per town and exactly one county pass. Merge in input order."""
    scan_cfg = config["scan"]
    towns = list(enabled_towns(config, include_optional=True))
    if not towns:
        raise ValueError("No towns configured")
    town_config = {**config, "scan": {**scan_cfg, "include_county_searches": False}}

    def fetch(town):
        if town is None:
            return fetch_all_towns({**config, "towns": {}, "optional_towns": {}})
        return fetch_all_towns(town_config, towns_filter=[town], include_optional=True)

    tasks = towns + ([None] if scan_cfg.get("include_county_searches") else [])
    merged, seen = [], set()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for batch in pool.map(fetch, tasks):
            _merge_unique(merged, seen, batch)
    validate_discovery(merged, fetch_report(), config)
    save_raw(merged, label="realtor-live-parallel")
    return merged


def distressed(config, live, include_public_records):
    previous = load_previous_compiled()
    final, stats, _ = compile_records(
        live, config=config, include_public_records=include_public_records,
    )
    kept, rejected = reverify_properties(
        final, raw_records=live, config=config,
        check_urls=config["scan"].get("check_listing_urls", True),
    )
    write_rejection_audit(rejected, label="reverify")
    stats.update(reverify_kept=len(kept), reverify_rejected=len(rejected), final_count=len(kept))
    annotate_staleness(kept, stale_hours=config["scan"].get("stale_hours", 48))
    for i, record in enumerate(kept, 1):
        record["id"] = i
    changes = detect_changes(kept, previous)
    change_file = save_change_report(changes)
    archive_compiled_snapshot(kept, change_file=change_file)
    save_compiled(kept)
    return kept, stats, changes


def run_worker(argv):
    args = arguments(argv)
    ensure_dirs()
    config = load_config()
    cfg = config["scan"]
    cfg["include_optional_towns"] = config["_include_optional"] = True
    cfg["include_county_searches"] = args.enable_counties or cfg.get("include_county_searches", False)
    workers = cfg["workers"] = max(1, min(4, args.workers or int(cfg.get("workers", 3))))
    days = args.new_days or int(cfg.get("new_listings_days", 7))
    scan_date, scan_time = scan.scan_timestamp()
    started = datetime.now(timezone.utc)
    durations = {}

    def timed(name, func):
        t = time.monotonic()
        result = func()
        durations[name] = round(time.monotonic() - t, 2)
        log.info("%s completed in %.2fs", name, durations[name])
        return result

    with discovery_session(workers):
        try:
            live = timed("discovery", lambda: discover(config, workers))
            final, stats, changes = timed("distressed", lambda: distressed(
                config, live, args.include_public_records))
            # Pool and new modes use the complete city, ZIP and county inventory
            # (including negatives), not just the subset that met distress rules.
            towns = dict(include_optional=True, towns_filter=None)
            jobs = {
                "pool_listings": lambda: scan._run_pool_listings(config, **towns, raw_records=live),
                "large_land": lambda: scan._run_large_land(config),
                "caves_listings": lambda: scan._run_caves_listings(config),
                "wheaton_listings": lambda: scan._run_wheaton_listings(config),
                "coming_soon": lambda: scan._run_coming_soon(config, **towns),
                "apartments_rent": lambda: scan._run_apartments_rent(config),
                "new_listings": lambda: scan._run_new_listings(config, **towns, days=days, extra_raw=live),
            }
            for mode, job in jobs.items():
                path, flag, key = MODES[mode]
                if getattr(args, "skip_" + flag.replace("-", "_")) or not cfg.get("include_" + mode, True):
                    continue
                previous = load_records_envelope(ROOT / path)
                records, details = timed(mode, job)
                if mode == "large_land":
                    stats.update({k: v for k, v in details.items() if k.startswith("parcel_")})
                if mode != "new_listings":
                    attach_mode_changes(mode, records, previous)
                stats[key] = len(records)
        finally:
            report = fetch_report()
            report["seconds"] = durations
            stamp = started.strftime("%Y%m%d-%H%M%S")
            (ROOT / "data/audit" / f"fetch-{stamp}.json").write_text(json.dumps(report, indent=2))

    if report["health"]["failed"]:
        raise RuntimeError(f"Failed discovery calls: {report['health']['failed']}. See private fetch audit.")
    if args.enable_counties and not any(arg.startswith("--skip-") for arg in argv):
        # Staging starts with an empty audit directory. Never accept a prior
        # run's coverage report or silently skip regional reconciliation.
        paths = list((ROOT / "data/audit").glob("caves-coverage-*.json"))
        if len(paths) != 1:
            raise RuntimeError("Expected one regional coverage report for the full refresh")
        regional = json.loads(paths[0].read_bytes())
        check_timestamp(regional.get("generated_at"), {
            "started_at": started.isoformat(), "finished_at": datetime.now(timezone.utc).isoformat(),
        }, "regional coverage")
        log.info("Verified %d planned searches", validate_searches(config, report, regional))
    resumed = validate_resumed(report["queries"])
    meta = {
        "scan_date": scan_date, "scan_time": scan_time,
        "started_at": started.isoformat(), "finished_at": datetime.now(timezone.utc).isoformat(),
        "total_properties": len(final), "stats": stats, "live_fetched": len(live),
        "workers": workers, "counties": cfg["include_county_searches"],
        "resumed_queries": resumed, "realtor_http": report["realtor_http"],
        "fetch_health": report["health"], "source_caps": report["truncated"],
        "seconds": durations,
        "changes": {"newly_active": len(changes["newly_active"]),
                    "removed": len(changes["removed_or_inactive"]),
                    "price_cuts": len(changes["price_cuts"])},
    }
    (ROOT / "data/last_scan.json").write_text(json.dumps(meta, indent=2))
    if not args.no_markdown:
        scan.rebuild_outputs(scan_date, scan_time)
    return 0


if __name__ == "__main__":
    args = arguments(sys.argv[1:])
    raise SystemExit(run_staged(ROOT, sys.argv[1:], render=not args.no_markdown))
