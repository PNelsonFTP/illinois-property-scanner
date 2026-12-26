# Regional cave and bunker searches

The scanner queries 34 named cities plus 24 rural counties in seven states. The installed HomeHarvest version resolves cities and counties to named areas. Its radius parameter only applies to an address, so the 60-mile hub setting does not guarantee a circle around each city. The county searches supplement the cities.

## Why these counties

County selection targets karst, terrain where soluble rock can create caves and sinkholes. This is one way to prioritize rural listings beyond city boundaries. County geology alone never qualifies a listing.

| State | Counties | Basis for prioritization |
|---|---|---|
| IL | Jo Daviess, Monroe, Hardin | [Illinois State Geological Survey](https://isgs.illinois.edu/research/hazards/) and [Illinois natural areas inventory](https://naturalheritage.illinois.gov/content/dam/soi/en/web/naturalheritage/documents/Natural%20Areas%20Inventory%20of%20Department%20Property_1974.pdf#page=33) |
| IN | Crawford, Harrison, Lawrence, Orange, Owen, Washington | [Indiana karst map and investigation guidance](https://www.in.gov/idem/cleanups/files/remediation_tech_guidance_karst_memo.pdf#page=2) |
| KY | Barren, Edmonson, Hart | [National Park Service overview of the Mammoth Cave region](https://www.nps.gov/places/mammoth-cave-national-park.htm) |
| MO | Perry, Pulaski, Shannon, Stone | [Perryville karst region](https://dnr.mo.gov/document-search/perry-county-karst-watershed-management-plan-summary-pub3067/pub3067), [Missouri cave geology](https://dnr.mo.gov/land-geology/geology/karst-missouri/caves) and surrounding Ozark inventory |
| AR | Carroll, Newton, Stone | [Northwest Arkansas cave terrain](https://www.arkansas.com/experiences/discover/attraction-listings/cosmic-cavern), [Buffalo National River](https://www.nps.gov/buff/learn/news/significant-damage-to-fitton-cave-discovered-at-buffalo-national-river.htm) and [Blanchard Springs](https://www.arkansas.com/state-parks/explore/parks/blanchard-springs-caverns) |
| TN | Van Buren, Warren, White | [Tennessee Cumberland Plateau natural areas](https://www.tn.gov/environment/natural-areas/what-we-do/sna/cu.html) |
| MI | Alpena, Presque Isle | [Michigan DNR overview of Rockport](https://www.michigan.gov/recsearch/parks/Rockport) |

## Coverage and cost

- The `caves_bunkers` section of [config.yaml](../config.yaml) reserves up to 96 additional logical searches for counties. The scanner checks the worst-case cost before fetching. Pagination, provider retries and the final MLS recheck are separate from this budget. The concurrency limit remains three area workers.
- Every city retains the additional land and farm query. During a December 12, 2026 spot check, the land query returned an extra property ID in both Glasgow, KY and Eureka Springs, AR. The all-type queries returned 273 and 263 records, respectively. A Barren County search returned 369 records versus 273 in Glasgow. These are raw counts from separate searches.
- County searches count all returned rows before applying pending and contingent flags locally. At 200 rows or more, a dedicated land and farm pass provides another opportunity to find listings near page boundaries. Below that threshold the full county result fits in one page, so the default skips the extra land query. Set `county_land_pass_paginated_only` to false to request both passes everywhere.
- Positive discovery retains feature matches and compact identifiers for overlap counts. A short-lived local checkpoint can reuse that filtered result after an interruption. The scanner always obtains fresh sold and pending checks for partitions with matches. Active candidates still undergo the independent MLS recheck.
- A county-wide query resolving entirely to another state or county raises an error when the response provides those fields. With both groups configured, losing all identifiable inventory in either cities or counties stops the run. Review the private fetch report for caps, errors and empty responses.

## Interpreting the audit

Private `data/raw/caves-candidates-<UTC>.json.gz` files preserve the positive feature matches before final screening. They omit unfiltered regional inventory and negative queries. The collector stops if these candidates exceed 500 rows or 8 MiB of serialized row data. These archives cannot serve as residential replay inputs.

Each successful staged run with `coverage_audit` enabled produces a private `data/audit/caves-coverage-<UTC>.json`. The file contains counts and area names. The scanner counts identifiers once, in configured order, with cities before counties. It prefers a property ID, falls back to a listing ID or link, and omits unidentified rows from overlap counts.

| Field | Meaning |
|---|---|
| `additional_county_ids` | Distinct inventory identifiers found beyond the city searches, before feature screening |
| `additional_county_candidates` | Additional text matches before active-status, distance and verification checks |
| `candidate_rows` | Feature matches in the area before deduplication, including matches shared with other searches |
| `overlap_ids` | Identifiers already found in earlier areas |
| `extra_land_ids` | Distinct identifiers from the supplemental land pass beyond the same area's all-type query |
| `empty_areas` | Named areas that returned zero rows for the all-type query |
| `county_queries` | Logical county searches including any checkpoint hits and negative checks |

The published list includes evidence retained after verification. It can contain different offers for overlapping tracts. The geography is selective. Descriptions may omit a feature or describe a nearby attraction, and a listing can remain undiscovered outside the configured partitions. Drive hours use straight-line distance divided by 55 mph and can substantially underestimate road time near the Great Lakes.

## Overlapping listings

Recheck individual listings before consolidating distinct property IDs for a single-family home. The rule requires a matching numbered address, city, ZIP, state, date, price, feature, home details, lot size and identical substantial remarks. The dashboard retains alternate links and flags the map location for review. This rule never collapses separate land tracts or apartment units.
