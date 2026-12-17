#!/usr/bin/env python3
"""Manage a per-user macOS safety check for the Illinois morning scan."""

import argparse
import os
from pathlib import Path
import plistlib
import re
import stat
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
LABEL = "com.pnelson.illinois-property-scanner.catchup"
DOMAIN = f"gui/{os.getuid()}"
LIBRARY = Path.home() / "Library"
AGENT = LIBRARY / "LaunchAgents" / f"{LABEL}.plist"
LOGS = LIBRARY / "Logs/IllinoisPropertyScanner"


def job(label, folder, *, probe=False):
    spec = {
        "Label": label,
        "ProgramArguments": [str(ROOT / ".venv/bin/python"), str(ROOT / "scripts/morning.py"),
                             "--probe" if probe else "--catch-up"],
        "WorkingDirectory": str(ROOT),
        "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"},
        "Umask": 0o077,
        "StandardOutPath": str(folder / "catchup.log"),
        "StandardErrorPath": str(folder / "catchup.err"),
        "RunAtLoad": True,
    }
    if not probe:
        # Calendar events missed during sleep coalesce on wake. The scanner owns
        # the Chicago date, hour and duplicate-run checks regardless of local TZ.
        spec["StartCalendarInterval"] = [{"Minute": n} for n in range(0, 60, 15)]
    return spec


def owned(path, *, directory=False):
    info = path.lstat()
    valid = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    forbidden = 0o022 if directory and path == AGENT.parent else 0o077
    if not valid or info.st_uid != os.getuid() or info.st_mode & forbidden:
        raise PermissionError(f"Unsafe ownership, type or permissions for {path}")


def launchctl(*args):
    result = subprocess.run(["/bin/launchctl", *args], capture_output=True, text=True, timeout=30)
    if result.returncode:
        if args[0] == "print" and (result.returncode == 113 or "Could not find service" in result.stderr):
            return None
        raise RuntimeError(result.stderr.strip() or f"launchctl {args[0]} exited {result.returncode}")
    return result.stdout


def loaded(path, label):
    status = launchctl("print", f"{DOMAIN}/{label}")
    if status is not None and f"path = {path}" not in (s.strip() for s in status.splitlines()):
        raise RuntimeError(f"Another service already uses {label}")
    return status


def check_file(expected):
    owned(AGENT)
    if AGENT.read_bytes() != expected:
        raise RuntimeError(f"Refusing to change another configuration at {AGENT}")


def prepare_logs(spec):
    # launchd can create these before applying the worker's umask.
    for key in ("StandardOutPath", "StandardErrorPath"):
        path = Path(spec[key])
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            owned(path)
        else:
            os.close(fd)


def configure(*, remove):
    spec = job(LABEL, LOGS)
    expected = plistlib.dumps(spec)
    if not remove:
        AGENT.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if AGENT.parent.exists():
        owned(AGENT.parent, directory=True)
    exists = os.path.lexists(AGENT)
    if exists:
        check_file(expected)
    status = loaded(AGENT, LABEL)
    if status is not None and not exists:
        raise RuntimeError(f"Loaded {LABEL} has no matching configuration")
    if remove:
        if status is not None:
            if re.search(r"^\s*(?:pid = \d+|state = running)$", status, re.M):
                raise RuntimeError("Wait for the running check to finish before removing its agent")
            launchctl("bootout", f"{DOMAIN}/{LABEL}")
        if exists:
            check_file(expected)
            AGENT.unlink()
        print(f"Removed {LABEL}" if exists else "Catch-up agent is already absent")
        return
    prepare_logs(spec)
    if status is not None:
        print(f"Already loaded {AGENT}")
        return
    if not exists:
        # Publish the complete, owner-only file without replacing an existing path.
        with tempfile.NamedTemporaryFile(dir=AGENT.parent) as tmp:
            tmp.write(expected)
            tmp.flush()
            os.link(tmp.name, AGENT)
    try:
        launchctl("bootstrap", DOMAIN, str(AGENT))
    except RuntimeError:
        if not exists:
            check_file(expected)
            AGENT.unlink()
        raise
    if loaded(AGENT, LABEL) is None:
        raise RuntimeError("Catch-up agent did not load")
    print(f"Loaded {AGENT}")


def probe():
    """Use the actual login session and executable without scheduling a scan."""
    with tempfile.TemporaryDirectory(prefix="probe-", dir=LOGS) as temp:
        folder = Path(temp)
        label = f"{LABEL}.{folder.name}"
        path = folder / f"{label}.plist"
        spec = job(label, folder, probe=True)
        path.write_bytes(plistlib.dumps(spec))
        prepare_logs(spec)
        launchctl("bootstrap", DOMAIN, str(path))
        try:
            deadline = time.monotonic() + 360
            while time.monotonic() < deadline:
                status = loaded(path, label)
                if status is None:
                    raise RuntimeError("Probe service disappeared")
                exit_code = re.search(r"^\s*last exit code = (-?\d+)$", status, re.M)
                if exit_code:
                    code = int(exit_code[1])
                    print(f"LaunchAgent probe exit code {code}")
                    return code
                if "last terminating signal =" in status:
                    raise RuntimeError("Probe was terminated by a signal")
                time.sleep(1)
            raise TimeoutError("LaunchAgent probe did not complete in six minutes")
        finally:
            try:
                launchctl("bootout", f"{DOMAIN}/{label}")
            finally:
                for key, stream in [("StandardOutPath", sys.stdout), ("StandardErrorPath", sys.stderr)]:
                    output = Path(spec[key])
                    if output.is_file() and not output.is_symlink():
                        print(output.read_text(errors="replace"), file=stream, end="")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--probe", action="store_true", help="Check access once in launchd without collecting")
    action.add_argument("--install", action="store_true", help="Install and load the catch-up agent")
    action.add_argument("--remove", action="store_true", help="Unload and remove the catch-up agent")
    args = parser.parse_args()
    if sys.platform != "darwin" or os.getuid() == 0:
        parser.error("Run this as the logged-in macOS user")
    os.umask(0o077)
    if not args.remove:
        LOGS.mkdir(mode=0o700, parents=True, exist_ok=True)
        owned(LOGS, directory=True)
    if args.probe:
        return probe()
    configure(remove=args.remove)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        raise SystemExit(str(exc)) from None
