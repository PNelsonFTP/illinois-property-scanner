"""Simulate a sleeping laptop, a slow connection and interrupted local Git releases."""

from datetime import datetime, timedelta, timezone
import fcntl
import json
import subprocess
import sys
from unittest.mock import Mock

import httpx
import pytest

from scanner import pipeline
from scanner.release_state import (ATTEMPT, COMPLETE, PENDING, chicago_day, due, hashes,
                                   read_state, retry_after, save_state)
from scripts import morning, review_report

NOW = datetime(2026, 12, 17, 12, 38, tzinfo=timezone.utc)
TODAY = "2026-12-17"


@pytest.mark.parametrize("instant,action", [
    ("2026-12-17T06:59:59-05:00", "before 06:00 Chicago"),  # EST laptop
    ("2026-12-17T12:00:00+00:00", "scan"),
    ("2026-12-17T23:59:59-06:00", "scan"),
    ("2026-03-08T10:59:59+00:00", "before 06:00 Chicago"),
    ("2026-03-08T11:00:00+00:00", "scan"),
    ("2026-11-01T12:00:00+00:00", "scan"),
])
def test_chicago_gate_across_travel_sleep_and_dst(instant, action):
    assert due(datetime.fromisoformat(instant), {}, {}) == action
    assert chicago_day("2026-12-18T04:00:00+00:00") == TODAY


def test_stale_pages_etag_saves_bandwidth_but_never_proves_release(monkeypatch):
    expected = morning.hashlib.sha256(b"new").hexdigest()
    monkeypatch.setattr(morning, "blob_hash", lambda *_: expected)
    get = Mock(side_effect=[httpx.Response(200, content=b"old", headers={"etag": '"old"'}),
                            httpx.Response(304), httpx.Response(200, content=b"new")])
    monkeypatch.setattr(morning.httpx, "get", get)
    monkeypatch.setattr(morning.time, "sleep", lambda _: None)
    morning.verify_pages("a" * 40, attempts=3)
    assert get.call_count == 3
    assert get.call_args_list[1].kwargs["headers"] == {"If-None-Match": '"old"'}
    get.side_effect = [httpx.Response(304)]
    with pytest.raises(RuntimeError, match="does not yet match"):
        morning.verify_pages("a" * 40, attempts=1)


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(morning, "ROOT", tmp_path)
    (tmp_path / "data/audit").mkdir(parents=True)
    (tmp_path / "data/last_scan.json").write_text('{"started_at":"2026-12-16T12:00:00+00:00"}')
    (tmp_path / "dashboard").mkdir()
    (tmp_path / pipeline.DASHBOARD).write_text("old")
    for name in ("collect", "county_watch", "verify_pages", "backup", "write_review"):
        monkeypatch.setattr(morning, name, Mock(return_value=None))
    return tmp_path


def test_catch_up_after_wake_only_once_and_no_bandwidth_after_success(workspace, monkeypatch):
    def complete(publish):
        assert publish
        save_state(workspace, COMPLETE, {"day": TODAY, "commit": "abc", "county_complete": True,
                   "hashes": hashes(workspace, ["data/last_scan.json", pipeline.DASHBOARD])})
    morning.collect.side_effect = complete
    monkeypatch.setattr(morning, "preflight", Mock(side_effect=AssertionError("unexpected network")))
    morning.catch_up(NOW - timedelta(hours=1))
    morning.collect.assert_not_called()
    morning.catch_up(NOW)
    morning.catch_up(NOW + timedelta(hours=6))
    morning.collect.assert_called_once_with(True)
    assert read_state(workspace, ATTEMPT)["result"] == "verified"


def test_verify_existing_release_once_after_install(workspace, monkeypatch):
    meta = {"started_at": NOW.isoformat(), "source_caps": [], "fetch_health": {"failed": 0}}
    (workspace / "data/last_scan.json").write_text(json.dumps(meta))
    save_state(workspace, "fetch-20261217-123800.json", {"health": meta["fetch_health"], "truncated": []})
    monkeypatch.setattr(morning, "preflight", Mock(return_value="a" * 40))
    monkeypatch.setattr(morning, "validate_release", Mock())
    monkeypatch.setattr(morning, "county_complete", lambda _: True)
    monkeypatch.setattr(morning, "blob_hash", lambda _, name: hashes(workspace, [name])[name])
    morning.catch_up(NOW)
    morning.catch_up(NOW + timedelta(minutes=15))
    morning.collect.assert_not_called()
    morning.preflight.assert_called_once()
    morning.verify_pages.assert_called_once_with("a" * 40)
    morning.backup.assert_called_once()
    assert read_state(workspace, COMPLETE)["day"] == TODAY
    assert read_state(workspace, ATTEMPT)["action"] == "verify"


def test_lock_skips_overlapping_scheduler(workspace, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["morning.py", "--catch-up"])
    monkeypatch.setattr(morning.os, "umask", lambda _: None)
    with (workspace / "data/.morning.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        morning.main()
    assert "already in progress" in capsys.readouterr().out
    morning.collect.assert_not_called()


def test_slow_connection_backoff_and_next_day_reset(workspace, monkeypatch):
    monkeypatch.setattr(morning.time, "time", NOW.timestamp)
    morning.collect.side_effect = TimeoutError("offline")
    with pytest.raises(TimeoutError):
        morning.catch_up(NOW)
    record = read_state(workspace, ATTEMPT)
    assert record["retry_at"] == NOW.timestamp() + 900
    assert "offline" not in json.dumps(record)
    morning.catch_up(NOW + timedelta(minutes=10))
    morning.collect.assert_called_once()
    with pytest.raises(TimeoutError):
        morning.catch_up(NOW + timedelta(minutes=15))
    assert read_state(workspace, ATTEMPT)["failures"] == 2
    assert [retry_after(n) for n in (1, 2, 3, 4, 5, 99)] == [15, 30, 60, 120, 240, 240]
    assert due(NOW + timedelta(days=1), {}, {**record, "retry_at": float("inf")}) == "scan"


def test_private_county_retry_keeps_published_mls_and_labels_check_time(workspace):
    record = {"day": TODAY, "commit": "good", "county_complete": False, "started_at": NOW.isoformat(),
              "hashes": hashes(workspace, ["data/last_scan.json", pipeline.DASHBOARD])}
    save_state(workspace, COMPLETE, record)
    watch = {"enabled_sources_complete": True, "generated_at": (NOW + timedelta(hours=1)).isoformat(),
             "records": [], "coverage": {}}
    save_state(workspace, "sheriff-watch-latest.json", watch)
    morning.catch_up(NOW + timedelta(hours=1))
    morning.collect.assert_not_called()
    morning.county_watch.assert_called_once()
    morning.backup.assert_called_once()
    assert read_state(workspace, COMPLETE)["county_complete"]
    assert "County follow-up completed at 07:38 AM CST" in review_report.review_text(record, watch, [], {})


@pytest.fixture
def pending(workspace, monkeypatch):
    # All repos, configuration and identities in this fixture are local to the test.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Test Scanner")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "test@example.invalid")
    git = morning.git
    git("init", "-q", "-b", "main")
    (workspace / "scanner").mkdir()
    (workspace / ".gitignore").write_text("data/audit/\ndata/.staging/\ndata/.refresh.lock\ndata/.regional-cache/\n")
    obsolete = "distressed-properties/by-area/former.md"
    old = workspace / obsolete
    old.parent.mkdir(parents=True)
    old.write_text("# Distressed Properties — Former")
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    monkeypatch.setenv("SCANNER_MORNING_BASE", base)
    monkeypatch.setattr(morning, "REMOTES", {"origin": "private", "public": "website"})
    heads = {"origin": base, "public": base}
    monkeypatch.setattr(morning, "remote_head", heads.__getitem__)
    monkeypatch.setattr(morning, "validate_release", Mock(return_value={}))
    monkeypatch.setattr(pipeline, "validate_release", Mock(return_value={}))
    monkeypatch.setattr(morning, "county_complete", Mock(return_value=True))
    previous_run = subprocess.run

    def worker(cmd, **kwargs):
        if cmd[:2] != [sys.executable, "-c"]:
            return previous_run(cmd, **kwargs)
        stage = kwargs["cwd"]
        for path in morning.release_files():
            if path != obsolete:
                (stage / path).parent.mkdir(parents=True, exist_ok=True)
                (stage / path).write_text("new")
        (stage / "data/last_scan.json").write_text(json.dumps({
            "started_at": NOW.isoformat(), "source_caps": [], "fetch_health": {"failed": 0}}))
        return subprocess.CompletedProcess(cmd, 0)
    monkeypatch.setattr(subprocess, "run", worker)
    pipeline.run_staged(workspace, ["--enable-counties"], render=True)
    assert not old.exists()
    record = read_state(workspace, PENDING)
    assert record["hashes"][obsolete] is None
    assert record["base"] == base
    return record, heads, git


def test_interrupted_push_and_delayed_pages_resume_without_duplicate(workspace, pending, monkeypatch):
    record, heads, git = pending
    # Simulate a prior interruption after staging, including an obsolete town.
    git("add", "-A")
    pushes = []
    def push(*args):
        if args[0] != "push":
            return git(*args)
        _, remote, ref = args
        pushes.append(remote)
        assert ref.endswith(":refs/heads/main")
        if pushes == ["origin", "public"]:
            raise TimeoutError("offline")
        heads[remote] = ref.split(":")[0]
    monkeypatch.setattr(morning, "git", push)
    with pytest.raises(TimeoutError):
        morning.finish_publication(record)
    assert heads["origin"] != heads["public"]
    assert read_state(workspace, PENDING) and not read_state(workspace, COMPLETE)
    morning.verify_pages.side_effect = [RuntimeError("Pages stale"), None]
    with pytest.raises(RuntimeError, match="Pages stale"):
        morning.finish_publication(record)
    assert not read_state(workspace, COMPLETE)
    morning.catch_up(NOW)
    assert git("rev-list", "--count", "HEAD") == "2"
    assert git("status", "--porcelain") == ""
    assert read_state(workspace, COMPLETE)["commit"] == heads["origin"] == heads["public"]
    assert not read_state(workspace, PENDING)
    assert pushes == ["origin", "public", "public"]
    morning.collect.assert_not_called()
    morning.catch_up(NOW)
    morning.collect.assert_not_called()


@pytest.mark.parametrize("case", ["changed", "unrelated", "diverged", "backup"])
def test_guard_against_unsafe_recovery(workspace, pending, case):
    record, heads, git = pending
    if case == "changed":
        (workspace / pipeline.DASHBOARD).write_text("edited")
    elif case == "unrelated":
        (workspace / "user.txt").write_text("in progress")
        git("add", "user.txt")
    elif case == "diverged":
        heads["public"] = "b" * 40
    else:
        morning.backup.side_effect = RuntimeError("backup unavailable")
    with pytest.raises(RuntimeError):
        morning.finish_publication(record)
    assert git("rev-parse", "HEAD") == record["base"]
    assert not read_state(workspace, COMPLETE)
    morning.verify_pages.assert_not_called()
    with pytest.raises(RuntimeError, match="waiting"):
        pipeline.check_publication_base(workspace, None)
