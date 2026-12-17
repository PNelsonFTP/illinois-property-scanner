# Illinois Property Scanner

[Open the live dashboard](https://pnelsonftp.github.io/illinois-property-scanner/dashboard/distressed-property-dashboard.html) · [Operations](docs/OPERATIONS.md) · [Verification](docs/VERIFICATION.md) · [Review and backlog](docs/TAKEOVER.md)

The scanner follows northern Illinois properties using Realtor.com listing data through HomeHarvest. Its 12 target areas are Wheaton, Oswego, Sandwich, Somonauk, Lake Holiday, Leland, Earlville, Waterman, Sheridan, Yorkville, Plano and Hinckley. Lake Holiday includes Wildwood under the Sandwich mailing address. Sheridan stays separate.

## Morning run

Use Python 3.12 on macOS or Linux, Git and Node.js for the dashboard interaction tests. The checked-in CI runs the offline suite. Network access is required for live discovery and publishing.

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt pytest
.venv/bin/python -m pytest -q
.venv/bin/python scripts/morning.py
```

Use `scripts/morning.py --publish` **instead of** the final command to run once and publish to the configured repositories. It checks the checkout and remote revisions, runs tests, collects private sheriff-sale leads, runs the full staged scan, validates every view, commits generated files, pushes both remotes and compares the deployed dashboard with the commit. See [Publishing](docs/PUBLISHING.md) for prerequisites and recovery.

Use `.venv/bin/python scripts/morning.py --catch-up` to check for a missing morning release after 06:00 Chicago time. A per-user macOS agent can catch up after sleep or login even when Codex is closed. See [Operations](docs/OPERATIONS.md) for installation, verification and recovery. Use `.venv/bin/python scripts/morning.py --validate` to check an existing full release offline. The scanner requires no external database, model API or web server. The local schedule stays on the configured Mac.

## Outputs

| Dashboard mode | Scope | File |
|---|---|---|
| Distressed | Scored active listings with seller or condition signals | `v2_compiled.json` |
| New to market | Seven-day window by default, with date source | `data/new_listings_7d.json` |
| Homes with pools | Residential pool evidence by type | `data/pool_listings.json` |
| Large land | Land and farm tracts of 20+ acres within 40 miles of Lake Holiday | `data/large_land.json` |
| Caves and bunkers | 34 cities and 24 counties with feature evidence | `data/caves_listings.json` |
| Wheaton | For-sale inventory in Wheaton 60187 and 60189 | `data/wheaton_listings.json` |
| Coming soon | Pre-market listings held separately | `data/coming_soon.json` |
| Apartments for rent | Wheaton and Somonauk / Lake Holiday area | `data/apartments_rent.json` |

Modes overlap. An appearance in multiple modes is one property with multiple qualifying features. The Markdown collection under `distressed-properties/` covers distressed listings only. The [county watch](docs/COUNTY_WATCH.md), [parcel review](docs/PARCELS.md) and [regional audit](docs/REGIONAL.md) are summarized privately on the collecting device in `data/audit/morning-review-latest.md`. See [evidence recovery](docs/EVIDENCE.md) for encrypted backups.

## More detail

[Configuration](docs/CONFIGURATION.md) · [Modes](docs/MODES.md) · [Architecture](docs/ARCHITECTURE.md) · [Acreage](docs/ACREAGE.md) · [Release history](CHANGELOG.md)
