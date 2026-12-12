"""Offline public-index fixtures, with deliberately synthetic addresses."""

import json
from datetime import datetime

import httpx
import pytest

from scanner.config import load_config
from scripts import sheriff_watch as watch

NOW = datetime(2026, 12, 12, 8, 0, tzinfo=watch.CENTRAL)


def _card(key=1, *, city="Montgomery", state="IL", zipcode="60538",
          status="Upcoming", start="1/4/2027 10:00 AM CST"):
    return f"""
    <div class="card property-card">
      <span class="property-status-badge">{status}</span>
      <div class="card-body">
        <h5 class="card-title"><a href="/Auctions/{key}/101-example-st">101 Example St</a></h5>
        <div class="text-muted"><span>{city}</span><span>{state},</span><span>{zipcode}</span></div>
        <p>Case Party VS Other Party</p><label>Opening Bid</label><strong>$100.00</strong>
      </div>
      <div class="card-footer"><span>Starts: {start}</span></div>
    </div>"""


def _page(count, cards, next_page=None):
    link = f'<a href="{next_page}">Next</a>' if next_page else ""
    return f'<span id="auctionSearchStatus">{count} auctions</span>' + "".join(cards) + link


def _collect(*pages):
    requested = []

    def serve(request):
        requested.append(str(request.url))
        assert str(request.url) == f"{watch.KENDALL}?page={len(requested)}"
        body = pages[len(requested) - 1]
        if isinstance(body, httpx.Response):
            return body
        return httpx.Response(200, text=body, headers={"content-type": "text/html"})

    with httpx.Client(transport=httpx.MockTransport(serve)) as client:
        return watch.collect(client, load_config(), NOW)


def test_scheduled_local_only_and_private_audit(tmp_path):
    report = _collect(
        _page(8, [
            _card(), _card(2, status="Canceled"), _card(3, status="Sold"),
            _card(4, start="12/12/2026 8:00 AM CST"),
        ], "/Auctions?page=2"),
        _page(8, [
            _card(5, city="Plano", zipcode="60545", start="4/5/2027 10:00 AM CDT"),
            _card(6, city="Joliet", zipcode="60431"),
            _card(7, state="IN"), _card(8, status="Bidding open"),
        ]),
    )
    assert report["count"] == 2
    first, second = report["records"]
    assert (first["city"], first["town"]) == ("Montgomery", "Oswego")
    assert first["sale_at"] == "2027-01-04T10:00:00-06:00"
    assert second["sale_at"] == "2027-04-05T10:00:00-05:00"
    assert first["status"] == "upcoming_sheriff_sale"
    assert second["source_url"] == watch.KENDALL + "/5/101-example-st"
    assert report["coverage"]["Kendall"]["complete"]
    assert not report["coverage"]["DuPage"]["complete"]
    latest = watch.save(report, tmp_path)
    assert latest.name == "sheriff-watch-latest.json"
    assert len(list(tmp_path.iterdir())) == 2
    for path in tmp_path.iterdir():
        assert path.stat().st_mode & 0o077 == 0
        text = path.read_text()
        assert json.loads(text) == report
        assert not any(word in text.lower() for word in ["party", "$100", "bid", "price"])


@pytest.mark.parametrize("response", [
    _page(2, [_card(), _card(status="Canceled")]),
    _page(1, [_card(start="invalid")]),
    _page(1, [_card(start="4/5/2027 10:00 AM CST")]),
    _page(1, [_card().replace('/Auctions/', 'https://external.invalid/Auctions/')]),
    _page(1, [_card(status="Unknown")]),
    "<body>No results</body>",
    httpx.Response(403, text="do not store private body"),
    httpx.Response(302, headers={"Location": "https://external.invalid/"})
])
def test_invalid_pages_and_duplicate_ids_never_become_matches(response):
    report = _collect(response)
    kendall = report["coverage"]["Kendall"]
    assert not kendall["complete"] and kendall["errors"]
    assert report["records"] == []
    assert "private body" not in json.dumps(report)


@pytest.mark.parametrize("link", [None, "/Auctions?page=1", "https://external.invalid/Auctions?page=2"])
def test_missing_page_or_untrusted_pagination(link):
    report = _collect(_page(2, [_card()], link))
    assert not report["coverage"]["Kendall"]["complete"]
    assert report["coverage"]["Kendall"]["distinct"] == 1
