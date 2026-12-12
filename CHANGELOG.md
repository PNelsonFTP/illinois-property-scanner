# Changelog

## 2026-12-12

- Expanded sheriff and tax checks, regional coverage and county PIN matching. Added a private daily review, verified encrypted backups and short-lived regional recovery.
- Split MLS current and cumulative days from listing age. Prevented false price cuts across listing IDs and matched simultaneous farm and residential listings by their exact IDs.

- Added a staged eight-mode morning workflow, private Kendall auction watch, Git history reconciliation and verification of deployed HTML.
- Restored pending and typed searches, removed the recheck location limit, improved date and price handling, and expanded the land footprint.
- Added per-mode changes, source health, review flags, compressed private archives and offline regression tests.
- See the [review and backlog](docs/TAKEOVER.md).

## 2026-08-01

- Documentation overhaul: README rewrite, new `docs/` set (modes, publishing, verification, acreage, architecture, configuration, operations, improvement backlog).
- Live refresh published: ~149 distressed, 93 new/7d, 58 pools, 43 large land.

## 2026-07-30

- Added **Large land (20+ ac)** mode within 40 miles of Lake Holiday (county/hub MLS sweeps, sold/pending negatives).
- Fixed acreage misreads of fractional lots (`.58` / `.43` acres).
- Land mode is all-or-nothing (does not add cities to location toggles).
- Homes-with-pools mode, $/sqft sorting, Zillow/Google-first open links.
- GitHub Pages is the primary viewing surface (`public` + `origin` remotes).

## 2026-07 (earlier)

- Optional towns: Leland, Earlville, Waterman, Sheridan.
- Reverify / audit / change-detection pipeline.
- New-to-market (7-day) view.
- Parallel full refresh script for faster discovery with a single accuracy gate.

## v3 (initial automation)

- Replaced one-time manual snapshot with live Realtor.com (HomeHarvest) scanning.
- MLS status verification; pending/contingent/sold exclusion.
- Portable project paths; interactive HTML dashboard + markdown exports.
