"""Short-lived, local checkpoints of filtered regional discovery only."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

from scanner.config import PROJECT_ROOT
from scanner.fetch import fetch_report, record_resumed

MAX_AGE = 15 * 60
CHICAGO = ZoneInfo("America/Chicago")
log = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def fingerprint():
    """A staged worker's code, config and previous successful release are immutable inputs."""
    digest = hashlib.sha256()
    for path in [PROJECT_ROOT / "config.yaml", PROJECT_ROOT / "data/last_scan.json",
                 *sorted((PROJECT_ROOT / "scanner").glob("*.py"))]:
        if path.exists():
            digest.update(path.name.encode())
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def valid_age(stamp: float, now: float):
    return (0 <= now - stamp <= MAX_AGE and
            datetime.fromtimestamp(stamp, CHICAGO).date() == datetime.fromtimestamp(now, CHICAGO).date())


def _encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _load(path, name, now):
    if not path.is_file() or path.is_symlink():
        return None
    try:
        obj = json.loads(path.read_bytes())
        body = obj["body"]
        event = body["event"]
        if (obj["digest"] == hashlib.sha256(_encoded(body)).hexdigest()
                and body["fingerprint"] == fingerprint()
                and valid_age(body["timestamp"], now)
                and event["pass"] == name and event["type"] == "for_sale"
                and event["count"] > 0 and not event["error"]):
            return body
    except (KeyError, TypeError, ValueError, OSError, OverflowError):
        log.warning("Discarding unreadable regional checkpoint for %s", name)
    return None


def regional_query(pass_name, collect):
    """Wrap exactly one positive search including its evidence filter."""
    folder = os.environ.get("SCANNER_REGIONAL_CACHE")
    if not folder or not pass_name.startswith("caves-"):
        return collect()
    path = Path(folder) / (hashlib.sha256(pass_name.encode()).hexdigest() + ".json")
    started = time.time()
    cached = _load(path, pass_name, started)
    if cached:
        record_resumed(cached["event"], cached["timestamp"])
        return cached["result"]
    result = collect()
    report = fetch_report()
    events = [e for e in report["queries"] if e["pass"] == pass_name]
    if (len(events) != 1 or events[0]["error"] or events[0]["type"] != "for_sale"
            or not events[0]["count"] or events[0]["location"] in report["truncated"]):
        return result
    body = {"timestamp": started, "event": events[0], "result": result,
            "fingerprint": fingerprint()}
    try:
        payload = _encoded({"body": body, "digest": hashlib.sha256(_encoded(body)).hexdigest()})
        with NamedTemporaryFile(dir=folder, delete=False) as handle:
            handle.write(payload)
        os.replace(handle.name, path)
    except (OSError, TypeError, ValueError) as exc:
        log.warning("Could not checkpoint %s (%s)", pass_name, type(exc).__name__)
    return result


def validate_resumed(events):
    stamps = [e["resumed_from"] for e in events if "resumed_from" in e]
    if stamps and not valid_age(min(stamps), time.time()):
        raise RuntimeError("Regional checkpoints expired during collection. Retry with fresh discovery.")
    return len(stamps)
