# Listing verification

The primary feed is Realtor.com through HomeHarvest. Repeating a lookup checks freshness but does not constitute independent-source corroboration. Alternate search links help an operator cross-check a property.

## Discovery and status

- City and ZIP searches are merged in configuration order. A foreclosure-specific hit supplements a broader hit. Active, sold and pending observations for the same ID remain distinct. County passes run once per scan.
- Reject incompatible or missing statuses, negative flags, active-under-contract evidence, incompatible source listing statuses and unresolved pending dates. Keep pre-market and rental inventory separate.
- Sold checks default to 90 days. Pending checks query current pending and contingent inventory without a date sort because the installed library adds an unsupported sort when a window is specified. Pending evidence takes priority. An older sale can be superseded by a later, explicitly dated listing with a different listing ID.
- Match by property ID and normalized unit-aware address. An unnumbered road name cannot eliminate unrelated parcels. A conflicting property ID blocks an address-only fallback on recheck.
- Full rechecks use current for-sale searches by ZIP, then city and state for misses. They bypass the discovery cache. Missing required coverage aborts the run. Listing page rate limits and access blocks are inconclusive.
- County CSV matches require a unique active source row with the same address, city and ZIP. Unmatched notices remain local. Public data excludes imported notes and parcel IDs.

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

The staged worker rejects partial discovery errors, empty configured residential geography, missing negative inventory and unverified records. The release check reconciles counts, freshness of mode files, duplicate IDs, statuses, acreage, pre-market separation, dashboard row identity and Markdown coverage. Each daily delta compares the same mode with its previous dataset. Changed matching rules can generate additions or removals without any market event.
