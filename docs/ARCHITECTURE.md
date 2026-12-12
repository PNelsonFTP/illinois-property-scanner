# Architecture

The morning entry point is `scripts/morning.py`. It runs the offline suite, the independent private auction watch and `scan.py refresh full`. Publication is optional. Data collection, matching, verification, ranking and rendering are deterministic Python and JavaScript operations with no language-model calls.

| Layer | Files and responsibilities |
|---|---|
| Orchestration | `scan.py` dispatches profiles and mode helpers. `scripts/parallel_full_refresh.py` coordinates one merged discovery and all requested views. |
| Isolation | `scanner/pipeline.py` locks the checkout for the staged refresh, copies inputs and Python files, runs the worker, validates and promotes generated files with rollback on errors. |
| Live data | `scanner/fetch.py` adapts HomeHarvest, bounds network work, tracks discovery health, preserves separate negative observations and writes compressed raw snapshots. The request cache lasts one run. |
| Eligibility | `normalize.py`, `geo.py`, `status.py`, `verify.py` and `dedup.py` handle identity, location, current status, sales and contracts. |
| Distressed | `distress.py`, `compile.py`, `public_records.py`, `lh_features.py`, `links.py` and `assessor.py` apply the configured rules and attach evidence and reference links. |
| Other views | `new_listings.py` and `pool_listings.py` use merged discovery. `large_land.py`, `caves.py`, `wheaton_listings.py`, `coming_soon.py` and `apartments_rent.py` use specialized passes. |
| Persistence | `audit.py`, `history.py` and `io_records.py` maintain local snapshots, rejection reasons, listing histories and changes. `scripts/reconcile_history.py` checks local history against Git. |
| Presentation | `build_dashboard.py` embeds a reduced projection of all modes. `build_markdown.py` writes the distressed collection. Git preserves released datasets and reports. |

The [dataset map](../README.md#outputs) names the public files. `data/last_scan.json` records timing, coverage and counts. `data/changes_latest.json` contains per-mode deltas. `data/history/`, `data/raw/`, `data/preview/` and `data/audit/` are local. Regional discovery retains short-lived, filtered [checkpoints](OPERATIONS.md#regional-recovery). [County sources](COUNTY_WATCH.md) and the daily review remain private. [Evidence backups](EVIDENCE.md) live outside Git. Do not treat public Git as a backup of local-only evidence.
