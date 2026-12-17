"""Offline checks only. No calls to the real launchd domain."""

import os
from pathlib import Path
import plistlib
from unittest.mock import Mock

import pytest

from scripts import install_catchup as agent


@pytest.fixture
def ctl(monkeypatch, tmp_path):
    monkeypatch.setattr(agent, "ROOT", tmp_path / "project with spaces")
    monkeypatch.setattr(agent, "AGENT", tmp_path / "agents" / f"{agent.LABEL}.plist")
    monkeypatch.setattr(agent, "LOGS", tmp_path / "logs")
    agent.LOGS.mkdir(mode=0o700)
    fake = Mock()
    monkeypatch.setattr(agent, "launchctl", fake)
    return fake


def test_install_is_private_idempotent_and_removable(ctl):
    status = f"\tpath = {agent.AGENT}\n\tstate = not running\n"
    ctl.side_effect = [None, "", status, status, status, "", None]
    agent.configure(remove=False)
    assert agent.AGENT.stat().st_mode & 0o777 == 0o600
    spec = plistlib.loads(agent.AGENT.read_bytes())
    assert spec["ProgramArguments"] == [str(agent.ROOT / ".venv/bin/python"),
                                        str(agent.ROOT / "scripts/morning.py"), "--catch-up"]
    assert spec["StartCalendarInterval"] == [{"Minute": i} for i in (0, 15, 30, 45)]
    assert spec["RunAtLoad"] and spec["Umask"] == 0o077
    assert spec["WorkingDirectory"] == str(agent.ROOT)
    assert "/opt/homebrew/bin" in spec["EnvironmentVariables"]["PATH"].split(":")
    for key in ("StandardOutPath", "StandardErrorPath"):
        assert Path(spec[key]).stat().st_mode & 0o777 == 0o600
    log = Path(spec["StandardOutPath"])
    log.write_text("previous run")
    agent.configure(remove=False)
    agent.configure(remove=True)
    agent.configure(remove=True)
    assert not agent.AGENT.exists()
    assert log.read_text() == "previous run"
    assert [c.args for c in ctl.call_args_list if c.args[0] != "print"] == [
        ("bootstrap", agent.DOMAIN, str(agent.AGENT)),
        ("bootout", f"{agent.DOMAIN}/{agent.LABEL}"),
    ]


@pytest.mark.parametrize("remove", [False, True])
def test_unrelated_files_and_links_are_never_changed(ctl, remove, tmp_path):
    agent.AGENT.parent.mkdir(mode=0o700)
    agent.AGENT.write_bytes(b"my other job")
    agent.AGENT.chmod(0o600)
    with pytest.raises(RuntimeError, match="another configuration"):
        agent.configure(remove=remove)
    original = agent.AGENT.rename(tmp_path / "original")
    agent.AGENT.symlink_to(original)
    with pytest.raises(PermissionError):
        agent.configure(remove=remove)
    assert original.read_bytes() == b"my other job"
    ctl.assert_not_called()


@pytest.mark.parametrize("unsafe", ["symlink", "hardlink", "public"])
def test_unsafe_log_blocks_install_without_touching_existing_data(ctl, tmp_path, unsafe):
    ctl.return_value = None
    path = agent.LOGS / "catchup.log"
    source = tmp_path / "original"
    source.write_text("preserve")
    source.chmod(0o600)
    if unsafe == "symlink":
        path.symlink_to(source)
    elif unsafe == "hardlink":
        path.hardlink_to(source)
    else:
        source = source.rename(path)
        source.chmod(0o644)
    with pytest.raises(PermissionError):
        agent.configure(remove=False)
    assert source.read_text() == "preserve"
    assert not agent.AGENT.exists() and all(c.args[0] != "bootstrap" for c in ctl.call_args_list)


def test_cannot_overwrite_conflicting_service_or_stop_active_run(ctl):
    ctl.return_value = "path = /some/other/job.plist"
    with pytest.raises(RuntimeError, match="Another service"):
        agent.configure(remove=False)
    assert not agent.AGENT.exists()
    agent.AGENT.write_bytes(plistlib.dumps(agent.job(agent.LABEL, agent.LOGS)))
    agent.AGENT.chmod(0o600)
    ctl.return_value = f"path = {agent.AGENT}\n\tstate = running\n"
    with pytest.raises(RuntimeError, match="running"):
        agent.configure(remove=True)
    assert agent.AGENT.exists() and all(c.args[0] == "print" for c in ctl.call_args_list)


def test_failed_bootstrap_leaves_no_new_agent(ctl):
    ctl.side_effect = [None, RuntimeError("bootstrap denied")]
    with pytest.raises(RuntimeError, match="bootstrap denied"):
        agent.configure(remove=False)
    assert not os.path.lexists(agent.AGENT)


@pytest.mark.parametrize("code", [0, 1, None])
def test_one_shot_probe_reports_result_and_always_boots_out(ctl, code, capsys):
    def command(op, target, *args):
        if op == "bootstrap":
            plist = Path(args[0])
            spec = plistlib.loads(plist.read_bytes())
            assert "StartCalendarInterval" not in spec
            assert spec["ProgramArguments"][-1] == "--probe" and spec["RunAtLoad"]
            assert spec["Label"] != agent.LABEL
            for key in ("StandardOutPath", "StandardErrorPath"):
                assert Path(spec[key]).stat().st_mode & 0o777 == 0o600
            Path(spec["StandardOutPath"]).write_text("probe output")
            Path(spec["StandardErrorPath"]).write_text("probe error")
        elif op == "print":
            if code is None:
                raise RuntimeError("print failed")
            return f"path = {ctl.call_args_list[0].args[2]}\nlast exit code = {code}\n"
        else:
            assert op == "bootout" and target == ctl.call_args_list[1].args[1]

    ctl.side_effect = command
    if code is None:
        with pytest.raises(RuntimeError, match="print failed"):
            agent.probe()
    else:
        assert agent.probe() == code
    out, err = capsys.readouterr()
    assert "probe output" in out and "probe error" in err
    assert [c.args[0] for c in ctl.call_args_list] == ["bootstrap", "print", "bootout"]
    assert not agent.AGENT.exists() and not list(agent.LOGS.iterdir())
