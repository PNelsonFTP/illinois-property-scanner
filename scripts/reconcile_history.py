#!/usr/bin/env python3
"""Reconcile local scan history with committed observations. Offline and idempotent."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scanner.compile import compile_records

HISTORY = ROOT / "data/history"
AUDIT = ROOT / "data/audit"


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def observations(rows):
    # Alternate links can change without a new observation.
    return sorted((str(r.get("property_id") or r.get("address")), r.get("verified_at") or "",
                   str(r.get("list_price")), str(r.get("dom")), r.get("status") or "") for r in rows)


def signature(rows):
    return hashlib.sha256(json.dumps(observations(rows)).encode()).hexdigest()


def restore_baseline():
    """Recover the pre-history snapshot and replay the original discovery inputs privately."""
    commit = git("log", "--reverse", "--format=%H", "--", "v2_compiled.json").splitlines()[0].decode()
    blob = git("show", f"{commit}:v2_compiled.json")
    rows = json.loads(blob)
    stamps = {r["verified_at"] for r in rows}
    if len(stamps) != 1 or len(rows) != json.loads(git("show", f"{commit}:data/last_scan.json"))["total_properties"]:
        raise ValueError("Initial revision cannot be reconstructed unambiguously")
    stamp = datetime.fromisoformat(stamps.pop()).astimezone(timezone.utc).strftime("%Y%m%d-%H%M%S")
    out = HISTORY / f"compiled-{stamp}.json"
    if not out.exists():
        with out.open("xb") as stream:
            stream.write(blob)
    if out.read_bytes() != blob:
        raise ValueError("Existing baseline differs from Git. Left intact.")
    baseline = HISTORY / f"baseline-{stamp}.json"
    if not baseline.exists():
        with baseline.open("x") as stream:
            json.dump({"source_commit": commit, "current_count": len(rows),
                       "sha256": hashlib.sha256(blob).hexdigest(),
                       "comparison": None, "reason": "First committed snapshot"}, stream, indent=2)
    for path in git("ls-tree", "--name-only", "-r", commit, "data/raw").decode().splitlines():
        if not path.endswith(".json"):
            continue
        raw = git("show", f"{commit}:{path}")
        data = json.loads(raw)
        if data["count"] != len(data["records"]):
            raise ValueError(f"Bad count in {path}")
        # Replays must never become live inventory or price observations.
        replay = HISTORY / ("replay-" + Path(path).name)
        if replay.exists():
            if json.loads(replay.read_bytes())["source_sha256"] != hashlib.sha256(raw).hexdigest():
                raise ValueError(f"Prior replay differs: {path}")
            continue
        accepted, stats, rejected = compile_records(data["records"], write_audit=False)
        with replay.open("x") as stream:
            json.dump({
                "kind": "historical_replay", "source_commit": commit,
                "source_path": path, "source_sha256": hashlib.sha256(raw).hexdigest(),
                "fetched_at": data["fetched_at"], "input_count": data["count"],
                "replayed_at": datetime.now(timezone.utc).isoformat(), "live_reverified": False,
                "statistics": stats, "rejections": dict(Counter(r["reason"] for r in rejected)),
                "candidates": [{k: row.get(k) for k in ("property_id", "listing_id", "address",
                    "city", "zip", "list_price", "distress_types", "distress_score")} for row in accepted],
            }, stream, indent=2)


def reconcile():
    scans = sorted(HISTORY.glob("compiled-*.json"))
    signatures = set()
    totals = Counter()
    paired = set()
    for path in scans:
        stamp = path.stem.removeprefix("compiled-")
        rows = json.loads(path.read_bytes())
        signatures.add(signature(rows))
        paired.add(stamp)
        totals["observations"] += len(rows)
        changes = HISTORY / f"changes-{stamp}.json"
        if not changes.exists():
            changes = HISTORY / f"baseline-{stamp}.json"
        if json.loads(changes.read_bytes())["current_count"] != len(rows):
            raise ValueError(f"Count mismatch for {stamp}")
        totals["snapshots"] += 1
    for path in HISTORY.glob("changes-[0-9]*.json"):
        if path.stem.removeprefix("changes-") not in paired:
            raise ValueError(f"Unpaired change report {path}")
        totals["change_reports"] += 1
    for path in AUDIT.glob("rejections-*.json"):
        data = json.loads(path.read_bytes())
        if len(data["rejections"]) != data["count"]:
            raise ValueError(f"Bad rejection count in {path}")
        if path.name.endswith("-latest.json"):
            latest = sorted(AUDIT.glob(path.name.replace("-latest", "-[0-9]*")))[-1]
            if latest.read_bytes() != path.read_bytes():
                raise ValueError(f"Stale pointer {path}")
        else:
            totals["rejection_files"] += 1
            totals["rejections"] += data["count"]
    for path in HISTORY.glob("replay-*.json"):
        totals["replay_files"] += 1
        totals["historical_raw_rows"] += json.loads(path.read_bytes())["input_count"]
    missing = []
    for rev in git("log", "--format=%H", "--", "v2_compiled.json").decode().splitlines():
        rows = json.loads(git("show", f"{rev}:v2_compiled.json"))
        totals["git_snapshots"] += 1
        if signature(rows) not in signatures:
            missing.append(rev)
    if not scans or scans[-1].read_bytes() != (ROOT / "v2_compiled.json").read_bytes():
        raise ValueError("Latest local snapshot does not match the published dataset")
    return {"checked_at": datetime.now(timezone.utc).isoformat(),
            **totals, "missing_git_observations": missing}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--restore-baseline", action="store_true",
                        help="Restore only the first Git snapshot and analyze its raw files in private history")
    args = parser.parse_args()
    os.umask(0o077)
    HISTORY.mkdir(exist_ok=True)
    AUDIT.mkdir(exist_ok=True)
    if args.restore_baseline:
        restore_baseline()
    report = reconcile()
    output = json.dumps(report, indent=2)
    (AUDIT / "history-reconciliation.json").write_text(output)
    print(output)
    return int(bool(report["missing_git_observations"]))


if __name__ == "__main__":
    raise SystemExit(main())
