# Private county watch

The morning workflow runs `.venv/bin/python scripts/sheriff_watch.py` separately from the eight listing modes. Four workers share the independent reads. The watch writes a timestamped report and `data/audit/sheriff-watch-latest.json` with owner-only permissions. These files stay local. Sheriff leads never establish current MLS availability. Check the linked official schedule for last-minute changes.

## Coverage

| County | Public source | Rule |
|---|---|---|
| Kendall | [Sheriff](https://www.kendallcountyil.gov/offices/sheriff/civil-process/sheriff-sales) and [Roup index](https://kendallcountysheriff-il.roup.com/Auctions?page=1) | Reconcile distinct auction IDs to the advertised total across all numbered pages. Keep only future upcoming cards matching an enabled town. |
| Kane | [Sheriff foreclosure division](https://www.kanesheriff.com/Pages/Civil-Warrants-Division.aspx), [foreclosure schedule](https://applications.kanecountyil.gov/foreclosures/foreclosures.pdf) and [weekly status](https://www.kanesheriff.com/Documents/Foreclosures/Weekly%20sales%20opening%20bid%20list.pdf) | Require a posting within seven days and check page and weekly row totals. On the weekly sale date, require an active case in both files. Mark future dates awaiting status. Withhold same-day leads lacking weekly confirmation. The sheriff lists a 9 AM start. ZIPs absent from the schedule stay blank. |
| DeKalb | [Sheriff current sales](https://dekalbcountyilsheriff.org/sheriffs-sale/) | Read the public monthly Current Sales PDF directly. Require a posting within 14 days, a sale date and time, and one address per case. Exclude cancellations and continuances. Cross-check target cities against their ZIPs. |
| DuPage, Kane, LaSalle | [DuPage Treasurer](https://www.dupagecounty.gov/elected_officials/treasurer/tax_sale_information.php), [Kane Treasurer](https://treasurer.kanecountyil.gov/Pages/Tax-Sale-Information.aspx), [LaSalle Treasurer](https://lasallecountytreasurer.com/schedule/) | Monitor each posted annual tax sale date separately. Require the printed weekday and date to agree. Label past dates explicitly. No parcel lists, ownership claims or property leads are derived from these dates. |

## Report fields and failures

- `count` and `records` retain the original Kendall results. `county_count` and `county_records` contain the additional Kane and DeKalb leads. Entries are scheduled events and can overlap other sources. They carry the source county even where a city crosses a county line.
- `coverage` records per-source counts, freshness, withheld entries and skips. `tax_calendars` holds dates, source URLs and collection health. A date marked `past` means the announced start date passed. It does not predict next year's date.
- `enabled_sources_complete` covers the three enabled sheriff sources and three treasurer calendars. A failure returns a nonzero watch status while retaining independent source results. Check for changes to the county document format or posted date before using a partial report. The county watch is independent of MLS validation.
- DeKalb's county site can reject automated access to its landing page. The separately published monthly PDF was accessible. Its URL follows the [December 2026 publication](https://dekalbcountyilsheriff.org/wp-content/uploads/2026/12/SHERIFF-SALE-SCHEDULE-2026.pdf) pattern. For the first 14 days of a month only, a missing PDF (HTTP 404) permits one previous-month check with the same freshness test. A denied request stops collection for that source. A filename change requires a parser update.
- Only projected address, location, sale time, status and source information are retained for leads. The watch discards raw documents, case numbers, named parties, firms and money fields. Its fixed document URLs reject redirects and oversized responses.

## Coverage limits

The [DuPage sheriff site](https://www.dupagesheriff.gov/robots.txt) excludes general crawlers. [LaSalle sheriff](https://www.lasallecountyil.gov/526/Civil-Process---Paper-Service) refers upcoming sales to [Public Notice Illinois](https://www.publicnoticeillinois.com/Terms-of-Use.aspx), whose terms exclude automated collection. [Intercounty](https://eadn-wc05-12514914.nxedge.io/wp-content/uploads/2024/04/Terms_and_Conditions_IC.pdf) and [The Judicial Sales Corporation](https://www.tjsc.com/Home/Terms) also restrict automation. These services stay outside the scanner pending permission or an approved feed. The [DeKalb Treasurer](https://dekalbcounty.org/departments/treasurer-collector/frequently-asked-questions/delinquent-tax-sale-information/) and Kendall treasurer returned access restrictions in the initial checks. Paid and restricted delinquency lists are excluded.
