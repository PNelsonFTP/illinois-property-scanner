"""Private regional evidence stays separate from active listing replays."""

import gzip
import json

import pytest

import scan
from scanner import fetch


def _candidate(pid, **changes):
    return {
        "property_id": pid, "status": "for_sale",
        "_listing_type_query": "for_sale", "_caves_source": "realtor-hub",
        "description": {"text": "An underground bunker on the property."},
        **changes,
    }


def test_only_live_collection_archives_filtered_positives(tmp_path, monkeypatch):
    monkeypatch.setattr(fetch, "RAW_DIR", tmp_path)
    positive = [_candidate(str(i), _caves_source=source) for i, source in enumerate((
        "realtor-hub", "realtor-hub-land", "realtor-county", "realtor-county-land",
    ))]
    raw = [
        *positive,
        _candidate("negative", _negative_check="sold"),
        _candidate("sold", _listing_type_query="sold"),
        _candidate("pending", _listing_type_query="pending"),
        _candidate("wrong_stream", _caves_source="realtor-pending-check"),
        _candidate("noise", description={"text": "A man cave."}),
        {"description": {"text": "An underground bunker."}},
    ]
    checked = []
    monkeypatch.setattr(scan, "fetch_caves_listings", lambda cfg: raw)
    monkeypatch.setattr(scan, "compile_caves_listings", lambda rows, **kw: ([], {}))

    def verify(rows, *, raw_records, **kw):
        checked.append(raw_records)
        return [], []

    monkeypatch.setattr(scan, "reverify_properties", verify)
    for func in ("write_rejection_audit", "save_caves_listings", "print_caves_summary"):
        monkeypatch.setattr(scan, func, lambda *args, **kw: None)
    scan._run_caves_listings({})
    assert checked == [raw]
    path, = tmp_path.glob("caves-candidates-*.json.gz")
    assert path.stat().st_mode & 0o077 == 0
    with gzip.open(path, "rt") as handle:
        payload = json.load(handle)
    assert payload["archive_kind"] == "caves-candidates"
    assert payload["records"] == positive
    assert payload["count"] == len(positive)

    monkeypatch.setattr(scan, "save_raw", lambda *a, **kw: pytest.fail("Archived a replay"))
    scan._run_caves_listings({}, raw_records=raw)


def test_cave_evidence_cannot_be_replayed_as_distress(tmp_path, monkeypatch):
    monkeypatch.setattr(scan, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(fetch, "RAW_DIR", tmp_path / "data/raw")
    path = fetch.save_raw([_candidate("one")], label="caves-candidates")
    assert scan._raw_candidates() == []
    with pytest.raises(ValueError, match="Cave candidates"):
        scan._read_raw(path)
    renamed = path.rename(tmp_path / "renamed.json.gz")
    with pytest.raises(ValueError, match="Cave candidates"):
        scan._read_raw(renamed)


def test_archive_size_guards_never_write_partial_or_unfiltered_dump(tmp_path, monkeypatch):
    monkeypatch.setattr(fetch, "RAW_DIR", tmp_path)
    assert fetch.save_raw([_candidate("one")], "caves-unfiltered") is None
    monkeypatch.setattr(fetch, "_MAX_CAVE_CANDIDATES", 1)
    assert fetch.save_raw([_candidate("one"), _candidate("two")], "caves-candidates") is None
    monkeypatch.setattr(fetch, "_MAX_CAVE_BYTES", 8)
    assert fetch.save_raw([_candidate("one")], "caves-candidates") is None
    monkeypatch.setattr(scan, "fetch_caves_listings", lambda cfg: [_candidate("one")])
    with pytest.raises(RuntimeError, match="could not be archived"):
        scan._run_caves_listings({})
    assert list(tmp_path.iterdir()) == []
