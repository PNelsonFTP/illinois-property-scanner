"""Reliability and data quality checks independent of the live providers."""

import json
from datetime import date, datetime
from types import SimpleNamespace

import pytest
from cryptography.exceptions import InvalidTag

from scanner import fetch, history, resume
from scanner.audit import detect_changes
from scanner.listing_age import listing_metrics, relist_evidence
from scanner.normalize import normalize_realtor_record
from scanner.privacy import check_public_files, public_text
from scanner.verify import build_negative_index, check_against_negatives, match_live_listing
from scripts import evidence_backup as storage


def test_cumulative_days_cannot_override_current_or_create_dom():
    rec = normalize_realtor_record({"details": [{"text": [
        "Cumulative Days On Market: 190", "Days on Market: 0", "Listing Date: 2024-08-01"
    ]}]})
    assert rec["dom"] == 0
    m = listing_metrics(rec, today=date(2024, 8, 9))
    assert m["cumulative_dom"] == 190 and m["elapsed_listing_days"] == 8
    only = normalize_realtor_record({"details": [{"text": ["Cumulative Days On Market: 1,243"]}]})
    assert only["dom"] is None and only["cumulative_dom"] == 1243


def test_calendar_age_uses_chicago_and_preserves_date_only():
    rec = {"list_date": "2024-03-11T03:00:00Z", "listing_date_source": "list_date"}
    assert listing_metrics(rec, today=date(2024, 3, 11))["elapsed_listing_days"] == 1
    rec["list_date"] = "2024-03-11"
    assert listing_metrics(rec, today=date(2024, 3, 11))["elapsed_listing_days"] == 0
    assert listing_metrics(rec, today=date(2024, 3, 10))["elapsed_listing_days"] is None
    rec["listing_date_source"] = "last_status_change_date"
    assert listing_metrics(rec, today=date(2024, 3, 11))["elapsed_listing_days"] is None


def test_no_cross_listing_price_cuts_or_mixed_dom_history(tmp_path):
    old = {"property_id": "p", "listing_id": "old", "list_price": 100, "dom": 140,
           "verified_at": "2024-04-01T19:00:00Z"}
    new = {**old, "listing_id": "new", "list_price": 70, "listed_local_date": "2024-04-04",
           "elapsed_listing_days": 0, "dom": 0, "dom_basis": "mls_current",
           "verified_at": "2024-04-04T19:00:00Z"}
    (tmp_path / "compiled-20240401-190000.json").write_text(json.dumps([old]))
    assert not detect_changes([new], [old])["price_cuts"]
    history.attach_history([new], history_dir=tmp_path)
    assert new["days_after_prior_observation"] == 3 and not new["price_history"]
    (tmp_path / "compiled-20240404-190000.json").write_text(json.dumps([new]))
    later = {**new, "list_price": 60}
    history.attach_history([later], history_dir=tmp_path)
    assert later["prior_last_seen"] == "2024-04-01"
    assert [v["v"] for v in later["dom_history"]] == [0]
    assert detect_changes([later], [new])["price_cuts"][0]["reduced_by"] == 10
    earlier = {**later, "listed_local_date": "2024-03-31"}
    assert relist_evidence(old, earlier) == {"listing_transition": "id_change_unconfirmed"}


def test_new_id_needs_current_recheck_and_no_future_list_date():
    old = {"property_id": "4", "listing_id": "a", "last_sold_date": "2020-01-02",
           "_negative_check": "sold"}
    new = {"property_id": "4", "listing_id": "b", "list_date": "2999-12-01", "status": "active"}
    assert not check_against_negatives(new, build_negative_index([old]))[0]
    assert not match_live_listing(new, {"by_pid": {"4": old}})[0]


def test_recovery_refuses_stale_cross_day_or_future_inputs():
    midnight = datetime.fromisoformat("2026-07-02T00:00:00-05:00").timestamp()
    assert not resume.valid_age(midnight - 1, midnight)
    assert not resume.valid_age(midnight + 1, midnight)
    assert resume.valid_age(midnight, midnight + 900)
    assert not resume.valid_age(midnight, midnight + 901)
    with pytest.raises(RuntimeError, match="expired"):
        resume.validate_resumed([{"resumed_from": 0}])


def test_corrupted_or_changed_checkpoints_are_refetched(monkeypatch, tmp_path):
    monkeypatch.setenv("SCANNER_REGIONAL_CACHE", str(tmp_path))
    name = "caves-hub-Example"
    monkeypatch.setattr(fetch, "scrape_property", lambda **kw: [{"property_id": "1"}])
    def get():
        with fetch.discovery_session(1):
            resume.regional_query(name, lambda: fetch.fetch_town_listings("town", "Example", pass_name=name))
            return "resumed_from" in fetch.fetch_report()["queries"][0]
    assert not get() and get()
    path, = tmp_path.glob("*.json")
    data = json.loads(path.read_bytes())
    data["body"]["result"] = []
    path.write_text(json.dumps(data))
    assert not get()
    monkeypatch.setattr(resume, "fingerprint", lambda: "changed")
    assert not get()


def test_empty_or_failed_call_never_checkpointed(monkeypatch, tmp_path):
    monkeypatch.setenv("SCANNER_REGIONAL_CACHE", str(tmp_path))
    name = "caves-hub-Missing"
    for fn in [lambda **kw: [], lambda **kw: 1/0]:
        monkeypatch.setattr(fetch, "scrape_property", fn)
        with fetch.discovery_session(1):
            assert resume.regional_query(name, lambda: fetch.fetch_town_listings(
                "town", "Missing", pass_name=name)) == []
        assert not list(tmp_path.iterdir())


def test_realtor_timeout_and_status_timing_are_scoped():
    calls = []
    def post(**kw):
        calls.append(kw["timeout"])
        return SimpleNamespace(status_code=200)
    client = fetch._TimedRequests(SimpleNamespace(post=post))
    with fetch.discovery_session(1):
        client.post()
        client.post(timeout=4)
        assert calls == [(8, 30), 4]
        assert fetch.fetch_report()["realtor_http"]["status"] == {"200": 2}


def test_contact_protection_checks_rendered_and_nested_data(tmp_path):
    text = "Email agent@example.org or (630) 555-0100"
    assert public_text(text) == "Email [redacted] or [redacted]"
    path = tmp_path / "page"
    for content in (text, "agent%40example.org", '{"listing":{"advertisers":[]}}', '630-555-0100'):
        path.write_text(content)
        with pytest.raises(ValueError, match="private data"):
            check_public_files(tmp_path, ["page"])
    path.write_text("MLS DOM 104 · PIN 02-14-300-010")
    check_public_files(tmp_path, ["page"])


def test_private_snapshots_dedup_restore_and_authenticate(tmp_path):
    root = tmp_path / "checkout"
    raw = root / "data/raw/source.json"
    raw.parent.mkdir(parents=True)
    raw.write_text("private test input")
    store = tmp_path / "store"
    key = tmp_path / "key/evidence.key"
    first = storage.backup(root, store, key)
    second = storage.backup(root, store, key)
    assert first != second and key.stat().st_mode & 0o077 == 0
    obj, = (store / "objects").iterdir()
    assert raw.read_bytes() not in obj.read_bytes()
    restore = tmp_path / "recovery"
    assert storage.verify(first, store, key, restore_to=restore) == 1
    assert (restore / "data/raw/source.json").read_bytes() == raw.read_bytes()
    with pytest.raises(FileExistsError):
        storage.verify(second, store, key, restore_to=restore)
    obj.write_bytes(obj.read_bytes()[:-1])
    with pytest.raises(InvalidTag):
        storage.verify("latest", store, key)
    key.unlink()
    with pytest.raises(RuntimeError, match="Missing backup key"):
        storage.backup(root, store, key)


def test_exact_farm_listing_kept_even_if_residential_record_returned_first(monkeypatch):
    from scanner.verify import _index_live_for_sale
    farm = {"property_id": "77", "listing_id": "farm", "status": "for_sale",
            "mls_status": "Active", "list_price": 125000}
    home = dict(farm, listing_id="home", list_price=95000)
    monkeypatch.setattr("homeharvest.scrape_property", lambda **kw: [home, farm])
    index = _index_live_for_sale(["60140"])
    for row in [home, farm]:
        ok, _, current = match_live_listing(row, index)
        assert ok and current["list_price"] == row["list_price"]
    assert not match_live_listing(dict(farm, listing_id="unknown"), index)[0]


def test_private_review_withholds_stale_auction_leads():
    from scripts.review_report import review_text
    meta = {"started_at": "2026-12-12T17:15:00+00:00"}
    watch = {"generated_at": "2026-12-11T18:00:00+00:00",
             "records": [{"address": "Old lead"}], "coverage": {}}
    body = review_text(meta, watch, [], {})
    assert "Old lead" not in body and "Previous results withheld" in body
    watch.update(generated_at=meta["started_at"], records=[], county_records=[
        {"address": "1 First St", "city": "Park", "status": "scheduled", "county": "Kane",
         "sale_at": "2026-12-15T09:00:00-06:00", "source_url": "https://example.org"}])
    assert "1 First St" in review_text(meta, watch, [], {})


def test_verified_syndicated_cave_house_requires_strong_identity():
    from scanner.caves import consolidate_verified_homes
    a = dict(address="14 Oak Lane", city="Example", state="IL", zip="61000",
             listing_id="22", property_id="abc", property_type="SFH", sqft=2000, beds=4, baths=3,
             year_built=1995, lot_size="42000 sq ft", list_price=300000, listed_local_date="2026-11-19",
             feature_type="Cave", reverify_note="reverify active (Active)", notes="A natural cave " * 16)
    b = dict(a, address="14 Oak Ln", property_id="def", listing_id="44")
    for items in ([a, b], [b, a]):
        only, = consolidate_verified_homes(items)
        assert only["property_id"] == "abc" and only["alternate_listings"][0]["property_id"] == "def"
        assert only["needs_review"]
    for change in ({"property_type": "Farm"}, {"lot_size": "50000 sq ft"},
                   {"reverify_note": ""}, {"address": "14 Oak Ln #4"}, {"notes": ""}):
        assert len(consolidate_verified_homes([a, dict(b, **change)])) == 2
