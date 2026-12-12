"""Regression tests for the published reports. All builds use isolated outputs."""

import json
import re
import shutil
import subprocess

import pytest

import build_dashboard as dashboard
import build_markdown as markdown


def test_markdown_area_coverage_and_tags(monkeypatch, tmp_path):
    base = tmp_path / "reports"
    (base / "by-area").mkdir(parents=True)
    notes = base / "by-area" / "notes.md"
    notes.write_text("Keep these private notes.")
    obsolete = base / "by-area" / "obsolete.md"
    obsolete.write_text("# Distressed Properties — Obsolete, IL\n")
    monkeypatch.setattr(markdown, "BASE", base)
    rows = [
        {"address": "One", "nearest_target": "Plano", "distress_types": ["reo"]},
        {"address": "Two", "nearest_target": "Yorkville", "distress_types": ["auction"]},
        {"address": "Three", "nearest_target": "Hinckley", "distress_types": ["needs-work"]},
        {"address": "Four", "nearest_target": "Future Town", "property_type": "Farm"},
    ]
    monkeypatch.setattr(markdown, "load_data", lambda: rows)
    markdown.main()
    for row in rows:
        slug = row["nearest_target"].lower().replace(" ", "-")
        assert row["address"] in (base / "by-area" / f"{slug}.md").read_text()
        assert f"by-area/{slug}.md" in (base / "_index.md").read_text()
    for filename, address in [
        ("foreclosure", "One"), ("auction", "Two"), ("as-is-fixer", "Three"), ("land", "Four")
    ]:
        assert address in (base / "by-type" / f"{filename}.md").read_text()
    assert not obsolete.exists()
    assert notes.read_text() == "Keep these private notes."


@pytest.mark.parametrize("render", [markdown.make_table, markdown.make_full_table])
def test_markdown_untrusted_cells(render):
    row = {
        "address": "Lake | Lot\r\n<script>[link](unsafe)",
        "notes": "Note | <img>",
        "listing_url": "javascript:bad()",
        "zillow_url": "https://example.com/a)b|c",
    }
    result = render([row])
    assert len(result.splitlines()) == 3
    assert r"Lake \| Lot &lt;script&gt;\[link\]" in result
    assert "javascript:" not in result
    assert "a%29b%7Cc" in result
    assert "<img>" not in result


def test_partial_refresh_stamps_count_checks_and_projection(tmp_path, monkeypatch):
    path = tmp_path / "last_scan.json"
    path.write_text(json.dumps({"scan_date": "December 10", "scan_time": "7:00 AM CST"}))
    monkeypatch.setenv("SCAN_DATE", "December 11")
    assert markdown.distressed_timestamp(path) == "December 10 at 7:00 AM CST"
    mode = tmp_path / "test.json"
    assert dashboard.load_mode(mode)[1]["stamp"] == "No scan available"
    mode.write_text(json.dumps({"generated_at": "2026-12-11T13:15:00Z", "records": [], "count": 0}))
    assert dashboard.load_mode(mode)[1]["stamp"] == "December 11, 2026 at 7:15 AM CST"
    mode.write_text(json.dumps({"records": [], "count": 1}))
    with pytest.raises(ValueError, match="Inconsistent"):
        dashboard.load_mode(mode)
    record = {"property_id": "123", "notes": "</script>" * 100, "internal": "private"}
    compact = dashboard.truncate_notes_for_embed([record])[0]
    assert len(record["notes"]) == 900 and len(compact["notes"]) == 200
    assert "internal" not in compact and compact["property_id"] == "123"
    assert "</script>" not in dashboard.embed_json(compact)


# Node runs the actual generated JS without loading images, external scripts or tiles.
DOM_STUB = """
const assert=require('node:assert/strict');
const elements=new Map();
function element(id){
  if(!elements.has(id))elements.set(id,{
    value:'',checked:false,style:{},classList:{toggle(){},add(){},remove(){}}
  });
  return elements.get(id);
}
const document={
  getElementById:element,body:element('body'),
  querySelectorAll(q){
    if(q==='.loc-cb'||q==='.loc-cb:checked')return TOWNS.map(value=>({value,checked:true}));
    return [];
  }
};
const localStorage={getItem(){},setItem(){}};
const window={addEventListener(){}};
const location={hash:''};
const history={replaceState(a,b,c){location.hash=c}};
element('fO').value='score';
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="Node required for offline JavaScript checks")
def test_rendered_filters_and_all_modes(monkeypatch, tmp_path):
    item = {
        "address": "One </script><img>", "city": "Wheaton", "nearest_target": "Wheaton",
        "state": "IL", "zip": "60189", "property_type": "SFH", "property_id": "1",
        "list_price": 230000, "dom": 0, "distress_types": ["reo"], "distress_score": 5,
        "acres": 100, "drive_hours_from_60189": 3, "listing_url": "javascript:bad()",
        "elapsed_listing_days": 5, "cumulative_dom": 150,
        "parcel_check": "matched", "parcel_pins": ["001-234"], "parcel_acres": 100.4,
        "parcel_source_url": "javascript:bad()",
    }
    other = dict(item, address="Two", property_id="2", dom=120, elapsed_listing_days=3,
                 cumulative_dom=260, parcel_pins=["998-010"], distress_types=["fixer"])
    rows = [item, other]
    for name in ["COMPILED", "NEW_LISTINGS", "LARGE_LAND", "POOL_LISTINGS", "CAVES_LISTINGS",
                 "WHEATON_LISTINGS", "COMING_SOON", "APARTMENTS_RENT", "CHANGES_LATEST"]:
        path = tmp_path / f"{name}.json"
        monkeypatch.setattr(dashboard, name, path)
        records = rows
        if name == "APARTMENTS_RENT":
            records = [dict(item, list_price=None, list_price_min=1800, list_price_max=2400)]
        if name == "NEW_LISTINGS":
            records = [dict(item, is_new_construction=True),
                       dict(other, listing_date_source="last_status_change_date",
                            days_since_listed=0, list_date="2026-12-11")]
        if name == "CHANGES_LATEST":
            payload = {"pool_listings": {"newly_active": [{"property_id": "2"}]}}
        else:
            payload = records if name == "COMPILED" else {"records": records}
        path.write_text(json.dumps(payload))
    outfile = tmp_path / "dashboard.html"
    monkeypatch.setattr(dashboard, "OUT", outfile)
    dashboard.main()
    script, = re.findall(r"<script>(.*?)</script>", outfile.read_text(), re.DOTALL)
    checks = """
    for(const m of ['distress','new','pool','land','caves','wheaton','soon','rent']){
      setMode(m);
      for(const view of ['cards','list']){
        setDensity(view);
        assert.equal(_lastFiltered.length,currentData().length,m);
        assert.ok(!$('grd').innerHTML.includes('</script><img>'));
        assert.ok(!$('grd').innerHTML.includes('javascript:'));
      }
    }
    assert.ok(marketTime(currentData()[0]).includes('0 MLS DOM'));
    assert.ok(marketTime(currentData()[0]).includes('5d since listed'));
    assert.ok(marketTime(currentData()[0]).includes('150 cumulative DOM'));
    assert.match($('grd').innerHTML,/1,800–.*2,400\\/mo/);
    $('fP').value='1799';go();assert.equal(_lastFiltered.length,0);
    $('fP').value='1800';go();assert.equal(_lastFiltered.length,1);
    clearFilters();
    setMode('pool');applyChangeFilter('new');
    assert.equal(mode,'pool');assert.equal(_lastFiltered[0].address,'Two');
    setMode('distress');$('fD').value='foreclosure';go();
    assert.equal(_lastFiltered.length,1);
    assert.ok($('sA').innerHTML.includes('<td>0</td>'));
    assert.ok(!$('sD').innerHTML.includes('fixer'));
    $('fD').value='as-is';go();assert.equal(_lastFiltered[0].address,'Two');
    clearFilters();setMode('land');setDensity('cards');
    assert.ok($('grd').innerHTML.includes('PINs matched'));
    $('fQ').value='998-010';go();assert.equal(_lastFiltered.length,1);
    assert.equal(_lastFiltered[0].property_id,'2');
    clearFilters();$('fO').value='elapsed';go();assert.equal(_lastFiltered[0].property_id,'1');
    $('fO').value='cumulative';go();assert.equal(_lastFiltered[0].property_id,'2');
    clearFilters();setMode('new');$('fBuild').value='exclude';go();
    assert.equal(_lastFiltered.length,1);
    assert.ok($('grd').innerHTML.includes('Status change'));
    $('fDom').value='10';go();assert.equal(_lastFiltered.length,0);
    assert.equal(approxBadge({needs_review:true}).includes('Approx location'),false);
    assert.equal(stale({verified_at:'2000-01-01T00:00:00Z',is_stale:false}),true);
    assert.equal(e('a"b'), 'a&quot;b');
    """
    subprocess.run(["node"], input=DOM_STUB + script + checks, text=True, check=True, timeout=10)
