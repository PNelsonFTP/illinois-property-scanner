"""Offline regression tests for the collection and release boundaries."""

import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from scanner import fetch, pipeline
from scripts import morning, parallel_full_refresh as refresh


def test_parallel_health_dedup_and_separate_negative_evidence(monkeypatch):
    calls = []
    def source(**kwargs):
        calls.append(kwargs)
        return [{"property_id": "42", "status": "for_sale"}]

    monkeypatch.setattr(fetch, "scrape_property", source)
    with fetch.discovery_session(3):
        with ThreadPoolExecutor(3) as workers:
            batches = list(workers.map(lambda town: fetch.fetch_town_listings(town, "60548"), ["A", "B", "C"]))
        assert [batch[0]["_fetch_town"] for batch in batches] == ["A", "B", "C"]
        assert len(calls) == 1
        assert fetch.get_fetch_health()["reused"] == 2
        pending = fetch.fetch_town_listings("C", "60548", listing_type="pending", past_days=30)
        assert "past_days" not in calls[-1]
        pending[0]["_negative_check"] = "pending"
        land = fetch.fetch_town_listings("C", "60548", property_type="land")
        assert calls[-1]["property_type"] == ["land"]
        fc = fetch.fetch_town_listings("C", "60548", foreclosure=True)
        merged, seen = [], set()
        for rows in [*batches, pending, land, fc]:
            fetch._merge_unique(merged, seen, rows)
        assert len(merged) == 2
        assert merged[0]["flags"]["is_foreclosure"] is True
        assert merged[1]["_negative_check"] == "pending"
        assert "flags" not in batches[1][0]

    with fetch.discovery_session(2):
        fetch.fetch_town_listings("New day", "60548")
        assert fetch.get_fetch_health()["calls"] == 1
        assert len(calls) == 5


def test_partial_and_empty_data_block_release():
    records = [{"_negative_check": k} for k in ("sold", "pending", None)]
    cfg = {"scan": {}, "towns": {"A": {"search_location": "A, IL", "zips": ["12345"]}}}
    report = {"health": {"failed": 0}, "queries": [{"type": "for_sale", "location": "12345", "count": 1}]}
    pipeline.validate_discovery(records, report, cfg)
    with pytest.raises(RuntimeError, match="negative"):
        pipeline.validate_discovery(records[1:], report, cfg)
    with pytest.raises(RuntimeError, match="Empty area"):
        pipeline.validate_discovery(records, {**report, "queries": []}, cfg)
    with pytest.raises(RuntimeError, match="Failed discovery"):
        pipeline.validate_discovery(records, {**report, "health": {"failed": 1}}, cfg)


def test_town_tasks_include_config_changes_without_repeating_counties(monkeypatch):
    config = {"towns": {"First": {"search_location": "First, IL"}, "New": {"search_location": "New, IL"}},
              "scan": {"include_county_searches": True, "include_sold_pending_checks": False,
                       "include_distress_passes": False, "include_foreclosure_search": False},
              "counties": ["West County, IL"]}
    calls = []
    def source(**kwargs):
        calls.append(kwargs["location"])
        return [{"property_id": "1", "status": "for_sale"}]

    monkeypatch.setattr(fetch, "scrape_property", source)
    monkeypatch.setattr(fetch.time, "sleep", lambda _: None)
    monkeypatch.setattr(refresh, "save_raw", lambda *a, **kw: None)
    with fetch.discovery_session(2):
        rows = refresh.discover(config, 2)
        assert fetch.get_fetch_health()["calls"] == 3
        assert calls.count("West County, IL") == 1
        assert len(rows) == 1 and rows[0]["_fetch_town"] == "First"


def test_replay_uses_latest_timestamp_across_filename_prefixes(tmp_path, monkeypatch):
    import scan
    monkeypatch.setattr(scan, "PROJECT_ROOT", tmp_path)
    raw = tmp_path / "data/raw"
    raw.mkdir(parents=True)
    (raw / "realtor-live-parallel-20261001-000000.json").write_text('{"records":[1]}')
    (raw / "realtor-live-20261211-000000.json").write_text('[2]')
    assert scan._load_latest_raw() == [2]


def test_refresh_lock_is_exclusive_and_releases_on_error(tmp_path):
    with pipeline.refresh_lock(tmp_path):
        with pytest.raises(RuntimeError, match="Another refresh is running"):
            with pipeline.refresh_lock(tmp_path):
                pass
    with pipeline.refresh_lock(tmp_path):
        pass


def test_promote_rolls_back_all_changes(tmp_path, monkeypatch):
    root, stage = tmp_path / "root", tmp_path / "stage"
    for folder in (root, stage):
        (folder / "data").mkdir(parents=True)
        (folder / "v2_compiled.json").write_text(folder.name)
        (folder / "data/last_scan.json").write_text(folder.name)
    (stage / "data/audit").mkdir()
    (stage / "data/audit/new.json").write_text("[]")
    replace = pipeline.os.replace

    def fail_once(src, dest):
        if src == stage / "data/last_scan.json":
            raise OSError("Simulated write failure")
        return replace(src, dest)
    monkeypatch.setattr(pipeline.os, "replace", fail_once)
    with pytest.raises(OSError, match="Simulated"):
        pipeline.promote(root, stage, render=False)
    assert (root / "v2_compiled.json").read_text() == "root"
    assert (root / "data/last_scan.json").read_text() == "root"
    assert not (root / "data/audit/new.json").exists()


def test_untrusted_remotes_and_dirty_checkouts_cannot_publish(monkeypatch):
    monkeypatch.setattr(morning, "git", lambda *args: "main" if args[0] == "branch" else "edited")
    with pytest.raises(RuntimeError, match="Unexpected push"):
        morning.remote_head("public")
    with pytest.raises(RuntimeError, match="clean main"):
        morning.preflight()


def test_public_file_list_never_sweeps_audit_or_notes(tmp_path, monkeypatch):
    monkeypatch.setattr(morning, "ROOT", tmp_path)
    monkeypatch.setattr(morning, "git", lambda *args: "")
    for name in ("data/audit/lead.json", "data/public_records/test.csv",
                 "distressed-properties/by-area/notes.md", "data/internal.json"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    files = morning.release_files()
    assert set(files).issuperset(pipeline.DATASETS)
    assert not any("internal" in name or "notes" in name or "audit" in name or "csv" in name for name in files)


def test_full_validation_does_not_accept_partial_output(tmp_path):
    shutil.copyfile(Path(__file__).parents[1] / "config.yaml", tmp_path / "config.yaml")
    (tmp_path / "data").mkdir()
    (tmp_path / "data/last_scan.json").write_text(json.dumps(
        {"total_properties": 1, "stats": {"final_count": 1}, "counties": False}))
    (tmp_path / "v2_compiled.json").write_text("[{}]")
    with pytest.raises(ValueError, match="Incomplete"):
        pipeline.validate_release(tmp_path, full=True)


def test_offline_replay_reads_compressed_raw(tmp_path, monkeypatch):
    import scan
    monkeypatch.setattr(scan, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(fetch, "RAW_DIR", tmp_path / "data" / "raw")
    path = fetch.save_raw([{"property_id": "9"}])
    assert path.name.endswith(".json.gz")
    assert scan._load_latest_raw() == [{"property_id": "9"}]


def test_empty_cave_hubs_do_not_fetch_unrelated_sale_history(monkeypatch):
    from scanner import caves
    calls = []
    def plain(*args, **kwargs):
        calls.append(kwargs["listing_type"])
        return [{"description": {"text": "A man cave and underground utilities."}}]
    monkeypatch.setattr(caves, "fetch_town_listings", plain)
    monkeypatch.setattr(caves.time, "sleep", lambda _: None)
    rows = caves.fetch_caves_listings({"caves_bunkers": {"hubs": ["Example, IL"]}})
    assert rows == [] and calls == ["for_sale", "for_sale"]


def test_changes_and_history_share_timestamp_and_preserve_prices(tmp_path, monkeypatch):
    from scanner import audit
    monkeypatch.setattr(audit, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(audit, "AUDIT_DIR", tmp_path / "data/audit")
    monkeypatch.setattr(audit, "HISTORY_DIR", tmp_path / "data/history")
    old = [{"property_id": "1", "list_price": 99000}]
    new = [{"property_id": "1", "list_price": 94000}]
    changes = audit.save_change_report(audit.detect_changes(new, old))
    snapshot = audit.archive_compiled_snapshot(new, change_file=changes)
    assert changes.stem.split("-", 1)[1] == snapshot.stem.split("-", 1)[1]
    digest = json.loads((tmp_path / "data/changes_latest.json").read_text())
    assert digest["price_cuts"][0]["reduced_by"] == 5000


def test_source_errors_are_retried_without_marking_them_empty(monkeypatch):
    from homeharvest.core.scrapers.realtor import RealtorScraper
    from homeharvest.core.scrapers.realtor.queries import GENERAL_RESULTS_QUERY
    from types import SimpleNamespace

    attempts = []
    def source(self, query, variables, operation_name):
        attempts.append(query)
        if len(attempts) == 1:
            return {"errors": [{"message": "The user aborted a request."}]}
        if len(attempts) == 2:
            return {"data": {"homeSearch": {"results": [], "total": 0}}}
        return {"errors": [{"message": "Invalid filter"}]}

    monkeypatch.setattr(RealtorScraper, "_dps_coming_soon_patched", False, raising=False)
    monkeypatch.setattr(RealtorScraper, "_graphql_post", source)
    monkeypatch.setattr(fetch.time, "sleep", lambda _: None)
    stub = SimpleNamespace(location="Test", limit=10000, extra_property_data=False)
    with fetch.discovery_session(1):
        with fetch.coming_soon_or_filter():
            result = RealtorScraper._graphql_post(
                stub, "search_location: $search_location " + GENERAL_RESULTS_QUERY, {}, "GetHomeSearch")
        assert result["data"]["homeSearch"]["results"] == []
        assert fetch.get_fetch_health()["retries"] == 1
        assert "advertisers" not in attempts[-1]
        assert "is_coming_soon: true" in attempts[-1]
        assert "is_coming_soon " in attempts[-1]
        with pytest.raises(RuntimeError, match="Invalid filter"):
            RealtorScraper._graphql_post(stub, GENERAL_RESULTS_QUERY, {}, "GetHomeSearch")
        assert "is_coming_soon" not in attempts[-1]
        assert len(attempts) == 3
