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
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scanner.pipeline import DATASETS, DASHBOARD, generated_areas, validate_release
from scanner.privacy import check_public_files
from scanner.release_state import (ATTEMPT, CENTRAL, COMPLETE, PENDING, chicago_day, due,
                                   hashes, read_state, retry_after, save_state)
from scripts.evidence_backup import backup, verify
from scripts.review_report import write_review

PAGES = "https://pnelsonftp.github.io/illinois-property-scanner/"
REMOTES = {
    "origin": "https://github.com/PNelsonFTP/distressed-property-scanner.git",
    "public": "https://github.com/PNelsonFTP/illinois-property-scanner.git",
}


class PreflightDNSUnavailable(RuntimeError):
    """Git could not resolve the approved host before starting a collection."""


def probe():
    """Exercise background access to the project, credentials and existing evidence."""
    print("Checking local scanner access", flush=True)
    if not shutil.which("node"):
        raise RuntimeError("Node is missing from the background PATH")
    with tempfile.NamedTemporaryFile(dir=ROOT / "data/audit"):
        pass
    with tempfile.NamedTemporaryFile(dir=ROOT / ".git"):
        pass
    verify("latest")
    head = git("rev-parse", "HEAD")
    for remote in REMOTES:
        if remote_head(remote) != head:
            raise RuntimeError(f"Review {remote}/main before enabling catch-up")
    print("Project, Node, Git, remote heads and encrypted backup verified")


def git(*args):
    # Only the read-only remote check needs a stable, inspectable diagnostic.
    lookup = args[0] == "ls-remote"
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    if lookup:
        env["LC_ALL"] = "C"
    return subprocess.check_output(
        ["git", *args], cwd=ROOT, timeout=120, text=True,
        env=env, stderr=subprocess.PIPE if lookup else None,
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
        try:
            tip = remote_head(remote)
        except subprocess.CalledProcessError as exc:
            url = REMOTES[remote]
            if (exc.returncode == 128 and exc.cmd == ["git", "ls-remote", url, "refs/heads/main"]
                    and re.fullmatch(rf"fatal: unable to access '{re.escape(url)}/?': Could not resolve host: github\.com",
                                     (exc.stderr or "").strip())):
                raise PreflightDNSUnavailable(f"GitHub DNS unavailable checking {remote}/main") from None
            raise
        if tip != head:
            raise RuntimeError(f"Review {remote}/main before publishing. No reset or force push.")
    return head


def release_files(base="HEAD"):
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
    for name in git("diff", "--no-renames", "--diff-filter=D", "--name-only",
                    base, "--", "distressed-properties/by-area").splitlines():
        if git("show", f"{base}:{name}").startswith("# Distressed Properties — "):
            paths.add(name)
    return sorted(paths)


def verify_pages(commit, attempts=20):
    """Pages can lag the push. Compare the served file with the exact Git blob."""
    expected = blob_hash(commit, DASHBOARD)
    headers = {}
    for n in range(attempts):
        try:
            response = httpx.get(PAGES + DASHBOARD, params={"v": commit[:12]},
                                 headers=headers, timeout=httpx.Timeout(15, read=45))
            if response.status_code == 200:
                if hashlib.sha256(response.content).hexdigest() == expected:
                    print(f"Verified deployed dashboard {commit[:12]} at {PAGES}")
                    return
                # Recheck an unchanged old deployment without downloading the
                # whole page again. A 304 never validates the new release.
                tag = response.headers.get("etag")
                headers = {"If-None-Match": tag} if tag else {}
        except httpx.HTTPError as exc:
            print(f"Pages check {n + 1} failed: {type(exc).__name__}")
        if n + 1 < attempts:
            time.sleep(10)
    raise RuntimeError("Dashboard on Pages does not yet match the validated commit")


def blob_hash(commit, name):
    return hashlib.sha256(subprocess.check_output(["git", "show", f"{commit}:{name}"], cwd=ROOT)).hexdigest()


def validate_pending(record):
    """Derive the allowlist locally. Never supply paths from a journal to Git."""
    base = record["base"]
    if not re.fullmatch(r"[0-9a-f]{40}", base) or git("branch", "--show-current") != "main":
        raise RuntimeError("Expected a main release with a known base")
    files = release_files(base)
    check_public_files(ROOT, files)
    meta = json.loads((ROOT / "data/last_scan.json").read_bytes())
    if (meta["started_at"] != record["started_at"] or meta["source_caps"]
            or hashes(ROOT, files) != record["hashes"]):
        raise RuntimeError("Generated files differ from the validated scan")
    validate_release(ROOT, full=True)
    return files


def publish(record, files):
    """Resume only the recorded release, including after either push or a Pages lag."""
    base = record["base"]
    day = chicago_day(record["started_at"])
    title = f"Refresh validated Illinois property listings for {day}"
    commit = git("rev-parse", "HEAD")
    heads = {remote: remote_head(remote) for remote in REMOTES}
    if not set(heads.values()) <= {base, commit}:
        raise RuntimeError("Remote changed independently. Review before publishing.")
    if commit == base:
        # An interrupted git add can leave staged release files. Never replace
        # different staged content, or include unrelated edits in the release.
        staged = set(git("diff", "--cached", "--no-renames", "--name-only").splitlines())
        changes = set(git("diff", "--no-renames", "--name-only", "HEAD").splitlines())
        changes.update(git("ls-files", "--others", "--exclude-standard").splitlines())
        if (not (changes | staged) <= set(files)
                or (staged and git("diff", "--name-only", "--", *sorted(staged)))):
            raise RuntimeError("Unexpected working tree or index changes")
        if hashes(ROOT, files) != record["hashes"]:
            raise RuntimeError("Generated files changed before commit")
        unstaged = sorted(set(files) - staged)
        if unstaged:
            git("add", "--", *unstaged)
        if not git("diff", "--cached", "--name-only"):
            raise RuntimeError("No new scan artifacts")
        git("commit", "--only", "-m", title, "--", *files)
        commit = git("rev-parse", "HEAD")
    if (git("branch", "--show-current") != "main" or git("status", "--porcelain")
            or git("log", "-1", "--format=%P") != base or git("log", "-1", "--format=%s") != title
            or set(git("diff", "--no-renames", "--name-only", base, commit).splitlines()) - set(files)
            or hashes(ROOT, files) != record["hashes"]):
        raise RuntimeError("Expected only the validated release commit on clean main")
    for remote, tip in heads.items():
        if tip == base:
            git("push", remote, f"{commit}:refs/heads/main")
    if any(remote_head(remote) != commit for remote in REMOTES):
        raise RuntimeError("Failed to verify published heads")
    verify_pages(commit)
    return commit


def county_complete(started):
    watch = read_state(ROOT, "sheriff-watch-latest.json")
    return bool(watch.get("enabled_sources_complete")
                and chicago_day(watch["generated_at"]) == chicago_day(started)
                and datetime.fromisoformat(watch["generated_at"]).timestamp()
                >= datetime.fromisoformat(started).timestamp() - 180)


def mark_complete(started, commit, stamp, county_ok):
    day = chicago_day(started)
    record = {"day": day, "started_at": started, "commit": commit, "backup": stamp,
              "county_complete": county_ok, "verified_at": datetime.now(CENTRAL).isoformat(),
              "hashes": {name: blob_hash(commit, name) for name in ("data/last_scan.json", DASHBOARD)}}
    save_state(ROOT, COMPLETE, record)
    print(f"Verified publication for {day} at {commit[:12]}", flush=True)


def finish_publication(pending, *, watch_ok=True):
    files = validate_pending(pending)
    write_review()
    stamp = backup()
    commit = publish(pending, files)
    started = pending["started_at"]
    complete = watch_ok and county_complete(started)
    mark_complete(started, commit, stamp, complete)
    (ROOT / "data/audit" / PENDING).unlink()
    if not complete and chicago_day(started) == datetime.now(CENTRAL).date().isoformat():
        raise RuntimeError("Release verified. The private county watch needs a separate retry.")


def recover_current(meta):
    """Adopt an already published scan only after independent verification."""
    head = preflight()
    validate_release(ROOT, full=True)
    if meta["source_caps"]:
        raise RuntimeError("Review capped discovery results")
    started = meta["started_at"]
    source = datetime.fromisoformat(started).strftime("fetch-%Y%m%d-%H%M%S.json")
    report = read_state(ROOT, source)
    if not report or report["health"] != meta["fetch_health"] or report["truncated"]:
        raise RuntimeError("Missing or incomplete full discovery audit")
    write_review()
    stamp = backup()
    verify_pages(head)
    mark_complete(started, head, stamp, county_complete(started))


def catch_up(now):
    """Called with the same lock held for both the scheduler and macOS checks."""
    day = now.astimezone(CENTRAL).date().isoformat()
    pending = read_state(ROOT, PENDING)
    complete = read_state(ROOT, COMPLETE)
    attempt = read_state(ROOT, ATTEMPT)
    if pending or (complete.get("day") == day
                   and complete.get("hashes") != hashes(ROOT, ["data/last_scan.json", DASHBOARD])):
        complete = {}
    action = due(now, complete, attempt)
    if action not in ("scan", "county"):
        print(f"{now.isoformat()} {action}", flush=True)
        return
    failures = attempt.get("failures", 0) if attempt.get("day") == day else 0
    run = {"day": day, "started_at": now.isoformat(), "action": "resume" if pending else action}
    save_state(ROOT, ATTEMPT, run)
    try:
        if pending:
            finish_publication(pending)
            complete = read_state(ROOT, COMPLETE)
        if complete.get("day") != day:
            meta = json.loads((ROOT / "data/last_scan.json").read_bytes())
            if chicago_day(meta["started_at"]) == day:
                run["action"] = "verify"
                save_state(ROOT, ATTEMPT, run)
                recover_current(meta)
            else:
                collect(True)
            complete = read_state(ROOT, COMPLETE)
        if complete["day"] != day:
            raise RuntimeError("No verified publication for the requested Chicago date")
        if not complete["county_complete"]:
            if county_watch() or not county_complete(complete["started_at"]):
                raise RuntimeError("Private county watch remains incomplete")
            write_review()
            complete.update(county_complete=True, backup=backup())
            save_state(ROOT, COMPLETE, complete)
        save_state(ROOT, ATTEMPT, {**run, "result": "verified", "commit": complete["commit"]})
    except Exception as exc:
        # Early wakes can precede DNS. Do not spend the full scan retry budget
        # when we never reached the tests, county watch or listing sources.
        deferred = run["action"] == "scan" and isinstance(exc, PreflightDNSUnavailable)
        if not deferred:
            failures += 1
        delay = 1 if deferred else retry_after(failures)
        ended = time.time()
        retry_at = ended + delay * 60
        status = "deferred" if deferred else "failed"
        error = type(exc).__name__
        stamp = datetime.fromtimestamp(ended, CENTRAL).isoformat(timespec="seconds")
        eligible = datetime.fromtimestamp(retry_at, CENTRAL).isoformat(timespec="seconds")
        save_state(ROOT, ATTEMPT, {**run, "result": status, "error": error,
                                   "failures": failures, "retry_at": retry_at})
        print(f"{stamp} {run['action']} {status} ({error}). Next check eligible at {eligible}", flush=True)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--publish", action="store_true", help="Publish validated outputs to both configured remotes")
    action.add_argument("--catch-up", action="store_true", help="Ensure today's release after 06:00 Chicago")
    action.add_argument("--verify-pages", action="store_true", help="Compare deployed HTML to HEAD, without scanning")
    action.add_argument("--validate", action="store_true", help="Validate existing full outputs, offline")
    action.add_argument("--probe", action="store_true", help="Test background access without collecting or publishing")
    args = parser.parse_args()
    os.umask(0o077)
    if args.probe:
        probe()
        return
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
            if args.catch_up:
                print("Morning collection already in progress")
                return
            raise RuntimeError("Morning collection already in progress") from None
        if args.catch_up:
            catch_up(datetime.now(CENTRAL))
        elif pending := read_state(ROOT, PENDING):
            if not args.publish:
                raise RuntimeError("Pending publication. Use --publish to resume.")
            finish_publication(pending)
        else:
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
    start = datetime.now(CENTRAL)
    log = audit / f"morning-{start:%Y%m%d-%H%M%S}.log"
    print(f"Private scan log {log}", flush=True)
    with ThreadPoolExecutor(max_workers=1) as executor, log.open("w") as stream:
        watch = executor.submit(county_watch)
        env = os.environ.copy()
        env.pop("SCANNER_MORNING_BASE", None)
        if base:
            env["SCANNER_MORNING_BASE"] = base
        result = subprocess.run([sys.executable, "scan.py", "refresh", "full"], cwd=ROOT, env=env,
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
    if publish_results:
        pending = read_state(ROOT, PENDING)
        if pending.get("base") != base or pending["started_at"] != meta["started_at"]:
            raise RuntimeError("Missing validated publication checkpoint")
        finish_publication(pending, watch_ok=not watch.result())
        return
    write_review()
    backup()
    if watch.result():
        raise RuntimeError("MLS run succeeded but the independent county records check was incomplete")


if __name__ == "__main__":
    main()
