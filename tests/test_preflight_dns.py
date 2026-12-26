"""Offline tests for a scheduled wake while DNS is unavailable."""

from datetime import datetime, timedelta
import json
import subprocess
from unittest.mock import Mock

import pytest

from scanner.release_state import ATTEMPT, COMPLETE, PENDING, CENTRAL, read_state, save_state
from scripts import morning


NOW = datetime(2026, 12, 20, 6, 13, 24, tzinfo=CENTRAL)
HEAD = "a" * 40


@pytest.fixture
def scheduled(tmp_path, monkeypatch):
    monkeypatch.setattr(morning, "ROOT", tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data/last_scan.json").write_text('{"started_at":"2026-12-19T12:00:00+00:00"}')
    monkeypatch.setattr(morning.time, "time", NOW.timestamp)
    monkeypatch.setattr(morning.subprocess, "run", Mock(side_effect=AssertionError("unexpected subprocess")))
    return tmp_path


def simulate_git(monkeypatch, *, failing="origin", reason="Could not resolve host: github.com", code=128):
    """Exercise the actual URL guard, preflight classification and Git options."""
    calls = []

    def response(cmd, **kwargs):
        assert cmd[0] == "git" and kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"
        if cmd[1] == "remote":
            assert cmd[2:-1] == ["get-url", "--push", "--all"]
            return morning.REMOTES[cmd[-1]]
        if cmd[1] != "ls-remote":
            return {"branch": "main", "status": "", "rev-parse": HEAD}[cmd[1]]
        assert kwargs["env"]["LC_ALL"] == "C" and kwargs["stderr"] == subprocess.PIPE
        calls.append(cmd[2])
        if cmd[2] != morning.REMOTES[failing]:
            return HEAD + "\trefs/heads/main"
        if reason is None:
            return "b" * 40 + "\trefs/heads/main"
        err = f"fatal: unable to access '{cmd[2]}/': {reason}\n"
        raise subprocess.CalledProcessError(code, cmd, stderr=err)

    monkeypatch.setattr(morning.subprocess, "check_output", response)
    return calls


@pytest.mark.parametrize("remote", ["origin", "public"])
def test_dns_defers_only_initial_scan_and_rechecks_both_heads(scheduled, monkeypatch, capsys, remote):
    calls = simulate_git(monkeypatch, failing=remote)
    for minute in (0, 15, 30, 45, 60):
        at = NOW + timedelta(minutes=minute)
        monkeypatch.setattr(morning.time, "time", at.timestamp)
        with pytest.raises(morning.PreflightDNSUnavailable):
            morning.catch_up(at)
        state = read_state(scheduled, ATTEMPT)
        assert state["result"] == "deferred" and state["failures"] == 0
        assert state["retry_at"] == at.timestamp() + 60
        check_count = len(calls)
        morning.catch_up(at + timedelta(seconds=59))
        assert len(calls) == check_count
    expected = [morning.REMOTES["origin"]] if remote == "origin" else list(morning.REMOTES.values())
    assert calls == expected * 5
    assert not read_state(scheduled, COMPLETE) and not read_state(scheduled, PENDING)
    log = capsys.readouterr().out
    assert "2026-12-20T06:13:24-06:00 scan deferred (PreflightDNSUnavailable)" in log
    assert "Next check eligible at 2026-12-20T06:14:24-06:00" in log


@pytest.mark.parametrize("reason,code", [
    ("Could not resolve host: github.com", 1),
    ("Could not resolve host: github.com.example", 128),
    ("Could not resolve proxy: private-proxy", 128),
    ("SSL certificate problem", 128),
    ("authentication failed: secret", 128),
    ("HTTP 403\nCould not resolve host: github.com", 128),
])
def test_other_git_errors_keep_normal_backoff_and_private_messages(scheduled, monkeypatch, capsys, reason, code):
    simulate_git(monkeypatch, reason=reason, code=code)
    with pytest.raises(subprocess.CalledProcessError):
        morning.catch_up(NOW)
    state = read_state(scheduled, ATTEMPT)
    assert state["result"] == "failed" and state["failures"] == 1
    assert state["retry_at"] == NOW.timestamp() + 900
    captured = capsys.readouterr()
    assert reason not in json.dumps(state) + captured.out + captured.err


def test_same_day_verification_does_not_take_scan_dns_shortcut(scheduled, monkeypatch):
    (scheduled / "data/last_scan.json").write_text(json.dumps({"started_at": NOW.isoformat()}))
    simulate_git(monkeypatch)
    with pytest.raises(morning.PreflightDNSUnavailable):
        morning.catch_up(NOW)
    state = read_state(scheduled, ATTEMPT)
    assert state["action"] == "verify" and state["result"] == "failed"
    assert state["failures"] == 1 and state["retry_at"] == NOW.timestamp() + 900


def test_real_failure_count_survives_dns_and_remote_mismatch_still_stops(scheduled, monkeypatch):
    save_state(scheduled, ATTEMPT, {"day": NOW.date().isoformat(), "failures": 3})
    simulate_git(monkeypatch)
    with pytest.raises(morning.PreflightDNSUnavailable):
        morning.catch_up(NOW)
    assert read_state(scheduled, ATTEMPT)["failures"] == 3
    at = NOW + timedelta(minutes=1)
    monkeypatch.setattr(morning.time, "time", at.timestamp)
    simulate_git(monkeypatch, failing="public", reason=None)
    with pytest.raises(RuntimeError, match="Review public/main"):
        morning.catch_up(at)
    state = read_state(scheduled, ATTEMPT)
    assert state["failures"] == 4 and state["retry_at"] == at.timestamp() + 120 * 60


def test_dns_during_publication_recovery_preserves_checkpoint_and_backoff(scheduled, monkeypatch):
    simulate_git(monkeypatch)
    pending = {"base": HEAD}
    save_state(scheduled, PENDING, pending)
    monkeypatch.setattr(morning, "finish_publication", lambda _: morning.remote_head("origin"))
    with pytest.raises(subprocess.CalledProcessError):
        morning.catch_up(NOW)
    assert read_state(scheduled, PENDING) == pending
    state = read_state(scheduled, ATTEMPT)
    assert state["action"] == "resume" and state["result"] == "failed"
    assert state["failures"] == 1 and state["retry_at"] == NOW.timestamp() + 900
