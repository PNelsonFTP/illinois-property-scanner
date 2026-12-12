#!/usr/bin/env python3
"""Check, collect and optionally publish one full morning scan."""

from __future__ import annotations

import argparse
import fcntl
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scanner.pipeline import DATASETS, DASHBOARD, generated_areas, validate_release
from scanner.privacy import check_public_files
from scripts.evidence_backup import backup
from scripts.review_report import write_review

PAGES = "https://pnelsonftp.github.io/illinois-property-scanner/"
REMOTES = {
    "origin": "https://github.com/PNelsonFTP/distressed-property-scanner.git",
    "public": "https://github.com/PNelsonFTP/illinois-property-scanner.git",
}


def git(*args):
    return subprocess.check_output(
        ["git", *args], cwd=ROOT, timeout=120, text=True,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    ).strip()


def remote_head(name):
    if git("remote", "get-url", "--push", "--all", name) != REMOTES[name]:
        raise RuntimeError(f"Unexpected push target for {name}")
    return git("ls-remote", REMOTES[name], "refs/heads/main").split()[0]


def preflight():
    if git("branch", "--show-current") != "main" or git("status", "--porcelain"):
        raise RuntimeError("Publishing requires a clean main checkout. Local edits left intact.")
    head = git("rev-parse", "HEAD")
    for remote in REMOTES:
        if remote_head(remote) != head:
            raise RuntimeError(f"Review {remote}/main before publishing. No reset or force push.")
    return head


def release_files():
    paths = set(DATASETS) | {DASHBOARD, "distressed-properties/_index.md",
            "distressed-properties/raw/all-properties.md",
            "distressed-properties/by-score/high-4-plus.md",
            "distressed-properties/by-score/all-scored.md"}
    for slug in ("as-is-fixer", "auction", "foreclosure", "high-dom", "land", "price-reduced"):
        paths.add(f"distressed-properties/by-type/{slug}.md")
    for path in generated_areas(ROOT):
        if re.fullmatch(r"[a-z0-9-]+\.md", path.name):
            paths.add(str(path))
    # Include only deletions of obsolete generated town reports.
    for name in git("diff", "--diff-filter=D", "--name-only", "--", "distressed-properties/by-area").splitlines():
        if git("show", f"HEAD:{name}").startswith("# Distressed Properties — "):
            paths.add(name)
    return sorted(paths)


def verify_pages(commit, attempts=20):
    """Pages can lag the push. Compare the served file with the exact Git blob."""
    expected = hashlib.sha256(subprocess.check_output(
        ["git", "show", f"{commit}:{DASHBOARD}"], cwd=ROOT)).digest()
    for n in range(attempts):
        try:
            response = httpx.get(PAGES + DASHBOARD, params={"v": commit[:12]}, timeout=15)
            if response.status_code == 200 and hashlib.sha256(response.content).digest() == expected:
                print(f"Verified deployed dashboard {commit[:12]} at {PAGES}")
                return
        except httpx.HTTPError as exc:
            print(f"Pages check {n + 1} failed: {type(exc).__name__}")
        if n + 1 < attempts:
            time.sleep(10)
    raise RuntimeError("Dashboard on Pages does not yet match the validated commit")


def publish(base):
    if git("rev-parse", "HEAD") != base or git("branch", "--show-current") != "main":
        raise RuntimeError("Branch moved during scan")
    if git("diff", "--cached", "--name-only"):
        raise RuntimeError("Another process staged changes")
    for remote in REMOTES:
        if remote_head(remote) != base:
            raise RuntimeError(f"{remote} moved during the run")
    files = release_files()
    if any((ROOT / path).is_symlink() for path in files):
        raise RuntimeError("Refusing to stage a symlink")
    check_public_files(ROOT, files)
    git("add", "--", *files)
    if not git("diff", "--cached", "--name-only"):
        raise RuntimeError("No new scan artifacts")
    today = datetime.now(ZoneInfo("America/Chicago")).date()
    git("commit", "--only", "-m", f"Refresh validated Illinois property listings for {today}", "--", *files)
    commit = git("rev-parse", "HEAD")
    if set(git("diff", "--name-only", base, commit).splitlines()) - set(files):
        raise RuntimeError("Unexpected files in release")
    for remote in REMOTES:
        git("push", remote, f"{commit}:refs/heads/main")
        if remote_head(remote) != commit:
            raise RuntimeError(f"Failed to verify {remote}")
    verify_pages(commit)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--publish", action="store_true", help="Publish validated outputs to both configured remotes")
    action.add_argument("--verify-pages", action="store_true", help="Compare deployed HTML to HEAD, without scanning")
    action.add_argument("--validate", action="store_true", help="Validate existing full outputs, offline")
    args = parser.parse_args()
    os.umask(0o077)
    if args.verify_pages:
        verify_pages(git("rev-parse", "HEAD"))
        return
    if args.validate:
        print(validate_release(ROOT, full=True))
        return
    with (ROOT / "data/.morning.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Morning collection already in progress") from None
        collect(args.publish)


def county_watch():
    try:
        return subprocess.run([sys.executable, "scripts/sheriff_watch.py"], cwd=ROOT, timeout=180).returncode
    except subprocess.TimeoutExpired:
        print("Private county watch timed out")
        return 1


def collect(publish_results):
    base = preflight() if publish_results else None
    subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=ROOT, check=True, timeout=180)
    audit = ROOT / "data/audit"
    audit.mkdir(parents=True, exist_ok=True)
    start = datetime.now(ZoneInfo("America/Chicago"))
    log = audit / f"morning-{start:%Y%m%d-%H%M%S}.log"
    print(f"Private scan log {log}", flush=True)
    with ThreadPoolExecutor(max_workers=1) as executor, log.open("w") as stream:
        watch = executor.submit(county_watch)
        result = subprocess.run([sys.executable, "scan.py", "refresh", "full"], cwd=ROOT,
                                stdout=stream, stderr=subprocess.STDOUT)
    if result.returncode:
        raise RuntimeError(f"Full refresh failed. See {log}")
    counts = validate_release(ROOT, full=True)
    meta = json.loads((ROOT / "data/last_scan.json").read_bytes())
    if datetime.fromisoformat(meta["started_at"]) < start:
        raise RuntimeError("No fresh run metadata")
    print(json.dumps({"counts": counts, "changes": meta["changes"],
                      "seconds": meta["seconds"], "source_caps": meta["source_caps"]}))
    # Verify encrypted local evidence before releasing listings. Private notices
    # have independent coverage and are never part of the public commit.
    write_review()
    backup()
    if publish_results:
        publish(base)
    if watch.result():
        raise RuntimeError("MLS run succeeded but the independent county records check was incomplete")


if __name__ == "__main__":
    main()
