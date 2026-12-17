"""Private checkpoints for the single-writer Chicago morning job."""

import hashlib
import json
import os
import tempfile
from datetime import datetime
from zoneinfo import ZoneInfo

CENTRAL = ZoneInfo("America/Chicago")
PENDING = "publication-pending.json"
COMPLETE = "publication-verified.json"
ATTEMPT = "morning-attempt.json"


def read_state(root, name):
    path = root / "data/audit" / name
    if path.is_symlink():
        raise ValueError(f"Invalid state path {name}")
    return json.loads(path.read_bytes()) if path.exists() else {}


def save_state(root, name, record):
    folder = root / "data/audit"
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=folder, delete=False) as out:
        try:
            json.dump(record, out, sort_keys=True, indent=2)
            out.flush()
            os.fsync(out.fileno())
            os.replace(out.name, folder / name)
        finally:
            if os.path.exists(out.name):
                os.unlink(out.name)


def hashes(root, files):
    """Fingerprint only the approved outputs. A removed town report has no blob."""
    result = {}
    for name in files:
        path = root / name
        if path.is_symlink():
            raise ValueError(f"Invalid release file {name}")
        result[str(name)] = hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None
    return result


def chicago_day(iso):
    stamp = datetime.fromisoformat(iso)
    if stamp.tzinfo is None:
        raise ValueError("Missing scan timezone")
    return stamp.astimezone(CENTRAL).date().isoformat()


def due(now, completed, attempt):
    """Return an action or a local reason for skipping. No Git or network calls."""
    local = now.astimezone(CENTRAL)
    day = local.date().isoformat()
    if local.hour < 6:
        return "before 06:00 Chicago"
    if completed.get("day") == day and completed.get("county_complete"):
        return "already verified"
    if attempt.get("day") == day and attempt.get("retry_at", 0) > now.timestamp():
        return "waiting for retry"
    return "county" if completed.get("day") == day else "scan"


def retry_after(failures):
    """Minutes from failure, limiting complete re-downloads on a slow connection."""
    return (15, 30, 60, 120, 240)[min(4, max(0, failures - 1))]
