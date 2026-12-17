"""Exercise the pinned HomeHarvest search path with offline HTTP replies."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from homeharvest.core.scrapers import ScraperInput, realtor

from scanner import fetch, pipeline


def reply(body, status=200):
    return SimpleNamespace(status_code=status, json=lambda: body)


LOCATION = reply({"data": {"search_suggestions": {"geo_results": [
    {"text": "Leland, IL", "area_type": "city"},
]}}})


def page(pid, total):
    return reply({"data": {"homeSearch": {"results": [{"property_id": pid}], "total": total}}})


@pytest.fixture
def transport(monkeypatch):
    delays = []
    post = Mock()
    with fetch.discovery_session(1):
        monkeypatch.setattr(realtor.requests, "original", SimpleNamespace(post=post))
        monkeypatch.setattr(fetch.time, "sleep", delays.append)
        yield post, delays


def test_only_failed_page_retried_and_timeout_scoped_to_retry(transport, monkeypatch):
    post, delays = transport
    monkeypatch.setattr(realtor.RealtorScraper, "DEFAULT_PAGE_SIZE", 1)
    post.side_effect = [
        requests.ReadTimeout(), LOCATION, page("first", 2),
        requests.ConnectionError(), requests.exceptions.ChunkedEncodingError(), page("second", 2),
    ]
    rows = fetch.fetch_town_listings("Leland", "Leland, IL", listing_type="pending")
    assert [row["property_id"] for row in rows] == ["first", "second"]
    bodies = [json.loads(c.kwargs["data"]) for c in post.call_args_list]
    assert [b["variables"].get("offset") for b in bodies] == [None, None, 0, 1, 1, 1]
    assert bodies[0] == bodies[1] and bodies[3] == bodies[4] == bodies[5]
    assert [c.kwargs["timeout"][1] for c in post.call_args_list] == [30, 45, 30, 30, 45, 45]
    assert delays == [2, 2, 4]
    report = fetch.fetch_report()
    assert report["realtor_http"]["status"] == {"200": 3, "exception": 3}
    assert report["health"]["retries"] == 3
    assert report["health"]["ok"] == report["health"]["calls"] == 1


@pytest.mark.parametrize("on_location", [True, False])
def test_exhaustion_blocks_release_without_nested_retries(transport, on_location):
    post, delays = transport
    post.side_effect = ([] if on_location else [LOCATION]) + [requests.ReadTimeout()] * 12
    assert fetch.fetch_town_listings("Leland", "Leland, IL") == []
    assert post.call_count == (4 if on_location else 5)
    assert delays == [2, 4, 8]
    report = fetch.fetch_report()
    assert report["health"]["retries"] == 3
    assert report["health"]["empty"] == 0 and report["health"]["failed"] == 1
    with pytest.raises(RuntimeError, match="Failed discovery"):
        pipeline.validate_discovery([], report, {})


@pytest.mark.parametrize("blocked", [
    requests.exceptions.SSLError(), requests.exceptions.ProxyError(),
    reply({"errors": [{"message": "timeout"}]}, 429), reply({}, 403),
])
def test_restrictions_and_security_errors_never_retried(transport, blocked):
    post, delays = transport
    post.side_effect = [blocked, LOCATION, page("unexpected", 1)]
    assert fetch.fetch_town_listings("Leland", "Leland, IL") == []
    assert post.call_count == 1 and delays == []
    assert fetch.get_fetch_health()["failed"] == 1


def test_mixed_failures_cannot_reset_budget_or_publish_partial_page(transport):
    post, delays = transport
    post.side_effect = [
        LOCATION, requests.ReadTimeout(), reply({"errors": [{"message": "timeout"}]}),
        requests.ConnectionError(), requests.ReadTimeout(), page("unexpected", 1),
    ]
    assert fetch.fetch_town_listings("Leland", "Leland, IL") == []
    assert post.call_count == 5 and len(delays) == 3
    post.side_effect = [LOCATION, requests.ReadTimeout(), reply({
        "data": {"homeSearch": {"results": [{"property_id": "partial"}], "total": 1}},
        "errors": [{"message": "invalid filter"}],
    })]
    assert fetch.fetch_town_listings("Leland", "Leland, IL", listing_type="pending") == []
    assert fetch.get_fetch_health()["failed"] == 2


def test_no_replay_for_other_operations(transport):
    post, delays = transport
    scraper = realtor.RealtorScraper(ScraperInput(location="Leland, IL", listing_type=None))
    post.side_effect = requests.ConnectionError()
    with pytest.raises(requests.ConnectionError):
        scraper._graphql_post("query", {}, "Other")
    assert post.call_count == 1 and delays == []
