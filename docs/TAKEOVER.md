# Maintenance review • December 12, 2026

## Prior records

The prior release was December 11. Both configured repositories and the original checkout pointed to the same revision. The project uses JSON, Markdown, local history and rejection files. No separate database or vault connector was configured.

- Reconciled 63 original snapshots and 63 corresponding change reports. Their counts matched. The latest stored compilation matched the December 11 dataset byte for byte. All 343 dated rejection files had matching counts, covering 113,136 rejections.
- Restored the initial July 7 baseline of 89 observations from the original Git blob. All 61 committed dataset revisions were represented in the resulting 64 local snapshots. Three additional historical scans existed only in the local archive. A July 20 revision added alternate URLs to existing observations.
- Replayed six historical raw files containing 1,724 observations into local history. Processed the 99 legacy rows separately. Replays can overlap, lack current status and remain excluded from live results. Raw files that were never retained cannot be reconstructed from compiled rows.
- The former workflow left raw snapshots in early Git revisions. Removing files from the current checkout does not remove them from prior commits. New input archives, CSVs, local diagnostics and sheriff notices are excluded from the publisher.

## December 12 acceptance run

The validated refresh took 208 seconds from discovery to final metadata, compared with roughly ten minutes between the prior scan stamp and its final output. Network conditions and inventory varied between runs. The new run used three workers, processed 3,025 residential observations, and completed 309 logical discovery calls with 15 cache hits, 16 retries, zero final failures and no reported source caps. A separate HTTP 429 on direct listing links stopped those probes. MLS rechecks remained available.

| Mode | December 11 | December 12 | Interpretation |
|---|---:|---:|---|
| Distressed | 50 | 56 | Nine additions and three removals under revised rules, with no price cuts among retained listings |
| New listings | 114 | 108 | 85 marked as new construction. Date fallbacks changed. |
| Pools | 97 | 95 | Negative inventory and evidence screening |
| Large land | 40 | 77 | All 40 retained. 22 flagged for location, acreage or possible cross-listing review. |
| Caves and bunkers | 7 | 9 | Nine reverified after screening 34 regional hubs |
| Wheaton | 56 | 57 | City and ZIP searches plus active recheck |
| Coming soon | 0 | 0 | Completed separately, no qualifying results |
| Apartments | 210 | 210 | Monthly rent ranges preserved |

The eight modes can overlap. Changes in thresholds, geographies and verification affect comparison with earlier releases. The browser checks exercise all eight modes with offline JavaScript fixtures.

## Changes made

| Finding | Change |
|---|---|
| Pending checks silently returned zero with the unsupported date sort | Use current pending and contingent inventory. Reject malformed responses and preserve negative observations across merges. |
| Individual workers reset counters and repeated county searches | Collect per-query evidence once per run, schedule towns dynamically, deduplicate repeated requests, run county sweeps once and merge in configuration order. |
| Land and mobile filters were passed as strings | Send property types as lists and preserve separate foreclosure search evidence. |
| The recheck stopped at 25 locations and assumed Illinois | Recheck all relevant ZIPs in parallel, then retry misses in the correct city and state. Stop detail probes after a host block. |
| Missing list dates made older listings appear new | Prefer the structured MLS listing date before last status change. Label the date source and new construction. |
| Distress keywords, HOA payment intervals, pool evidence and boundary checks produced false positives | Tighten matching and normalize monthly fees, dates, unit addresses and statuses. Require verified MLS matches for CSV leads. |
| The 40-mile land ring crossed unsearched county boundaries | Expand land searches from five to 13 counties. Retain distance and acreage thresholds. Flag approximate locations, text-only evidence and possible cross-listings. |
| Regional searches dominated runtime | Bound concurrency, request only needed listing fields, filter evidence before retaining rows and fetch negative checks for eligible hubs. |
| Markdown reports missed three markets and two REO rows | Generate area reports from actual coverage. Reconcile generated counts and dashboard IDs. Support change filters in all eight modes. |
| Old files could be replaced by partial or offline scans | Stage the full run, validate before promotion, roll back write errors, isolate historical previews and check the deployed Git blob. |
| No automated off-market discovery | Maintain a separate local [Kendall sheriff auction watch](https://kendallcountysheriff-il.roup.com/Auctions?page=1), reconciled against the numbered index. |

## Follow-up implementation

| Original priority | Implemented | Remaining limitation |
|---|---|---|
| 2 | [Private county watch](COUNTY_WATCH.md) checks three sheriff schedules, Kane weekly status and three treasurer calendars. | DuPage and LaSalle sheriff access remains restricted. Tax calendars supply dates only. |
| 3 | [Regional coverage](REGIONAL.md) includes 24 rural counties across seven states in addition to all 34 cities. The audit measures incremental property IDs. | Additional counties and actual road travel times remain open. |
| 4 | [Parcel checks](PARCELS.md) match supplied PINs against nine GIS layers, identify potential overlaps, compare polygon acreage and refine reliable city placeholders. | Partial sales and outdated parcel boundaries require independent confirmation. |
| 5 | Dashboard and Markdown separate calendar age, current MLS days and cumulative days. Distressed history tracks listing ID transitions and separates price histories. | Daily observations establish when a listing was last seen. They cannot prove withdrawal dates. |
| 6 | Successful regional discovery can resume for up to 15 minutes after interruption. Live status and negative checks run again. HomeHarvest calls now have scoped timeouts and latency measurements. | Other modes restart from fresh data. |
| 7 | [Encrypted local backups](EVIDENCE.md), restore verification, contact redaction and publication checks are in place. | Early public Git objects remain accessible. A second failure domain and independent key custody are still needed. |

## Follow-up collection on December 12

The final full scan took 221 seconds before publication. It completed 371 discovery calls without a final failure or reported cap. Regional discovery covered 34 cities and 24 counties. The counties added 4,857 IDs to the 49,440 distinct observed IDs. The 28 active regional results included two verified listings for one house, leaving 27 offerings. Both listing URLs remain available. Land checks matched 142 of 155 supplied PIN references and replaced eight city markers.

Compared with the first release that day, the revised scanner retained 53 of 56 distressed listings. Three had cumulative days that qualified under the previous calculation while their current listing days fell below the threshold. Five more records qualified for the seven-day window. The in-app change indicator compares consecutive scans, including unpublished local verification passes.

## Remaining work in priority order

| Priority | Follow-up | Why it remains open |
|---|---|---|
| 1 | Add a licensed second listing feed and measure missed, inactive and incorrectly classified listings on a reviewed sample by town. | Repeated searches of one provider cannot establish complete market coverage. Obtain feed access and a labeled reference set before reporting recall. |
| 2 | Obtain permitted DuPage and LaSalle sheriff exports and parcel-level tax lists. | DuPage automated listing access is excluded. Other sources need stable formats, cancellation checks and parcel matching. Keep those leads separate until verified. |
| 3 | Fill geographic gaps in regional cave searches using additional ZIP or county partitions, with a query budget and overlap report. | The installed library treats area queries as named areas. A city hub does not cover every surrounding community. Drive times are straight-line estimates. |
| 4 | Reconcile flagged parcel splits, incomplete PIN lists and disputed positions with fresher county records. | Address-only merging can combine different tracts. City-center distance and text acreage still require review. |
| 5 | Confirm withdrawal intervals using a historical feed where available. | The two often disagree. Elapsed time can include withdrawn periods and must not silently change scores. |
| 6 | Extend interruption recovery beyond regional discovery if retries become costly. | Reusing a partly completed run needs strict data-age limits and a fresh status pass. Full retries currently favor consistency. |
| 7 | Coordinate any early Git history replacement and independent backup storage. | Coordinated history replacement affects both repositories and existing clones. No published history was rewritten. |
| 8 | Consider an always-on runner if the collecting device cannot stay available. | The current schedule uses the local checkout, credentials and private history. A hosted runner would need equivalent isolation and protected state. |

See [Operations](OPERATIONS.md), [Verification](VERIFICATION.md) and [Publishing](PUBLISHING.md) for the current workflow.
