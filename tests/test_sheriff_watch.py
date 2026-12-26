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


# County schedules are synthetic. Party and case text must never be persisted.
KANE_LIST = """Foreclosure Sales Properties List AS POSTED 12/12/2026
2026 12/17/2026 25FC001 26SCH001 11 EXAMPLE ST Montgomery 555,555.00
12/17/2026 25FC002 26SCH002 12 EXAMPLE ST Montgomery 555,555.00
12/17/2026 25FC003 26SCH003 13 EXAMPLE ST Montgomery 555,555.00
2027 1/7/2027 18CH001 26SCH004 14 EXAMPLE ST Montgomery 555,555.00
1/7/2027 18CH002 26SCH005 15 EXAMPLE ST Aurora 555,555.00
Page 1 of 1"""
WEEKLY = """Property Status / Opening Bids Report     for 12/17/2026
Dec 17 25FC001 11 EXAMPLE ST Montgomery 555,555.00 0.00 0.00 Active
       25FC002 12 EXAMPLE ST Montgomery 555,555.00 0.00 0.00 Continued
Page(s): 1 / 1   Number of Rows: 2"""
DEKALB_LIST = """SHERIFF SALE SCHEDULE 2026
Updated December 10, 2026
December 10, 2026 at 1:00 p.m. at the DeKalb County Public Safety Building
25 FC 90 Seller Party vs Buyer Party
    Law Firm      10 Example St. Sandwich, IL 60548
January 14, 2027 at 1:00 p.m. at the DeKalb County Public Safety Building
25 FC 91 Seller Party vs Buyer Party
    Law Firm      11 Example St. Sandwich, IL 60548
25 FC 92 Seller Party vs Buyer Party
Cancelled 12/03/26 Law Firm      12 Example St. Sandwich, IL 60548
25 FC 93 Seller Party vs Buyer Party
    Law Firm      15 Example St. DeKalb, IL 60115
Disclaimer: Subject to change"""
TAX_DATES = {
    "LaSalle": "Annual Tax Sale – TUESDAY November 10, 2026",
    "DuPage": "annual real estate Tax Sale will begin on Thursday, November 19, 2026.",
    "Kane": "annual Real Estate and Mobile Home Tax Sale on Monday, October 26, 2026.",
}


def _county_sources(monkeypatch, *, kane=KANE_LIST, weekly=WEEKLY, dekalb=DEKALB_LIST):
    county = watch.county
    sheets = {county.KANE: kane, county.KANE_STATUS: weekly, county.DEKALB.format(NOW): dekalb}
    monkeypatch.setattr(county, "_pdf", lambda client, url: [sheets[url]])
    urls = {county.TAX[name][0]: text for name, text in TAX_DATES.items()}
    urls[watch.KENDALL + "?page=1"] = _page(1, [_card()])
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(
            200, text=urls[str(req.url)], headers={"content-type": "text/html; charset=utf-8"}))) as client:
        return watch.collect_all(client, load_config(), NOW)


def test_county_reports_isolated_statuses_and_taxes(monkeypatch, tmp_path):
    report = _county_sources(monkeypatch)
    assert report["enabled_sources_complete"]
    assert report["count"] == 1
    assert report["county_count"] == 3
    a, b, c = report["county_records"]
    assert (a["county"], a["town"], a["zip"], a["status"]) == ("Kane", "Oswego", "", "weekly_active")
    assert b["status"] == "scheduled_awaiting_weekly_status"
    assert (c["town"], c["sale_at"]) == ("Sandwich", "2027-01-14T13:00:00-06:00")
    assert report["coverage"]["Kane"]["withheld"] == 2
    assert report["coverage"]["DeKalb"]["withheld"] == 1
    assert report["coverage"]["DeKalb"]["past_start"] == 1
    assert not report["coverage"]["LaSalle"]["complete"]
    assert not report["coverage"]["DuPage"]["complete"]
    assert len(report["tax_calendars"]) == 3
    assert all(entry["state"] == "past" for entry in report["tax_calendars"].values())
    assert report["tax_calendars"]["LaSalle"]["date"] == "2026-11-10"
    data = watch.save(report, tmp_path).read_text()
    assert all(word not in data for word in ("Party", "Law Firm", "555,555", "25FC", "25 FC", "26SCH"))


@pytest.mark.parametrize("invalid", [
    DEKALB_LIST.replace("December 10", "October 10", 1),
    DEKALB_LIST.replace("25 FC 91", "25 FC 90"),
    DEKALB_LIST.replace("11 Example", "Firm Name"),
    DEKALB_LIST.replace("Disclaimer:", ""),
    DEKALB_LIST.replace("1:00 p.m.", "unknown time"),
    DEKALB_LIST.replace("60548", "60601"),
])
def test_malformed_dekalb_never_changes_other_counties(monkeypatch, invalid):
    report = _county_sources(monkeypatch, dekalb=invalid)
    assert not report["enabled_sources_complete"]
    assert not report["coverage"]["DeKalb"]["complete"]
    assert report["coverage"]["Kane"]["complete"]
    assert len(report["records"]) == 1
    assert all(r["county"] == "Kane" for r in report["county_records"])
    assert "Firm Name" not in json.dumps(report)


@pytest.mark.parametrize("modified", [
    {"weekly": WEEKLY.replace("Rows: 2", "Rows: 3")},
    {"weekly": WEEKLY.replace("25FC002", "25FC001")},
    {"kane": KANE_LIST.replace("Page 1 of 1", "Page 1 of 2")},
    {"kane": KANE_LIST.replace("26SCH002", "26SCH001")},
    {"kane": KANE_LIST.replace("12/12/2026", "12/01/2026")},
])
def test_malformed_kane_never_changes_other_counties(monkeypatch, modified):
    report = _county_sources(monkeypatch, **modified)
    assert not report["enabled_sources_complete"]
    assert not report["coverage"]["Kane"]["complete"]
    assert report["coverage"]["DeKalb"]["complete"]
    assert all(r["county"] == "DeKalb" for r in report["county_records"])


@pytest.mark.parametrize("day,expected", [
    ("2026-12-01", ["2026/12/2026", "2026/12/2027", "2026/11/2026"]),
    ("2026-12-18", ["2026/12/2026", "2026/12/2027"]),
    ("2027-01-01", ["2027/01/2027", "2026/12/2027", "2026/12/2026"]),
    ("2027-01-14", ["2027/01/2027", "2026/12/2027"]),
    ("2027-02-03", ["2027/02/2027", "2027/01/2027"]),
])
def test_dekalb_rollover_only_on_missing_file(monkeypatch, day, expected):
    county = watch.county
    urls = []

    def fetch(client, url):
        urls.append(url)
        if len(urls) < len(expected):
            response = httpx.Response(404, request=httpx.Request("GET", url))
            response.raise_for_status()
        return ["schedule"]

    monkeypatch.setattr(county, "_pdf", fetch)
    now = datetime.fromisoformat(day).replace(tzinfo=watch.CENTRAL)
    paths = [f"https://dekalbcountyilsheriff.org/wp-content/uploads/{s[:7]}/SHERIFF-SALE-SCHEDULE-{s[8:]}.pdf"
             for s in expected]
    assert county._dekalb_pages(None, now) == (paths[-1], ["schedule"])
    assert urls == paths


@pytest.mark.parametrize("day,code,count", [(1, 403, 2), (1, 429, 2), (1, 404, 3), (15, 404, 1)])
def test_dekalb_january_bounds(monkeypatch, day, code, count):
    county = watch.county
    urls = []

    def missing(client, url):
        urls.append(url)
        httpx.Response(404 if len(urls) == 1 else code, request=httpx.Request("GET", url)).raise_for_status()

    monkeypatch.setattr(county, "_pdf", missing)
    now = NOW.replace(year=2027, month=1, day=day)
    with pytest.raises(httpx.HTTPStatusError) as exc:
        county._dekalb_pages(None, now)
    assert exc.value.response.status_code == code
    assert len(urls) == count


def test_dekalb_rollover_keeps_actual_url_and_posting_age(monkeypatch):
    county = watch.county
    now = NOW.replace(day=31)
    source = "https://dekalbcountyilsheriff.org/wp-content/uploads/2026/12/SHERIFF-SALE-SCHEDULE-2027.pdf"

    def schedule(client, url):
        if url != source:
            httpx.Response(404, request=httpx.Request("GET", url)).raise_for_status()
        return [DEKALB_LIST.replace("Updated December 10", "Updated December 17")]

    monkeypatch.setattr(county, "_pdf", schedule)
    rows, coverage = county.dekalb(None, load_config(), now)
    assert coverage["complete"] and coverage["posted"] == "2026-12-17"
    assert coverage["source_url"] == source
    assert len(rows) == 1 and rows[0]["source_url"] == source
    # Looking back into December cannot reset the age of the posting.
    with pytest.raises(county.SourceError, match="Stale posting"):
        county.dekalb(None, load_config(), now.replace(year=2027, month=1, day=1))


@pytest.mark.parametrize("response", [
    httpx.Response(403, text="Party"),
    httpx.Response(302, headers={"location": "https://external.invalid/"}),
    httpx.Response(200, text="Party", headers={"content-type": "text/html"}),
    httpx.Response(200, content=b"bad PDF", headers={"content-type": "application/pdf"}),
])
def test_untrusted_dekalb_document_no_redirect_or_retry(response):
    calls = []

    def serve(req):
        calls.append(req)
        return response

    c = watch.county
    with httpx.Client(transport=httpx.MockTransport(serve), follow_redirects=True) as client:
        rows, info = c.checked(c.DEKALB.format(NOW), c.dekalb, client, load_config(), NOW)
    assert not rows and not info["complete"]
    assert "Party" not in json.dumps(info)
    assert len(calls) == 1


def test_tax_dates_are_never_silently_guessed(monkeypatch):
    c = watch.county
    monkeypatch.setattr(c, "_read", lambda *a: TAX_DATES["Kane"].encode())
    assert c.tax_calendar(None, "Kane", NOW.replace(month=8))["state"] == "upcoming"
    assert c.tax_calendar(None, "Kane", NOW.replace(month=10, day=26))["state"] == "today"
    monkeypatch.setattr(c, "_read", lambda *a: TAX_DATES["Kane"].replace("Monday", "Friday").encode())
    with pytest.raises(ValueError):
        c.tax_calendar(None, "Kane", NOW)
