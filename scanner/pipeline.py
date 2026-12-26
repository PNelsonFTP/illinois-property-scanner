"""Local staging, coverage checks and rollback for the daily and full profiles."""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from scanner.audit import _slim_change_item, detect_changes, rent_range_changes
from scanner.config import load_config
from scanner.privacy import check_public_files
from scanner.release_state import PENDING, hashes, save_state
from scanner.geo import enabled_towns
from scanner.status import is_verified_active, is_verified_active_rental

# Path, CLI skip suffix, key in last_scan.stats
MODES = {
    "new_listings": ("data/new_listings_7d.json", "new-listings", "new_listings_7d"),
    "pool_listings": ("data/pool_listings.json", "pool-listings", "pool_listings"),
    "large_land": ("data/large_land.json", "large-land", "large_land"),
    "caves_listings": ("data/caves_listings.json", "caves", "caves_listings"),
    "wheaton_listings": ("data/wheaton_listings.json", "wheaton", "wheaton_listings"),
    "coming_soon": ("data/coming_soon.json", "coming-soon", "coming_soon"),
    "apartments_rent": ("data/apartments_rent.json", "apartments", "apartments_rent"),
}
DASHBOARD = "dashboard/distressed-property-dashboard.html"
DATASETS = ("v2_compiled.json", *(v[0] for v in MODES.values()),
            "data/changes_latest.json", "data/last_scan.json")


def read(path):
    return json.loads(path.read_bytes())


def load_inventory(root, mode):
    if mode == "distressed":
        return read(root / "v2_compiled.json")
    return read(root / MODES[mode][0])["records"]


def validate_changes(mode, current, previous, digest, *, legacy=False):
    """Reconcile the public change list against the prior saved inventory."""
    expected = detect_changes(current, previous)
    for key in ("newly_active", "removed", "price_cuts"):
        source = "removed_or_inactive" if key == "removed" else key
        if digest.get(key) != [_slim_change_item(row) for row in expected[source]]:
            raise ValueError(f"Change report mismatch for {mode} {key}")
    if mode == "apartments_rent" and not legacy:
        if digest.get("rent_range_changes") != rent_range_changes(current, previous):
            raise ValueError("Change report mismatch for rental ranges")


def check_timestamp(value, meta, label):
    start = datetime.fromisoformat(meta["started_at"])
    end = datetime.fromisoformat(meta["finished_at"])
    stamp = datetime.fromisoformat(value) if value else None
    if not stamp or not stamp.tzinfo or not start <= stamp <= end:
        raise ValueError(f"Timestamp outside collection window for {label}")


def validate_discovery(records, report, config):
    if report["health"]["failed"]:
        raise RuntimeError("Failed discovery queries. Review the private fetch audit.")
    sources = Counter(row.get("_negative_check") or "active" for row in records)
    scan = config["scan"]
    if not sources["active"] or (scan.get("include_sold_pending_checks", True)
                                and not (sources["sold"] and sources["pending"])):
        raise RuntimeError(f"Missing sale or negative inventory: {dict(sources)}")
    covered = {q["location"] for q in report["queries"]
               if q["type"] == "for_sale" and q["count"]}
    missing = [name for name, town in enabled_towns(config, include_optional=True).items()
               if not covered.intersection([town["search_location"], *town.get("zips", [])])]
    if scan.get("include_county_searches"):
        missing.extend(set(config["counties"]) - covered)
    if missing:
        raise RuntimeError(f"Empty area and ZIP coverage: {missing}")


def validate_release(root, *, render=True, full=False, previous=None):
    """Cross-check all refreshed envelopes and the two generated views."""
    meta = read(root / "data/last_scan.json")
    stats = meta["stats"]
    config = load_config(root / "config.yaml")
    records = {"distressed": read(root / "v2_compiled.json")}
    if meta["total_properties"] != len(records["distressed"]) or stats["final_count"] != len(records["distressed"]):
        raise ValueError("Distress count mismatch")
    if full and (not meta.get("counties") or meta["fetch_health"]["failed"] or meta.get("source_caps")):
        raise ValueError("Incomplete full refresh")
    changes = read(root / "data/changes_latest.json")
    if full:
        check_timestamp(changes.get("generated_at"), meta, "changes")
    for mode, (path, _, key) in MODES.items():
        if key not in stats and not full:
            continue
        payload = read(root / path)
        rows = records[mode] = payload["records"]
        if payload["count"] != len(rows) or stats[key] != len(rows):
            raise ValueError(f"Count mismatch for {mode}")
        if full:
            check_timestamp(payload.get("generated_at"), meta, mode)
        elif datetime.fromisoformat(payload["generated_at"]) < datetime.fromisoformat(meta["started_at"]):
            raise ValueError(f"Stale envelope for {mode}")
        if mode not in changes:
            raise ValueError(f"Missing change report for {mode}")

    active_ids = set()
    for mode, rows in records.items():
        if full and previous:
            old_rows = load_inventory(previous, mode)
            validate_changes(mode, rows, old_rows, changes if mode == "distressed" else changes[mode])
        ids = [str(r["property_id"]) for r in rows if r.get("property_id")]
        if len(ids) != len(set(ids)):
            raise ValueError(f"Repeated property ID in {mode}")
        if mode not in {"coming_soon", "apartments_rent"}:
            active_ids.update(ids)
        if mode in {"distressed", "pool_listings", "wheaton_listings", "large_land", "apartments_rent"}:
            if not rows:
                raise ValueError(f"Unexpected empty inventory for {mode}")
            if previous:
                path = "v2_compiled.json" if mode == "distressed" else MODES[mode][0]
                if (previous / path).exists():
                    old = read(previous / path)
                    old_count = len(old if isinstance(old, list) else old["records"])
                    if old_count >= 20 and len(rows) * 3 < old_count:
                        raise ValueError(f"Review sharp inventory decline in {mode}: {old_count} to {len(rows)}")
        for row in rows:
            if full:
                check_timestamp(row.get("verified_at"), meta, mode)
            if not row.get("address") or row.get("_negative_check") or row.get("is_stale"):
                raise ValueError(f"Invalid or stale record in {mode}")
            if mode == "coming_soon":
                if not row.get("is_coming_soon") or str(row.get("property_id")) in active_ids:
                    raise ValueError("Pre-market and active inventory conflict")
            else:
                check = is_verified_active_rental if mode == "apartments_rent" else is_verified_active
                if not check(row, config)[0]:
                    raise ValueError(f"Unverified status in {mode}")
            if mode == "large_land":
                cfg = config["large_land"]
                if row["acres"] < cfg["min_acres"] or row["miles_from_lake_holiday"] > cfg["radius_miles"]:
                    raise ValueError("Invalid acreage or distance")
    if render:
        from build_dashboard import truncate_notes_for_embed

        reports = [p.relative_to(root) for p in (root / "distressed-properties").rglob("*.md")
                   if p.name == "_index.md" or p.read_text().startswith("# Distressed Properties")]
        check_public_files(root, [*DATASETS, DASHBOARD, *reports])
        html = (root / DASHBOARD).read_text()
        embedded_changes, _ = json.JSONDecoder().raw_decode(html.split("const CHANGES=", 1)[1])
        if embedded_changes != changes:
            raise ValueError("Dashboard changes mismatch")
        for mode, code in zip(("distressed", *MODES), "DNPLCWSR", strict=True):
            if mode not in records:
                continue
            marker = f"const P{code}="
            embedded, _ = json.JSONDecoder().raw_decode(html.split(marker, 1)[1])
            if embedded != truncate_notes_for_embed(records[mode]):
                raise ValueError(f"Dashboard mismatch for {mode}")
        areas = (root / "distressed-properties/by-area").glob("*.md")
        area_rows = sum(len(re.findall(r"^\| \d+ \|", f.read_text(), re.M)) for f in areas)
        if area_rows != meta["total_properties"]:
            raise ValueError("Markdown area count mismatch")
    return {k: len(v) for k, v in records.items()}


@contextmanager
def refresh_lock(root):
    (root / "data").mkdir(exist_ok=True)
    with (root / "data/.refresh.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another refresh is running") from None
        yield


def stage_inputs(root, stage):
    (stage / "data").mkdir()
    (stage / "scripts").mkdir()
    for name in ("config.yaml", "scan.py", "scripts/parallel_full_refresh.py",
                 "build_markdown.py", "build_dashboard.py", *DATASETS):
        if (root / name).exists():
            shutil.copy2(root / name, stage / name)
    shutil.copytree(root / "scanner", stage / "scanner", ignore=shutil.ignore_patterns("__pycache__"))
    for directory, pattern in [("data/public_records", "*.csv"), ("data/history", "compiled-*.json")]:
        (stage / directory).mkdir()
        for f in (root / directory).glob(pattern):
            shutil.copy2(f, stage / directory / f.name)


def generated_areas(root):
    return {p.relative_to(root) for p in (root / "distressed-properties/by-area").glob("*.md")
            if p.read_text().startswith("# Distressed Properties — ")}


def promote(root, stage, *, render):
    """Replace each file atomically on the same volume. Restore the prior set on error."""
    files = [p.relative_to(stage) for name in ("audit", "history", "raw")
             for p in (stage / "data" / name).glob("*.json*") if p.name.endswith((".json", ".json.gz"))
             if not (p.name.startswith("compiled-") and (root / p.relative_to(stage)).exists())]
    obsolete = set()
    if render:
        files.extend(p.relative_to(stage) for p in (stage / "distressed-properties").rglob("*.md"))
        obsolete = generated_areas(root) - generated_areas(stage)
    files.extend(Path(p) for p in DATASETS if (stage / p).exists())
    if render:
        files.append(Path(DASHBOARD))
    # Mark a scheduled release ready only after *all* its validated files have
    # replaced the previous set. Include this move in the same rollback.
    pending = Path("data/audit") / PENDING
    ordered = [*files, *obsolete]
    if pending in ordered:
        ordered.remove(pending)
        ordered.append(pending)
    backups = stage / "backup"
    changed = []
    try:
        for path in ordered:
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            backup = backups / path
            if target.exists():
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, backup)
            if path in obsolete:
                target.unlink()
            else:
                os.replace(stage / path, target)
            changed.append(path)
    except BaseException:
        for path in reversed(changed):
            if (backups / path).exists():
                os.replace(backups / path, root / path)
            else:
                (root / path).unlink(missing_ok=True)
        raise


def check_publication_base(root, base):
    """A long fetch must not replace edits or a release still awaiting a push."""
    if (root / "data/audit" / PENDING).exists():
        raise RuntimeError("A validated release is waiting. Resume with scripts/morning.py --publish")
    if base:
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=root, text=True, timeout=30).strip()
        if (git("rev-parse", "HEAD") != base or git("branch", "--show-current") != "main"
                or git("status", "--porcelain")):
            raise RuntimeError("Checkout changed during collection. Local work left intact.")


def run_staged(root, argv, *, render):
    with refresh_lock(root):
        base = os.environ.get("SCANNER_MORNING_BASE")
        check_publication_base(root, base)
        private = root / "data/.staging"
        private.mkdir(mode=0o700, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=private) as temp:
            stage = Path(temp)
            stage_inputs(root, stage)
            entry = "from scripts.parallel_full_refresh import run_worker; import sys; sys.exit(run_worker(sys.argv[1:]))"
            try:
                cache = root / "data/.regional-cache"
                cache.mkdir(mode=0o700, exist_ok=True)
                if cache.is_symlink():
                    raise RuntimeError("Invalid regional checkpoint directory")
                subprocess.run([sys.executable, "-c", entry, *argv], cwd=stage, check=True, timeout=2700,
                               env={**os.environ, "SCANNER_REGIONAL_CACHE": str(cache.resolve())})
                full = "--enable-counties" in argv and not any(a.startswith("--skip-") for a in argv)
                counts = validate_release(stage, render=render, full=full, previous=root)
                check_publication_base(root, base)
                if base:
                    if not full or not render or not re.fullmatch(r"[0-9a-f]{40}", base):
                        raise ValueError("A publication requires a full validated release")
                    meta = read(stage / "data/last_scan.json")
                    if meta["source_caps"]:
                        raise RuntimeError("Truncated source results cannot be published")
                    reports = {p.relative_to(stage) for p in (stage / "distressed-properties").rglob("*.md")}
                    paths = [*DATASETS, DASHBOARD, *reports, *generated_areas(root)]
                    save_state(stage, PENDING, {"base": base, "started_at": meta["started_at"],
                                                "hashes": hashes(stage, paths)})
                print("Validated listing counts", counts)
                promote(root, stage, render=render)
                # No checkpoint from a successful run is eligible in another collection.
                for path in cache.glob("*.json"):
                    if re.fullmatch(r"[0-9a-f]{64}\.json", path.name):
                        try:
                            path.unlink(missing_ok=True)
                        except OSError:
                            pass  # Prior release digest already invalidates it.
            except BaseException:
                for report in (stage / "data/audit").glob("fetch-*.json"):
                    (root / "data/audit").mkdir(exist_ok=True)
                    shutil.copy2(report, root / "data/audit" / ("failed-" + report.name))
                raise
    return 0
