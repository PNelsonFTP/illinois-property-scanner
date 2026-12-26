# Listing verification

The primary feed is Realtor.com through HomeHarvest. Repeating a lookup checks freshness but does not constitute independent-source corroboration. Alternate search links help an operator cross-check a property.

## Discovery and status

- City and ZIP searches are merged in configuration order. A foreclosure-specific hit supplements a broader hit. Active, sold and pending observations for the same ID remain distinct. County passes run once per scan.
- Reject incompatible or missing statuses, negative flags, active-under-contract evidence, incompatible source listing statuses and unresolved pending dates. Keep pre-market and rental inventory separate.
- Sold checks default to 90 days. Pending checks query current pending and contingent inventory without a date sort because the installed library adds an unsupported sort when a window is specified. Pending evidence takes priority. An older sale can be superseded by a later, explicitly dated listing with a different listing ID.
- Match by property ID and normalized unit-aware address. An unnumbered road name cannot eliminate unrelated parcels. A conflicting property ID blocks an address-only fallback on recheck.
- Full rechecks use current for-sale searches by ZIP, then city and state for misses. They bypass the discovery cache. Missing required coverage aborts the run. Listing page rate limits and access blocks are inconclusive.
- County CSV matches require a unique active source row with the same address, city and ZIP. Unmatched notices remain local. Public data excludes notes and parcel IDs from manual CSVs. The land view can include parcel IDs supplied in structured public listing data.

| Mode | Checks in the full workflow |
|---|---|
| Distressed | Status, town, score, composite rule, sold and pending, fresh lookup, optional detail URL |
| New and pool listings | Same-run city, ZIP and county inventory with sold and pending checks, plus recency or pool evidence |
| Large land | Configured county and hub searches, acreage and distance, negative inventory, fresh lookup |
| Caves and bunkers | Regional feature evidence, distance band, negative checks for matching hubs, fresh lookup |
| Wheaton | City and two ZIPs, sold and pending for all three, fresh lookup |
| Coming soon | Dedicated filter with explicit pre-market evidence, quarantined from active modes |
| Apartments | Rental status, property type and rental geography |
| Sheriff watch | Independent, private lead list. No MLS availability claim |

## Release checks

The full worker compares each recorded search with the configured town, location, pass and listing type. Missing, repeated and failed searches stop promotion. Zero-row results remain valid where expected. Oswego includes an additional foreclosure search for ZIP 60538. Land checks cover sold and pending inventory in every configured county and hub. Regional areas with candidates require both checks even when every candidate overlaps another area.

The release check reconciles counts, per-row verification times, duplicate IDs, statuses, acreage, pre-market separation, all displayed dashboard fields, the change digest and Markdown area counts. Staging recomputes each category's additions, removals and fixed-price cuts against its previous dataset. Advertised rent range changes use the same property and listing IDs, with at least one comparable endpoint. Changed matching rules can generate additions or removals without a market event.

## Listing age and transitions

Current MLS DOM comes from the exact Days on Market field. Cumulative DOM is stored and displayed separately, and never substitutes for current DOM. Elapsed days use Chicago calendar dates and a genuine list date. An estimated status-change date does not establish listing age. The current DOM alone contributes the market-time component of the score.

Different listing IDs for the same property do not produce a price cut. Distressed histories begin a separate price and DOM series when the listing ID changes. A later listing requires a new list date after the previous verified observation. The interval is the number of days since that observation. No offline or withdrawal duration is inferred. Older history mixed cumulative and current observations, so only explicitly typed current DOM is charted.

The live lookup keeps distinct listing IDs for the same property, including farms marketed in multiple categories. A different listing alone cannot reverify an earlier listing. Sold negatives can be superseded only by a distinct, dated, current listing after every recorded sale. Pending or contingent status still takes precedence.
